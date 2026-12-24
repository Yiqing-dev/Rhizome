# SPDX-License-Identifier: Apache-2.0
"""Relations between the findings of different papers (R10: L1-L3)."""

import json

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from rhizome import jobs
from rhizome.api.app import create_app
from rhizome.db.models import KV, RELATION_TYPES, SYMMETRIC_RELATIONS, DiscoveryState, Edge, Entity, HumanDecision, Job, ReviewItem, utcnow
from rhizome.pipeline import decisions, relation_rules
from rhizome.pipeline import evidence_index as ix
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.ingest import ingest_text
from rhizome.pipeline.rebuild import rebuild
from rhizome.services import concepts, discovery_state, relations, synthesis
from rhizome.services.review import apply_agent, list_items, resolve
from rhizome.services.views import entity_edges

NEED = "Compare the wallabine response between paired donors and unpaired donors in a prospective cohort"
OFFER = "Holds the wallabine response of paired donors and unpaired donors from a prospective cohort"


def paper(n, **kw):
    return yaml.safe_dump({"rxf_version": 2, "paper": {"title": f"Relation paper {n}", "doi": f"10.5555/rhz.rel.{n}", "year": 2024}, **kw}, sort_keys=False)


def dataset(**kw):
    return {"id": "d1", "accession": "GSE700001", "database": "GEO", "name": "Quoll cohort", "evidence": "Methods", **kw}


def claim(text="Wallabine drives remission", **kw):
    return {"id": "c1", "text": text, "stance": "supports", "evidence": "Fig. 1", "evidence_type": "causal", **kw}


def ingest(s, *texts):
    out = [ingest_text(s, t, f"{i}.yaml") for i, t in enumerate(texts)]
    assert all(r.ok for r in out), [r.report for r in out if not r.ok]
    s.commit()
    return out


@pytest.fixture()
def pair(session):
    """One paper's claim needs a test, another paper's data could give it."""
    ingest(session, paper(1, claims=[claim()], issues=[{"id": "x1", "text": "The donors were not matched.", "test": f"{NEED}.", "severity": "major", "affected_claims": ["c1"], "location": "Fig. 1"}]),
           paper(2, assets={"datasets": [dataset(validation_value=[f"{OFFER}."])]}))
    return session


def questions(s, etype=None):
    return [it for it in s.execute(select(ReviewItem).where(ReviewItem.kind == "relation", ReviewItem.status == "pending").order_by(ReviewItem.id)).scalars()
            if etype is None or it.payload["type"] == etype]


def edges(s, etype=None):
    return list(s.execute(select(Edge).where(Edge.type.in_([etype] if etype else RELATION_TYPES)).order_by(Edge.id)).scalars())


# ---- L1: what may be linked --------------------------------------------------------------------------------

@pytest.fixture()
def things(session):
    g = Graph(session)
    out = {}
    for t in ("dataset", "method", "idea", "claim", "observation"):
        for n in ("one", "two"):
            out[t, n] = g.create(t, f"{t}:{n}", f"{t} {n}")
    out["work", "one"] = g.create("work", "work:doi:10.5555/one", "Work one")
    for axis in ("problem", "pattern"):
        out["concept", axis] = g.create("concept", f"concept:{axis}:x", f"A {axis}", attrs={"axis": axis})
    out["topic", "one"] = g.create("topic", "topic:one", "topic one")
    return out


QUOTE = {"source_refs": [{"rxf": "a" * 64, "path": "assets.ideas[0]", "field": "original_context", "text": "as in the earlier work"}],
         "target_refs": [{"rxf": "b" * 64, "path": "issues[0]", "field": "test", "text": "it was left open"}]}
