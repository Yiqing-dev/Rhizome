# SPDX-License-Identifier: Apache-2.0
"""What a paper itself says can be found: statements with their limits, issues, cards and reports, not
only the names of assets (R07: I1, I3, I4)."""

import json

import pytest
import yaml
from sqlalchemy import select, text

from conftest import example
from rhizome.db.models import ChunkEmbedding, DocumentChunk, Edge, Entity, Extraction, HumanDecision, ReviewCard
from rhizome.pipeline import decisions
from rhizome.pipeline import evidence_index as ix
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.ingest import ingest_text
from rhizome.pipeline.rebuild import rebuild
from rhizome.services import documents
from rhizome.services.recall import recall, recall_plan
from rhizome.services.search import Filters, search, search_page

CLAIM = "Chromatin accessibility changes precede expression changes along root developmental trajectories."

# one word per place, found nowhere else
MARKED = yaml.safe_load("""
rxf_version: 1
prompt_version: test
depth: deep
paper: {doi: 10.5555/rhz.marked.1, title: Marked paper about axolotl limbs, year: 2024, type: [research], organisms: [Ambystoma mexicanum]}
topics: [{name: limb regeneration, relation: about}]
claims:
  - {text: Blastema cells keep positional memory after amputation., evidence_type: causal, evidence: Fig. 7 zanzibarite,
     boundary: Only shown in juveniles kept at quokkadelic temperature., logic_jump: false}
assets:
  datasets: [{name: Axolotl blastema counts, organism: Ambystoma mexicanum, tissue: vombatusine limb, modality: scRNA-seq, role: produces}]
  methods: [{name: LimbTrace, role: proposes, io: numbatish barcodes -> lineage tree}]
  ideas: [{text: Reuse positional priors for organoid patterning., origin: model,
           transfer: {type: cross-problem, to: organoid engineering, barrier: Needs a bilbyform scaffold.}}]
issues:
  - {severity: major, location: Fig. 2, text: The control lacks a pademelonic arm., test: Repeat with a potoroovian washout.}
review_cards:
  - {q: "Which stage was used for the bettongular assay?", a: The dunnartic stage., about: LimbTrace}
""")
MARKS = {"quokkadelic": ("claim_statement", "claim"), "zanzibarite": ("claim_statement", "claim"),
         "vombatusine": ("asset_context", "dataset"), "numbatish": ("asset_context", "method"), "bilbyform": ("asset_context", "idea"),
         "pademelonic": ("issue", "work"), "potoroovian": ("issue", "work"),
         "bettongular": ("card", "method"), "dunnartic": ("card", "method")}


@pytest.fixture()
def embedded(monkeypatch):
    """Every text the embedding model is given."""
    from rhizome.ml import get_embedder

    seen: list[str] = []
    emb = get_embedder()
    real = emb.embed
    monkeypatch.setattr(emb, "embed", lambda texts: (seen.extend(texts), real(texts))[1])
    return seen


def take(s, doc, name="t.yaml", **kw):
    r = ingest_text(s, yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), name, **kw)
    assert r.ok, r.report
    s.flush()
    return r


def rows(s):
    return {c.chunk_key: (c.work_key, c.entity_key, c.source_kind, c.item_path, c.text, c.text_hash, json.dumps(c.meta_json, sort_keys=True))
            for c in s.execute(select(DocumentChunk)).scalars()}


def hits(s, q, **f):
    return search(s, q, Filters(**f), limit=10)


@pytest.mark.parametrize("q", ["pseudotime", "time-resolved sampling"])
def test_a_condition_only_in_the_boundary_is_recalled(library, session, q):
    """The gap this index closes: both returned nothing before, with the untouched example."""
    for found in (recall(session, q), recall_plan(session, q)["results"], hits(session, q)):
        h = next(h for h in found[:5] if h["type"] == "claim" and h["name"] == CLAIM)
        v = h["matched_evidence"][0]
        assert (v["work_key"], v["evidence"], v["logic_jump"]) == ("work:doi:10.5555/rhz.example.0001", "Fig. 3B", True)
        assert v["boundary"] == "Pseudotime ordering; no time-resolved sampling." and v["field"] == "boundary"
        assert v["snippet"] in session.execute(select(DocumentChunk.text).where(DocumentChunk.chunk_key == v["chunk_key"])).scalar_one()
        assert v["item_path"] == "claims[1]" and v["verification"] == "unverified"


