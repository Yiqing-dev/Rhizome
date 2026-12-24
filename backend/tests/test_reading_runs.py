# SPDX-License-Identifier: Apache-2.0
"""Readings as records: fixed when they start, resumed without paying twice, stopped at their limits."""

import json
import sqlite3
from pathlib import Path

import pytest
import yaml
from sqlalchemy import func, select

pytest.importorskip("anthropic")

from reading_fakes import IDENT, Client, pdf, use  # noqa: E402
from rhizome import jobs  # noqa: E402
from rhizome.db.models import Entity, Extraction, Job, ReadingRun, ReadingStage  # noqa: E402
from rhizome.db.session import session_scope  # noqa: E402
from rhizome.inference import reading_runs as runs  # noqa: E402
from rhizome.services import readings  # noqa: E402

OPEN = "### Sparse sampling\nWhere: Fig. 3\nContext: retina\nThe paper says: The estimate fails below 50 cells.\n\n## Coverage\nNo supplement."
DEEP = "## Evidence and reasoning\n- Runtime grows as n log n [Methods]\n"


def rxf(entries, title=IDENT["title"], doi=IDENT["doi"], depth="light", **more):
    doc = {"rxf_version": 2, "language": "en", "depth": depth, "prompt_version": "open-reading-v1",
           "paper": {"doi": doi, "title": title, "year": 2026}, "tldr": ["T."],
           "observations": [{"id": f"o{i}", "text": t, "evidence": e} for i, (_g, t, e) in enumerate(entries, 1)], **more}
    where = {g: [{"path": "observations", "id": f"o{i}"}] for i, (g, _t, _e) in enumerate(entries, 1)}
    return f"```yaml\n{yaml.safe_dump(doc, sort_keys=False)}```\n\n```json\n{json.dumps(where)}\n```"


ONE = [("g001", "The estimate fails below 50 cells", "Fig. 3")]
BOTH = [*ONE, ("g002", "Runtime grows as n log n", "Methods")]
GROUPS = {"groups": [{"inputs": ["open:001"], "verdict": "kept", "statement": "Fails below 50 cells.", "basis": "Fig. 3 shows it.",
                      "source_refs": [{"doc": "main", "locator": "Fig. 3", "quote": None}]},
                     {"inputs": ["deep:001"], "verdict": "kept", "statement": "n log n.", "basis": "Stated.",
                      "source_refs": [{"doc": "main", "locator": "Methods", "quote": None}]}], "not_covered": []}


@pytest.fixture()
def go(settings, session, monkeypatch):
    """Queue readings and run their jobs with a scripted client."""
    session.commit()

    class Go:
        client = None

        def start(self, *files, **kw):
            with session_scope() as s:
                return readings.start(s, [(f"p{i}.pdf", f) if isinstance(f, bytes) else f for i, f in enumerate(files)] or [("p.pdf", pdf())], **kw)

        def run(self, job_id, client=None):
            if client is not None:
                self.client = use(monkeypatch, client)
            j = jobs.run_job(job_id)
            with session_scope() as s:
                return jobs.job_view(s.get(Job, j.id if j else job_id))

        def again(self, job_id, **kw):
            with session_scope() as s:
                return readings.go_on(s, s.get(Job, job_id), **kw).id

    return Go()


def count(model, *where):
    with session_scope() as s:
        return s.execute(select(func.count()).select_from(model).where(*where)).scalar_one()


def http_error(status, headers=None):
    import anthropic
    import httpx2 as httpx

    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    cls = {429: anthropic.RateLimitError, 401: anthropic.AuthenticationError}.get(status, anthropic.InternalServerError)
    return cls("no", response=httpx.Response(status, request=req, headers=headers), body=None)


def cut_off(cause):
    import anthropic
    import httpx2 as httpx

    e = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    e.__cause__ = cause
    return e


