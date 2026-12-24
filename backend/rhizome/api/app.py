# SPDX-License-Identifier: Apache-2.0
"""REST API. Every capability is here first; the UI, MCP server and CLI are thin clients."""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import __version__, jobs, rawstore
from ..config import (Settings, get_settings, redact_url, set_settings, settings_problems, token_path, ui_language,
                      update_settings)
from ..db.models import EDGE_TYPES, Entity, Job
from ..db.session import session_scope
from ..i18n import _
from ..services import datasets as dataset_service

log = logging.getLogger(__name__)


# ---- auth ----------------------------------------------------------------------------

def get_or_create_token(settings: Settings) -> str:
    """The desktop shell generates the token and passes it in RHIZOME_API_TOKEN; it is written to the
    data dir as well so the CLI and the MCP server (other processes) can reach the running app."""
    p = token_path(settings)
    env = os.environ.get("RHIZOME_API_TOKEN")
    # a fresh token on every start (the CLI and the MCP server re-read the file when they connect)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    tok = env or secrets.token_urlsafe(32)
    p.write_text(tok, "utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:  # pragma: no cover - Windows ACLs
        pass
    return tok


# ---- request models -------------------------------------------------------------------

class IngestBody(BaseModel):
    text: str
    filename: str = "inline.yaml"
    repair: bool = False  # apply the known-drift fixes (recorded in L1), never done silently
    replace: bool = False  # this export supersedes the paper's earlier ones (they are retracted)


class InboxRetryBody(BaseModel):
    repair: bool = False


SearchScope = Literal["assets", "reports", "source", "all"]
Axis = Literal["pattern", "problem", "principle"]


class RecallBody(BaseModel):
    text: str
    limit: int | None = None
    scope: SearchScope = "assets"


class IndexBody(BaseModel):
    scope: Literal["missing", "all"] = "missing"
    work_id: int | None = None


TopicScope = Literal["auto", "about", "applicable", "all"]


class TopicBody(BaseModel):
    name: str
    definition: str | None = None
    examples: list[str] = Field(default_factory=list)
    counter_examples: list[str] = Field(default_factory=list)
    parent: str | None = None
    aliases: list[str] = Field(default_factory=list)
    retro_tag: bool = True
    k: int | None = None


class DecisionBody(BaseModel):
    op: str
    payload: dict[str, Any]


class AnswerData(BaseModel):
    """What goes with an answer beyond one line. On a shared idea: which assets belong, and how the user
    words the concept. On a relation: which one it is, what it rests on, and its reservations."""
    model_config = {"extra": "forbid"}

    type: str | None = None
    reverse: bool | None = None
    rationale: str | None = Field(None, max_length=4000)
    conditions: str | None = Field(None, max_length=4000)
    counterevidence: str | None = Field(None, max_length=4000)
    status_of_evidence: Literal["shown", "potential", "tentative"] | None = None
    dependency: Literal["hard", "usual"] | None = None

    name: str | None = Field(None, max_length=200)
    definition: str | None = Field(None, max_length=4000)
    include: list[str] | None = Field(None, max_length=30)
    exclude: list[str] | None = Field(None, max_length=30)

    # on a finding of a re-reading: the user's own words for it, and what it is filed as
    text: str | None = Field(None, max_length=4000)
    as_: Literal["claim_of", "claim", "observation", "issue", "idea", "dataset", "method"] | None = Field(None, alias="as")
    examples: list[str] | None = Field(None, max_length=30)
    counter_examples: list[str] | None = Field(None, max_length=30)
    members: list[str] | None = Field(None, max_length=200)
    into: str | None = None


class ResolveBody(BaseModel):
    action: str
    note: str | None = None
    data: AnswerData | None = None


class DiscoveryBody(BaseModel):
    """Start a scan now. It runs on this computer; ``ask`` allows asking the chosen model, which for
    Claude costs money and sends it the short texts shown in the question."""
    kind: Literal["concepts", "relations"] = "concepts"
    full: bool = False
    ask: bool = False
    items: list[int] | None = Field(None, max_length=100)


class RediscoverBody(BaseModel):
    """``topic``: key or name; alone, its definition is the question. ``within``: only its papers."""
    model_config = {"extra": "forbid"}

    query: str = Field("", max_length=2000)
    topic: str | None = Field(None, max_length=300)
    within: bool = False
    works: list[str] | None = Field(None, min_length=1, max_length=50)
    limit: int = Field(30, ge=1, le=60)


class RereadBody(BaseModel):
    """What the user confirmed: the passages of a plan, the model, and how much at most."""
    model_config = {"extra": "forbid"}

    plan: dict[str, Any]
    chunks: list[str] = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=100)
    max_papers: int = Field(ge=1, le=20)
    max_chunks: int = Field(ge=1, le=60)
    max_calls: int = Field(ge=1, le=40)
    again: str | None = Field(None, max_length=64)
    resend: bool = False


class GradeBody(BaseModel):
    rating: int = Field(ge=1, le=4)


class SuspendBody(BaseModel):
    suspended: bool = True
    entity: bool = False  # also: never make cards for this asset again


class DismissBody(BaseModel):
    kind: str
    topic: str | None = None


class JobBody(BaseModel):
    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)


class ApplyAgentBody(BaseModel):
    min_confidence: float = Field(0.8, ge=0.5, le=1.0)


class SecretBody(BaseModel):
    name: str
    value: str | None = None  # None / empty removes the stored secret


class ReadRetryBody(BaseModel):
    only: Literal["open", "deep"] | None = None