def test_the_chinese_question_on_the_english_example_is_recorded_as_it_is(library, session):
    """The built-in light models do not translate: this stays a known miss (a multilingual model finds it).
    A bilingual question in the export (test_retrieve_when.py) is what makes it a hit offline."""
    assert recall(session, "拟时序能证明真实的先后顺序吗？") == []


def test_every_place_is_found_by_word_and_given_to_the_embedder(session, embedded):
    r = take(session, MARKED)
    link = documents.attach(session, session.get(Entity, r.work_id), "# Notes\n\nThe kowarioid passage.".encode(), role="report", name="r.md")
    documents.index_link(session, link)
    for mark, (kind, etype) in MARKS.items():
        assert any(mark in t for t in embedded), mark
        h = hits(session, mark)[0]
        assert h["type"] == etype, mark
        v = h["matched_evidence"][0]
        assert (v["source_kind"], v["work_id"], mark in v["snippet"].lower()) == (kind, r.work_id, True), mark
    assert any("Notes" in t and "kowarioid" in t for t in embedded)
    assert not any("kowarioid" in (v["snippet"]) for h in hits(session, "kowarioid") for v in h["matched_evidence"])
    p = hits(session, "kowarioid", scope="reports")[0]
    assert (p["kind"], p["source_kind"], p["work_id"], p["locator"]["lines"]) == ("passage", "report", r.work_id, [1, 3])
    assert "id" not in p and p["result_key"] == f"passage:{p['chunk_key']}"


def test_none_of_it_reaches_the_text_entities_are_matched_by(session, embedded):
    from rhizome.pipeline.graph import entity_text

    take(session, MARKED)
    everything = " ".join(entity_text(e) for e in session.execute(select(Entity).where(Entity.type != "work")).scalars()).lower()
    for mark in ("quokkadelic", "zanzibarite", "pademelonic", "potoroovian", "bettongular", "dunnartic"):
        assert mark not in everything


def test_rebuilding_changes_nothing_and_embeds_nothing(library, session, embedded):
    take(session, MARKED)
    before, top = rows(session), {q: [h["key"] for h in hits(session, q)[:5]] for q in ("quokkadelic", "pseudotime", "RootNet input")}
    for _ in range(2):
        embedded.clear()
        out = rebuild(session, backup=False)
        assert out["evidence"]["changed"] == out["evidence"]["removed"] == out["evidence"]["embedded"] == 0
        assert not any("quokkadelic" in t for t in embedded)
        assert rows(session) == before
        assert {q: [h["key"] for h in hits(session, q)[:5]] for q in top} == top
        n = session.execute(text("select count(*) from chunk_fts where chunk_fts match '\"quokkadelic\"'")).scalar_one()
        assert n == 1


def test_searching_leaves_no_trace_in_the_learning_history(library, session):
    from rhizome.services import recall as r

    cards = session.execute(select(ReviewCard.id, ReviewCard.state, ReviewCard.due, ReviewCard.introduced_at)).all()
    r._seen.clear()
    hits(session, "Which TF family gates the transition")
    recall_plan(session, "TCP factors", scope="all")
    assert not r._seen
    assert session.execute(select(ReviewCard.id, ReviewCard.state, ReviewCard.due, ReviewCard.introduced_at)).all() == cards


# ---- I3: what is withdrawn stays away -------------------------------------------------------------

def test_a_retracted_export_is_gone_at_once_and_back_after_undo(session):
    r = take(session, MARKED)
    session.commit()
    d = decisions.record(Graph(session), "retract", {"work": r.work_key, "extraction_ids": [r.extraction_id], "reason": "test"})
    for mark in MARKS:  # before any rebuild
        assert not any(mark in v["snippet"].lower() for h in hits(session, mark) for v in h["matched_evidence"]), mark
    rebuild(session, backup=False)
    assert session.execute(select(DocumentChunk.id)).all() == []
    assert session.execute(select(ChunkEmbedding.chunk_key)).all() == []
    decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    for mark, (kind, _t) in MARKS.items():  # the cards too: nobody suspended them
        assert hits(session, mark)[0]["matched_evidence"][0]["source_kind"] == kind, mark