def test_open_reading_with_nothing_to_keep(go):
    c = Client({"identify": [IDENT], "open": ["No bookmarks\n\n## Coverage\nNo supplement was provided."], "export": [rxf([])]})
    j = go.run(go.start(mode="open")["jobs"][0]["id"], c)
    assert j["status"] == "done" and j["result"]["status"] == "done" and c.stages == ["identify", "open", "export"]
    assert j["run"]["status"] == "done" and j["run"]["mode"] == "open" and j["run"]["usage"]["calls"] == 3
    assert count(Entity, Entity.type == "observation") == 0
    with session_scope() as s:
        ex = s.get(Extraction, j["run"]["extraction_id"])
        assert ex.output["depth"] == "light" and ex.schema_version == "rxf-v2"
        found = runs.details(s, s.get(ReadingRun, j["run"]["run_id"]))
        assert found["texts"]["open"].startswith("No bookmarks") and found["comparison"]["groups"] == []
        assert found["comparison"]["coverage"]["open"] == ["No supplement was provided."]


def test_a_doubtful_note_is_a_question_and_not_a_finding(go):
    text = OPEN.replace("## Coverage", "Loose remark.\n\n### Odd\nWhere: Fig. 9\nThe paper says: Something about Fig. 9.\n\n## Coverage")
    c = Client({"identify": [IDENT], "open": [text], "export": [rxf(ONE)]})
    j = go.run(go.start(mode="open")["jobs"][0]["id"], c)
    assert j["result"]["status"] == "needs_review" and j["result"]["review_items"] == 1
    from rhizome.services.review import list_items

    with session_scope() as s:
        items = list_items(s, "evidence_review")["items"]
        assert [i["payload"]["reasons"] for i in items] == [["place_not_found"]] and items[0]["actions"] == ("observation", "idea", "reject", "skip")


@pytest.mark.parametrize("mode, stages", [("legacy", ["review"]), ("open", ["open"]), ("deep", ["review"])])
def test_a_cut_off_answer_is_never_a_success(go, mode, stages):
    c = Client({"identify": [IDENT], stages[0]: [("max_tokens", DEEP)]})
    j = go.run(go.start(mode=mode)["jobs"][0]["id"], c)
    assert j["status"] == "failed" and "truncated" in j["error"] and j["run"]["error_code"] == "truncated"
    assert count(Extraction) == 0 and j["run"]["can_go_on"]
    # what was finished is not sent again
    c2 = Client({"identify": [], stages[0]: [("max_tokens", DEEP)]})
    j = go.run(go.again(j["id"]), c2)
    assert c2.stages == stages and j["run"]["usage"]["calls"] == 3 and [s["attempt"] for s in j["run"]["stages"]] == [1, 1, 2]


def test_a_truncated_export_is_refused_even_when_it_can_be_read(go):
    c = Client({"identify": [IDENT], "open": [OPEN], "export": [("max_tokens", rxf(ONE))]})
    j = go.run(go.start(mode="open")["jobs"][0]["id"], c)
    assert j["result"]["status"] == "partial" and j["result"]["error_code"] == "truncated" and count(Extraction) == 0


def test_an_export_that_was_refused_is_asked_for_again(go):
    """Going on after an invalid export does not read the same refused words from the disk."""
    bad = "```yaml\nrxf_version: 2\n```"
    c = Client({"identify": [IDENT], "open": [OPEN], "export": [bad, bad]})
    j = go.run(go.start(mode="open")["jobs"][0]["id"], c)
    assert j["result"]["status"] == "invalid" and "paper is missing" in j["result"]["errors"] and count(Extraction) == 0
    assert j["run"]["finished"] == ["identify", "open"] and j["run"]["can_go_on"]
    c = Client({"export": [rxf(ONE)]})
    j = go.run(go.again(j["id"]), c)
    assert j["result"]["status"] == "done" and c.stages == ["export"] and j["run"]["usage"]["calls"] == 5
    # the same for an identification nobody can read
    c = Client({"identify": ["not json"]})
    j = go.run(go.start(pdf(note="i"), mode="open")["jobs"][0]["id"], c)
    assert j["status"] == "failed" and j["run"]["error_code"] == "bad_answer" and j["run"]["finished"] == []
    c = Client({"identify": [{**IDENT, "doi": "10.5555/i", "title": "I"}], "open": [("refusal", "")]})
    j = go.run(go.again(j["id"]), c)
    assert c.stages == ["identify", "open"] and j["run"]["error_code"] == "refusal"