LEGAL = {
    "solves": [("method", "one", "concept", "problem"), ("idea", "one", "work", "one")],
    "validates": [("dataset", "one", "claim", "one"), ("work", "one", "method", "one")],
    "complements": [("dataset", "one", "claim", "one"), ("observation", "one", "observation", "two")],
    "shares_assumption": [("method", "one", "claim", "one"), ("method", "one", "method", "two")],
    "violates_assumption": [("dataset", "one", "method", "one"), ("observation", "one", "claim", "one")],
    "alternative_to": [("method", "one", "method", "two"), ("idea", "one", "idea", "two")],
    "generalizes": [("method", "one", "method", "two"), ("claim", "two", "claim", "one")],
    "inspired_by": [("idea", "one", "work", "one"), ("method", "one", "observation", "one")],
    "requires": [("idea", "one", "dataset", "one"), ("method", "one", "concept", "pattern")],
    "explains": [("claim", "one", "observation", "one"), ("idea", "one", "claim", "one")],
}
ILLEGAL = {
    "solves": [("dataset", "one", "concept", "problem"), ("method", "one", "concept", "pattern"), ("concept", "problem", "method", "one")],
    "validates": [("claim", "one", "dataset", "one"), ("dataset", "one", "idea", "one")],
    "complements": [("dataset", "one", "work", "one"), ("topic", "one", "idea", "one")],
    "shares_assumption": [("dataset", "one", "method", "one")],
    "violates_assumption": [("method", "one", "dataset", "one"), ("dataset", "one", "idea", "one")],
    "alternative_to": [("method", "one", "idea", "one"), ("claim", "one", "claim", "two")],
    "generalizes": [("method", "one", "claim", "one"), ("dataset", "one", "dataset", "two")],
    "inspired_by": [("work", "one", "idea", "one"), ("claim", "one", "work", "one")],
    "requires": [("dataset", "one", "idea", "one"), ("idea", "one", "claim", "one")],
    "explains": [("observation", "one", "claim", "one"), ("claim", "one", "method", "one")],
}


def relate(s, etype, src, dst, **basis):
    return decisions.record(Graph(s), "relate", {"type": etype, "src": src.key, "dst": dst.key, "basis": {**QUOTE, "rationale": "Both say so.", **basis}})


@pytest.mark.parametrize("etype", RELATION_TYPES)
def test_every_relation_has_its_ends(things, session, etype):
    for a, an, b, bn in LEGAL[etype]:
        src, dst = things[a, an], things[b, bn]
        d = relate(session, etype, src, dst)
        ed = Graph(session).edge(*relation_rules.orient(etype, src, dst), etype)
        assert ed is not None and ed.status == "confirmed" and ed.attrs["bases"][0]["id"] == d.payload["basis"]["id"]
        assert relate(session, etype, src, dst).id == d.id and len(ed.attrs["bases"]) == 1
    n = len(edges(session))
    for a, an, b, bn in ILLEGAL[etype]:
        with pytest.raises(decisions.DecisionError, match=etype):
            relate(session, etype, things[a, an], things[b, bn])
    loop = things[LEGAL[etype][0][0], "one"]
    with pytest.raises(decisions.DecisionError, match="itself"):
        relate(session, etype, loop, loop)
    assert len(edges(session)) == n


def test_a_relation_without_direction_is_stored_once(things, session):
    a, b = things["method", "one"], things["method", "two"]
    first = relate(session, "alternative_to", b, a, conditions="small samples")
    assert (first.payload["src"], first.payload["dst"]) == (a.key, b.key)
    assert first.payload["basis"]["source_refs"][0]["path"] == "issues[0]"  # its quotation went with it
    relate(session, "alternative_to", a, b, source_refs=[{"rxf": "c" * 64, "field": "io", "text": "other words"}])
    (ed,) = edges(session)
    assert (ed.src, ed.dst, len(ed.attrs["bases"])) == (a.id, b.id, 2)
    relate(session, "generalizes", a, b)
    relate(session, "generalizes", b, a)
    assert len(edges(session, "generalizes")) == 2  # with a direction the two are different


def test_what_a_relation_has_to_say(things, session):
    m, d, i, w = things["method", "one"], things["dataset", "one"], things["idea", "one"], things["work", "one"]
    with pytest.raises(decisions.DecisionError, match="rationale"):
        relate(session, "validates", d, m, rationale=" ")
    with pytest.raises(decisions.DecisionError, match="influence"):  # being alike is no influence
        relate(session, "inspired_by", i, w, source_refs=[])
    with pytest.raises(decisions.DecisionError, match="open point"):
        relate(session, "solves", m, w, target_refs=[])
    for bad in ({"status_of_evidence": "certain"}, {"source_refs": ["text"]}):
        with pytest.raises(decisions.DecisionError):
            relate(session, "validates", d, m, **bad)
    assert relate(session, "validates", d, m).payload["basis"]["status_of_evidence"] == "potential"  # not shown unless said so
    assert relate(session, "explains", i, things["claim", "one"]).payload["basis"]["status_of_evidence"] == "tentative"
    assert relate(session, "requires", i, d).payload["basis"]["dependency"] == "usual"
    with pytest.raises(decisions.DecisionError, match="dependency"):
        relate(session, "requires", m, d, dependency="maybe")