def test_rejected_entities_edges_and_invalid_accessions_do_not_come_back(library, session):
    g = Graph(session)
    decisions.record(g, "reject_entity", {"key": "method:repo:github.com/rhizome-examples/rootnet"})
    for q in ("paired snRNA counts cell-type specific GRN", "Which TF family gates the meristem"):
        for h in hits(session, q):
            assert h["name"] != "RootNet" and not any("RootNet" in v["snippet"] for v in h["matched_evidence"])
    claim = session.execute(select(Entity).where(Entity.canonical_name == CLAIM)).scalar_one()
    ed = session.execute(select(Edge).where(Edge.dst == claim.id, Edge.type == "supports")).scalar_one()
    ed.status = "rejected"
    session.flush()
    assert not any(h["matched_evidence"] for h in hits(session, "pseudotime"))

    doc = json.loads(json.dumps(MARKED))
    doc["paper"].update(doi="10.5555/rhz.marked.2", title="Another marked paper")
    doc["assets"]["datasets"] = [{"accession": "GSE12", "database": "GEO", "tissue": "thylacinid ear", "role": "produces"},
                                 {"accession": "not-an-accession", "database": "GEO", "tissue": "numbered bandicootine ear", "role": "uses"}]
    take(session, doc, "bad.yaml")
    ex = session.execute(select(Extraction).where(Extraction.work_key == "work:doi:10.5555/rhz.marked.2")).scalar_one()
    assert ex.meta["item_keys"]["assets.datasets[1]"] is None
    assert hits(session, "thylacinid")[0]["matched_evidence"]
    assert not any(h["matched_evidence"] for h in hits(session, "bandicootine"))
    rebuild(session, backup=False)
    assert not any(h["name"] == "RootNet" for h in hits(session, "RootNet"))
    assert not session.execute(select(DocumentChunk.id).where(DocumentChunk.entity_key.like("%rootnet"))).all()


def test_suspended_cards_are_not_found_and_new_ones_are(library, session):
    from rhizome.services.cards import suspend

    q = "Which TF family gates the meristem-to-elongation transition in the root atlas?"
    v = next(v for h in hits(session, q) for v in h["matched_evidence"] if v["source_kind"] == "card")
    assert v["item_path"] == "review_cards[0]"
    suspend(session, v["card_id"], True)
    assert not any(x["source_kind"] == "card" and x["chunk_key"] == v["chunk_key"] for h in hits(session, q) for x in h["matched_evidence"])
    suspend(session, v["card_id"], False)
    assert any(x["chunk_key"] == v["chunk_key"] for h in hits(session, q) for x in h["matched_evidence"])


def test_a_merge_moves_the_records_and_undoing_it_moves_them_back(library, session):
    doc = json.loads(json.dumps(MARKED))
    doc["paper"].update(doi="10.5555/rhz.marked.3", title="Marked paper about axolotl limbs, second edition")
    a, b = take(session, MARKED), take(session, doc, "b.yaml")
    before = rows(session)
    g = Graph(session)
    d = decisions.record(g, "merge", {"from": b.work_key, "into": a.work_key})
    assert {v["work_id"] for h in hits(session, "quokkadelic") for v in h["matched_evidence"]} == {a.work_id}
    assert not session.execute(select(DocumentChunk.id).where(DocumentChunk.work_key == b.work_key)).all()
    rebuild(session, backup=False)
    assert len([v for h in hits(session, "quokkadelic") for v in h["matched_evidence"]]) == 2  # both exports, one paper
    decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    assert rows(session) == before


def test_a_split_takes_its_statements_along(session):
    one, two = json.loads(json.dumps(MARKED)), json.loads(json.dumps(MARKED))
    two["paper"].update(doi="10.5555/rhz.marked.4", title="Zebrafish fins remember")
    two["claims"][0].update(boundary="Only in monotremic zebrafish.")
    a, b = take(session, one), take(session, two, "two.yaml")
    g = Graph(session)
    claim = session.execute(select(Entity).where(Entity.type == "claim")).scalar_one()
    decisions.record(g, "split", {"key": claim.key, "new_name": "Zebrafish fin cells keep positional memory.",
                                  "edges": [{"src": b.work_key, "dst": claim.key, "type": "supports"}]})
    for _ in range(2):
        got = {q: [(h["name"], [v["work_id"] for v in h["matched_evidence"]]) for h in hits(session, q) if h["matched_evidence"]]
               for q in ("quokkadelic", "monotremic")}
        assert got["quokkadelic"] == [("Blastema cells keep positional memory after amputation.", [a.work_id])]
        assert got["monotremic"] == [("Zebrafish fin cells keep positional memory.", [b.work_id])]
        rebuild(session, backup=False)