def test_a_crash_goes_on_with_the_missing_stage_only(go, monkeypatch):
    """The process dies while the second reading is written down; the next start has the first one."""
    class Killed(BaseException):
        pass

    jid = go.start(mode="dual")["jobs"][0]["id"]
    use(monkeypatch, Client({"identify": [IDENT], "open": [OPEN], "review": [DEEP], "reconcile": [GROUPS], "export": []}))
    real, seen = runs.end, []

    def dies(s, run, st, **kw):
        if st.stage == "reconcile" and not seen:
            seen.append(1)
            raise Killed
        return real(s, run, st, **kw)

    monkeypatch.setattr(runs, "end", dies)
    with pytest.raises(Killed):
        jobs.run_job(jid)
    monkeypatch.setattr(runs, "end", real)
    with session_scope() as s:
        s.get(Job, jid).owner_pid = 0
        assert jobs.recover_stale_jobs(s) == 1
    # the third request was sent and nobody saw how it ended: not repeated on its own
    j = go.run(jid, Client({}))
    assert j["result"]["status"] == "unknown_outcome" and j["run"]["finished"] == ["identify", "open", "review"]
    # the user says so: only the comparison and the export are sent
    c = Client({"reconcile": [GROUPS], "export": [rxf(BOTH, depth="deep")]})
    j = go.run(go.again(jid), c)
    assert j["result"]["status"] == "done" and c.stages == ["reconcile", "export"], j
    assert j["run"]["usage"]["calls"] == 6  # the one without a known end counts too


def test_a_crash_after_the_import_adds_nothing(go, monkeypatch):
    jid = go.start(mode="open")["jobs"][0]["id"]
    c = Client({"identify": [IDENT], "open": [OPEN], "export": [rxf(ONE)]})
    use(monkeypatch, c)
    finish = jobs._finish
    monkeypatch.setattr(jobs, "_finish", lambda *a, **k: None)  # the job never hears that it is done
    jobs.run_job(jid)
    monkeypatch.setattr(jobs, "_finish", finish)
    before = [count(m) for m in (Entity, Extraction, ReadingStage)]
    with session_scope() as s:
        s.get(Job, jid).owner_pid = 0
        jobs.recover_stale_jobs(s)
    c2 = use(monkeypatch, Client({}))
    assert jobs.run_job(jid).result["status"] == "done" and c2.calls == []
    assert [count(m) for m in (Entity, Extraction, ReadingStage)] == before


@pytest.mark.parametrize("answers, job_status", [({"identify": [IDENT], "open": [("max_tokens", "x")]}, "failed"),
                                                 ({"identify": [IDENT], "open": [cut_off(None)]}, "done")])
def test_a_crash_after_a_failure_does_not_try_again_by_itself(go, monkeypatch, answers, job_status):
    jid = go.start(mode="open")["jobs"][0]["id"]
    use(monkeypatch, Client(answers))
    finish = jobs._finish
    monkeypatch.setattr(jobs, "_finish", lambda *a, **k: None)
    jobs.run_job(jid)
    monkeypatch.setattr(jobs, "_finish", finish)
    with session_scope() as s:
        s.get(Job, jid).owner_pid = 0
        jobs.recover_stale_jobs(s)
    c = Client({})
    j = go.run(jid, c)
    assert c.calls == [] and j["status"] == job_status and j["run"]["can_go_on"]


def test_limits_stop_before_anything_is_sent(go, settings, monkeypatch):
    settings.reading_max_calls = 4
    with pytest.raises(readings.ReadingRefused, match="budget_calls"):
        go.start(mode="dual")
    settings.reading_max_tokens = 20_000  # a PDF of three pages and an answer of 32,000 do not fit
    c = Client({"identify": [IDENT], "open": [OPEN]})
    j = go.run(go.start(mode="open")["jobs"][0]["id"], c)
    assert j["status"] == "failed" and j["run"]["error_code"] == "budget_tokens" and c.stages == ["identify"]
    # corrections count too
    settings.reading_max_calls, settings.reading_max_tokens = 3, 1_500_000
    bad = "```yaml\nrxf_version: 2\n```"
    c = Client({"identify": [{**IDENT, "doi": "10.5555/other", "title": "Other"}], "open": [OPEN], "export": [bad, bad]})
    j = go.run(go.start(pdf(note="b"), mode="open")["jobs"][0]["id"], c)
    assert j["result"]["error_code"] == "budget_calls" and len(c.calls) == 3


