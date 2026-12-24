# SPDX-License-Identifier: Apache-2.0
"""A question put to the library: what is known, what may have been missed, and nothing sent or changed
(R11: T1, T4)."""

import copy
import json
import socket

import pytest
from fastapi.testclient import TestClient
from reread_library import CLAIM, QUESTION, SEXES, counted, fill, passage
from sqlalchemy import select
from typer.testing import CliRunner

from rhizome import rawstore
from rhizome.api.app import create_app
from rhizome.cli import app as cli
from rhizome.client import connect
from rhizome.db.models import DocumentChunk, DocumentLink, Edge, Entity, Extraction, RawObject, ReviewItem
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.ingest import ingest_text
from rhizome.pipeline.rebuild import rebuild
from rhizome.pipeline.retro import retro_tag
from rhizome.services import documents, rediscover
from rhizome.services.rediscover import PlanRefused, check, choose
from rhizome.services.snapshot import make_snapshot


@pytest.fixture()
def lib(session):
    return fill(session)


@pytest.fixture()
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("something tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def codes(e) -> list[str]:
    return [c["code"] for c in e.value.detail["changed"]]


# ---- T1 ----------------------------------------------------------------------------------------------------

def test_a_fact_only_in_the_supplement_is_found_and_nothing_changes(lib, session, no_network):
    before = counted(session)
    p = rediscover.plan(session, QUESTION)
    session.commit()
    assert counted(session) == before
    x = passage(p, SEXES)
    w = next(w for w in p["papers"] if x in w["passages"])
    assert (w["work_key"], x["locator"]["doc"], x["locator"]["pages"], x["source_kind"], x["file"]) == (lib["one"].key, "si1", [1, 2], "supplement", "notes.pdf")
    assert len(x["source_sha"]) == 64 and x["estimated_tokens"] > 5 and x["reason"]["by"] == "words" and "wallabine" in x["reason"]["terms"]
    assert w["known_entries"] == 1 and w["estimated_tokens"] >= x["estimated_tokens"] + rediscover.OVERHEAD
    known = next(k for k in p["known"] if k["name"] == CLAIM)
    assert not rediscover.plan(session, "zoological museum opening hours")["known"]  # the nearest of a few entries is not "known about it"
    assert known["type"] == "claim" and known["sources"][0]["title"] == "Wallabine in quolls"
    (clue,) = [r for r in p["reports"] if r["work_key"] == lib["one"].key][:1]
    assert "Figure 2" in clue["places"] and clue["chunk_key"] not in {y["chunk_key"] for v in p["papers"] for y in v["passages"]}  # a pointer only
    assert len(p["plan_hash"]) == 64 and p["estimate"]["papers"] == 2 and p["estimate"]["requests"] == 2
    json.dumps(p)


def test_what_the_library_has_is_shown_next_to_the_passage(lib, session):
    p = rediscover.plan(session, QUESTION)
    abstract = passage(p, "by 41 percent")
    assert abstract["current_coverage"]["state"] == "similar" and abstract["current_coverage"]["entries"][0]["text"] == CLAIM
    assert passage(p, "In lemurs")["current_coverage"] == {"state": "none", "entries": []}


def test_the_users_own_words_are_not_among_the_entries(lib, session):
    assert [e["statement"] for e in rediscover.entries_of(session, lib["one"].key)] == [CLAIM]


def test_without_a_file_the_gap_is_named(lib, session):
    p = rediscover.plan(session, QUESTION)
    w = next(w for w in p["papers"] if w["work_key"] == lib["three"].key)
    assert w["passages"] == [] and w["missing_materials"] == [{"code": "no_pdf"}] and w["estimated_tokens"] == 0
    only = rediscover.plan(session, QUESTION, works=[lib["three"].key])
    assert [w["work_key"] for w in only["papers"]] == [lib["three"].key] and only["estimate"]["requests"] == 0
    with pytest.raises(PlanRefused, match="nothing_chosen"):
        choose(only, max_papers=1, max_chunks=1)


def test_a_file_that_cannot_be_read_and_one_that_is_only_cited(session):
    import yaml
    from pdf_files import build

    doc = {"rxf_version": 2, "paper": {"title": "Scanned", "doi": "10.5555/rhz.scan", "year": 2020},
           "observations": [{"id": "o1", "text": "Wallabine is bitter.", "evidence": "Table S1", "source_ref": {"doc": "si2", "page": 1}}]}
    r = ingest_text(session, yaml.safe_dump(doc, sort_keys=False), "scan.yaml", build([[]]))
    assert r.ok, r.report
    documents.index_all(session)
    (w,) = rediscover.plan(session, "Is wallabine bitter?", works=[session.get(Entity, r.work_id).key])["papers"]
    assert {(m["code"], m["doc"]) for m in w["missing_materials"]} == {("needs_ocr", "main"), ("not_attached", "si2")}


def test_a_report_leads_to_the_figure_it_names(lib, session, monkeypatch):
    real = rediscover.search
    monkeypatch.setattr(rediscover, "search", lambda s, q, f, limit: [] if f.scope == "source" else real(s, q, f, limit=limit))
    p = rediscover.plan(session, QUESTION)
    x = passage(p, "Figure 2.")
    assert x["reason"] == {"by": "report", "terms": [], "relevance": None, "place": "Figure 2"}


def test_a_topic_is_a_question_too(lib, session):
    p = rediscover.plan(session, topic="wallabine")
    assert p["topic"]["name"] == "wallabine" and p["query"] == "" and "wallabine" in p["asked"]
    assert {w["work_key"]: w["on_topic"] for w in p["papers"]} == {lib["one"].key: True, lib["two"].key: False, lib["three"].key: False}
    inside = rediscover.plan(session, QUESTION, topic="wallabine", within=True)
    assert [w["work_key"] for w in inside["papers"]] == [lib["one"].key]
    for bad in ({"query": " "}, {"query": "x", "topic": "no such"}, {"query": "x", "works": ["work:none"]}):
        with pytest.raises(PlanRefused):
            rediscover.plan(session, **bad)


def test_a_sentence_cut_in_two_brings_its_other_half(lib, session):
    rows = session.execute(select(DocumentChunk).where(DocumentChunk.source_kind == "source", DocumentChunk.work_key == lib["one"].key)
                           .order_by(DocumentChunk.seq)).scalars().all()
    if len(rows) < 2:  # short pages are one passage: cut it here
        first = rows[0]
        second = DocumentChunk(**{k: getattr(first, k) for k in ("work_key", "link_key", "source_kind", "source_sha", "item_path", "locator_json", "meta_json",
                                                                  "parser_version", "generation")}, chunk_key="x" * 40, seq=first.seq + 1,
                               text="and only above that dose.", text_hash="h" * 64)
        session.add(second)
        session.flush()
        rows = [first, second]
    assert [r.id for r in rediscover._needed(session, rows[1])] == ([rows[0].id] if rows[1].text[0].islower() else [])


# ---- a plan is what was looked at ------------------------------------------------------------------------------

def test_the_hash_covers_the_question_and_the_choice(lib, session):
    p = rediscover.plan(session, QUESTION)
    assert rediscover.plan(session, QUESTION)["plan_hash"] == p["plan_hash"] != rediscover.plan(session, QUESTION + " Why?")["plan_hash"]
    x = passage(p, SEXES)
    one, left = choose(p, chunks=[x["chunk_key"]], max_papers=1, max_chunks=1)
    assert one["plan_hash"] != p["plan_hash"] and one["estimate"]["passages"] == 1
    assert {k for e in left for k in e["passages"]} == {y["chunk_key"] for w in p["papers"] for y in w["passages"]} - {x["chunk_key"]}
    for change in (lambda q: q.update(asked="Another question"), lambda q: q["papers"][0]["passages"].pop(), lambda q: q.update(kind="x"),
                   lambda q: q["papers"][0]["passages"][0].update(text_hash="0" * 64), lambda q: q.pop("papers")):
        q = copy.deepcopy(p)
        change(q)
        with pytest.raises(PlanRefused, match="plan_altered|not_a_plan"):
            choose(q, max_papers=5, max_chunks=50)
    with pytest.raises(PlanRefused, match="not_a_plan"):
        choose(["nothing"], max_papers=1, max_chunks=1)


def test_limits(lib, session):
    p = rediscover.plan(session, QUESTION)
    every = [x["chunk_key"] for w in p["papers"] for x in w["passages"]]
    cut, left = choose(p, max_papers=1, max_chunks=1)
    assert cut["estimate"]["passages"] == 1 and sum(len(e["passages"]) for e in left) == len(every) - 1
    for kw in ({"chunks": every, "max_papers": 1, "max_chunks": 50}, {"chunks": every, "max_papers": 5, "max_chunks": 1}):
        with pytest.raises(PlanRefused, match="over_limit"):  # what was named is never cut down in silence
            choose(p, **kw)
    with pytest.raises(PlanRefused, match="not_in_plan"):
        choose(p, chunks=["0" * 40], max_papers=1, max_chunks=1)
    with pytest.raises(PlanRefused, match="bad_limit"):
        choose(p, max_papers=0, max_chunks=1)


def test_a_plan_out_of_date_is_refused(lib, session):
    p = rediscover.plan(session, QUESTION)
    assert {c.work.key for c in check(session, p)} == {lib["one"].key, lib["two"].key}
    x = passage(p, SEXES)
    one, _left = choose(p, chunks=[x["chunk_key"]], max_papers=1, max_chunks=1)
    row = session.execute(select(DocumentChunk).where(DocumentChunk.chunk_key == x["chunk_key"])).scalar_one()

    with session.begin_nested() as t:
        row.text_hash = "0" * 64
        session.flush()
        with pytest.raises(PlanRefused, match="plan_expired") as e:
            check(session, one)
        assert codes(e) == ["passage_changed"]
        t.rollback()
    with session.begin_nested() as t:
        row.work_key = lib["two"].key
        session.flush()
        with pytest.raises(PlanRefused) as e:
            check(session, one)
        assert codes(e) == ["other_paper"]
        t.rollback()
    with session.begin_nested() as t:
        session.delete(row)
        session.flush()
        with pytest.raises(PlanRefused) as e:
            check(session, one)
        assert codes(e) == ["passage_gone"]
        t.rollback()

    # a report never becomes a source, whatever a plan says
    report = session.execute(select(DocumentChunk).where(DocumentChunk.source_kind == "report")).scalars().first()
    forged = copy.deepcopy(one)
    forged["papers"][0]["passages"][0].update(chunk_key=report.chunk_key, source_sha=report.source_sha, text_hash=report.text_hash, context=[])
    forged["plan_hash"] = rediscover.digest(forged)
    with pytest.raises(PlanRefused) as e:
        check(session, choose(forged, max_papers=1, max_chunks=1)[0])
    assert codes(e) == ["not_the_paper"]

    path = rawstore.path_for(x["source_sha"], session.get(RawObject, x["source_sha"]).kind)
    data = path.read_bytes()
    path.write_bytes(data + b"\n")
    with pytest.raises(PlanRefused) as e:
        check(session, one)
    assert codes(e) == ["file_changed"]
    path.unlink()
    with pytest.raises(PlanRefused) as e:
        check(session, one)
    assert codes(e) == ["file_gone"]
    path.write_bytes(data)
    check(session, one)
    documents.detach(session, session.execute(select(DocumentLink).where(DocumentLink.raw_sha == x["source_sha"])).scalar_one())
    with pytest.raises(PlanRefused):
        check(session, one)


# ---- T4 --------------------------------------------------------------------------------------------------------------

def test_a_snapshot_can_be_asked_but_not_changed(lib, session, settings, tmp_path, no_network):
    live = rediscover.plan(session, QUESTION)
    snap = make_snapshot(settings, tmp_path / "snap" / "rhizome.db")
    data = snap.read_bytes()
    c = connect(settings, snapshot=snap)
    p = c.rediscover(QUESTION)
    assert [k["name"] for k in p["known"]][0] == live["known"][0]["name"]
    assert p["estimate"]["passages"] == 0 and {m["code"] for w in p["papers"] for m in w["missing_materials"]} >= {"not_synced"}  # the texts stay at home
    with pytest.raises(Exception, match="read-only|snapshot"):
        c.reread(live, [passage(live, SEXES)["chunk_key"]], "m", 1, 1, 1)
    with pytest.raises(Exception, match="read-only|snapshot"):
        c.resolve(1, "accept")
    run = CliRunner().invoke(cli, ["--snapshot", str(snap), "--json", "rediscover", QUESTION])
    assert run.exit_code == 0 and json.loads(run.stdout)["estimate"]["passages"] == 0
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(live), "utf-8")
    run = CliRunner().invoke(cli, ["--snapshot", str(snap), "reread", "--plan", str(plan), "--execute"])
    assert run.exit_code == 2 and "read-only" in run.output.lower()
    assert snap.read_bytes() == data