# ---- I4: with less than the full index --------------------------------------------------------------

def test_without_a_word_index_and_for_two_letter_words(library, session, monkeypatch):
    doc = json.loads(json.dumps(MARKED))
    doc["claims"][0]["boundary"] = "只在低温下成立, at pH 5"
    r = take(session, doc)
    for q in ("低温", "pH"):  # shorter than a trigram
        assert any(v["work_id"] == r.work_id for h in hits(session, q) for v in h["matched_evidence"]), q
    from rhizome.services import evidence_search

    monkeypatch.setattr(evidence_search, "has_fts", lambda s, table="entity_fts": False)
    for q in ("低温", "pseudotime", "potoroovian"):
        assert any(h["matched_evidence"] for h in hits(session, q)), q


def test_type_filters_hold_for_evidence_and_passages(session):
    r = take(session, MARKED)
    link = documents.attach(session, session.get(Entity, r.work_id), b"A numbatish passage.", role="report", name="r.md")
    documents.index_link(session, link)
    for scope in ("assets", "all", "reports"):
        found = hits(session, "numbatish", types=("method",), scope=scope)
        assert all(h["kind"] == "entity" and h["type"] == "method" for h in found), scope
    assert [h["kind"] for h in hits(session, "numbatish", scope="all")][:2].count("passage") == 1
    assert all(h["type"] == "claim" for h in hits(session, "memory", types=("claim",)))


def test_filters_that_drop_the_first_candidates_look_further(session, monkeypatch):
    """The best matches are all of another type: the wanted one is still found."""
    from rhizome.services import evidence_search

    monkeypatch.setattr(evidence_search, "WINDOW", 5)
    doc = json.loads(json.dumps(MARKED))
    doc["issues"] = [{"severity": "minor", "location": f"Fig. {i}", "text": "gliderine gliderine gliderine"} for i in range(30)]
    doc["claims"][0]["boundary"] = "A long condition in which, among many other words about the setting, gliderine appears once."
    take(session, doc)
    found = hits(session, "gliderine", types=("claim",))
    assert found[0]["matched_evidence"][0]["source_kind"] == "claim_statement"


def test_pages_follow_each_other_and_repeat(library, session):
    take(session, MARKED)
    whole = [h["result_key"] for h in search(session, "root regulatory limb memory", limit=30)]
    paged = [h["result_key"] for o in range(0, 30, 7) for h in search(session, "root regulatory limb memory", limit=7, offset=o)][:30]
    assert whole == paged and len(set(whole)) == len(whole)
    page = search_page(session, "root", limit=2)
    assert page["has_more"] and len(page["results"]) == 2 and page["index"]["records"] == "ready"


def test_an_empty_query_still_browses_with_totals(library, session):
    page = search_page(session, "", Filters(types=("claim",)), limit=2)
    assert page["total"] == 3 and page["has_more"] and "matched_evidence" not in page["results"][0]
    jump = search_page(session, "", Filters(logic_jump=True), limit=10)
    assert [h["name"] for h in jump["results"]] == [CLAIM] and jump["total"] == 1
    assert CLAIM not in [h["name"] for h in search_page(session, "", Filters(logic_jump=False), limit=10)["results"]]


def test_the_logic_jump_filter(library, session):
    q = "accessibility changes TCP transition"
    assert [h["name"] for h in hits(session, q, logic_jump=True)] == [CLAIM]
    rest = hits(session, q, logic_jump=False)
    assert rest and all(h["type"] == "claim" and h["name"] != CLAIM for h in rest)


def test_vectors_beyond_the_memory_budget_are_streamed(session, monkeypatch):
    doc = json.loads(json.dumps(MARKED))
    doc["issues"] = [{"severity": "minor", "location": f"Fig. {i}", "text": f"Point number {i} about sampling"} for i in range(40)]
    take(session, doc)
    from rhizome.pipeline.graph import embed_texts

    q = embed_texts(session, ["Point number 17 about sampling"], persist=False)[0]
    full = ix._ChunkVectors().nearest(session, "hashing-v1", q, ix.STRUCTURED)
    small = ix._ChunkVectors()
    small.BLOCK, small.BUDGET = 7, 7 * 1024 * 2
    for _ in range(2):
        small.reads = 0
        assert small.nearest(session, "hashing-v1", q, ix.STRUCTURED) == full
        assert small.reads >= len(full) // 7 - 1  # one block kept, the others read again
    assert small._used() <= small.BUDGET
    assert ix._ChunkVectors().nearest(session, "hashing-v1", q, ix.STRUCTURED, types=("method",)) != full


