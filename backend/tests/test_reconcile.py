# SPDX-License-Identifier: Apache-2.0
"""Two readings of one paper: every note has one place in the comparison, what agrees is merged with all
its places, what does not agree stays apart, and what cannot be settled is asked, never passed as done."""

import json

import pytest
import yaml
from sqlalchemy import select

from reading_fakes import IDENT, Client, pdf
from rhizome.inference import reconcile
from rhizome.pipeline.pdf import read_pages

OPEN = """### Limit
Where: Fig. 3
Context: retina, one snapshot
The paper says: The estimate fails below 50 cells.
Question: When does velocity from one snapshot fail?

### Runtime
Where: Methods
The paper says: Runtime grows as n log n.

### Order only
Where: Results
The paper says: Pseudotime gives an order, not a rate.

### Data
Where: Table 2
The paper says: All accessions are listed.

## Coverage
No supplement.
"""
DEEP = """## Input coverage
- No supplement.

## Evidence and reasoning
- The estimate is unusable with fewer than 50 cells per group [Fig. 1]
- Runtime grows as n log n only up to 1e6 cells [Table 2]
- Pseudotime measures the rate of change [Results]
- The uncertainty estimate can be used on its own [Fig. 3]
"""
OPENED, DEEPER = [f"open:00{i}" for i in range(1, 5)], [f"deep:00{i}" for i in range(1, 5)]


def group(inputs, verdict, statement, *places, basis="Checked at that place."):
    return {"inputs": inputs, "verdict": verdict, "statement": statement, "basis": basis,
            "source_refs": [{"doc": "main", "locator": p, "quote": None} for p in places]}


GROUPS = [group([OPENED[0], DEEPER[0]], "merged", "The estimate fails below 50 cells per group.", "Fig. 3", "Fig. 1"),
          group([OPENED[1], DEEPER[1]], "kept_separate", "Runtime grows as n log n; tested up to 1e6 cells.", "Methods", "Table 2"),
          group([OPENED[2], DEEPER[2]], "conflict", "Order only, against: a rate.", "Results"),
          group([OPENED[3]], "kept", "All accessions are listed.", "Table 2"),
          group([DEEPER[3]], "kept", "The uncertainty estimate can be used on its own.", "Fig. 3")]
WHERE = {"g001": [{"path": "claims", "id": "c1"}], "g002": [{"path": "claims", "id": "c2"}, {"path": "observations", "id": "o1"}],
         "g004": [{"path": "observations", "id": "o2"}], "g005": [{"path": "assets.ideas", "id": "i1"}]}


def rxf(**change):
    doc = {"rxf_version": 2, "language": "en", "depth": "deep", "prompt_version": "deep-review-v3",
           "paper": {"doi": IDENT["doi"], "title": IDENT["title"], "year": 2026}, "tldr": ["Velocity from one snapshot."],
           "claims": [{"id": "c1", "text": "The velocity estimate fails below 50 cells per group", "evidence_type": "causal", "evidence": "Fig. 3; Fig. 1"},
                      {"id": "c2", "text": "Runtime grows as n log n", "evidence_type": "correlational", "evidence": "Methods"}],
           "observations": [{"id": "o1", "text": "The runtime was tested up to 1e6 cells", "evidence": "Table 2"},
                            {"id": "o2", "text": "All accessions are listed in one table", "evidence": "Table 2"}],
           "assets": {"ideas": [{"id": "i1", "text": "The uncertainty estimate can be used on its own", "origin": "model", "evidence": "Fig. 3"}]}}
    return {**doc, **change}


def answer(doc=None, where=WHERE):
    return f"```yaml\n{yaml.safe_dump(doc or rxf(), sort_keys=False)}```\n```json\n{json.dumps(where)}\n```"


def read(session, client, note="", **kw):
    pytest.importorskip("anthropic")
    from rhizome.inference.reader import read_paper

    return read_paper(session, pdf(note=note), "lin.pdf", client=client, model="claude-opus-5-5", lang="en", mode="dual", **kw)


def script(**change):
    return Client({"identify": [IDENT], "open": [OPEN], "review": [DEEP], "reconcile": [{"groups": GROUPS, "not_covered": ["supplement"]}],
                   "export": [answer()], **change})


def comparison(session, out):
    from rhizome.db.models import ReadingRun
    from rhizome.inference.reading_runs import details

    return details(session, session.get(ReadingRun, out["run_id"]))["comparison"]


