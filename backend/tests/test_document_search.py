# SPDX-License-Identifier: Apache-2.0
"""Reports, papers and supplements as passages: every interface gives the same places back (R08)."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from typer.testing import CliRunner

from rhizome import rawstore
from rhizome.api.app import create_app
from rhizome.db.models import DocumentChunk, DocumentLink, Entity, Extraction
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.rebuild import rebuild
from rhizome.services import documents
from rhizome.services.document_search import excerpt
from rhizome.services.search import Filters, search

FILLER = "The remaining text of this section talks about ordinary matters at some length. " * 30
REPORT = f"""# Reading report

## 1. What was measured

The nuclei were counted with a quollish cytometer. {FILLER}

{FILLER}

{FILLER}

## 2. Reservations

| concern | where |
|---|---|
| sample size | Fig. 2 |
| the wallabine control | Table S4 |
"""


def report(session, work_id, text=REPORT, name="report.md", **kw):
    link = documents.attach(session, session.get(Entity, work_id), text.encode(), role="report", name=name, **kw)
    documents.index_link(session, link)
    session.flush()
    return link


@pytest.fixture()
def api(library, session, settings):
    app = create_app(settings, start_worker=False)
    return TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})


def passages(s, q, scope="reports", **f):
    return [h for h in search(s, q, Filters(scope=scope, **f), limit=10) if h["kind"] == "passage"]


def test_a_report_answers_with_the_place(library, session):
    wid = library["deep-grn-atlas.yaml"].work_id
    link = report(session, wid)
    h = passages(session, "quollish cytometer")[0]
    assert (h["work_id"], h["role"], h["file"], h["source_kind"]) == (wid, "report", "report.md", "report")
    assert h["locator"]["heading"] == ["Reading report", "1. What was measured"] and h["locator"]["lines"][0] == 1
    lines = REPORT.split("\n")
    a, b = h["locator"]["lines"]
    row = session.execute(select(DocumentChunk).where(DocumentChunk.chunk_key == h["chunk_key"])).scalar_one()
    assert row.text in "\n".join(lines[a - 1:b]) and h["snippet"] in row.text  # quoted from the stored text
    t = passages(session, "wallabine control")[0]
    assert t["locator"]["table"] and "| concern | where |" in t["snippet"]
    e = excerpt(session, h["chunk_key"])
    assert e["text"] == row.text and not e["before"] and e["after"] and e["document"]["link_key"] == link.link_key


def test_one_place_is_shown_once_with_its_neighbours_folded(library, session):
    report(session, library["deep-grn-atlas.yaml"].work_id)
    for scope in ("reports", "all"):
        found = passages(session, "remaining text ordinary matters", scope)
        keys = [h["chunk_key"] for h in found]
        folded = [k for h in found for k in h["folded"]]
        assert len(set(keys + folded)) == len(keys) + len(folded)
        seqs = session.execute(select(DocumentChunk.seq).where(DocumentChunk.chunk_key.in_(keys))).scalars().all()
        assert all(abs(a - b) > 1 for i, a in enumerate(seqs) for b in seqs[i + 1:])
    everything = search(session, "quollish", Filters(scope="all"), limit=50)
    assert len({h["result_key"] for h in everything}) == len(everything)


def test_the_default_scope_is_untouched_by_passages(library, session):
    q = "chromatin accessibility trajectories"
    before = [(h["key"], h["relevance"]) for h in search(session, q, limit=20)]
    report(session, library["deep-grn-atlas.yaml"].work_id, "# R\n\n" + "chromatin accessibility trajectories. " * 40)
    assert [(h["key"], h["relevance"]) for h in search(session, q, limit=20)] == before


def test_filters_of_the_paper_hold_for_its_passages(library, session):
    report(session, library["deep-grn-atlas.yaml"].work_id)
    assert passages(session, "quollish", year_min=2025) and not passages(session, "quollish", year_min=2026)
    assert passages(session, "quollish", organism="Arabidopsis thaliana") and not passages(session, "quollish", organism="Homo sapiens")


def test_a_report_goes_and_comes_with_its_paper(library, session):
    r = library["deep-grn-atlas.yaml"]
    report(session, r.work_id)
    session.commit()
    d = decisions.record(Graph(session), "retract", {"work": r.work_key})
    assert not passages(session, "quollish")
    rebuild(session, backup=False)
    assert not passages(session, "quollish")
    decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    documents.index_all(session)
    assert passages(session, "quollish")[0]["title"].startswith("A single-nucleus")


def test_http_cli_and_mcp_agree(api, library, session, settings, tmp_path, monkeypatch):
    from rhizome import jobs, mcp_server
    from rhizome.cli import app as cli
    from rhizome.client import LocalClient

    wid = library["deep-grn-atlas.yaml"].work_id
    r = api.post(f"/entity/{wid}/documents", files=[("files", ("报告 一.md", REPORT.encode()))], data={"role": "report"})
    assert r.status_code == 200, r.text
    assert r.json()["job"]["kind"] == "index_documents" and r.json()["documents"][0]["status"] == "pending"
    assert jobs.run_all() == 1
    assert api.get(f"/entity/{wid}/documents").json()["documents"][0]["status"] == "ready"
    page = api.get("/search", params={"q": "quollish cytometer", "scope": "reports"}).json()
    assert set(page) >= {"results", "has_more", "offset", "index"} and page["index"]["documents"] == {"report": {"ready": 1}}
    h = page["results"][0]
    for need in ("source_kind", "work_key", "work_id", "title", "item_path", "locator", "snippet", "chunk_key", "verification"):
        assert need in h, need
    assert "text" not in h and len(h["snippet"]) <= 300
    full = api.get(f"/chunks/{h['chunk_key']}").json()
    assert full["text"].startswith("The nuclei were counted") or "quollish" in full["text"]
    monkeypatch.setattr(mcp_server, "client", lambda force=False: LocalClient(settings))
    assert json.loads(mcp_server.rhz_excerpt(h["chunk_key"]))["text"] == full["text"]
    assert json.loads(mcp_server.rhz_search("quollish cytometer", scope="reports"))[0]["chunk_key"] == h["chunk_key"]
    assert json.loads(mcp_server.rhz_recall("quollish cytometer", scope="all"))["passages"][0]["chunk_key"] == h["chunk_key"]
    assert json.loads(mcp_server.rhz_search("x", scope="everything"))["ok"] is False
    assert json.loads(mcp_server.rhz_excerpt("nope"))["ok"] is False
    run = CliRunner().invoke
    base = ["--data-dir", str(settings.data_dir)]
    out = json.loads(run(cli, [*base, "--json", "search", "quollish cytometer", "--scope", "reports"]).stdout)
    assert out[0]["chunk_key"] == h["chunk_key"]
    text = run(cli, [*base, "excerpt", h["chunk_key"]]).stdout
    assert "报告 一.md" in text and "quollish" in text
    assert run(cli, [*base, "search", "x", "--scope", "nowhere"]).exit_code == 2
    si = tmp_path / "补充 说明.txt"
    si.write_text("A plain bandicootish note.", "utf-8")
    done = run(cli, [*base, "attach", library["deep-grn-atlas.yaml"].work_key, str(si), "--doc", "si1"])
    assert done.exit_code == 0 and "si1" in done.stdout and "ready" in done.stdout, done.output
    session.expire_all()
    assert passages(session, "bandicootish", "source")[0]["locator"] == {"doc": "si1", "lines": [1, 1]}
    again = json.loads(run(cli, [*base, "--json", "reindex", "--scope", "all"]).stdout)
    assert again["result"]["status"] == "done" and again["result"]["files"] == {"ready": 2}


@pytest.mark.parametrize("params, code", [({"scope": "chunks"}, 422), ({"logic_jump": "maybe"}, 422), ({"scope": "all"}, 200)])
def test_bad_search_parameters(api, params, code):
    assert api.get("/search", params={"q": "root", **params}).status_code == code


def test_attaching_checks_what_it_gets(api, library, session):
    wid = library["deep-grn-atlas.yaml"].work_id
    method = session.execute(select(Entity.id).where(Entity.type == "method")).scalars().first()

    def post(entity, files, **data):
        r = api.post(f"/entity/{entity}/documents", files=[("files", f) for f in files], data=data)
        return r.status_code, (r.json().get("detail") or {}) if r.status_code != 200 else {}

    assert post(method, [("a.md", b"x")], role="report")[0] == 404
    assert post(999999, [("a.md", b"x")], role="report")[0] == 404
    assert post(wid, [("a.md", b"x")], role="boss") == (422, {"code": "bad_role", "file": "a.md"})
    assert post(wid, [("a.md", b"")], role="report") == (422, {"code": "empty", "file": "a.md"})
    assert post(wid, [("a.pdf", b"not a pdf")], role="main") == (422, {"code": "main_not_pdf", "file": "a.pdf"})
    assert post(wid, [("a.md", b"x"), ("b.md", b"y")], role="report", doc="r1") == (422, {"code": "doc_for_one", "file": None})
    assert post(wid, [("a.md", b"x")], role="report", doc="../../etc")[1]["code"] == "bad_doc"
    assert post(wid, [("a.txt", b"x")], doc="si1")[0] == 200
    assert post(wid, [("b.txt", b"y")], doc="si1")[1]["code"] == "doc_taken"
    assert post(wid, [("good.txt", b"one more"), ("bad.txt", b"")])[0] == 422
    assert [d["name"] for d in api.get(f"/entity/{wid}/documents").json()["documents"]] == ["a.txt"]  # all or none
    for kind in ("read_paper", "ingest_batch", "index_documents"):  # no way around the routes that check
        assert api.post("/jobs", json={"kind": kind, "payload": {"path": "/etc/passwd"}}).status_code == 422


def test_the_original_is_served_and_can_be_taken_off(api, library, session):
    wid = library["deep-grn-atlas.yaml"].work_id
    html = b"<script>alert(1)</script> a supplement"
    d = api.post(f"/entity/{wid}/documents", files=[("files", ("x.txt", html))]).json()["documents"][0]
    r = api.get(f"/entity/{wid}/documents/{d['link_key']}/file")
    assert r.content == html and r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"].startswith("attachment") and r.headers["x-content-type-options"] == "nosniff"
    assert api.get(f"/entity/{library['light-scenic-benchmark.yaml'].work_id}/documents/{d['link_key']}/file").status_code == 404
    rawstore.path_for(d["sha256"], "text").unlink()
    assert api.get(f"/entity/{wid}/documents/{d['link_key']}/file").json()["detail"]["code"] == "file_missing"
    seen = api.get(f"/entity/{wid}/documents").json()["documents"][0]
    assert d["original"] is True and seen["original"] is False  # whatever the index still has of it
    assert api.delete(f"/entity/{wid}/documents/{d['link_key']}").json() == {"documents": []}
    assert api.delete(f"/entity/{wid}/documents/{d['link_key']}").status_code == 404


def test_the_readers_report_stays_with_its_own_export(library, session):
    """Two exports of one paper: the report belongs to the one it was written with, and leaves with it."""
    r = library["deep-grn-atlas.yaml"]
    first = session.get(Extraction, r.extraction_id)
    newer = Extraction(kind="rxf", work_key=first.work_key, tier=1, model="m", schema_version=first.schema_version, input_hashes=["f" * 64],
                       output=first.output, meta={}, created_at=first.created_at)
    session.add(newer)
    session.flush()
    work = Graph(session).by_key(first.work_key)
    documents.index_link(session, documents.attach(session, work, REPORT.encode(), role="report", name="atlas.md", extraction=first, run_id="run1"))
    link = session.execute(select(DocumentLink)).scalar_one()
    assert (link.extraction_id, link.role, link.rxf_sha) == (first.id, "report", first.input_hashes[0])
    assert passages(session, "quollish")
    first.is_current = False
    session.flush()
    assert not passages(session, "quollish")


def test_the_one_passage_with_a_rare_word_is_not_lost_among_many_alike(library, session):
    """Hundreds of passages sound like the question and one answers it: it is the best by its words alone, so
    it is read by the reranker whatever its place in the fused order."""
    alike = [f"## Part {k}\n\nThe check of batch {k} is in the log. {FILLER[:300 + 7 * (k % 50)]}" for k in range(1, 401)]
    alike[230] = f"## Part 231\n\n{FILLER[:1200]} The gabragaqua check was never run."
    report(session, library["deep-grn-atlas.yaml"].work_id, "# Notes\n\n" + "\n\n".join(alike) + "\n")
    top = passages(session, "was the gabragaqua check run")[0]
    assert top["locator"]["heading"][-1] == "Part 231" and "gabragaqua" in top["snippet"]