# ---- libraries from before the index ----------------------------------------------------------------

def older(s):
    """As 0.1.22 left it: no places in the exports, no records."""
    for ex in s.execute(select(Extraction).where(Extraction.kind == "rxf")).scalars():
        ex.meta = {k: v for k, v in ex.meta.items() if k != "item_keys"}
    ix.remove(s, ix._rows(s))
    s.execute(text("delete from kv where k in ('evidence_index', 'document_links')"))
    s.commit()


def test_an_older_library_is_caught_up_in_batches(library, session, embedded, monkeypatch):
    take(session, MARKED)
    before = rows(session)
    older(session)
    assert not ix.is_complete(session) and documents.due(session)
    assert recall(session, "pseudotime") == []  # as it was; the page says the index is partial
    assert search_page(session, "pseudotime")["index"]["records"] == "partial"
    monkeypatch.setattr(ix, "BACKFILL_BATCH", 1)
    asked = iter([False, False, True])
    out = ix.backfill(session, cancelled=lambda: next(asked, True))
    assert out == {"papers": 2, "complete": False} and 0 < len(rows(session)) < len(before)
    done = ix.backfill(session)
    assert done["complete"] and rows(session) == before
    embedded.clear()
    documents.index_all(session, scope="all")
    assert embedded == [] and rows(session) == before


def test_the_worker_queues_the_catch_up_once(library, session):
    from rhizome import jobs
    from rhizome.db.models import Job

    older(session)
    jobs.Worker().startup()
    jobs.Worker().startup()
    assert [j.kind for j in session.execute(select(Job).where(Job.kind == "index_documents")).scalars()] == ["index_documents"]
    j = jobs.run_next()
    assert j.status == "done" and j.result["status"] == "done" and j.result["records_complete"]
    session.expire_all()
    assert recall(session, "pseudotime") and not documents.due(session)


def test_a_long_run_hands_over_to_a_second_job_and_can_be_cancelled(library, session, monkeypatch):
    from rhizome import jobs

    older(session)
    monkeypatch.setattr(jobs, "INDEX_SLICE", -1.0)
    jid = jobs.enqueue(session, "index_documents", {}).id
    session.commit()
    j = jobs.run_job(jid)
    assert j.result["status"] == "partial" and j.result["next_job"] > jid
    out = jobs.request_cancel(session, j.result["next_job"])
    assert (out.status, out.result) == ("done", {"status": "cancelled"})
    session.commit()
    assert jobs.run_next() is None


def test_old_exports_resolve_without_creating_anything(library, session):
    """Places are looked up by id, name and key only: a name nothing knows any more is left out."""
    from rhizome.pipeline.materialize import locate_items
    from rhizome.rxf.schema import parse_stored

    g = Graph(session)
    n = session.execute(select(Entity.id)).all()
    for ex in session.execute(select(Extraction).where(Extraction.kind == "rxf")).scalars():
        doc = parse_stored(ex.output, ex.schema_version)
        assert locate_items(g, doc, ex.meta) == {k: v for k, v in ex.meta["item_keys"].items()}
        for c in doc.claims:
            c.text = "Something nobody ever said about anything."
        assert not any(k.startswith("claims") for k in locate_items(g, doc, ex.meta))
    assert session.execute(select(Entity.id)).all() == n


def test_a_changed_model_uses_words_until_the_rebuild(library, session, monkeypatch):
    from rhizome.ml import get_embedder

    monkeypatch.setattr(get_embedder(), "name", "other-model")
    rows_ = ix._rows(session)
    assert ix.embed_rows(session, rows_) == 0  # not mixed with the old model's
    from rhizome.services.evidence_search import status

    assert status(session)["without_vector"] == len(rows_)


def test_human_decisions_are_not_touched_by_indexing(library, session):
    decisions.record(Graph(session), "add_alias", {"key": "topic:grn inference", "alias": "调控网络推断"})
    before = [(d.id, d.op, d.payload) for d in session.execute(select(HumanDecision)).scalars()]
    documents.index_all(session, scope="all")
    assert [(d.id, d.op, d.payload) for d in session.execute(select(HumanDecision)).scalars()] == before


def test_example_is_untouched():
    assert "拟时序" not in example("deep-grn-atlas.yaml") and "retrieve_when" not in example("deep-grn-atlas.yaml")