def test_only_requests_that_were_not_processed_are_repeated(go, monkeypatch):
    import httpx2 as httpx

    from rhizome.inference import reader

    waits = []
    monkeypatch.setattr(reader.time, "sleep", waits.append)
    c = Client({"identify": [http_error(429, {"retry-after": "7"}), cut_off(httpx.ConnectError("no route")), IDENT],
                "open": [cut_off(httpx.ReadTimeout("silence"))]})
    j = go.run(go.start(mode="open")["jobs"][0]["id"], c)
    assert waits[0] == 7.0 and len(waits) == 2 and c.stages == ["identify"] * 3 + ["open"]
    assert j["status"] == "done" and j["result"]["status"] == "unknown_outcome"  # the answer may have been written and billed
    assert [s["status"] for s in j["run"]["stages"]] == ["failed", "failed", "done", "unknown_outcome"]
    c = Client({"identify": [http_error(500)] * 3})
    j = go.run(go.start(pdf(note="c"), mode="open")["jobs"][0]["id"], c)
    assert j["status"] == "failed" and len(c.calls) == 3 and j["run"]["error_code"] == "server"
    c = Client({"identify": [http_error(401)]})
    j = go.run(go.start(pdf(note="d"), mode="open")["jobs"][0]["id"], c)
    assert j["run"]["error_code"] == "auth" and len(c.calls) == 1


def test_through_the_real_sdk_with_a_cut_stream(settings, session, monkeypatch):
    """Nothing is patched but the address: requests, event streams and a connection that breaks half-way."""
    from fake_api import fake_api
    from reading_fakes import stage_of

    settings.inference_backend = "anthropic"
    session.commit()
    texts = {"identify": json.dumps(IDENT), "open": OPEN, "review": DEEP, "reconcile": json.dumps(GROUPS), "export": rxf(BOTH, depth="deep")}
    with fake_api(lambda body: ("end_turn", texts[stage_of(body)]), monkeypatch) as api:
        with session_scope() as s:
            jid = readings.start(s, [("p.pdf", pdf())], mode="dual")["jobs"][0]["id"]
        real = api.answer

        def cut_the_comparison(body):
            api.cut = stage_of(body) == "reconcile"
            return real(body)

        api.answer = cut_the_comparison
        assert jobs.run_job(jid).result["status"] == "unknown_outcome"
        assert [stage_of(b) for b in api.requests] == ["identify", "open", "review", "reconcile"]
        api.answer = real
        with session_scope() as s:
            jid = readings.go_on(s, s.get(Job, jid)).id
        job = jobs.run_job(jid)
        assert job.result["status"] == "done", job.result
        assert [stage_of(b) for b in api.requests[4:]] == ["reconcile", "export"]
    first = api.requests[1]
    assert first["stream"] is True and first["fallbacks"] == "default" and "sk-ant" not in json.dumps(api.requests)
    with session_scope() as s:
        v = jobs.job_view(s.get(Job, jid))
        assert v["run"]["usage"]["cache_read"] == 1500 and v["run"]["usage"]["calls"] == 6
        assert "JVBERi0" not in json.dumps(v)  # no file content in what the interface gets


def test_no_write_lock_while_waiting_for_the_answer(go, settings):
    """Another program can write to the library during every request."""
    c = Client({"identify": [IDENT], "open": [OPEN], "review": [DEEP], "reconcile": [GROUPS], "export": [rxf(BOTH, depth="deep")]})
    path = settings.db_url.split("sqlite:///", 1)[1]
    seen = []

    def write(stage, _kw):
        with sqlite3.connect(path, timeout=0.2) as db:
            db.execute("insert or replace into kv (k, v) values ('probe', '1')")
        seen.append(stage)

    c.on_call = write
    j = go.run(go.start(mode="dual")["jobs"][0]["id"], c)
    assert j["result"]["status"] == "done" and seen == ["identify", "open", "review", "reconcile", "export"]