def test_a_read_only_server(lib, session, settings):
    p = rediscover.plan(session, QUESTION)
    app = create_app(settings, read_only=True, start_worker=False)
    api = TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})
    assert api.post("/rediscover", json={"query": QUESTION}).json()["plan_hash"] == p["plan_hash"]
    body = {"plan": p, "chunks": [passage(p, SEXES)["chunk_key"]], "model": "m", "max_papers": 1, "max_chunks": 1, "max_calls": 1}
    assert api.post("/reread", json=body).status_code == 403
    assert api.post("/rediscover", json={"query": ""}).status_code == 422
    assert api.post("/rediscover", json={"query": "x", "topic": "none"}).status_code == 404
    assert TestClient(app).post("/rediscover", json={"query": QUESTION}).status_code == 401


def test_retro_tagging_looks_at_findings_too_and_works_on_older_libraries(library, session):
    """Exports of version 1, without files: as before, and claims are among the candidates now."""
    g = Graph(session)
    d = decisions.record(g, "create_topic", {"name": "spatially variable genes", "definition": "Genes whose expression varies with the place in the tissue"})
    topic = g.by_key(d.payload["key"]) if d.payload.get("key") else g.by_alias("topic", "spatially variable genes")
    n = {m: session.query(m).count() for m in (Extraction, Edge)}
    out = retro_tag(session, topic.key)
    items = session.execute(select(ReviewItem).where(ReviewItem.kind == "retro_tag")).scalars().all()
    assert out["queued"] == len([it for it in items if it.payload["topic"] == topic.key]) and out["candidates"] > 0
    assert {m: session.query(m).count() for m in (Extraction, Edge)} == n  # a tag is a question, not a finding
    seen = []
    import rhizome.pipeline.retro as retro

    real = retro.knn
    try:
        retro.knn = lambda s, v, types, k: seen.append(tuple(types)) or real(s, v, types=types, k=k)
        retro_tag(session, topic.key)
    finally:
        retro.knn = real
    assert {"claim", "observation"} <= {t for ts in seen for t in ts}
    rebuild(session, backup=False)
    assert retro_tag(session, topic.key)["queued"] == 0