def questions(session):
    from rhizome.services.review import list_items

    session.flush()
    return list_items(session, "evidence_review")["items"]


# ---- the rules, without a model ---------------------------------------------------------------------

def notes():
    return [*reconcile.open_notes(OPEN)["items"], *reconcile.report_notes(DEEP)["items"]]


def test_every_note_has_exactly_one_place(settings):
    ns = notes()
    assert [x["id"] for x in ns] == OPENED + DEEPER and reconcile.group_problems(GROUPS, ns) == []
    wrong = [*GROUPS[:3], group([OPENED[3], OPENED[0], "open:099"], "kept", "x", "Fig. 1")]
    problems = "\n".join(reconcile.group_problems(wrong, ns))
    assert "open:099 is not one of the notes" in problems and "open:001 is in 2 places" in problems and "deep:004 is in no group" in problems
    settled = reconcile.settle(wrong, ns)
    assert sorted(x for gr in settled for x in gr["inputs"]) == sorted(OPENED + DEEPER)
    last = settled[-1]
    assert last["inputs"] == [DEEPER[3]] and last["verdict"] == "unverified" and last["reasons"] == ["not_grouped", "unverified"]
    assert next(gr for gr in settled if OPENED[3] in gr["inputs"])["reasons"] == ["used_twice"]
    assert [gr["coverage"] for gr in reconcile.settle(GROUPS, ns)] == ["both", "both", "both", "open_only", "deep_only"]


def test_a_made_up_place_is_not_a_finding(settings):
    texts = reconcile.Texts({"main": read_pages(pdf()).pages})
    groups = reconcile.settle([group([OPENED[0], DEEPER[0]], "merged", "x", "Fig. 9"), group([OPENED[1]], "kept", "y", "Fig. 3", "Fig. 9"),
                               group([OPENED[2]], "kept", "z", "Results")], notes()[:3] + notes()[4:5])
    reconcile.check_places(groups, texts)
    assert groups[0]["verdict"] == "unverified" and "place_not_found" in groups[0]["reasons"]
    assert groups[1]["verdict"] == "kept" and groups[1]["reasons"] == ["place_not_found"]  # one of its places is there
    assert groups[2]["verdict"] == "kept" and groups[2]["reasons"] == [] and groups[2]["source_refs"][0]["page"] == 1


def test_long_notes_are_compared_in_parts_that_keep_places_together(settings):
    items = [{"id": f"open:{i:03d}", "text": "x" * 900, "locator": f"Fig. {i % 7}", "needs_check": False} for i in range(1, 60)]
    parts = reconcile.batches(items, 10_000)
    assert sorted(x["id"] for p in parts for x in p) == [x["id"] for x in items] and len(parts) > 1
    order = [x["locator"] for p in parts for x in p]
    assert order == sorted(order) and reconcile.batches(items, 10**6) == [items]


# ---- a whole reading ----------------------------------------------------------------------------------

def test_eight_notes_are_all_accounted_for(settings, session):
    from rhizome.db.models import Edge, Entity, Extraction

    c = script()
    out = read(session, c)
    assert c.stages == ["identify", "open", "review", "reconcile", "export"] and out["usage"]["calls"] == 5
    assert out["status"] == "needs_review" and out["review_items"] == 1, out
    comp = comparison(session, out)
    by = {gr["group_id"]: gr for gr in comp["groups"]}
    assert sorted(x for gr in by.values() for x in gr["inputs"]) == sorted(OPENED + DEEPER)
    assert [r["locator"] for r in by["g001"]["source_refs"]] == ["Fig. 3", "Fig. 1"] and by["g001"]["verdict"] == "merged"
    assert {(o["path"], o["id"]) for o in by["g002"]["outputs"]} == {("claims", "c2"), ("observations", "o1")}
    assert by["g003"]["review_required"] and by["g003"]["outputs"] == [] and not by["g004"]["review_required"]
    assert by["g005"]["coverage"] == "deep_only" and [(o["path"], o["id"]) for o in by["g005"]["outputs"]] == [("assets.ideas", "i1")] and comp["not_covered"] == ["supplement"]
    # the conflict is no fact of the paper
    names = [e.canonical_name for e in session.execute(select(Entity)).scalars()]
    assert not any("rate" in n and "Pseudotime" in n for n in names)
    ex = session.get(Extraction, out["ingest"]["extraction_id"])
    docs = {(d["role"], d["extraction_id"], d["run_id"]) for d in _documents(session, out)}
    assert docs == {("main", ex.id, None), ("report", ex.id, out["run_id"]), ("open_notes", ex.id, out["run_id"])}
    assert ex.meta["reader"]["comparison_sha"] == out["comparison_sha"]
    # both readings were told nothing of each other, the comparison was told of both and of no export rule
    from reading_fakes import said

    assert "unusable with fewer" not in said(c.calls[1]) and "Pseudotime gives an order" not in said(c.calls[2])
    third = said(c.calls[3])
    assert "unusable with fewer" in third and "Pseudotime gives an order" in third and "RXF" not in third and "topics:" not in third
    papers = [json.dumps(k["messages"][0]["content"][0]) for k in c.calls[1:]]
    assert len(set(papers)) == 1  # the same bytes each time
    assert "EXPORT INSTRUCTIONS" in said(c.calls[4]) and session.execute(select(Edge)).first()


