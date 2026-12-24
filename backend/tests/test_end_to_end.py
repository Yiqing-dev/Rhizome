# SPDX-License-Identifier: Apache-2.0
"""Whole ways through the program, over the same routes the app uses. E01 is in test_upgrade.py, E02 and
E10 are walked through in a browser (docs/knowledge-upgrade-status.zh.md), E08 is in test_reread.py and
E09 in test_hpc.py and test_client_parity.py."""

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select

from conftest import EXAMPLES
from reading_fakes import IDENT, Client, pdf, said, use
from rhizome import jobs
from rhizome.api.app import create_app
from rhizome.db.models import Edge, Entity, Extraction, HumanDecision, Job, ReadingStage, ReviewCard
from rhizome.db.session import session_scope


@pytest.fixture()
def api(settings):
    app = create_app(settings, start_worker=False)
    return TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})


def ingest(api, doc, name="p.yaml"):
    r = api.post("/ingest", json={"text": doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), "filename": name})
    assert r.status_code == 200, r.text
    jobs.run_all()
    return r.json()


def find(api, q, **kw):
    r = api.get("/search", params={"q": q, **kw})
    assert r.status_code == 200, r.text
    return r.json()["results"]


def paper(n, **parts):
    return {"rxf_version": 2, "paper": {"title": f"End to end paper {n}", "doi": f"10.5555/e2e.{n}", "year": 2020 + n}, **parts}


# ---- E03 -------------------------------------------------------------------------------------------------

def test_a_chat_export_first_and_its_files_later(api, settings, session):
    """E03: only the YAML of a chat, then the report and the supplement."""
    text = (EXAMPLES / "deep-v2.yaml").read_text("utf-8")
    w = ingest(api, text, "from-chat.yaml")["work_id"]
    assert find(api, "交界处", types="observation") and not find(api, "wallaby lots", scope="source")
    raw = {p: p.read_bytes() for p in Path(settings.raw_dir).rglob("*") if p.is_file()}
    assert raw
    for role, name, body in (("report", "chat.report.md", "# Review\n\n## Doubts\n\nThe numbat ordering is a guess [Fig. 3B].\n"),
                             ("supplement", "table-s1.csv", "wallaby lots,batch\n17,A\n18,B\n")):
        r = api.post(f"/entity/{w}/documents", files={"files": (name, body.encode())}, data={"role": role})
        assert r.status_code == 200, r.text
        jobs.run_all()
    docs = {d["name"]: d["status"] for d in api.get(f"/entity/{w}/documents").json()["documents"]}
    assert docs == {"chat.report.md": "ready", "table-s1.csv": "ready"}
    (hit,) = find(api, "numbat ordering", scope="reports")
    assert (hit["kind"], hit["work_id"], hit["locator"]["heading"][-1]) == ("passage", w, "Doubts")
    assert find(api, "wallaby lots", scope="source")[0]["source_kind"] == "supplement"
    assert find(api, "交界处", types="observation")  # what was there is as it was
    ex = session.execute(select(Extraction).where(Extraction.work_key == api.get(f"/entity/{w}").json()["key"], Extraction.kind == "rxf")).scalar_one()
    from rhizome import rawstore

    assert rawstore.read(ex.input_hashes[0], "rxf").decode() == text and all(p.read_bytes() == b for p, b in raw.items())


# ---- E04 -------------------------------------------------------------------------------------------------

WORKER = """
    import json, sys, time
    sys.path[:0] = {path!r}
    import anthropic
    from reading_fakes import Client
    from rhizome import jobs
    from rhizome.config import Settings, set_settings
    from rhizome.inference import reader

    set_settings(Settings(data_dir={data!r}, offline=True, language="en"))
    client = Client({{"identify": [json.loads({ident!r})], "open": [{open!r}], "review": ["never answered"]}})

    def waiting(stage, kw):
        if stage == "review":
            print("SECOND READING SENT", flush=True)
            time.sleep(120)

    client.on_call = waiting
    anthropic.Anthropic = lambda **kw: client
    reader.availability = lambda: {{"enabled": True, "reason": None, "model": "claude-opus-5-5"}}
    jobs.run_job({job})
"""