def test_the_older_way_to_add_an_edge_keeps_the_same_rules(things, session):
    g, m, d = Graph(session), things["method", "one"], things["dataset", "one"]
    with pytest.raises(decisions.DecisionError, match="rationale"):
        decisions.record(g, "add_edge", {"src": d.key, "dst": m.key, "type": "validates"})
    with pytest.raises(decisions.DecisionError, match="validates goes from"):
        decisions.record(g, "add_edge", {"src": m.key, "dst": d.key, "type": "validates", "evidence": "x"})
    with pytest.raises(decisions.DecisionError, match="tag_concept"):
        decisions.record(g, "add_edge", {"src": m.key, "dst": things["concept", "pattern"].key, "type": "has_concept"})
    decisions.record(g, "add_edge", {"src": d.key, "dst": m.key, "type": "validates", "evidence": "Used in Fig. 3", "attrs": {"status_of_evidence": "shown"}})
    (ed,) = edges(session)
    assert ed.attrs["bases"][0]["status_of_evidence"] == "shown" and ed.attrs["bases"][0]["generated_by"] == "user"
    decisions.record(g, "add_edge", {"src": m.key, "dst": things["topic", "one"].key, "type": "about"})  # as before


def test_merging_keeps_the_bases_of_both(things, session):
    g, a, b, c = Graph(session), things["method", "one"], things["method", "two"], things["claim", "one"]
    third = g.create("method", "method:zzz", "method three")
    relate(session, "shares_assumption", a, c)
    relate(session, "shares_assumption", third, c, source_refs=[{"rxf": "c" * 64, "text": "elsewhere"}])
    relate(session, "alternative_to", a, third)
    relate(session, "alternative_to", b, third, conditions="cheap", source_refs=[{"rxf": "d" * 64, "text": "again"}])
    decisions.record(g, "merge", {"from": third.key, "into": a.key})
    shared = edges(session, "shares_assumption")
    assert len(shared) == 1 and len(shared[0].attrs["bases"]) == 2
    (alt,) = edges(session, "alternative_to")  # the one between a and itself is gone
    assert (alt.src, alt.dst) == (a.id, b.id) and alt.attrs["bases"][0]["target_refs"][0]["text"] == "again"  # turned with its sides


def test_words_alike_do_not_make_a_relation(session):
    ingest(session, paper(1, claims=[claim("Tumour growth is slowed by wallabine")]), paper(2, claims=[claim("Tumor growth is slowed by wallabine")]))
    relations.discover(session)
    assert not edges(session)
    assert all(it.status == "pending" and it.payload["status_of_evidence"] != "shown" for it in questions(session))


# ---- finding --------------------------------------------------------------------------------------------------

def test_a_need_finds_data_of_another_paper(pair):
    s = pair
    out = relations.discover(s)
    assert out["status"] == "done" and out["left"] == 0 and out["failed"] == 0
    (it,) = questions(s, "validates")
    p = it.payload
    assert (p["src_name"], p["dst_name"], p["status_of_evidence"], p["generated_by"]) == ("Quoll cohort", "Wallabine drives remission", "potential", "local")
    assert p["source_refs"][0]["text"] == f"{OFFER}." and p["source_refs"][0]["field"] == "validation_value"
    ref = p["target_refs"][0]
    assert ref["text"] == f"{NEED}." and ref["path"] == "issues[0]" and ref["field"] == "test" and len(ref["rxf"]) == 64
    assert {"type": "violates_assumption", "src": p["src"], "dst": p["dst"]} in p["options"]
    assert not edges(s)  # nothing is a fact yet
    ctx = next(x for x in list_items(s, "relation")["items"] if x["id"] == it.id)["context"]
    assert ctx["src"]["papers"][0]["title"] == "Relation paper 2" and ctx["works"][ref["work"]]["title"] == "Relation paper 1"
    assert relations.discover(s)["scanned"] == 0 and len(questions(s, "validates")) == 1


