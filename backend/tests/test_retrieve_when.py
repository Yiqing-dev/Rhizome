# SPDX-License-Identifier: Apache-2.0
"""Items found by the questions they answer (R06: Q1-Q3). The questions here were written for these
tests: they show that the path works, not how well real questions find real papers."""

import pytest
import yaml
from sqlalchemy import select

from conftest import example
from rhizome.db.models import DocumentChunk, Entity, EntityAlias, Extraction
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph, entity_text
from rhizome.pipeline.ingest import ingest_text
from rhizome.pipeline.rebuild import rebuild
from rhizome.rxf import load_rxf
from rhizome.services.recall import recall, recall_plan
from rhizome.services.search import Filters, search
from rhizome.services.views import entity_card


def paper(n, **kw):
    return yaml.safe_dump({"rxf_version": 2, "paper": {"title": f"Question paper {n}", "doi": f"10.5555/rhz.ask.{n}", "year": 2020 + n}, **kw},
                          sort_keys=False, allow_unicode=True)


def method(name, *asked, **kw):
    return {"name": name, "evidence": "Methods", "io": "table → rank", "retrieve_when": list(asked), **kw}


def put(s, body, name="x.yaml"):
    r = ingest_text(s, body, name)
    assert r.ok, r.report
    s.commit()
    return r


def shown(s, q, etype="method"):
    """The evidence a search gives; the nearest entity by meaning may be listed without any."""
    return [v for h in search(s, q, Filters(types=(etype,))) for v in h["matched_evidence"]]


def questions(s):
    return s.execute(select(DocumentChunk).where(DocumentChunk.source_kind == "question").order_by(DocumentChunk.id)).scalars().all()


def test_found_by_the_question_alone_in_both_languages(session, library):
    put(session, paper(1, assets={"methods": [method("ToyRank", "Which tool sorts wobbly stopwatches?", "怎样给走不准的秒表排序？")]},
                       observations=[{"id": "o1", "text": "Dials disagree at dusk.", "evidence": "Fig. 5", "context": "Humid rooms.",
                                      "retrieve_when": ["When is a sundial misleading?"]}]))
    for q, name, field in (("wobbly stopwatches", "ToyRank", "assets.methods[0].retrieve_when[0]"),
                           ("走不准的秒表", "ToyRank", "assets.methods[0].retrieve_when[1]"),
                           ("misleading sundial", "Dials disagree at dusk.", "observations[0].retrieve_when[0]")):
        assert not any(t in entity_text(e).lower() for e in session.execute(select(Entity)).scalars() for t in ("stopwatch", "秒表", "sundial"))
        h = search(session, q)[0]
        v = h["matched_evidence"][0]
        assert (h["name"], v["source_kind"], v["item_path"]) == (name, "question", field)
        assert v["question"] == v["snippet"] and v["evidence"] in ("Methods", "Fig. 5")  # the item's place and words come along
        assert v["statement"] and v["statement"] != v["question"]
        assert recall(session, q)[0]["name"] == name
    assert recall_plan(session, "When is a sundial misleading?")["results"][0]["name"] == "Dials disagree at dusk."


def test_the_bilingual_sample_answers_the_question_the_old_one_could_not(session, library):
    q = "拟时序能证明真实的先后顺序吗？"
    assert recall(session, q) == []  # the known miss of the version 1 sample stays recorded
    put(session, example("deep-v2.yaml"))
    top = recall(session, q)[0]
    v = top["matched_evidence"][0]
    assert top["type"] == "claim" and v["question"] == q
    assert (v["evidence"], v["boundary"]) == ("Fig. 3B", "Pseudotime ordering only. No time-resolved sampling.")


def test_many_questions_take_one_place(session):
    same = ["How are wobbly stopwatches sorted?", "How to sort wobbly stopwatches?", "Sorting stopwatches that wobble: how?"]
    put(session, paper(1, assets={"methods": [method("ToyRank", *same), *(method(f"Watch{n}", io=f"stopwatch {n} → rank") for n in range(5))]}))
    hits = search(session, "sort wobbly stopwatches", Filters(types=("method",)), limit=5)
    assert [h["name"] for h in hits].count("ToyRank") == 1 and hits[0]["name"] == "ToyRank" and len(hits) == 5
    assert len(hits[0]["matched_evidence"]) == 1