def test_a_worker_that_is_killed_between_two_readings(api, settings, monkeypatch):
    """E04: the first reading is written down, the process is ended during the second one. The next start
    has the first reading, sends the second one only when told to, and never shows one to the other."""
    pytest.importorskip("anthropic")
    import json

    from test_reconcile import DEEP, GROUPS, OPEN, answer

    use(monkeypatch, Client({}))
    r = api.post("/read", files={"files": ("lin.pdf", pdf(), "application/pdf")}, data={"mode": "dual"})
    assert r.status_code == 200, r.text
    jid = r.json()["jobs"][0]["id"]
    code = textwrap.dedent(WORKER).format(path=[str(Path(__file__).parent)], data=str(settings.data_dir), ident=json.dumps(IDENT), open=OPEN, job=jid)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])})
    line = p.stdout.readline()
    assert "SECOND READING SENT" in line, line + p.communicate(timeout=20)[0]
    p.kill()
    p.wait(20)
    with session_scope() as s:
        assert [x.stage for x in s.execute(select(ReadingStage).where(ReadingStage.status == "done").order_by(ReadingStage.id)).scalars()] == ["identify", "open"]
        for _ in range(50):  # the system may take a moment to forget the process
            if jobs.recover_stale_jobs(s):
                break
            time.sleep(0.1)
        else:
            raise AssertionError("the job is not taken up again")
    nobody = Client({})
    use(monkeypatch, nobody)
    jobs.run_job(jid)
    assert api.get(f"/jobs/{jid}").json()["result"]["status"] == "unknown_outcome" and not nobody.calls  # sent, end unknown: not paid twice unasked
    c = Client({"review": [DEEP], "reconcile": [{"groups": GROUPS, "not_covered": []}], "export": [answer()]})
    use(monkeypatch, c)
    j = api.post(f"/read/{jid}/retry").json()
    jobs.run_job(j["jobs"][0]["id"] if j.get("jobs") else j["id"])
    assert c.stages == ["review", "reconcile", "export"]
    assert "The estimate fails below 50 cells" not in said(c.calls[0]) and "bookmark" not in said(c.calls[0]).lower()
    with session_scope() as s:
        run_id = s.execute(select(ReadingStage.run_id).distinct()).scalar_one()
    got = api.get(f"/read/runs/{run_id}").json()
    assert got["status"] in ("done", "needs_review")
    placed = [x for g in got["comparison"]["groups"] for x in g["inputs"]]
    assert sorted(placed) == sorted([f"open:00{i}" for i in range(1, 5)] + [f"deep:00{i}" for i in range(1, 5)])  # every note has one place


# ---- E05 -------------------------------------------------------------------------------------------------

def test_an_observation_without_a_home(api, session, monkeypatch):
    """E05: only the open reading saw it, it belongs to no topic and nobody has a use for it yet."""
    from test_reconcile import read, script

    done = read(session, script())
    session.commit()
    jobs.run_all()
    lost = [h for h in api.get("/search", params={"types": "observation", "no_topic": True}).json()["results"] if h["name"].startswith("All accessions")]
    assert len(lost) == 1
    (hit,) = [h for h in find(api, "accessions listed table", types="observation") if h["id"] == lost[0]["id"]]
    assert hit["matched_evidence"][0]["locator"]["evidence"] == "Table 2"
    comparison = api.get(f"/read/runs/{done['run_id']}").json()["comparison"]["groups"]
    assert next(g for g in comparison if g["inputs"] == ["open:004"])["outputs"][0]["path"] == "observations"
    card = api.get(f"/entity/{lost[0]['id']}").json()
    assert set(card["edges"]) == {"records"} and card["attrs"].get("transfer") is None  # its paper, and nothing it was not asked for
    assert not session.execute(select(ReviewCard)).first()


# ---- E06 -------------------------------------------------------------------------------------------------

def _set(n, name, limit):
    return paper(n, assets={"datasets": [{"id": "d1", "name": name, "role": "uses", "evidence": f"Methods {n}", "limitations": [limit]}]},
                 review_cards=[{"q": f"What limits {name}?", "a": limit, "about": "d1"}])