def test_a_method_for_an_open_point_and_for_a_shared_question(session):
    ingest(session, paper(1, issues=[{"severity": "major", "text": "Doublets were not removed from droplet sequencing data.", "test": "Remove doublets from droplet sequencing data and repeat the clustering."}]),
           paper(2, assets={"methods": [{"id": "m1", "name": "Quollsplit", "evidence": "Methods", "io": "droplet sequencing data -> doublets to remove from the clustering"}]}))
    d = decisions.record(Graph(session), "create_concept", {"axis": "problem", "name": "How to remove doublets", "definition": "How to remove doublets from droplet sequencing data"})
    relations.discover(session)
    found = {(it.payload["src_name"], it.payload["dst"].split(":")[0]) for it in questions(session, "solves")}
    assert found == {("Quollsplit", "work"), ("Quollsplit", "concept")}
    for it in questions(session, "solves"):
        resolve(session, it.id, "accept", note="It finds them before clustering.")
    ends = {ed.dst for ed in edges(session, "solves")}
    assert Graph(session).by_key(d.payload["key"]).id in ends and len(ends) == 2


def test_a_name_in_another_text(session):
    ingest(session, paper(1, assets={"methods": [{"id": "m1", "name": "Wombatnet", "evidence": "Methods", "io": "counts -> graph"}]}),
           paper(2, assets={"ideas": [{"id": "i1", "text": "Learn burrows from soil", "evidence": "Discussion", "original_context": "Extends the way Wombatnet reads tunnels.",
                                       "prerequisites": ["a trained Wombatnet model"]}]}))
    relations.discover(session)
    got = {it.payload["type"]: it.payload for it in questions(session) if it.payload["rule"] == "named"}
    assert got["inspired_by"]["dst_name"] == "Wombatnet" and "Wombatnet" in got["inspired_by"]["source_refs"][0]["text"]
    assert got["requires"]["dst_name"] == "Wombatnet"


def test_a_pair_without_a_clear_direction_is_asked_about_once(session):
    ingest(session, paper(1, claims=[claim("Wallabine lowers tumour burden in quolls")]),
           paper(2, claims=[claim("Wallabine lowers tumour burden in quolls of both sexes")]))
    relations.discover(session)
    (it,) = questions(session, "generalizes")
    src, dst = it.payload["src"], it.payload["dst"]
    relations.discover(session, full=True)
    assert [x.id for x in questions(session, "generalizes")] == [it.id]
    resolve(session, it.id, "accept", data={"reverse": True})  # the user knows which one is the broader
    names = dict(session.execute(select(Entity.id, Entity.key)).all())
    assert [(names[e.src], names[e.dst]) for e in edges(session, "generalizes")] == [(dst, src)]
    relations.discover(session, full=True)
    assert not questions(session, "generalizes")


def test_a_paper_is_listed_once_beside_a_question(session):
    from rhizome.services.search import papers_of

    row = {"work_id": 7, "title": "Quolls", "year": 2020, "evidence": None}
    assert papers_of([{**row, "edge": "supports"}, {**row, "edge": "contradicts"}, {**row, "work_id": 8}]) == [
        {"id": 7, "title": "Quolls", "year": 2020}, {"id": 8, "title": "Quolls", "year": 2020}]


def test_ideas_of_one_concept_are_not_asked_about_two_by_two(session):
    def idea(n, field):
        return paper(n, assets={"ideas": [{"id": "i1", "text": f"Idea for {field}", "evidence": "Discussion",
                                           "abstraction": f"Remove one component at a time and compare with the complete system of {field}."}]})

    fields = ["birds", "stars", "ports", "songs"]
    ingest(session, *(idea(n, f) for n, f in enumerate(fields)))
    concepts.discover(session)
    relations.discover(session)
    assert [it for it in session.execute(select(ReviewItem).where(ReviewItem.kind == "concept")).scalars()] and not questions(session)
    ingest(session, *(idea(n, f) for n, f in ((8, "clocks"), (9, "rivers"))))  # before the next look for concepts
    relations.discover(session)
    asked = [it.payload for it in questions(session, "alternative_to")]
    assert 1 <= len(asked) <= 2 and all(p["rule"] == "same_principle" for p in asked)


def test_what_one_paper_brings_together_is_not_asked(session):
    ingest(session, paper(1, claims=[claim()], assets={"datasets": [dataset(validation_value=[f"{OFFER}."])]},
                          issues=[{"text": "x", "test": f"{NEED}.", "severity": "major", "affected_claims": ["c1"]}]))
    relations.discover(session)
    assert not questions(session)