def test_questions_change_nothing_about_what_an_item_is(session):
    """Two methods with the same questions stay two; adding or removing questions moves no key, no merge
    and no word of the item."""
    def snapshot(asked):
        text = paper(1, claims=[{"id": "c1", "text": "Alpha raises beta.", "evidence_type": "causal", "evidence": "Fig. 1", "retrieve_when": asked}],
                     assets={"methods": [method("Copper sieve", *asked, io="gravel → size"), method("Lantern clock", *asked, io="oil → hours")],
                             "ideas": [{"text": "Try gravel in clocks.", "retrieve_when": asked}]})
        r = put(session, text, "a.yaml")
        rebuild(session, backup=False)
        out = (sorted((e.key, e.canonical_name, entity_text(e), str(e.attrs.get("transfer"))) for e in session.execute(select(Entity)).scalars()),
               sorted(session.execute(select(EntityAlias.norm)).scalars()))
        assert len(questions(session)) == 4 * len(asked)
        decisions.record(Graph(session), "retract", {"work": r.work_key})
        rebuild(session, backup=False)
        assert questions(session) == []
        return out

    assert snapshot([]) == snapshot(["What measures time without a spring?"]) == snapshot(["What measures time without a spring?", "什么能计时？"])


def test_what_counts_as_a_question():
    def asked(*q):
        r = load_rxf(paper(1, assets={"methods": [method("A", *q)]}))
        return r.doc.assets.methods[0].retrieve_when if r.ok else [(p.path, p.kind) for p in r.problems]

    assert asked("  Why  so\tslow? ", "WHY SO SLOW?", "Ｗｈｙ so slow？", "为什么慢？") == ["Why so slow?", "为什么慢？"]
    assert asked() == []
    at = "assets.methods.0.retrieve_when"
    assert asked("") == [(f"{at}.0", "empty")] and asked("ok?", 7) == [(f"{at}.1", "bad_type")]
    assert asked("   ")[0][0] == f"{at}.0"
    assert asked("x" * 301) == [(f"{at}.0", "too_long")]
    assert asked(*(f"q{i}?" for i in range(13))) == [(at, "too_long")]


def test_version_1_exports_get_no_questions(session, library):
    assert questions(session) == []


def test_the_user_corrects_questions_without_touching_the_export(session):
    r = put(session, paper(1, assets={"methods": [method("ToyRank", "Which tool sorts wobbly stopwatches?")]},
                           issues=[{"severity": "minor", "text": "No control group.", "retrieve_when": ["What about a baseline?"]}]))
    ex = session.get(Extraction, r.extraction_id)
    before = dict(ex.output)
    m = session.execute(select(Entity).where(Entity.type == "method")).scalar_one()
    v = entity_card(session, m.id)["statements"][0]
    assert v["questions"] == ["Which tool sorts wobbly stopwatches?"]
    where = {"work": r.work_key, "sha": v["source_sha"], "path": v["item_path"], "key": m.key}
    d = decisions.record(Graph(session), "set_questions", {**where, "questions": [" How are kettles ranked? ", "how are kettles ranked?"]})
    for _ in range(2):
        assert not shown(session, "wobbly stopwatches")
        assert search(session, "kettles ranked")[0]["matched_evidence"][0]["question"] == "How are kettles ranked?"
        rebuild(session, backup=False)
    session.refresh(ex)
    assert ex.output == before
    # a corrected export of the paper keeps them
    put(session, paper(1, assets={"methods": [method("ToyRank", "Another question?", io="table → order")]}), "b.yaml")
    assert not shown(session, "another question")
    decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    assert search(session, "wobbly stopwatches")[0]["name"] == "ToyRank"
    for bad in ({"questions": [""]}, {"questions": "one"}, {"path": "assets.methods[9]"}, {"sha": "0" * 64}):
        with pytest.raises(decisions.DecisionError):
            decisions.record(Graph(session), "set_questions", {**where, "questions": ["ok?"], **bad})


def test_a_question_is_not_evidence(session):
    from rhizome.services.evidence_search import statements

    put(session, paper(1, claims=[{"id": "c1", "text": "Alpha raises beta.", "evidence_type": "causal", "evidence": "Fig. 1",
                                   "logic_jump": True, "retrieve_when": ["Does zeta matter?"]}]))
    c = session.execute(select(Entity).where(Entity.type == "claim")).scalar_one()
    assert len(statements(session, c)) == 1
    (h,) = search(session, "does zeta matter", Filters(types=("claim",)))
    v = h["matched_evidence"][0]
    assert v["verification"] == "unverified" and v["logic_jump"] is True and v["statement"] == "Alpha raises beta."
    assert not search(session, "zeta", Filters(types=("claim",), logic_jump=False))


def test_a_snapshot_keeps_the_explanation(session, settings, tmp_path):
    import json

    from typer.testing import CliRunner

    from rhizome.cli import app
    from rhizome.services.snapshot import make_snapshot

    put(session, paper(1, assets={"methods": [method("ToyRank", "Which tool sorts wobbly stopwatches?")]}))
    snap = make_snapshot(settings, tmp_path / "remote" / "rhizome.db")
    r = CliRunner().invoke(app, ["--snapshot", str(snap), "--json", "search", "wobbly stopwatches"])
    v = json.loads(r.stdout)[0]["matched_evidence"][0]
    assert v["question"] == "Which tool sorts wobbly stopwatches?" and v["evidence"] == "Methods"