def test_what_was_asked_for_is_fixed_when_it_is_queued(go, settings):
    r = go.start(mode="open", request_id="click-1")
    settings.anthropic_model = "claude-other"
    settings.reading_mode, settings.reading_max_calls = "dual", 9
    c = Client({"identify": [IDENT], "open": [OPEN], "export": [rxf(ONE)]})
    j = go.run(r["jobs"][0]["id"], c)
    assert {k["model"] for k in c.calls} == {r["jobs"][0]["run"]["model"]} != {"claude-other"} and j["run"]["budget"]["max_calls"] == 8
    # a file changed while it waited is not what the user chose
    r = go.start(pdf(note="e"), mode="open")
    Path(r["jobs"][0]["payload"]["path"]).write_bytes(pdf(note="something else"))
    c = Client({})
    j = go.run(r["jobs"][0]["id"], c)
    assert j["status"] == "failed" and "staged_file_changed" in j["error"] and c.calls == []


def test_the_same_request_twice_is_one_reading(go):
    a = go.start(pdf(note="1"), pdf(note="2"), mode="open", request_id="batch")
    b = go.start(pdf(note="1"), pdf(note="2"), mode="open", request_id="batch")
    assert [j["id"] for j in a["jobs"]] == [j["id"] for j in b["jobs"]] and count(ReadingRun) == 2
    other = {"doi": "10.5555/rhz.reading.9", "title": "Second paper"}
    c = Client({"identify": [IDENT, {**IDENT, **other}], "open": [OPEN, OPEN.replace("50", "70")],
                "export": [rxf(ONE), rxf([("g001", "The estimate fails below 70 cells", "Fig. 3")], title=other["title"], doi=other["doi"])]})
    out = [go.run(j["id"], c) for j in a["jobs"]]
    works = {j["result"]["work"]["key"] for j in out}
    assert len(works) == 2 and all(j["result"]["status"] == "done" for j in out)
    pdfs = [k["messages"][0]["content"][0]["source"]["data"] for k in c.calls]
    assert len(set(pdfs[:3])) == 1 and len(set(pdfs[3:])) == 1 and pdfs[0] != pdfs[3]
    assert "below 70" not in str(c.calls[2]) and "below 50" not in str(c.calls[5])


def test_reading_anyway_keeps_mode_and_attachments(go):
    files = [("p.pdf", pdf()), ("table.csv", b"gene,value\nPax6,3\n")]
    manifest = {"papers": [{"main": 0, "attachments": [{"file": 1, "doc": "si1", "role": "supplement"}]}]}
    c = Client({"identify": [IDENT], "open": [OPEN], "export": [rxf(ONE)]})
    j = go.run(go.start(*files, mode="open", manifest=manifest)["jobs"][0]["id"], c)
    assert j["result"]["status"] == "done"
    assert [b.get("title") for b in c.calls[1]["messages"][0]["content"]] == ["main", "si1", None]
    dup = go.start(*files, mode="open", manifest=manifest)["jobs"][0]["id"]
    c = Client({"identify": [IDENT]})
    j = go.run(dup, c)
    assert j["result"]["status"] == "duplicate" and len(c.calls) == 1
    with session_scope() as s:
        again = readings.read_again(s, s.get(Job, dup)).id
        assert readings.read_again(s, s.get(Job, dup)).id == again
    c = Client({"identify": [IDENT], "open": [OPEN], "export": [rxf(ONE, tldr=["Second time."])]})
    j = go.run(again, c)
    assert j["result"]["status"] == "done" and j["run"]["mode"] == "open" and len(c.calls[1]["messages"][0]["content"]) == 3
    from rhizome.services.documents import documents_of

    with session_scope() as s:
        docs = documents_of(s, j["run"]["work_key"])
        assert [(d["role"], d["doc"]) for d in docs if d["role"] == "supplement"] == [("supplement", "si1")]