def _documents(session, out):
    from rhizome.services.documents import documents_of

    return documents_of(session, out["work"]["key"])


def test_what_is_wrong_goes_back_once_and_then_to_the_user(settings, session):
    # a note left out, then put right
    left_out = {"groups": GROUPS[:4], "not_covered": []}
    c = script(reconcile=[left_out, {"groups": GROUPS, "not_covered": []}])
    out = read(session, c, note="a")
    assert c.stages.count("reconcile") == 2 and "deep:004 is in no group" in c.calls[4]["messages"][-1]["content"]
    assert out["review_items"] == 1
    # left out for good: it is asked about. The export names an item that is not there and one that comes from nowhere
    bad = answer(rxf(), {**WHERE, "g004": [{"path": "claims", "id": "c9"}], "g005": []})
    c = script(reconcile=[left_out, left_out], export=[bad, bad])
    out = read(session, c, note="b", force=True)
    assert out["status"] == "needs_review" and c.stages.count("export") == 2
    repair = c.calls[-1]["messages"][-1]["content"]
    assert "g004 points at claims c9, which is not in the file" in repair and "observations o2 comes from no entry" in repair
    comp = comparison(session, out)
    by = {gr["group_id"]: gr for gr in comp["groups"]}
    assert "not_exported" in by["g004"]["reasons"] and "not_grouped" in by["g005"]["reasons"]
    assert {x["id"] for x in comp["unmapped"]} == {"o2", "i1"}
    reasons = sorted(r for q in questions(session) for r in q["payload"]["reasons"] if q["payload"]["run"] == out["run_id"])
    assert reasons.count("no_source") == 2 and "not_exported" in reasons and "conflict" in reasons


def test_an_exported_conflict_is_noticed(settings, session):
    bad = rxf()
    bad["observations"].append({"id": "o3", "text": "Pseudotime measures the rate of change", "evidence": "Results"})
    where = {**WHERE, "g003": [{"path": "observations", "id": "o3"}]}
    c = script(export=[answer(bad, where), answer(bad, where)])
    out = read(session, c)
    assert "g003 is conflict and must not be exported" in c.calls[-1]["messages"][-1]["content"]
    q = questions(session)
    assert out["review_items"] == 1 and q[0]["payload"]["reasons"] == ["conflict", "exported_anyway"]
    assert q[0]["actions"] == ("keep", "reject", "skip") and q[0]["context"]["entities"][0]["name"].startswith("Pseudotime measures")
    from rhizome.services.review import resolve

    resolve(session, q[0]["id"], "reject")
    from rhizome.db.models import Entity

    e = session.get(Entity, q[0]["context"]["entities"][0]["id"])
    assert e.status == "rejected"


@pytest.mark.parametrize("failing, left", [("open", "review"), ("review", "open")])
def test_one_of_two_readings_is_a_part_and_can_be_kept_alone(settings, session, failing, left):
    from rhizome.db.models import Extraction, ReadingRun
    from rhizome.inference import reading_runs as runs
    from rhizome.inference.reader import read_run

    c = script(**{failing: [("max_tokens", "half")]})
    out = read(session, c)
    assert out["status"] == "partial" and out["finished"] == [left] and out["error_code"] == "truncated"
    assert "reconcile" not in c.stages and session.execute(select(Extraction)).first() is None
    run = session.get(ReadingRun, out["run_id"])
    assert runs.view(session, run)["single"] == [left]
    with pytest.raises(runs.ReadingStopped, match="no_such_reading"):
        runs.go_on(session, run, failing)
    runs.go_on(session, run, left)  # the user settles for the one there is
    single = {"open": answer(rxf(claims=[], assets={}, depth="light", observations=[
        {"id": f"o{i}", "text": t, "evidence": "Results"} for i, t in enumerate(("Fails below 50", "n log n", "An order", "Accessions listed"), 1)]),
        {f"g00{i}": [{"path": "observations", "id": f"o{i}"}] for i in range(1, 5)}), "review": answer()}[left]
    c2 = Client({"export": [single]})
    out = read_run(session, run, client=c2)
    assert out["status"] == "done" and c2.stages == ["export"], out
    ex = session.get(Extraction, out["ingest"]["extraction_id"])
    assert ex.output["depth"] == ("light" if left == "open" else "deep") and runs.view(session, run)["reduced"] == "truncated"