class SettingsPatch(BaseModel):
    language: str | None = None
    theme: str | None = None
    accent: str | None = None
    offline: bool | None = None
    contact_email: str | None = None
    inbox_dir: str | None = None
    embedder: str | None = None
    reranker: str | None = None
    nli: str | None = None
    inference_backend: str | None = None
    anthropic_model: str | None = None
    infer_on_import: bool | None = None
    agent_review_limit: int | None = Field(None, ge=1, le=500)
    reading_mode: Literal["legacy", "open", "deep", "dual"] | None = None
    reading_max_calls: int | None = Field(None, ge=1, le=50)
    reading_max_tokens: int | None = Field(None, ge=20_000, le=20_000_000)
    local_llm_path: str | None = None
    backup_dir: str | None = None
    backup_keep_daily: int | None = None
    review_daily_new: int | None = None
    review_daily_max: int | None = None
    remotes: list[dict[str, Any]] | None = None
    thresholds: dict[str, Any] | None = None


# ---- app -----------------------------------------------------------------------------

def create_app(settings: Settings | None = None, read_only: bool = False, start_worker: bool = True,
               token: str | None = None, watch_inbox: bool = False) -> FastAPI:
    if settings is not None:
        set_settings(settings)
    st = get_settings()
    if not read_only:
        st.ensure_dirs()
        from ..db.session import init_db

        init_db(st)
    api_token = token or get_or_create_token(st)
    worker: jobs.Worker | None = None
    inbox_stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal worker
        stop = inbox_stop
        if start_worker and not read_only:
            worker = jobs.Worker()
            worker.start()
        if watch_inbox and not read_only:
            from ..inbox import watch

            threading.Thread(target=watch, kwargs={"stop": stop}, daemon=True, name="rhizome-inbox").start()
        if not read_only:  # the first search should not pay for loading the vector index
            from ..pipeline.graph import VECTORS

            threading.Thread(target=VECTORS.preload, args=(st,), daemon=True, name="rhizome-preload").start()
        yield
        stop.set()
        if worker:
            worker.stop()

    app = FastAPI(title="Rhizome", version=__version__, lifespan=lifespan)

    from fastapi.responses import JSONResponse

    from ..ml import ModelUnavailable

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        """uvicorn prints unhandled errors to stderr only; put them in the log with an id the
        user can quote, and answer with that id instead of a bare 500."""
        rid = secrets.token_hex(4)
        log.exception("request %s %s failed [%s]", request.method, request.url.path, rid)
        return JSONResponse(status_code=500, content={"detail": _("api.internal_error", id=rid), "request_id": rid})

    @app.exception_handler(ModelUnavailable)
    async def _model_unavailable(request: Request, exc: ModelUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc), "model_unavailable": True})
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173",
                                                      "tauri://localhost", "http://tauri.localhost"],
                       allow_methods=["*"], allow_headers=["*"])

    def _authed(request: Request) -> bool:
        header = request.headers.get("authorization", "")
        supplied = header[7:] if header.lower().startswith("bearer ") else request.headers.get("x-rhizome-token")
        return bool(supplied) and supplied.isascii() and secrets.compare_digest(supplied.encode(), api_token.encode())

    def auth(request: Request) -> None:
        if not _authed(request):
            raise HTTPException(401, _("api.unauthorized"))

    @app.middleware("http")
    async def _loopback_host(request: Request, call_next):
        # bound to loopback: a page on another site that resolves its own name to 127.0.0.1 (DNS
        # rebinding) arrives with that name in Host and is refused before any route runs
        # (enforced once `rhz serve` listens; in-process test clients have no real Host)
        if getattr(app.state, "enforce_host", False) and st.host in ("127.0.0.1", "localhost", "::1"):
            host = request.headers.get("host", "").rsplit(":", 1)[0] if not request.headers.get("host", "").startswith("[") \
                else request.headers.get("host", "").split("]")[0] + "]"
            if host not in ("127.0.0.1", "localhost", "[::1]", "::1", ""):
                return JSONResponse({"detail": "bad host"}, status_code=421)
        response = await call_next(request)
        # the shell must never be cached across upgrades; hashed assets may be cached forever
        path = request.url.path
        if path.startswith("/assets/"):
            response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        elif path == "/" or path.startswith("/ui/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def db() -> Iterator[Session]:
        with session_scope(read_only=read_only) as s:
            yield s

    def writable(request: Request) -> None:
        if read_only:
            raise HTTPException(403, _("api.read_only"))
        if getattr(app.state, "moved_to", None):  # the library was copied elsewhere: no more writes here
            raise HTTPException(409, _("api.library_moved", path=app.state.moved_to))
        # During a rebuild the write lock is held for a long time: answer at once instead of
        # making the caller wait for the 30 s busy timeout and then fail. Queueing jobs and the
        # desktop-integration endpoints don't need the lock.
        path = request.url.path
        if path.startswith(("/jobs", "/system")):
            return
        with session_scope(read_only=False) as s:
            busy = jobs.running(s, "rebuild")
        if busy:
            raise HTTPException(503, _("api.rebuilding"), headers={"Retry-After": "30"})

    A = [Depends(auth)]
    W = [Depends(auth), Depends(writable)]

    @app.get("/health")
    def health(request: Request) -> dict[str, Any]:
        """Liveness for anyone on the machine; version and language only for a caller with the
        token (an unauthenticated page must not be able to fingerprint the app)."""
        moved = getattr(app.state, "moved_to", None)
        out: dict[str, Any] = {"ok": True, "app": "rhizome", "read_only": read_only or bool(moved), "moved_to": moved}
        if _authed(request):
            st = get_settings()
            out.update(version=__version__, language=ui_language(), theme=st.theme, accent=st.accent)
        return out

    # ---- ingest ----
    @app.post("/ingest", dependencies=W)
    async def ingest(request: Request, s: Session = Depends(db)) -> dict[str, Any]:
        from ..pipeline.ingest import ingest_text

        ctype = request.headers.get("content-type", "")
        if ctype.startswith("multipart/"):
            form = await request.form()
            f = form.get("file")
            if f is None or isinstance(f, str):
                raise HTTPException(422, "file is required")
            from ..rxf.loader import RxfEncodingError, decode_rxf

            try:
                text = decode_rxf(await f.read())
            except RxfEncodingError as e:
                raise HTTPException(422, {"ok": False, "report": str(e), "problems": [], "repairable": []})
            pdf_part = form.get("pdf")
            pdf = await pdf_part.read() if pdf_part is not None and not isinstance(pdf_part, str) else None
            filename = f.filename or "upload.yaml"
            repair = str(form.get("repair", "")).lower() in ("1", "true", "yes")
            replace = str(form.get("replace", "")).lower() in ("1", "true", "yes")
        else:
            body = IngestBody.model_validate(await request.json())
            text, filename, pdf, repair, replace = body.text, body.filename, None, body.repair, body.replace
        # network lookups and model inference are blocking: keep them off the event loop
        res = await run_in_threadpool(lambda: ingest_text(s, text, filename, pdf, repair=repair, replace=replace))
        if not res.ok:
            raise HTTPException(422, res.to_dict())
        return res.to_dict()

    # ---- imports from the app: one batch at a time, progress the UI can always find again ----
    @app.post("/import", dependencies=W)
    async def import_files(request: Request, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.imports import ImportBusy, NothingToImport, stage

        form = await request.form()
        uploads = [(f.filename or "upload", await f.read()) for f in form.getlist("files") if not isinstance(f, str)]
        try:
            infer_raw = str(form.get("infer", "")).lower()
            infer = None if infer_raw == "" else infer_raw in ("1", "true")
            return await run_in_threadpool(lambda: stage(s, uploads, repair=str(form.get("repair", "")).lower() in ("1", "true"), infer=infer))
        except ImportBusy:
            raise HTTPException(409, _("api.import_busy"))
        except NothingToImport:
            raise HTTPException(422, {"code": "not_rxf"})

    @app.get("/read/status", dependencies=A)
    def read_status() -> dict[str, Any]:
        from ..inference.reader import availability
        from ..services.readings import options

        return {**availability(), **options()}

    @app.get("/read/jobs", dependencies=A)
    def read_jobs(s: Session = Depends(db)) -> dict[str, Any]:
        """Readings under way, stopped ones that need the user, and those of the last day."""
        from ..inference.reading_runs import recent_jobs

        return {"jobs": [jobs.job_view(j) for j in recent_jobs(s)]}

    @app.get("/read/prompts/{name}", dependencies=A, response_class=PlainTextResponse)
    def read_prompt(name: str, lang: str | None = None) -> str:
        """A reading prompt for a chat, whole."""
        from ..inference.prompts import TEMPLATES, template

        if name not in TEMPLATES:
            raise HTTPException(404, _("api.not_found"))
        return template(name, lang or ui_language(), chat=True)

    @app.get("/read/runs/{run_id}", dependencies=A)
    def read_run_details(run_id: str, s: Session = Depends(db)) -> dict[str, Any]:
        """One reading with what it wrote and, for a dual one, how the two compare."""
        from ..db.models import ReadingRun
        from ..inference.reading_runs import details, details_of_export

        run = s.get(ReadingRun, run_id)
        found = details(s, run) if run is not None else details_of_export(s, run_id)
        if found is None:
            raise HTTPException(404, _("api.not_found"))
        return found

    @app.post("/read", dependencies=W)
    async def read_papers(request: Request, s: Session = Depends(db)) -> dict[str, Any]:
        """Queue one reading per paper (inference/reader.py): identify, check the library, read, export
        RXF, validate, ingest. ``files``; optional ``mode`` (else the setting), ``force``, ``request_id`` (the same
        one again gives the same jobs) and ``manifest``, which says by position which files belong together:
        {"papers": [{"main": 0, "attachments": [{"file": 1, "doc": "si1", "role": "supplement"}]}]}."""
        from ..inference.reader import availability
        from ..services import readings

        avail = availability()
        if not avail["enabled"]:
            raise HTTPException(409, {"code": "reader_unavailable", "reason": avail["reason"]})
        form = await request.form()
        force = str(form.get("force", "")).lower() in ("1", "true")
        files = [(Path((f.filename or "paper.pdf").replace("\\", "/")).name or "paper.pdf", await f.read())
                 for f in form.getlist("files") if not isinstance(f, str)]
        try:
            manifest = json.loads(str(form["manifest"])) if form.get("manifest") else None
        except ValueError:
            raise HTTPException(422, {"code": "bad_manifest"})
        return await run_in_threadpool(lambda: _reading(s, lambda: readings.start(
            s, files, mode=str(form.get("mode") or "") or None, force=force, request_id=str(form.get("request_id") or "") or None, manifest=manifest)))

    def _reading(s: Session, act: Callable[[], Any]) -> Any:
        from ..services.readings import ReadingRefused

        try:
            return act()
        except ReadingRefused as e:
            s.rollback()
            raise HTTPException(e.status, {"code": e.code, **e.detail})

    def _read_job(s: Session, job_id: int) -> Job:
        j = s.get(Job, job_id)
        if j is None or j.kind != "read_paper":
            raise HTTPException(404, _("api.not_found"))
        return j

    @app.post("/read/{job_id}/force", dependencies=W)
    def read_force(job_id: int, s: Session = Depends(db)) -> dict[str, Any]:
        """Read a paper the library already has anyway (a second export of the same work), the same way and
        with the same attachments."""
        from ..services import readings

        j = _read_job(s, job_id)
        if not (j.payload or {}).get("run"):  # queued by a version without runs
            if not Path(str((j.payload or {}).get("path", ""))).exists():
                raise HTTPException(409, {"code": "staged_file_gone"})
            return jobs.job_view(jobs.enqueue(s, "read_paper", {**j.payload, "force": True}))
        return jobs.job_view(_reading(s, lambda: readings.read_again(s, j)))

    @app.post("/read/{job_id}/retry", dependencies=W)
    def read_retry(job_id: int, body: ReadRetryBody | None = None, s: Session = Depends(db)) -> dict[str, Any]:
        """Go on with a reading that stopped: only what is missing is sent. ``only`` settles for the one of two
        readings that succeeded."""
        from ..services import readings

        j = _read_job(s, job_id)
        return jobs.job_view(_reading(s, lambda: readings.go_on(s, j, body.only if body else None)))

    @app.post("/read/{job_id}/dismiss", dependencies=W)
    def read_dismiss(job_id: int, s: Session = Depends(db)) -> dict[str, Any]:
        """Give a stopped reading up: the copies of its files that wait here are removed."""
        from ..services import readings

        j = _read_job(s, job_id)
        _reading(s, lambda: readings.dismiss(s, j))
        return {"ok": True}

    @app.get("/import/active", dependencies=A)
    def import_active(s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.imports import active

        return {"active": active(s)}

    @app.post("/import/{batch}/cancel", dependencies=W)
    def import_cancel(batch: str, s: Session = Depends(db)) -> dict[str, Any]:
        """Stop the batch after the file in hand; the rest stays staged for resume or dismiss."""
        from ..services.imports import cancel

        try:
            return cancel(s, batch)
        except KeyError:
            raise HTTPException(404, _("api.not_found"))

    @app.post("/import/{batch}/resume", dependencies=W)
    def import_resume(batch: str, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.imports import ImportBusy, resume

        try:
            return resume(s, batch)
        except KeyError:
            raise HTTPException(404, _("api.not_found"))
        except ImportBusy:
            raise HTTPException(409, _("api.import_busy"))

    @app.post("/import/{batch}/repair", dependencies=W)
    def import_repair(batch: str, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.imports import ImportBusy, repair_failed

        try:
            return repair_failed(s, batch)
        except ImportBusy:
            raise HTTPException(409, _("api.import_busy"))

    @app.delete("/import/{batch}", dependencies=W)
    def import_dismiss(batch: str, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.imports import ImportBusy, dismiss

        try:
            return {"dismissed": dismiss(s, batch)}
        except ImportBusy:
            raise HTTPException(409, _("api.import_busy"))

    # ---- inbox files that failed (error/) ----
    def _failed_file(name: str) -> Path:
        err = get_settings().inbox / "error"
        p = err / name
        if Path(name).name != name or not p.is_file() or name.endswith(".error.txt"):
            raise HTTPException(404, "no such file")
        return p

    @app.get("/inbox/failed", dependencies=A)
    def inbox_failed() -> dict[str, Any]:
        from ..inbox import looks_like_rxf
        from ..pipeline.ingest import read_inbox_file
        from ..rxf.loader import load_rxf

        err = get_settings().inbox / "error"
        files = []
        for p in sorted(err.iterdir(), key=lambda q: q.stat().st_mtime, reverse=True) if err.is_dir() else []:
            rep = p.with_name(p.name + ".error.txt")
            if not p.is_file() or p.name.endswith(".error.txt") or p.suffix.lower() == ".pdf" or not (rep.exists() or looks_like_rxf(p)):
                continue  # what came with an export goes with it
            try:
                repairable = load_rxf(read_inbox_file(p)[0]).repairable
            except (OSError, UnicodeDecodeError):
                repairable = []
            files.append({"name": p.name, "report": rep.read_text("utf-8") if rep.exists() else None,
                          "repairable": repairable, "has_pdf": p.with_suffix(".pdf").exists(),
                          "modified": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()})
        return {"files": files}

    @app.post("/inbox/failed/{name}", dependencies=W)
    async def inbox_retry(name: str, body: InboxRetryBody) -> dict[str, Any]:
        """Import a failed file again (after editing it, or with repair=true); it moves to done/ on success."""
        from ..pipeline.ingest import ingest_file

        res = await run_in_threadpool(ingest_file, _failed_file(name), body.repair)
        if not res.ok:
            raise HTTPException(422, res.to_dict())
        return res.to_dict()

    # ---- search / entities ----
    @app.get("/search", dependencies=A)
    def search(q: str = "", types: str | None = None, edge_type: str | None = None, organism: str | None = None,
               modality: str | None = None, year_min: int | None = None, year_max: int | None = None,
               tier: int | None = None, topic: int | None = None, no_topic: bool = False, scope: SearchScope = "assets",
               concept: str | None = None, no_concept: Axis | None = None,
               logic_jump: bool | None = None, limit: int = Query(20, ge=1, le=100),
               offset: int = Query(0, ge=0), s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.search import DEFAULT_TYPES, Filters, search_page

        f = Filters(types=tuple(types.split(",")) if types else DEFAULT_TYPES, edge_type=edge_type,
                    organism=organism, modality=modality, year_min=year_min, year_max=year_max, tier=tier,
                    topic=topic, no_topic=no_topic, scope=scope, logic_jump=logic_jump, concept=concept, no_concept=no_concept)
        return search_page(s, q, f, limit=limit, offset=offset)

    @app.get("/concepts", dependencies=A)
    def concepts_ep(s: Session = Depends(db)) -> dict[str, Any]:
        """The shared ideas, questions and principles found so far, and what belongs to none."""
        from ..services.concepts import overview

        return overview(s)

    @app.post("/discovery", dependencies=W)
    def discovery(body: DiscoveryBody, s: Session = Depends(db)) -> dict[str, Any]:
        """Look for shared ideas or for relations, now. Local; a paid model only when ``ask`` says so: then
        it names the groups, or judges the questions on relations (``items``, or the best ones waiting)."""
        if body.kind == "relations" and body.ask:
            return jobs.job_view(jobs.enqueue(s, "judge_relations", {"items": body.items} if body.items else {}))
        payload = {k: v for k, v in (("full", body.full), ("ask", body.ask), ("items", body.items)) if v}
        return jobs.job_view(jobs.enqueue(s, f"discover_{body.kind}", payload))

    def _plan(s: Session, act: Callable[[], Any]) -> Any:
        from ..services.rediscover import PlanRefused

        try:
            return act()
        except PlanRefused as e:
            s.rollback()
            raise HTTPException(e.status, {"code": e.code, **e.detail})

    @app.post("/rediscover", dependencies=A)
    def rediscover_(body: RediscoverBody, s: Session = Depends(db)) -> dict[str, Any]:
        """A question put to the library: what is known, which passages may say more, what reports point at.
        A search on this computer only; the answer is a plan that can be read again with POST /reread."""
        from ..services.rediscover import plan

        return _plan(s, lambda: plan(s, body.query, topic=body.topic, within=body.within, works=body.works, limit=body.limit))

    @app.post("/reread", dependencies=W)
    def reread_(body: RereadBody, s: Session = Depends(db)) -> dict[str, Any]:
        """Send the chosen passages of a plan to the chosen model, paper by paper. Every finding comes back as
        a question in the review queue. 409 with ``plan_expired`` when anything in it changed."""
        from ..inference.reread import start

        return _plan(s, lambda: start(s, body.plan, chunks=body.chunks, max_papers=body.max_papers, max_chunks=body.max_chunks,
                                      max_calls=body.max_calls, model=body.model, again=body.again, resend=body.resend))

    @app.get("/reread", dependencies=A)
    def reread_rounds(s: Session = Depends(db)) -> dict[str, Any]:
        from ..inference.reread import recent

        return {"jobs": recent(s)}

    @app.get("/chunks/{chunk_key}", dependencies=A)
    def chunk(chunk_key: str, around: int = Query(1, ge=0, le=3), s: Session = Depends(db)) -> dict[str, Any]:
        """One passage or statement in full, with its neighbours in the document."""
        from ..services.document_search import excerpt

        out = excerpt(s, chunk_key, around)
        if out is None:
            raise HTTPException(404, _("api.not_found"))
        return out

    @app.get("/index/status", dependencies=A)
    def index_status(s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.evidence_search import status

        return status(s)

    @app.post("/index/rebuild", dependencies=W)
    def index_rebuild(body: IndexBody, s: Session = Depends(db)) -> dict[str, Any]:
        """Bring the evidence index up to date in the background: what it lacks, or (``all``) every file
        and record read again, of one paper or the whole library. Nothing is sent anywhere."""
        payload: dict[str, Any] = {} if body.scope == "missing" else {"scope": "all"}
        if body.work_id is not None:
            payload["work"] = _paper(s, body.work_id).key
        return jobs.job_view(jobs.enqueue(s, "index_documents", payload))

    # touch=false: a machine reader (Claude's rhz_get) looking something up is not you seeing it,
    # so it must not reset the forgetting clock recall relies on
    @app.get("/entity/by-key", dependencies=A)
    def entity_by_key(key: str, touch: bool = True, s: Session = Depends(db)) -> dict[str, Any]:
        from ..pipeline.graph import Graph
        from ..services.views import entity_card

        e = Graph(s).resolve_ref(key)
        if e is None:
            raise HTTPException(404, _("api.not_found"))
        return entity_card(s, e.id, touch_access=touch and not read_only)

    @app.get("/entity/{entity_id}", dependencies=A)
    def entity(entity_id: int, touch: bool = True, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import entity_card

        card = entity_card(s, entity_id, touch_access=touch and not read_only)
        if card is None:
            raise HTTPException(404, _("api.not_found"))
        return card

    @app.get("/entity/{entity_id}/neighbors", dependencies=A)
    def neighbors(entity_id: int, hops: int = 1, edge_types: str | None = None, limit: int = Query(300, le=300),
                  offset: int = 0, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import neighbors as nb

        types = [t for t in edge_types.split(",") if t in EDGE_TYPES] if edge_types else None
        return nb(s, entity_id, hops=hops, edge_types=types, limit=limit, offset=offset)

    @app.get("/entity/{entity_id}/related", dependencies=A)
    def related(entity_id: int, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.recall import related_to_work, recall
        from ..pipeline.graph import entity_text

        e = s.get(Entity, entity_id)
        if e is None:
            raise HTTPException(404, _("api.not_found"))
        if e.type == "work":
            return {"related": related_to_work(s, entity_id)}
        return {"related": [h for h in recall(s, entity_text(e), limit=8, min_relevance=0.0) if h["id"] != e.id]}

    @app.get("/entity/{entity_id}/edges", dependencies=A)
    def entity_edges(entity_id: int, type: str, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                     s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import entity_edges as ee

        return ee(s, entity_id, type, offset, limit)

    # ---- files of a paper ----
    def _paper(s: Session, work_id: int) -> Entity:
        e = s.get(Entity, work_id)
        if e is None or e.type != "work" or e.status == "rejected":
            raise HTTPException(404, _("api.not_found"))
        return e

    @app.get("/entity/{work_id}/documents", dependencies=A)
    def documents(work_id: int, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.documents import documents_of

        return {"documents": documents_of(s, _paper(s, work_id).key)}

    @app.post("/entity/{work_id}/documents", dependencies=W)
    async def attach_documents(work_id: int, request: Request, s: Session = Depends(db)) -> dict[str, Any]:
        """Files for a paper the library has (multipart ``files`` + ``role`` + optional ``doc``): kept in raw/,
        read and indexed on this computer in the background."""
        from ..services.documents import DocumentError, attach_files, documents_of

        form = await request.form()
        files = [(f.filename or "file", await f.read()) for f in form.getlist("files") if not isinstance(f, str)]
        role, doc = str(form.get("role") or "supplement"), str(form.get("doc") or "") or None

        def run() -> dict[str, Any]:
            work = _paper(s, work_id)
            try:
                made = attach_files(s, work, files, role, doc)
            except DocumentError as e:
                s.rollback()
                raise HTTPException(422, {"code": e.code, "file": e.file})
            job = jobs.enqueue(s, "index_documents", {})
            return {"ok": True, "documents": documents_of(s, work.key), "attached": made, "job": jobs.job_view(job)}

        return await run_in_threadpool(run)

    def _link(s: Session, work_id: int, link_key: str) -> Any:
        from sqlalchemy import select

        from ..db.models import DocumentLink

        link = s.execute(select(DocumentLink).where(DocumentLink.link_key == link_key, DocumentLink.active,
                                                    DocumentLink.work_key == _paper(s, work_id).key)).scalar_one_or_none()
        if link is None:
            raise HTTPException(404, _("api.not_found"))
        return link

    @app.delete("/entity/{work_id}/documents/{link_key}", dependencies=W)
    def detach_document(work_id: int, link_key: str, s: Session = Depends(db)) -> dict[str, Any]:
        """Take a file off a paper again. Its bytes stay in raw/; the paper's own PDF and reports written
        with an export go with that export instead."""
        from ..services.documents import detach, documents_of

        link = _link(s, work_id, link_key)
        if link.extraction_id is not None:
            raise HTTPException(409, {"code": "belongs_to_export"})
        detach(s, link)
        return {"documents": documents_of(s, link.work_key)}

    @app.get("/entity/{work_id}/documents/{link_key}/file", dependencies=A)
    def document_file(work_id: int, link_key: str, s: Session = Depends(db)) -> FileResponse:
        """The stored original. Always a download of inert bytes, except a PDF, which the browser shows."""
        from ..db.models import RawObject

        link = _link(s, work_id, link_key)
        obj = s.get(RawObject, link.raw_sha)
        p = rawstore.path_for(link.raw_sha, obj.kind) if obj is not None else None
        if p is None or not p.is_file():
            raise HTTPException(404, {"code": "file_missing"})
        pdf = obj.kind == "pdf"
        return FileResponse(p, media_type="application/pdf" if pdf else "application/octet-stream", filename=link.name,
                            content_disposition_type="inline" if pdf else "attachment",
                            headers={"X-Content-Type-Options": "nosniff"})

    # ---- topics ----
    @app.get("/topic/{topic_id}/assets", dependencies=A)
    def topic_assets(topic_id: int, role: str | None = None, column: str | None = None,
                     offset: int = Query(0, ge=0), limit: int = Query(150, ge=1, le=500),
                     scope: TopicScope | None = None, year: int | None = None,
                     s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import topic_assets as ta

        out = ta(s, topic_id, role=role, column=column, offset=offset, limit=limit, scope=scope, year=year)
        if out is None:
            raise HTTPException(404, _("api.not_found"))
        from ..inference.organise import last_run

        out["ai"] = {"enabled": get_settings().inference_backend == "anthropic" and not read_only,
                     "last_run": last_run(s, out["topic"]["key"])}
        return out

    @app.get("/topic/{topic_id}/overview", dependencies=A)
    def topic_overview(topic_id: int, scope: TopicScope | None = None, year: int | None = None,
                       s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import topic_overview as to

        out = to(s, topic_id, scope=scope, year=year)
        if out is None:
            raise HTTPException(404, _("api.not_found"))
        return out

    @app.get("/topic/{topic_id}/papers", dependencies=A)
    def topic_papers(topic_id: int, having: list[int] = Query(..., min_length=1, max_length=4),
                     scope: TopicScope | None = None, year: int | None = None,
                     s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import topic_papers as tp

        out = tp(s, topic_id, having, scope=scope, year=year)
        if out is None:
            raise HTTPException(404, _("api.not_found"))
        return out

    @app.post("/topic/{topic_id}/organise", dependencies=W)
    def organise(topic_id: int, s: Session = Depends(db)) -> dict[str, Any]:
        topic = s.get(Entity, topic_id)
        if topic is None or topic.type != "topic":
            raise HTTPException(404, _("api.not_found"))
        return jobs.job_view(jobs.enqueue(s, "organise_topic", {"topic": topic.key}))

    @app.get("/topic/{topic_id}/changes", dependencies=A)
    def topic_changes(topic_id: int, since: str | None = None, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import topic_changes as tc

        since_dt = datetime.fromisoformat(since) if since else datetime.utcnow() - timedelta(days=30)
        return tc(s, topic_id, since_dt)

    @app.get("/topic-map", dependencies=A)
    def topic_map(include_candidates: bool = False, s: Session = Depends(db)) -> dict[str, Any]:
        from ..inference.organise import last_tree_run
        from ..services.views import topic_map as tm

        out = tm(s, include_candidates)
        out["ai"] = {"enabled": get_settings().inference_backend == "anthropic" and not read_only,
                     "last_run": last_tree_run(s)}
        return out

    @app.post("/topic-map/organise", dependencies=W)
    def organise_tree_ep(s: Session = Depends(db)) -> dict[str, Any]:
        return jobs.job_view(jobs.enqueue(s, "organise_tree", {}))

    @app.post("/topic", dependencies=W)
    def create_topic(body: TopicBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..pipeline import decisions
        from ..pipeline.canonicalize import free_key
        from ..pipeline.graph import Graph

        g = Graph(s)
        payload = body.model_dump(exclude={"retro_tag", "k"})
        try:
            d = decisions.record(g, "create_topic", payload)
        except decisions.DecisionError as e:
            raise HTTPException(422, str(e))
        topic = g.by_alias("topic", body.name) or g.by_key(free_key("topic", body.name))
        job = jobs.enqueue(s, "retro_tag", {"topic": topic.key, "k": body.k}) if body.retro_tag else None
        return {"topic_id": topic.id, "key": topic.key, "decision_id": d.id, "job_id": job.id if job else None}

    @app.get("/rxf/instructions", dependencies=A, response_class=PlainTextResponse)
    def rxf_instructions(lang: str | None = None, version: int = Query(1, ge=1, le=2)) -> str:
        from ..rxf.guide import instructions

        return instructions(lang, version)

    @app.get("/vocab", dependencies=A, response_class=PlainTextResponse)
    def vocab(include_candidates: bool = True, mark: bool = False, s: Session = Depends(db)) -> str:
        """``mark=true`` (the download button): remember what went into the Project, so the home
        page can say when the vocabulary has moved on."""
        from ..services.vocab import export_vocab, mark_exported

        text = export_vocab(s, include_candidates)
        if mark and not read_only:
            with session_scope() as w:
                mark_exported(w, text)
        return text

    # ---- review queue & decisions ----
    @app.get("/review", dependencies=A)
    def review(kind: str | None = None, limit: int = Query(50, le=200), offset: int = 0, first: int | None = None,
               s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.review import list_items

        return list_items(s, kind, limit, offset, first)

    @app.post("/review/dismiss", dependencies=W)
    def dismiss_items(body: DismissBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.review import dismiss

        return {"dismissed": dismiss(s, body.kind, body.topic)}

    @app.post("/review/agent/apply", dependencies=W)
    def apply_agent_ep(body: ApplyAgentBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.review import apply_agent

        return apply_agent(s, body.min_confidence)

    # declared after the literal /review/... paths: a literal path must not be read as an item id
    @app.post("/review/{item_id}", dependencies=W)
    def resolve(item_id: int, body: ResolveBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.review import resolve as do_resolve

        try:
            return do_resolve(s, item_id, body.action, body.note, body.data.model_dump(exclude_none=True, by_alias=True) if body.data else None)
        except LookupError:
            raise HTTPException(404, _("api.not_found"))
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.post("/decision", dependencies=W)
    def decision(body: DecisionBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..pipeline import decisions
        from ..pipeline.graph import Graph
        from ..services import concepts

        try:
            d = decisions.record(Graph(s), body.op, body.payload)
        except decisions.DecisionError as e:
            raise HTTPException(422, str(e))
        concepts.follow_decision(s, d)
        job = jobs.enqueue(s, "rebuild", {}).id if body.op in decisions.NEEDS_REBUILD else None
        return {"id": d.id, "op": d.op, "rebuild_job": job}

    @app.get("/decisions", dependencies=A)
    def list_decisions(limit: int = Query(100, le=200), offset: int = 0, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import decision_list

        return decision_list(s, limit, offset)

    @app.delete("/decision/{decision_id}", dependencies=W)
    def revoke(decision_id: int, s: Session = Depends(db)) -> dict[str, Any]:
        from ..pipeline import decisions
        from ..pipeline.graph import Graph

        try:
            changed = decisions.revoke(Graph(s), decision_id)
        except decisions.DecisionError:
            raise HTTPException(404, _("api.not_found"))
        job = jobs.enqueue(s, "rebuild", {}) if changed else None  # coalesced with a queued one
        return {"revoked": decision_id, "changed": changed, "rebuild_job": job.id if job else None}

    # ---- recall / digest / data ----
    @app.post("/recall", dependencies=A)
    def recall(body: RecallBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.recall import recall_plan

        return recall_plan(s, body.text, body.limit, body.scope)

    @app.post("/recall/code", dependencies=A)
    def recall_code(body: RecallBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.recall import context_from_code, recall_plan

        ctx = context_from_code(body.text)
        return {"context": ctx, **recall_plan(s, ctx, body.limit, body.scope)}

    @app.get("/digest", dependencies=A)
    def digest(days: int = 7, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.synthesis import weekly_digest

        return weekly_digest(s, days)

    @app.post("/digest/ack", dependencies=W)
    def digest_ack(s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.synthesis import ack_digest

        return {"ack_at": ack_digest(s)}

    @app.get("/data/{accession}", dependencies=A)
    def data(accession: str, s: Session = Depends(db)) -> dict[str, Any]:
        out = dataset_service.dataset_info(s, accession)
        if out is None:
            raise HTTPException(404, _("api.not_found"))
        return out

    @app.get("/stats", dependencies=A)
    def stats(s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.views import home_stats

        return home_stats(s)

    # ---- review cards (FSRS) ----
    @app.get("/cards/due", dependencies=A)
    def cards_due(limit: int = 20, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.cards import due_cards

        return {"cards": due_cards(s, limit)}

    @app.post("/cards/{card_id}/suspend", dependencies=W)
    def suspend_card(card_id: str, body: SuspendBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.cards import suspend as do_suspend

        try:
            return do_suspend(s, card_id, body.suspended, entity=body.entity)
        except LookupError:
            raise HTTPException(404, _("api.not_found"))

    @app.post("/cards/{card_id}/grade", dependencies=W)
    def grade(card_id: str, body: GradeBody, s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.cards import grade as do_grade

        try:
            return do_grade(s, card_id, body.rating)
        except LookupError:
            raise HTTPException(404, _("api.not_found"))

    # ---- jobs ----
    @app.post("/jobs", dependencies=W)
    def create_job(body: JobBody, s: Session = Depends(db)) -> dict[str, Any]:
        if body.kind in jobs.DEDICATED:  # they act on files or cost money: their own route checks what they get
            raise HTTPException(422, _("api.job_dedicated", kind=body.kind))
        try:
            return jobs.job_view(jobs.enqueue(s, body.kind, body.payload))
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.delete("/synthesis/threshold", dependencies=W)
    def reset_synthesis_threshold(s: Session = Depends(db)) -> dict[str, Any]:
        from ..services.synthesis import reset_threshold

        return {"threshold": reset_threshold(s)}

    @app.get("/jobs", dependencies=A)
    def list_jobs(active: bool = False, limit: int = Query(20, le=200), s: Session = Depends(db)) -> dict[str, Any]:
        """Active jobs (queued / running), or the most recent ones; plus the last failure."""
        from sqlalchemy import select

        if active:
            rows = jobs.active_jobs(s)
        else:
            rows = list(s.execute(select(Job).order_by(Job.id.desc()).limit(limit)).scalars())
        failed = s.execute(select(Job).where(Job.status == "failed").order_by(Job.id.desc()).limit(1)).scalar_one_or_none()
        return {"jobs": [jobs.job_view(j) for j in rows], "last_failed": jobs.job_view(failed) if failed else None}

    @app.get("/jobs/{job_id}", dependencies=A)
    def job(job_id: int, s: Session = Depends(db)) -> dict[str, Any]:
        j = s.get(Job, job_id)
        if j is None:
            raise HTTPException(404, _("api.not_found"))
        return jobs.job_view(j)

    @app.post("/jobs/{job_id}/cancel", dependencies=W)
    def cancel_job(job_id: int, s: Session = Depends(db)) -> dict[str, Any]:
        j = jobs.request_cancel(s, job_id)
        if j is None:
            raise HTTPException(404, _("api.not_found"))
        return jobs.job_view(j)

    # ---- settings ----
    @app.get("/settings", dependencies=A)
    def get_settings_ep() -> dict[str, Any]:
        cur = get_settings()
        data = cur.model_dump(mode="json")
        data["database_url"] = redact_url(cur.database_url)
        data["ui_language"] = ui_language()
        data["problems"] = settings_problems(cur)
        return data

    @app.patch("/settings", dependencies=W)
    def patch_settings(body: SettingsPatch) -> dict[str, Any]:
        # only the fields the client sent; null resets one to its default
        patch = body.model_dump(exclude_unset=True)
        if "remotes" in patch:  # ssh targets and options run commands: settings.json / CLI only
            raise HTTPException(422, _("api.settings_file_only", field="remotes"))
        from ..inference import reset_backend
        from ..ml import reset_models
        from ..ml.registry import BUILTIN, missing_runtime

        for kind, builtin in BUILTIN.items():
            if patch.get(kind) not in (None, builtin) and missing_runtime():
                raise HTTPException(422, _("ml.unavailable", kind=kind, model=patch[kind], module=missing_runtime()))
        before = get_settings()
        fetch = {k: patch.pop(k) for k in BUILTIN if k in patch and jobs.needs_download(k, patch[k])}
        settled = [k for k in BUILTIN if k in patch]
        if fetch and patch.get("offline", before.offline):
            raise HTTPException(422, _("ml.offline", model=", ".join(fetch.values())))
        try:
            update_settings(patch)
        except ValueError as e:
            raise HTTPException(422, str(e))
        model_job = rebuild_job = None
        if fetch or settled:
            with session_scope() as s:
                job = jobs.want_models(s, fetch, settled)
                model_job = job.id if job else None
        reset_models()
        reset_backend()
        after = get_settings()
        if any(getattr(after, k) != getattr(before, k) for k in BUILTIN):
            # vectors, merges and claim links all came from the models: work them out again
            with session_scope() as s:
                rebuild_job = jobs.enqueue(s, "rebuild", {}).id
        return {**get_settings_ep(), "rebuild_job": rebuild_job, "model_job": model_job}

    @app.post("/settings/secret", dependencies=W)
    def set_secret_ep(body: SecretBody) -> dict[str, Any]:
        """Store an API key in the operating system's credential store (never in settings.json);
        the response never echoes the value."""
        from ..inference import reset_backend
        from ..secrets import SecretStoreUnavailable, secret_source, set_secret

        try:
            set_secret(body.name, body.value)
        except ValueError as e:
            raise HTTPException(422, str(e))
        except SecretStoreUnavailable as e:
            raise HTTPException(422, _("settings.secret_store_unavailable", error=str(e)))
        reset_backend()
        return {"name": body.name, "source": secret_source(body.name)}

    @app.post("/settings/anthropic/test", dependencies=A)
    def test_anthropic_ep() -> dict[str, Any]:
        """Prove the stored key and the chosen model work: one model lookup and one tiny message,
        billed to the user's account. A success also clears a backend that an earlier failure had
        disabled."""
        from ..inference import anthropic_api, reset_backend
        from ..secrets import get_secret

        out = anthropic_api.check(get_settings().anthropic_model, get_secret("anthropic_api_key"))
        if out["ok"]:
            reset_backend()
        return out

    # ---- desktop integration ----
    from .. import system as sysint

    @app.get("/system", dependencies=A)
    def system_info() -> dict[str, Any]:
        return sysint.info()

    @app.post("/system/open/{target}", dependencies=W)
    def system_open(target: str) -> dict[str, Any]:
        try:
            return {"opened": str(sysint.open_folder(target))}
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.post("/system/backup", dependencies=W)
    def system_backup() -> dict[str, Any]:
        from ..db.session import backup_database, backup_status

        try:
            path = backup_database(get_settings(), tag="manual")
        except OSError as e:
            raise HTTPException(500, _("api.backup_failed", error=str(e))) from e
        return {"path": str(path) if path else None, **backup_status(get_settings())}

    @app.post("/system/claude-desktop", dependencies=W)
    def system_claude() -> dict[str, Any]:
        return sysint.install_claude_desktop()

    @app.post("/system/data-dir", dependencies=W)
    def system_data_dir(body: dict[str, Any]) -> dict[str, Any]:
        try:
            out = sysint.move_data_dir(body.get("path"), copy=bool(body.get("copy", True)))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        except OSError as e:  # disk full, permission denied, path too long
            raise HTTPException(422, _("api.move_failed", error=str(e))) from e
        if out.get("restart_required"):
            # from now on this process would write into the old copy: stop writing here
            app.state.moved_to = out["data_dir"]
            inbox_stop.set()
            if worker:
                worker.stop()
        return out

    @app.post("/system/restart", dependencies=A)
    def system_restart() -> dict[str, Any]:
        """Ask the desktop shell to restart the app (it relaunches on exit code 75)."""
        if not os.environ.get("RHIZOME_PARENT_PID"):
            raise HTTPException(409, _("api.restart_manually"))
        sysint.exit_for_restart()
        return {"restarting": True}

    # ---- static frontend ----
    dist = Path(os.environ.get("RHIZOME_FRONTEND_DIST", Path(__file__).resolve().parent.parent / "web"))
    if (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(dist / "index.html")

        @app.get("/ui/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            return FileResponse(dist / "index.html")

    app.state.token = api_token
    app.state.read_only = read_only
    return app