@pytest.mark.parametrize("manifest, code", [
    ({"papers": [{"main": 5}]}, "no_such_file"), ({"papers": [{"main": True}]}, "no_such_file"), ({"papers": []}, "bad_manifest"),
    ({"papers": [{"main": 0, "attachments": [{"file": 0}]}]}, "is_the_paper"),
    ({"papers": [{"main": 0, "attachments": [{"file": 2}]}]}, "is_the_paper"),  # the same bytes under another name
    ({"papers": [{"main": 0, "attachments": [{"file": 1, "doc": "si1"}, {"file": 3, "doc": "si1"}]}]}, "doc_taken"),
    ({"papers": [{"main": 0, "attachments": [{"file": 1, "role": "main"}]}]}, "bad_role"),
    ({"papers": [{"main": 0, "attachments": [{"file": 1, "doc": "../x"}]}]}, "bad_doc"),
    ({"papers": [{"main": 0}, {"main": 0}]}, "main_twice"), ({"papers": [{"main": 1}]}, "not_assigned"),
    ({"papers": [{"main": 0, "attachments": [{"file": 4}]}]}, "attachment_format")])
def test_a_manifest_that_makes_no_sense_is_refused(settings, session, manifest, code):
    files = [("a.pdf", pdf()), ("a.csv", b"x,y\n"), ("copy.pdf", pdf()), ("b.csv", b"z\n"), ("c.docx", b"PK\x03\x04")]
    with pytest.raises(readings.ReadingRefused) as e:
        readings.start(session, files, mode="open", manifest=manifest)
    assert e.value.code == code and e.value.status == 422
    assert session.execute(select(func.count()).select_from(ReadingRun)).scalar_one() == 0


def test_stop_and_give_up(go):
    r = go.start(mode="dual")
    jid = r["jobs"][0]["id"]
    c = Client({"identify": [IDENT], "open": [OPEN]})
    c.on_call = lambda stage, _kw: _cancel(jid) if stage == "open" else None
    j = go.run(jid, c)
    assert j["result"]["status"] == "cancelled" and c.stages == ["identify", "open"] and j["run"]["finished"] == ["identify", "open"]
    path = Path(r["jobs"][0]["payload"]["path"])
    assert path.exists() and j["run"]["can_go_on"]
    with session_scope() as s:
        assert [x.id for x in runs.recent_jobs(s)] == [jid]
        readings.dismiss(s, s.get(Job, jid))
    assert not path.exists() and not path.parent.exists()
    with session_scope() as s:
        assert runs.recent_jobs(s) == []
        with pytest.raises(readings.ReadingRefused, match="staged_file_gone"):
            readings.go_on(s, s.get(Job, jid))
    # one that never started
    jid = go.start(pdf(note="q"), mode="open")["jobs"][0]["id"]
    _cancel(jid)
    with session_scope() as s:
        assert jobs.job_view(s.get(Job, jid))["run"]["status"] == "cancelled"


def _cancel(jid):
    with session_scope() as s:
        jobs.request_cancel(s, jid)