def test_a_known_relation_leaves_room_for_another_kind(pair):
    s = pair
    relations.discover(s)
    (it,) = questions(s, "validates")
    resolve(s, it.id, "accept", note="Same cohort.")
    limit = "Only unpaired donors from a single hospital were sampled"
    ingest(s, paper(3, claims=[claim(boundary=f"{limit}, elsewhere unknown")]), paper(4, assets={"datasets": [dataset(limitations=[f"{limit}."])]}))
    relations.discover(s, full=True)
    assert [x.payload["type"] for x in questions(s) if {x.payload["src"], x.payload["dst"]} == {it.payload["src"], it.payload["dst"]}] == ["violates_assumption"]


# ---- L2: every source gets its turn ----------------------------------------------------------------------------

def bulk(s, n, words, start=0):
    """``n`` papers with one dataset each, all of one moment."""
    g, now = Graph(s), utcnow()
    g.clock = now
    records = []
    for i in range(start, start + n):
        w = g.create("work", f"work:doi:10.5555/bulk.{i}", f"Bulk paper {i}", embed=False)
        d = g.create("dataset", f"dataset:BULK{i}", f"Bulk set {i}", embed=False)
        g.upsert_edge(w, d, "produces")
        text = words(i)
        records.append(ix.Record(chunk_key=ix.make_key("asset_context", f"bulk{i}", "p"), work_key=w.key, source_kind="asset_context", item_path="assets.datasets[0]",
                                 text=text, entity_key=d.key, extraction_id=None, source_sha=f"{i:064d}", seq=0, locator={},
                                 meta={"fields": [["validation_value", 0, len(text)]]}))
    g.clock = None
    ix.store(s, records)
    s.commit()


def test_two_thousand_and_one_sources_with_one_failure(session, monkeypatch):
    ingest(session, paper(1, claims=[claim()], issues=[{"text": "x", "test": f"{NEED}.", "severity": "major", "affected_claims": ["c1"]}]))
    relations.discover(session)
    n = 2001
    bulk(session, n, lambda i: f"{OFFER}." if i in (0, n - 1) else f"Lemur {i * 7919} strut {i * 104729} gable {i * 1299709}.")
    first = session.execute(select(DiscoveryState).where(DiscoveryState.source_key == "dataset:BULK0", DiscoveryState.task == "relations")).first()
    assert first is None  # not on the list before the scan puts it there
    real, calls = relations._look, []

    def breaks(p, rows):
        calls.append(len(rows))
        if len(calls) == 30:
            raise MemoryError("in the middle")
        return real(p, rows)

    monkeypatch.setattr(relations, "_look", breaks)
    with pytest.raises(MemoryError):
        relations.discover(session)
    session.rollback()
    done = discovery_state.counts(session, "relations")
    assert done["pending"] == n - 29 * relations.BATCH and done["done"] + done["held"] == 29 * relations.BATCH + 2  # what was finished stays so
    out = relations.discover(session)
    assert out["scanned"] == n - 29 * relations.BATCH and out["left"] == 0 and out["failed"] == 0
    assert discovery_state.counts(session, "relations")["pending"] == 0
    assert {it.payload["src"] for it in questions(session, "validates")} == {"dataset:BULK0", f"dataset:BULK{n - 1}"}  # the first and the last


def test_a_source_that_cannot_be_read_does_not_hold_up_the_rest(pair, monkeypatch):
    s = pair
    monkeypatch.setattr(relations, "_named", lambda p, key, finds: 1 / 0 if key.startswith("claim:") else None)
    out = relations.discover(s)
    assert out["failed"] == 1 and out["scanned"] == 2 and questions(s, "validates")
    row = s.execute(select(DiscoveryState).where(DiscoveryState.task == "relations", DiscoveryState.retry_count > 0)).scalar_one()
    assert (row.source_key.split(":")[0], row.status, "ZeroDivisionError" in row.result_ref["error"]) == ("claim", "pending", True)
    assert relations.discover(s)["failed"] == 1 and relations.discover(s)["failed"] == 1
    assert row.status == "failed" and relations.discover(s)["failed"] == 0  # given up, and said so