def test_a_merge_taken_back_after_two_rebuilds(api, session):
    """E06: two datasets of two papers become one and two again. No condition changes its paper, and what
    was learned stays learned."""
    for n, name, limit in ((1, "Quoll tray set", "Only wet trays."), (2, "Bilby shelf records", "Night shifts only.")):
        ingest(api, _set(n, name, limit))
    ids = {h["name"]: h for h in find(api, "", types="dataset")}
    a, b = ids["Quoll tray set"], ids["Bilby shelf records"]
    due = api.get("/cards/due").json()
    cards = due if isinstance(due, list) else due["cards"]
    assert len(cards) == 2 and all(api.post(f"/cards/{c['id']}/grade", json={"rating": 3}).status_code == 200 for c in cards)
    learned = [(c.id, str(c.due), c.suspended) for c in session.execute(select(ReviewCard).order_by(ReviewCard.id)).scalars()]

    def limits(q):
        return {v["title"]: v["snippet"] for h in find(api, q, types="dataset") for v in h["matched_evidence"]}

    d = api.post("/decision", json={"op": "merge", "payload": {"from": b["key"], "into": a["key"]}}).json()
    for _ in range(2):
        jobs.run_all()
        api.post("/jobs", json={"kind": "rebuild"})
        jobs.run_all()
        assert len(find(api, "", types="dataset")) == 1
        for q, title, other in (("wet trays", "End to end paper 1", "Night"), ("night shifts", "End to end paper 2", "wet")):
            got = limits(q)
            assert title in got and other not in got[title]
    assert api.delete(f"/decision/{d['id']}").json()["changed"]
    for _ in range(2):
        api.post("/jobs", json={"kind": "rebuild"})
        jobs.run_all()
    assert {h["key"] for h in find(api, "", types="dataset")} == {a["key"], b["key"]}
    assert set(limits("wet trays")) == {"End to end paper 1"} and set(limits("night shifts")) == {"End to end paper 2"}
    session.expire_all()
    assert [(c.id, str(c.due), c.suspended) for c in session.execute(select(ReviewCard).order_by(ReviewCard.id)).scalars()] == learned


# ---- E07 -------------------------------------------------------------------------------------------------

def test_a_concept_across_topics_and_a_relation_that_is_no_proof(api, session):
    """E07: the concept leaves the tree of topics alone; "could test this" never reads as "is confirmed"."""
    from test_relation_discovery import NEED, OFFER

    idea = "Leave one component out and compare the error at the edge of the region."
    for n, topic in ((1, "tray physics"), (2, "root biology"), (3, "traffic models")):
        ingest(api, paper(n, topics=[{"id": "t1", "name": topic, "relation": "about"}], assets={"ideas": [{"id": "i1", "text": f"{idea[:-1]} in {topic}.", "origin": "model",
                                                                                                   "abstraction": idea, "evidence": "Fig. 2"}]}))
    ingest(api, paper(4, claims=[{"id": "c1", "text": "Accessibility changes before expression.", "evidence_type": "correlational", "evidence": "Fig. 1"}],
                      issues=[{"id": "x1", "text": "Order only.", "test": f"{NEED}.", "severity": "major", "affected_claims": ["c1"]}]))
    ingest(api, paper(5, assets={"datasets": [{"id": "d1", "name": "Quoll cohort", "role": "produces", "evidence": "Methods", "validation_value": [f"{OFFER}."]}]}))
    topics = {(e.key, e.status) for e in session.execute(select(Entity).where(Entity.type == "topic")).scalars()}
    for kind in ("concepts", "relations"):
        api.post("/discovery", json={"kind": kind})
        jobs.run_all()
    group = next(i for i in api.get("/review", params={"kind": "concept"}).json()["items"] if len(i["context"]["members"]) == 3)
    assert api.post(f"/review/{group['id']}", json={"action": "accept", "data": {"name": "Leave one out"}}).status_code == 200
    ask = next(i for i in api.get("/review", params={"kind": "relation"}).json()["items"] if i["payload"]["type"] == "validates")
    r = api.post(f"/review/{ask['id']}", json={"action": "accept"}).json()
    session.expire_all()
    assert {(e.key, e.status) for e in session.execute(select(Entity).where(Entity.type == "topic")).scalars()} == topics
    edge = session.execute(select(Edge).where(Edge.type == "validates")).scalar_one()
    basis = edge.attrs["bases"][0]
    assert basis["status_of_evidence"] == "potential", basis
    assert api.delete(f"/decision/{r['decision_id']}").json()["changed"]
    jobs.run_all()
    session.expire_all()
    assert not session.execute(select(Edge).where(Edge.type == "validates", Edge.status == "active")).first()
    assert session.execute(select(HumanDecision)).first() and session.execute(select(Job).where(Job.status == "failed")).first() is None