def test_routes(go, settings, monkeypatch):
    from fastapi.testclient import TestClient

    from rhizome.api.app import create_app
    from rhizome.inference import reader

    app = create_app(settings, start_worker=False)
    c = TestClient(app)
    c.headers["Authorization"] = f"Bearer {app.state.token}"
    monkeypatch.setattr(reader, "availability", lambda: {"enabled": True, "reason": None, "model": "m"})
    f = [("files", ("p.pdf", pdf(), "application/pdf")), ("files", ("si.csv", b"a,b\n1,2\n", "text/csv"))]
    man = json.dumps({"papers": [{"main": 0, "attachments": [{"file": 1}]}]})
    assert c.post("/read", files=f, data={"mode": "fast"}).json()["detail"]["code"] == "bad_mode"
    assert c.post("/read", files=f, data={"manifest": "{"}).status_code == 422
    r = c.post("/read", files=f, data={"mode": "open", "manifest": man, "request_id": "r1"})
    assert r.status_code == 200, r.text
    job = r.json()["jobs"][0]
    assert [x["doc"] for x in job["run"]["files"]] == ["main", "si1"] and "path" not in job["run"]["files"][0]
    api = use(monkeypatch, Client({"identify": [IDENT], "open": [("refusal", "")]}))
    jobs.run_job(job["id"])
    # after a reload the panel finds it again, with its stages
    got = c.get("/read/jobs").json()["jobs"]
    assert [g["id"] for g in got] == [job["id"]] and got[0]["run"]["finished"] == ["identify"] and got[0]["run"]["error_code"] == "refusal"
    again = c.post(f"/read/{job['id']}/retry").json()
    assert again["id"] != job["id"] and c.post(f"/read/{job['id']}/retry").status_code == 409  # it is on its way
    api.answers = {"open": [OPEN], "export": [rxf(ONE)]}
    jobs.run_job(again["id"])
    got = c.get("/read/jobs").json()["jobs"]
    assert [g["id"] for g in got] == [again["id"]] and got[0]["result"]["status"] == "done"
    run = c.get(f"/read/runs/{got[0]['run']['run_id']}").json()
    assert run["notes"]["open"]["items"][0]["id"] == "open:001" and run["work"]["id"] == got[0]["result"]["work"]["id"]
    card = c.get(f"/entity/{run['work']['id']}").json()
    assert card["readings"][0]["run_id"] == run["run_id"] and card["exports"][0]["reader"]["mode"] == "open"
    assert c.get("/read/runs/nope").status_code == 404 and c.get("/read/prompts/nope").status_code == 404
    assert "书签" in c.get("/read/prompts/open-reading-v1", params={"lang": "zh_CN"}).text
    assert c.post("/jobs", json={"kind": "read_paper", "payload": {"path": "/etc/passwd"}}).status_code == 422
    # settings
    assert c.patch("/settings", json={"reading_mode": "dual", "reading_max_calls": 6}).json()["reading_mode"] == "dual"
    assert c.get("/read/status").json()["mode"] == "dual" and c.patch("/settings", json={"reading_mode": "x"}).status_code == 422
    assert c.patch("/settings", json={"reading_max_calls": 0}).status_code == 422
    c.patch("/settings", json={"reading_mode": None})
    assert c.get("/read/status").json()["mode"] == "legacy"


def test_a_reading_stays_on_this_computer(go, settings, tmp_path):
    """No snapshot carries what a reading wrote down, its questions or its files."""
    from rhizome.services.snapshot import make_snapshot

    c = Client({"identify": [IDENT], "open": [OPEN + "\n\n### Odd\nWhere: Fig. 9\nThe paper says: SECRETNOTE"], "export": [rxf(ONE)]})
    go.run(go.start(mode="open")["jobs"][0]["id"], c)
    make_snapshot(settings, tmp_path / "snap.db")
    data = (tmp_path / "snap.db").read_bytes()
    assert b"SECRETNOTE" not in data and b"reads/" not in data
    with sqlite3.connect(tmp_path / "snap.db") as db:
        assert db.execute("select count(*) from reading_run").fetchone()[0] == 0
        assert db.execute("select count(*) from reading_stage").fetchone()[0] == 0


def test_the_command_line(go, settings, monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from rhizome.cli import app

    a = tmp_path / "论文 1.pdf"
    a.write_bytes(pdf())
    (tmp_path / "si.csv").write_text("a,b\n")
    run = CliRunner()
    base = ["--data-dir", str(settings.data_dir)]
    c = use(monkeypatch, Client({"identify": [IDENT], "open": [("max_tokens", "x")]}))
    r = run.invoke(app, [*base, "read", str(a), "--mode", "open", "--supplement", str(tmp_path / "si.csv")])
    assert r.exit_code == 1 and "truncated" in r.output and "--resume" in r.output, r.output
    c.answers = {"open": [OPEN], "export": [rxf(ONE)]}
    r = run.invoke(app, [*base, "read", "--resume", "1"])
    assert r.exit_code == 0 and "ingested" in r.output and "4 requests" in r.output, r.output
    assert run.invoke(app, [*base, "read", str(a), "--mode", "fast"]).exit_code == 2
    assert run.invoke(app, [*base, "read", str(a), str(a), "--supplement", str(a)]).exit_code == 2