def test_the_right_one_behind_many_that_do_not_qualify(session):
    """The nearest are data of the claim's own paper: they use up no place."""
    own = [dataset(id=f"d{i}", accession=f"GSE8{i:05d}", name=f"Own {i}", validation_value=[f"{NEED}."]) for i in range(40)]
    ingest(session, paper(1, claims=[claim()], issues=[{"text": "x", "test": f"{NEED}.", "severity": "major", "affected_claims": ["c1"]}], assets={"datasets": own}),
           paper(2, assets={"datasets": [dataset(validation_value=[f"{OFFER}."])]}))
    relations.discover(session)
    assert [it.payload["src_name"] for it in questions(session, "validates")] == ["Quoll cohort"]


def test_a_limit_on_questions_loses_nothing(session, monkeypatch):
    monkeypatch.setattr(relations, "PER_RUN", 4)
    ingest(session, paper(1, claims=[claim()], issues=[{"text": "x", "test": f"{NEED}.", "severity": "major", "affected_claims": ["c1"]}]))
    bulk(session, 11, lambda i: f"{OFFER} {'abcdefghijk'[i] * 5}.")
    out = relations.discover(session)
    assert out["scanned"] == 13 and out["queued"] <= 4 and out["left"] == 0 and out["held"] > 0  # all looked at, few shown
    seen = {it.payload["src"] for it in questions(session)}
    for _ in range(12):
        if not relations.due(session):
            break
        relations.discover(session)
        seen |= {it.payload["src"] for it in questions(session)}
    assert seen == {f"dataset:BULK{i}" for i in range(11)} and not relations.due(session)


def test_a_full_queue_waits(session, monkeypatch):
    monkeypatch.setattr(relations, "MAX_WAITING", 2)
    ingest(session, paper(1, claims=[claim()], issues=[{"text": "x", "test": f"{NEED}.", "severity": "major", "affected_claims": ["c1"]}]))
    bulk(session, 5, lambda i: f"{OFFER} {'abcde'[i] * 5}.")
    relations.discover(session)
    assert len(questions(session)) == 2 and not relations.due(session)
    resolve(session, questions(session)[0].id, "reject")
    assert relations.due(session) and relations.discover(session)["queued"] == 1


# ---- L3: answers -------------------------------------------------------------------------------------------------

def test_a_yes_keeps_both_sides_and_is_no_proof(pair):
    s = pair
    relations.discover(s)
    (it,) = questions(s, "validates")
    out = resolve(s, it.id, "accept", data={"rationale": "The cohort has the pairs the test asks for.", "conditions": "adults", "counterevidence": "one site only"})
    (ed,) = edges(s)
    (b,) = ed.attrs["bases"]
    assert ed.status == "confirmed" and ed.type == "validates" and b["status_of_evidence"] == "potential"
    assert (b["rationale"], b["conditions"], b["counterevidence"]) == ("The cohort has the pairs the test asks for.", "adults", "one site only")
    assert b["source_refs"][0]["text"] == f"{OFFER}." and b["target_refs"][0]["text"] == f"{NEED}."
    assert (b["generated_by"], b["reviewed_by"]) == ("local", "user")
    (seen,) = entity_edges(s, ed.dst, "validates")["edges"]  # as the page shows it: each quotation with its paper
    assert {seen["papers"][r["work"]]["type"] for r in (*b["source_refs"], *b["target_refs"])} == {"work"}
    resolve(s, it.id, "accept")  # once more: nothing happens
    assert len(edges(s)) == 1 and s.execute(select(func.count()).select_from(HumanDecision)).scalar_one() == 1
    s.commit()
    before = [(e.type, e.attrs["bases"]) for e in edges(s)]
    rebuild(s, backup=False)
    assert [(e.type, e.attrs["bases"]) for e in edges(s)] == before
    assert relations.discover(s, full=True)["queued"] == 0
    decisions.revoke(Graph(s), out["decision_id"])
    rebuild(s, backup=False)
    assert not edges(s) and [x.id for x in questions(s, "validates")] == [it.id]


def test_a_no_holds_until_there_is_new_evidence(pair):
    s = pair
    relations.discover(s)
    (it,) = questions(s, "validates")
    no = resolve(s, it.id, "reject")
    assert relations.discover(s, full=True)["queued"] == 0
    rebuild(s, backup=False)
    assert relations.discover(s, full=True)["queued"] == 0 and not edges(s)
    ingest(s, paper(3, assets={"datasets": [dataset(validation_value=[f"{OFFER}, and of their siblings."])]}))
    relations.discover(s)
    (again,) = questions(s, "validates")
    assert again.id != it.id and again.payload["more_evidence"]
    decisions.revoke(Graph(s), no["decision_id"])
    assert {x.id for x in questions(s, "validates")} == {it.id, again.id}