def test_two_runs_of_one_paper_keep_their_own_reports(settings, session):
    """Finished in turns, each with its own export; the same export from a third run changes neither."""
    from rhizome.db.models import Entity, Extraction

    one = read(session, script(), note="1")
    n = len(session.execute(select(Entity)).scalars().all())
    deep2 = DEEP.replace("on its own", "by itself")
    two = read(session, script(review=[deep2], export=[answer(rxf(tldr=["Read again."]))]), note="2", force=True)
    same = read(session, script(review=[deep2 + "\n## Not verified\n- a third look\n"], export=[answer()]), note="3", force=True)
    ids = [r["ingest"]["extraction_id"] for r in (one, two, same)]
    assert ids[0] == ids[2] != ids[1] and same["ingest"]["duplicate"]
    ex1, ex2 = session.get(Extraction, ids[0]), session.get(Extraction, ids[1])
    from rhizome.services.views import _report_text, entity_card

    assert "on its own" in _report_text(ex1) and "by itself" in _report_text(ex2) and "third look" not in _report_text(ex1)
    docs = {d["run_id"]: d["extraction_id"] for d in _documents(session, one) if d["role"] == "report"}
    assert docs == {one["run_id"]: ids[0], two["run_id"]: ids[1], same["run_id"]: ids[0]}
    card = entity_card(session, one["work"]["id"], touch_access=False)
    assert {r["run_id"]: r["extraction_id"] for r in card["readings"]} == docs
    assert len(session.execute(select(Entity)).scalars().all()) == n


# ---- the user's answer ---------------------------------------------------------------------------------

def test_answers_add_entries_that_can_be_taken_back(settings, session):
    from rhizome.db.models import Entity, Extraction, ReviewCard, Work
    from rhizome.pipeline import decisions
    from rhizome.pipeline.graph import Graph
    from rhizome.pipeline.rebuild import rebuild
    from rhizome.services.review import resolve
    from rhizome.services.search import search

    out = read(session, script())
    work = session.get(Entity, out["work"]["id"])
    before = (work.attrs["tldr"], work.attrs["depth"], session.get(Work, work.id).tier, session.execute(select(ReviewCard)).first())
    q = questions(session)[0]
    assert {n["id"] for n in q["payload"]["notes"]} == {OPENED[2], DEEPER[2]} and q["context"]["work"]["id"] == work.id  # both passages
    made = resolve(session, q["id"], "observation", note="Pseudotime gives an order; the paper shows no rate")
    ex = session.get(Extraction, made["extraction_id"])
    assert ex.meta["scope"] == "supplement" and ex.meta["source"]["run"] == out["run_id"] and ex.output["depth"] == "light"
    item = ex.output["observations"][0]
    assert item["evidence"] == "Results" and item["origin"] == "user" and item["source_ref"] == {"doc": "main", "page": 1, "section": None,
                                                                                                 "figure": None, "table": None}
    assert questions(session) == []

    def here():
        return any(h["name"].startswith("Pseudotime gives an order") for h in search(session, "pseudotime order rate"))

    assert here()
    for _ in range(2):
        session.commit()
        rebuild(session, backup=False)
        work = session.execute(select(Entity).where(Entity.key == out["work"]["key"])).scalar_one()
        assert (work.attrs["tldr"], work.attrs["depth"], session.get(Work, work.id).tier, session.execute(select(ReviewCard)).first()) == before
        assert here()
    from rhizome.services.views import entity_card, recent_works

    card = entity_card(session, work.id, touch_access=False)
    assert [x["scope"] for x in card["exports"]] == ["paper", "supplement"] and card["exports"][1]["added"][0]["type"] == "observation"
    assert recent_works(session)[0]["depth"] == "deep"
    d = decisions.record(Graph(session), "retract", {"work": work.key, "extraction_ids": [ex.id]})
    session.commit()
    rebuild(session, backup=False)
    assert not here() and entity_card(session, work.id, touch_access=False)["exports"][0]["scope"] == "paper"
    decisions.revoke(Graph(session), d.id)
    session.commit()
    rebuild(session, backup=False)
    assert here()