def test_more_evidence_joins_the_relation_there_is(pair):
    s = pair
    relations.discover(s)
    resolve(s, questions(s, "validates")[0].id, "accept", note="First.")
    ingest(s, paper(3, assets={"datasets": [dataset(validation_value=[f"{OFFER}, and of their siblings."])]}))
    relations.discover(s)
    second = resolve(s, questions(s, "validates")[0].id, "accept", data={"rationale": "Second.", "status_of_evidence": "shown"})
    (ed,) = edges(s, "validates")
    assert [b["rationale"] for b in ed.attrs["bases"]] == ["First.", "Second."]
    rebuild(s, backup=False)
    (ed,) = edges(s, "validates")
    assert [b["rationale"] for b in ed.attrs["bases"]] == ["First.", "Second."]
    decisions.revoke(Graph(s), second["decision_id"])
    rebuild(s, backup=False)
    (ed,) = edges(s, "validates")
    assert [b["rationale"] for b in ed.attrs["bases"]] == ["First."]


def test_more_evidence_joins_the_question_there_is(pair):
    s = pair
    relations.discover(s)
    ingest(s, paper(3, assets={"datasets": [dataset(validation_value=[f"{OFFER}, and of their siblings."])]}))
    relations.discover(s)
    (it,) = questions(s, "validates")
    assert len(it.payload["source_refs"]) == 2


def test_another_relation_than_the_suggested_one(pair):
    s = pair
    relations.discover(s)
    (it,) = questions(s, "validates")
    with pytest.raises(ValueError):
        resolve(s, it.id, "accept", data={"type": "generalizes"})
    assert it.status == "pending"
    resolve(s, it.id, "accept", data={"type": "complements", "rationale": "Together they answer it."})
    (ed,) = edges(s)
    assert ed.type == "complements" and Graph(s).by_id(ed.src).key < Graph(s).by_id(ed.dst).key and ed.attrs["bases"][0]["status_of_evidence"] == "tentative"


def test_a_question_whose_words_are_gone_leaves(pair):
    s = pair
    relations.discover(s)
    (it,) = questions(s, "validates")
    work = Graph(s).by_key(it.payload["source_refs"][0]["work"])
    decisions.record(Graph(s), "retract", {"work": work.key})
    rebuild(s, backup=False)
    assert it.status == "obsolete" or s.get(ReviewItem, it.id).status == "obsolete"


def test_the_older_agent_does_not_confirm_relations(pair):
    s = pair
    relations.discover(s)
    (it,) = questions(s, "validates")
    it.payload = {**it.payload, "agent": {"action": "accept", "confidence": 0.99, "reason": "sure"}}
    s.flush()
    assert apply_agent(s, 0.5)["applied"] == 0 and it.status == "pending" and not edges(s)


# ---- a model's opinion ------------------------------------------------------------------------------------------------

class Answers:
    """Stands in for the API client."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []
        self.beta = self.messages = self

    def create(self, **kw):
        from types import SimpleNamespace

        self.requests.append(kw)
        a = self.answers.pop(0)
        return SimpleNamespace(stop_reason=a if isinstance(a, str) else "end_turn", content=[] if isinstance(a, str) else [SimpleNamespace(type="text", text=json.dumps(a))])


def test_claude_is_asked_only_on_request_and_settles_nothing(pair, monkeypatch):
    from rhizome.inference import agent

    s = pair
    relations.discover(s)
    (it,) = questions(s, "validates")
    good = {"holds": "yes", "type": "validates", "rationale": "The pairs are there.", "conditions": "adults", "counterevidence": "", "status_of_evidence": "potential",
            "dependency": "not_applicable", "confidence": 0.8}
    assert relations.judge(s)["skipped"]
    client = Answers({**good, "type": "solves"}, "refusal", good)
    monkeypatch.setattr(agent, "ready_agent", lambda: (agent.TopicAgent("some-model", client=client), None))
    assert relations.judge(s, item_ids=[it.id]) == {"judged": 0, "failed": 1, "remaining": 0}  # a relation that is not possible
    assert relations.judge(s, item_ids=[it.id])["failed"] == 1 and "judgement" not in it.payload
    assert relations.judge(s, item_ids=[it.id])["judged"] == 1
    assert it.status == "pending" and not edges(s) and it.payload["judgement"]["prompt_version"] == relations.PROMPT_VERSION
    sent = json.loads(client.requests[-1]["messages"][0]["content"])
    assert set(sent) == {"A", "B", "suggested", "possible"} and sent["A"]["statements"][0]["text"] == f"{OFFER}."
    assert "GSE700001" not in json.dumps(sent)  # names and statements, no keys
    resolve(s, it.id, "accept")
    b = edges(s)[0].attrs["bases"][0]
    assert (b["generated_by"], b["model"], b["rationale"], b["status_of_evidence"]) == ("model", "some-model", "The pairs are there.", "potential")


# ---- the nightly run, the digest, the API --------------------------------------------------------------------------------

def test_the_nightly_run_goes_on_where_it_was(pair):
    s = pair
    jobs._nightly(s, {})
    s.commit()
    (j,) = s.execute(select(Job).where(Job.kind == "discover_relations")).scalars()
    assert jobs.run_job(j.id).result["queued"] == 1
    s.expire_all()
    jobs._nightly(s, {})
    s.commit()
    assert s.execute(select(func.count()).select_from(Job).where(Job.kind == "discover_relations")).scalar_one() == 1


def test_the_digest_keeps_what_could_be_tested_apart(pair, settings):
    s = pair
    relations.discover(s)
    s.commit()
    app = create_app(settings, start_worker=False)
    api = TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})
    d = api.get("/digest").json()["relations"]
    (q,) = [x for x in d["pending"] if x["type"] == "validates"]
    assert q["src"]["papers"][0]["title"] == "Relation paper 2" and q["src"]["refs"][0]["text"] == f"{OFFER}." and q["status_of_evidence"] == "potential"
    assert api.post("/jobs", json={"kind": "judge_relations"}).status_code == 422
    assert api.post(f"/review/{q['item_id']}", json={"action": "accept", "data": {"status_of_evidence": "proved"}}).status_code == 422
    r = api.post(f"/review/{q['item_id']}", json={"action": "accept", "data": {"rationale": "The pairs are there."}}).json()
    d = api.get("/digest").json()["relations"]
    assert [x["type"] for x in d["confirmed"]["potential"]] == ["validates"] and d["confirmed"]["shown"] == []
    assert api.delete(f"/decision/{r['decision_id']}").json()["changed"]
    j = api.post("/discovery", json={"kind": "relations", "full": True}).json()
    assert j["kind"] == "discover_relations"


def test_a_library_from_before(pair):
    s = pair
    s.add(KV(k=discovery_state.BASELINE, v={"at": utcnow().isoformat(), "synthesis": None}))
    s.commit()
    assert relations.discover(s)["scanned"] == 0 and not questions(s)
    assert relations.discover(s, full=True)["scanned"] == 3 and questions(s)


# ---- the weekly pairs as before --------------------------------------------------------------------------------------------

def test_the_weekly_pairs_reach_every_new_asset(library, session, settings):
    settings.thresholds.synthesis_sim = 0.05
    first = synthesis.generate_candidates(session, max_items=1)
    held = discovery_state.counts(session, "synthesis")
    assert first == 1 and held["pending"] == 0 and held["held"] > 0
    total = first
    while n := synthesis.generate_candidates(session, max_items=2):
        total += n
    assert total > 3 and discovery_state.counts(session, "synthesis")["held"] == 0
    it = session.execute(select(ReviewItem).where(ReviewItem.kind == "synthesis", ReviewItem.status == "pending").limit(1)).scalar_one()
    bar = synthesis.current_threshold(session)
    out = resolve(session, it.id, "useful", "Use one for the other")
    d = session.get(HumanDecision, out["decision_id"])
    assert d.op == "create_idea" and synthesis.current_threshold(session) < bar
    assert session.execute(select(Entity).where(Entity.type == "idea", Entity.canonical_name == "Use one for the other")).scalar_one().attrs["origin"] == "user"


def test_symmetric_types_are_the_ones_without_a_direction():
    assert set(SYMMETRIC_RELATIONS) == {"complements", "shares_assumption", "alternative_to"}