def test_the_page_says_where_every_point_went(settings, session):
    from rhizome.services.review import resolve

    out = read(session, script())
    by = {gr["group_id"]: gr for gr in comparison(session, out)["groups"]}
    assert [(o["path"], o["entity"]["type"]) for o in by["g002"]["outputs"]] == [("claims", "claim"), ("observations", "observation")]
    assert by["g001"]["question"] is None and by["g003"]["question"]["status"] == "pending"
    resolve(session, questions(session)[0]["id"], "reject")
    gr = next(gr for gr in comparison(session, out)["groups"] if gr["group_id"] == "g003")
    assert gr["question"]["status"] == "resolved" and gr["question"]["answer"] == "reject"


def test_a_model_idea_or_nothing(settings, session):
    from rhizome.db.models import Extraction
    from rhizome.services.review import resolve

    read(session, script())
    q = questions(session)[0]
    made = resolve(session, q["id"], "idea")
    idea = session.get(Extraction, made["extraction_id"]).output["assets"]["ideas"][0]
    assert idea["origin"] == "model" and idea["text"] == "Order only, against: a rate."
    n = len(session.execute(select(Extraction)).scalars().all())
    read(session, script(export=[answer(rxf(tldr=["Again."]))]), note="x", force=True)
    q = questions(session)[0]
    assert resolve(session, q["id"], "reject")["status"] == "resolved"
    assert len(session.execute(select(Extraction)).scalars().all()) == n + 1 and questions(session) == []


def test_questions_wait_while_their_export_is_withdrawn(settings, session):
    from rhizome.pipeline import decisions
    from rhizome.pipeline.graph import Graph
    from rhizome.pipeline.rebuild import rebuild

    out = read(session, script())
    d = decisions.record(Graph(session), "retract", {"work": out["work"]["key"]})
    session.commit()
    rebuild(session, backup=False)
    assert questions(session) == []
    decisions.revoke(Graph(session), d.id)
    session.commit()
    rebuild(session, backup=False)
    assert len(questions(session)) == 1


def test_everything_comes_back_from_raw(settings, session, tmp_path):
    """The library file is lost: exports, added entries, reports and notes are replayed from raw/."""
    from rhizome.db.models import Base, Extraction
    from rhizome.pipeline.ingest import recover_from_raw
    from rhizome.services.review import resolve
    from rhizome.services.views import entity_card

    out = read(session, script())
    resolve(session, questions(session)[0]["id"], "observation")
    session.commit()
    before = [(x.meta.get("scope"), x.input_hashes, x.meta.get("reader", {}).get("run_id"), x.meta.get("report_sha"))
              for x in session.execute(select(Extraction).order_by(Extraction.id)).scalars()]
    for table in reversed(Base.metadata.sorted_tables):
        session.execute(table.delete())
    session.commit()
    session.expunge_all()
    from rhizome.pipeline.graph import VECTORS

    VECTORS.clear()
    rep = recover_from_raw(session)
    assert rep["recovered"] == 2 and rep["failed"] == 0 and rep["documents"]["problems"] == [], rep
    assert [(x.meta.get("scope"), x.input_hashes, x.meta.get("reader", {}).get("run_id"), x.meta.get("report_sha"))
            for x in session.execute(select(Extraction).order_by(Extraction.id)).scalars()] == before
    from rhizome.db.models import Entity

    work = session.execute(select(Entity).where(Entity.key == out["work"]["key"])).scalar_one()
    card = entity_card(session, work.id, touch_access=False)
    assert "Evidence and reasoning" in card["exports"][0]["report"] and card["exports"][1]["scope"] == "supplement"
    assert {d["role"] for d in card["documents"]} == {"main", "report", "open_notes"}
    from rhizome.inference.reading_runs import details_of_export

    again = details_of_export(session, out["run_id"])  # the record of the run is gone, what it found is not
    assert len(again["comparison"]["groups"]) == 5 and again["texts"]["open"].strip() == OPEN.strip() and again["work"]["id"] == work.id
    assert details_of_export(session, "nope") is None
