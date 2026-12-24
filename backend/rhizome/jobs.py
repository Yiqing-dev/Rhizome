# SPDX-License-Identifier: Apache-2.0
"""Task table + background worker (no Redis). Every step is an idempotent batch that can be re-run."""

from __future__ import annotations

import contextvars
import logging
import os
import threading
import traceback
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .config import get_settings
from .db.models import KV, Job, utcnow
from .db.session import session_scope

log = logging.getLogger(__name__)

Handler = Callable[[Session, dict[str, Any]], dict[str, Any]]
HANDLERS: dict[str, Handler] = {}


def handler(kind: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


# Kinds whose result only depends on the library state: a second request while one is still
# queued is the same work, so it is coalesced instead of running the whole thing twice.
COALESCE = ("rebuild", "nightly", "enrich", "agent_review", "organise_tree", "make_cards", "download_model",
            "index_documents", "discover_concepts", "discover_relations", "judge_relations")
# Kinds that read files or may cost money: only their own routes queue them, with a payload they checked.
DEDICATED = ("read_paper", "ingest_batch", "index_documents", "download_model", "discover_concepts", "discover_relations",
             "judge_relations", "reread")
# Kinds that mostly wait for the network, for minutes: the worker runs them beside the queue, so
# imports go on meanwhile.
ASIDE = ("download_model",)

# The id of the job the current thread is running (handlers that report progress read it).
CURRENT_JOB: contextvars.ContextVar[int | None] = contextvars.ContextVar("rhizome_current_job", default=None)


def set_progress(job_id: int | None, data: dict[str, Any]) -> None:
    """Progress of a long job, written in its own short transaction so the UI can poll it while the
    handler's transaction is still open."""
    if job_id is None:
        return
    with session_scope() as s:
        _kv_set(s, f"job:{job_id}:progress", data)


def progress_of(s: Session, job_id: int) -> dict[str, Any] | None:
    row = s.get(KV, f"job:{job_id}:progress")
    return dict(row.v) if row is not None and row.v else None


def enqueue(s: Session, kind: str, payload: dict[str, Any] | None = None) -> Job:
    if kind not in HANDLERS:
        raise ValueError(f"unknown job kind {kind}")
    payload = payload or {}
    if kind in COALESCE:
        for j in s.execute(select(Job).where(Job.kind == kind, Job.status == "queued")).scalars():
            if (j.payload or {}) == payload:
                return j
    j = Job(kind=kind, payload=payload)
    s.add(j)
    s.flush()
    return j


def active_jobs(s: Session) -> list[Job]:
    return list(s.execute(select(Job).where(Job.status.in_(("queued", "running"))).order_by(Job.id)).scalars())


def running(s: Session, kind: str) -> bool:
    return s.execute(select(Job.id).where(Job.kind == kind, Job.status == "running")).first() is not None


def job_view(j: Job) -> dict[str, Any]:
    from sqlalchemy.orm import object_session

    out = {"id": j.id, "kind": j.kind, "status": j.status, "payload": j.payload, "result": j.result,
           "error": j.error, "created_at": j.created_at.isoformat() if j.created_at else None,
           "started_at": j.started_at.isoformat() if j.started_at else None,
           "finished_at": j.finished_at.isoformat() if j.finished_at else None}
    s = object_session(j)
    if j.status == "running" and s is not None:
        out["progress"] = progress_of(s, j.id)
    if j.kind == "read_paper" and s is not None and (j.payload or {}).get("run"):
        from .db.models import ReadingRun
        from .inference.reading_runs import view

        run = s.get(ReadingRun, j.payload["run"])
        out["run"] = view(s, run) if run is not None else None
    if j.kind == "reread" and s is not None:
        from .db.models import ReadingRun
        from .inference.reread import view as round_of

        found = [s.get(ReadingRun, r["run"]) for r in (j.payload or {}).get("runs", [])]
        out["rounds"] = [round_of(s, run) for run in found if run is not None]
    return out


def _finish(job_id: int, **values: Any) -> None:
    """Write the outcome only if this process still owns the job (a restart may have requeued it)."""
    with session_scope() as s:
        s.execute(update(Job).where(Job.id == job_id, Job.status == "running", Job.owner_pid == os.getpid())
                  .values(finished_at=utcnow(), **values))


def run_next(only_id: int | None = None) -> Job | None:
    """Claim and run one queued job (``only_id``, or the oldest that is not run ASIDE) in its own
    transaction."""
    with session_scope() as s:
        q = select(Job).where(Job.status == "queued")
        q = q.where(Job.id == only_id) if only_id is not None else q.where(Job.kind.notin_(ASIDE)).order_by(Job.id).limit(1)
        j = s.execute(q).scalar_one_or_none()
        if j is None:
            return None
        claimed = s.execute(update(Job).where(Job.id == j.id, Job.status == "queued")
                            .values(status="running", started_at=utcnow(), owner_pid=os.getpid())).rowcount
        if not claimed:
            return None
        job_id, kind, payload = j.id, j.kind, dict(j.payload or {})
    token = CURRENT_JOB.set(job_id)
    try:
        with session_scope() as s:
            result = HANDLERS[kind](s, payload)
        _finish(job_id, status="done", result=result)
    except Exception as e:
        log.exception("job %s (%s) failed", job_id, kind)
        try:
            _finish(job_id, status="failed", error=f"{e}\n{traceback.format_exc()[-8000:]}")
            if kind == "nightly":
                with session_scope() as s:
                    _kv_set(s, "last_nightly_failure", {"at": utcnow().isoformat()})
        except Exception:  # noqa: BLE001 - the database itself may be the problem
            log.exception("could not record the failure of job %s", job_id)
    finally:
        CURRENT_JOB.reset(token)
    with session_scope() as s:
        return s.get(Job, job_id)


def run_job(job_id: int) -> Job | None:
    """Run exactly this job in the calling process (CLI, LocalClient) without draining the queue
    that belongs to the app's worker."""
    return run_next(only_id=job_id)


def run_all() -> int:
    n = 0
    while run_next() is not None:
        n += 1
    return n


STALE_RUNNING = timedelta(hours=6)
CHECK_EVERY = 300.0  # seconds between nightly / daily-backup checks


def recover_stale_jobs(s: Session) -> int:
    """Jobs left `running` by a process that is gone (crash, kill, power cut) are re-queued; every
    handler is idempotent. A job another live process is running (the CLI, a second app) is left
    alone."""
    from .system import pid_alive

    n = 0
    for j in s.execute(select(Job).where(Job.status == "running")).scalars():
        if j.owner_pid is None or (j.owner_pid != os.getpid() and not pid_alive(j.owner_pid)):
            j.status, j.started_at, j.owner_pid, j.error = "queued", None, None, "requeued after restart"
            n += 1
    return n


def maybe_schedule_nightly(s: Session) -> Job | None:
    row = s.get(KV, "last_nightly")
    last = row.v.get("at") if row and row.v else None
    from datetime import datetime

    if last and utcnow() - datetime.fromisoformat(last) < timedelta(hours=24):
        return None
    fail = s.get(KV, "last_nightly_failure")
    failed_at = fail.v.get("at") if fail and fail.v else None
    if failed_at and utcnow() - datetime.fromisoformat(failed_at) < timedelta(hours=6):
        return None  # back off: a failing nightly would otherwise rerun every 30 minutes
    pending = s.execute(select(Job).where(
        Job.kind == "nightly",
        (Job.status == "queued") | ((Job.status == "running") & (Job.started_at > utcnow() - STALE_RUNNING)),
    )).first()
    if pending:
        return None
    return enqueue(s, "nightly")


class Worker(threading.Thread):
    def __init__(self, interval: float = 2.0):
        super().__init__(daemon=True, name="rhizome-worker")
        self.interval = interval
        self._halt = threading.Event()  # not `_stop`: threading.Thread._stop() is a method
        self._last_check = 0.0
        self._aside: threading.Thread | None = None

    def stop(self) -> None:
        self._halt.set()

    @staticmethod
    def _daily_backup() -> None:
        from .db.session import maybe_daily_backup

        try:
            path = maybe_daily_backup(get_settings())
            if path:
                log.info("daily backup written to %s", path)
        except Exception:  # a missing backup folder must not stop the worker
            log.exception("daily backup failed")

    def startup(self) -> None:
        try:
            with session_scope() as s:
                recover_stale_jobs(s)
        except Exception:
            log.exception("could not recover stale jobs")
        try:
            from .services.documents import due

            with session_scope() as s:
                if due(s):  # a library from before this index, or files still to be read
                    enqueue(s, "index_documents", {})
        except Exception:
            log.exception("could not queue indexing")
        self._daily_backup()
        self._last_check = 0.0

    def step(self, now: float | None = None) -> bool:
        """One pass of the loop (tested synchronously): flush buffered views; by wall clock, at
        start and every CHECK_EVERY seconds, busy or not, the daily backup and the nightly check
        (short desktop sessions must still get them); then one job. Returns whether a job ran."""
        import time

        from .services.recall import flush_seen

        now = time.monotonic() if now is None else now
        flush_seen()
        if now - self._last_check > CHECK_EVERY or self._last_check == 0.0:
            self._last_check = now
            self._daily_backup()
            with session_scope() as s:
                maybe_schedule_nightly(s)
            try:
                maybe_check_updates()
            except Exception:  # noqa: BLE001 - never more than a log line
                log.exception("update check failed")
        self._start_aside()
        return run_next() is not None

    def _start_aside(self) -> None:
        if self._aside is not None and self._aside.is_alive():
            return
        with session_scope() as s:
            job_id = s.execute(select(Job.id).where(Job.status == "queued", Job.kind.in_(ASIDE))
                               .order_by(Job.id).limit(1)).scalar_one_or_none()
        if job_id is not None:
            self._aside = threading.Thread(target=run_job, args=(job_id,), daemon=True, name="rhizome-download")
            self._aside.start()

    def run(self) -> None:  # pragma: no cover - the loop glue; step() is what the tests run
        self.startup()
        while not self._halt.is_set():
            try:
                if not self.step():
                    self._halt.wait(self.interval)
            except Exception:
                log.exception("worker loop error")
                self._halt.wait(self.interval * 5)


# ---- handlers ------------------------------------------------------------------------

@handler("rebuild")
def _rebuild(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .pipeline.rebuild import rebuild

    job_id = CURRENT_JOB.get()
    return rebuild(s, backup=p.get("backup", True), force=p.get("force", False),
                   progress=lambda step, done, total: set_progress(job_id, {"step": step, "done": done, "total": total}))


WANTED_MODELS = "wanted_models"  # KV: {kind: model} chosen in the settings, waiting for its files


def needs_download(kind: str, model: str | None) -> bool:
    from .ml.hf import MODELS, is_downloaded

    return model in MODELS and MODELS[model].kind == kind and not is_downloaded(model, get_settings().models_dir)


def want_models(s: Session, fetch: dict[str, str], settled: Iterable[str] = ()) -> Job | None:
    """Models chosen in the settings whose files are not here yet: queue their download. The library
    keeps working with the old model until then. A newer choice of the same kind (``settled``: one
    already in force) cancels a download still under way."""
    row = s.get(KV, WANTED_MODELS)
    before = dict(row.v or {}) if row else {}
    wanted = {**{k: v for k, v in before.items() if k not in settled}, **fetch}
    if wanted != before:
        _kv_set(s, WANTED_MODELS, wanted)
    return enqueue(s, "download_model", {"models": fetch}) if fetch else None


class DownloadCancelled(RuntimeError):
    pass


@handler("download_model")
def _download_model(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    """Fetch the chosen models, then switch to them and rebuild with their scores."""
    import time

    from .config import update_settings
    from .ml import reset_models
    from .ml.hf import download

    job_id = CURRENT_JOB.get()
    last = 0.0

    def still_wanted(kind: str, model: str) -> bool:
        with session_scope() as own:
            row = own.get(KV, WANTED_MODELS)
            return bool(row and (row.v or {}).get(kind) == model)

    ready: dict[str, str] = {}
    for kind, model in p["models"].items():
        def progress(done: int, total: int, kind: str = kind, model: str = model) -> None:
            nonlocal last
            if time.monotonic() - last < 1.0 and done < total:
                return
            last = time.monotonic()
            if not still_wanted(kind, model):
                raise DownloadCancelled(model)
            set_progress(job_id, {"step": "download", "model": model, "done": done, "total": total})

        if not still_wanted(kind, model):
            continue
        try:
            download(model, get_settings().models_dir, progress)
        except DownloadCancelled:
            continue
        if still_wanted(kind, model):
            ready[kind] = model
    if not ready:
        return {"applied": {}, "rebuild_job": None}
    row = s.get(KV, WANTED_MODELS)
    _kv_set(s, WANTED_MODELS, {k: v for k, v in ((row.v or {}) if row else {}).items() if k not in ready})
    changed = any(getattr(get_settings(), kind) != model for kind, model in ready.items())
    update_settings(ready)
    reset_models()
    return {"applied": ready, "rebuild_job": enqueue(s, "rebuild", {}).id if changed else None}


INDEX_SLICE = 20.0  # seconds: a long indexing run lets the other jobs (imports) go in between


@handler("index_documents")
def _index_documents(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    """Records, passages and vectors the evidence index still lacks (services/documents.py). What is not
    done within a slice goes on in a job of its own, queued behind those already waiting."""
    import time

    from .services.documents import index_all

    job_id = CURRENT_JOB.get()
    until = time.monotonic() + INDEX_SLICE
    out = index_all(s, progress=lambda step, done, total: set_progress(job_id, {"step": step, "done": done, "total": total}),
                    stop=lambda: "cancelled" if cancel_requested(job_id) else "partial" if time.monotonic() > until else None,
                    scope="all" if p.get("scope") == "all" else "missing", work_key=p.get("work"))
    if out["status"] == "partial":
        out["next_job"] = enqueue(s, "index_documents", {}).id
    return out


def _slices(job_id: int | None) -> Callable[[], str | None]:
    """For a long local job: ``cancelled`` when the user stopped it, ``partial`` when its slice is over."""
    import time

    until = time.monotonic() + INDEX_SLICE
    return lambda: "cancelled" if cancel_requested(job_id) else "partial" if time.monotonic() > until else None


@handler("discover_concepts")
def _discover_concepts(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    """What assets have in common (services/concepts.py): what is new since the last scan, everything
    (``full``), who may belong to one concept (``concept``), or names for groups (``items``)."""
    from .services import concepts

    job_id = CURRENT_JOB.get()
    stop, ask = _slices(job_id), bool(p.get("ask"))
    if p.get("items"):
        return {"status": "done", "named": concepts.name_groups(s, ask=ask, item_ids=p["items"], stop=stop)}
    progress = lambda step, done, total: set_progress(job_id, {"step": step, "done": done, "total": total})  # noqa: E731
    if p.get("concept"):
        out = concepts.match(s, p["concept"], stop=stop, progress=progress)
    else:
        out = concepts.discover(s, full=bool(p.get("full")), ask=ask, stop=stop, progress=progress)
    if out["status"] == "partial":  # the vectors made so far are kept
        out["next_job"] = enqueue(s, "discover_concepts", {k: p[k] for k in ("concept", "ask") if p.get(k)}).id
    return out


@handler("discover_relations")
def _discover_relations(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    """What findings of different papers have to do with each other (services/relations.py). Local."""
    from .services import relations

    job_id = CURRENT_JOB.get()
    out = relations.discover(s, full=bool(p.get("full")), stop=_slices(job_id),
                             progress=lambda step, done, total: set_progress(job_id, {"step": step, "done": done, "total": total}))
    if out["status"] == "partial":
        out["next_job"] = enqueue(s, "discover_relations", {}).id
    return out


@handler("judge_relations")
def _judge_relations(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    """Ask Claude about questions on relations; only ever queued by the user."""
    from .services import relations

    job_id = CURRENT_JOB.get()
    return relations.judge(s, item_ids=p.get("items"), stop=lambda: "cancelled" if cancel_requested(job_id) else None)


def request_cancel(s: Session, job_id: int) -> Job | None:
    """Ask a job to stop at the next point where nothing is lost. One that has not started never does;
    kinds that cannot stop run to their end."""
    j = s.get(Job, job_id)
    if j is None:
        return None
    if s.execute(update(Job).where(Job.id == job_id, Job.status == "queued")
                 .values(status="done", result={"status": "cancelled"}, finished_at=utcnow())).rowcount == 0:
        _kv_set(s, f"job:{job_id}:cancel", {"at": utcnow().isoformat()})
    elif j.kind == "read_paper" and (j.payload or {}).get("run"):
        from .db.models import ReadingRun

        s.execute(update(ReadingRun).where(ReadingRun.run_id == j.payload["run"]).values(status="cancelled", error_code="cancelled"))
    elif j.kind == "reread":
        from .db.models import ReadingRun

        mine = [r["run"] for r in (j.payload or {}).get("runs", [])]
        s.execute(update(ReadingRun).where(ReadingRun.run_id.in_(mine), ReadingRun.status == "queued").values(status="cancelled", error_code="cancelled"))
    s.flush()
    s.refresh(j)
    return j


def cancel_requested(job_id: int | None) -> bool:
    if job_id is None:
        return False
    with session_scope() as s:
        return s.get(KV, f"job:{job_id}:cancel") is not None


@handler("retro_tag")
def _retro(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .pipeline.retro import retro_tag

    return retro_tag(s, p["topic"], p.get("k"))


@handler("nightly")
def _nightly(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .pipeline.graph import Graph
    from .pipeline.materialize import promote_topics
    from .services import communities, concepts, relations, synthesis

    comm = communities.detect(s)
    promoted = promote_topics(Graph(s))
    out: dict[str, Any] = {"communities": len(set(comm.values())), "topics_promoted": promoted}
    row = s.get(KV, "last_synthesis")
    last = row.v.get("at") if row and row.v else None
    from datetime import datetime

    if p.get("force_synthesis") or not last or utcnow() - datetime.fromisoformat(last) >= timedelta(days=7):
        # everything added since the last batch is on the list (weeks without a run, a run that failed)
        out["synthesis_candidates"] = synthesis.generate_candidates(s)
        _kv_set(s, "last_synthesis", {"at": utcnow().isoformat()})
    if concepts.due(s) and not running(s, "discover_concepts"):
        out["concepts_job"] = enqueue(s, "discover_concepts", {}).id
    if relations.due(s) and not running(s, "discover_relations"):
        out["relations_job"] = enqueue(s, "discover_relations", {}).id
    _kv_set(s, "last_nightly", {"at": utcnow().isoformat()})
    maybe_agent_review(s)
    if not get_settings().offline:
        enqueue(s, "enrich", {})  # metadata that failed at ingest time (separate job: goes online)
    return out


@handler("agent_review")
def _agent_review(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .inference.agent import review_with_agent

    return review_with_agent(s, limit=int(p["limit"]) if p.get("limit") else None, item_ids=p.get("item_ids"),
                             force=bool(p.get("force")))


@handler("make_cards")
def _make_cards_job(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .pipeline.materialize import make_pending_cards

    return make_pending_cards(s, limit=int(p.get("limit", 500)))


@handler("ingest_batch")
def _ingest_batch(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .services.imports import run_batch

    return run_batch(s, p["batch"], only=p.get("only"), repair=bool(p.get("repair")))


@handler("organise_tree")
def _organise_tree(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .inference.organise import organise_tree

    return organise_tree(s)


@handler("organise_topic")
def _organise_topic(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .inference.organise import organise_topic

    return organise_topic(s, p["topic"])


@handler("read_paper")
def _read_paper(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    """Read one paper with the API (inference/reader.py): start its run, or go on with it. The waiting files
    are removed once the paper is in the library; a duplicate or a failure keeps them so the user can run
    it again."""
    from pathlib import Path

    from .db.models import ReadingRun
    from .inference.reader import read_paper, read_run

    job_id = CURRENT_JOB.get()

    def progress(step: str) -> None:
        set_progress(job_id, {"step": step, "at": utcnow().isoformat()})

    if p.get("run"):
        run = s.get(ReadingRun, p["run"])
        if run is None:
            raise RuntimeError("this reading is not in the library")
        return read_run(s, run, progress=progress, cancelled=lambda: cancel_requested(job_id))
    path = Path(p["path"])  # queued by a version without runs
    if not path.exists():
        raise RuntimeError(f"staged file is gone: {path.name}")
    out = read_paper(s, path.read_bytes(), p.get("name") or path.name, force=bool(p.get("force")), progress=progress)
    if out["status"] == "done":
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass
    return out


@handler("reread")
def _reread(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    """Read the passages the user chose again, paper by paper (inference/reread.py). Only its own route queues
    it; what is sent is checked once more there."""
    from .inference.reread import go

    job_id = CURRENT_JOB.get()
    return go(s, p, progress=lambda x: set_progress(job_id, {**x, "at": utcnow().isoformat()}), cancelled=lambda: cancel_requested(job_id))


def maybe_agent_review(s: Session) -> Job | None:
    """With the Anthropic backend selected, unjudged topic and claim questions get a run of the agent."""
    if get_settings().inference_backend != "anthropic":
        return None
    from .inference.agent import pending_unjudged

    return enqueue(s, "agent_review", {}) if pending_unjudged(s) else None


@handler("enrich")
def _enrich(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .pipeline.ingest import enrich_missing

    return enrich_missing(s, limit=int(p.get("limit", 50)))


@handler("sync")
def _sync(s: Session, p: dict[str, Any]) -> dict[str, Any]:
    from .services.snapshot import sync

    st = get_settings()
    target = next((r for r in st.remotes if r.name == p["remote"]), None)
    if target is None:
        raise LookupError(f"remote {p['remote']} not configured")
    s.commit()
    cmds = sync(st, target)
    return {"remote": target.name, "steps": len(cmds)}


def _kv_set(s: Session, k: str, v: Any) -> None:
    row = s.get(KV, k)
    if row is None:
        s.add(KV(k=k, v=v))
    else:
        row.v = v


# ---- update notice -------------------------------------------------------------------------

RELEASES_URL = "https://api.github.com/repos/Yiqing-dev/Rhizome/releases/latest"
UPDATE_KEY = "update_check"
UPDATE_EVERY = timedelta(hours=24)


def version_tuple(v: str) -> tuple[int, ...]:
    out = []
    for part in str(v).lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def maybe_check_updates(force: bool = False) -> dict[str, Any] | None:
    """Once a day (settings.check_updates, never offline): the newest published release, kept in
    KV so the home page can say a fixed version exists. Returns the stored record."""
    from . import __version__
    from .external.verify import get

    st = get_settings()
    with session_scope() as s:
        row = s.get(KV, UPDATE_KEY)
        rec = dict(row.v or {}) if row else {}
    if not st.check_updates or st.offline:
        return rec or None
    last = rec.get("checked_at")
    if not force and last and utcnow() - datetime.fromisoformat(last) < UPDATE_EVERY:
        return rec
    try:
        r = get(RELEASES_URL, retries=0)
        if r.status_code != 200:
            return rec or None
        body = r.json()
    except Exception as e:  # noqa: BLE001 - offline laptops, rate limits: try again tomorrow
        log.info("update check skipped: %s", e)
        return rec or None
    latest = str(body.get("tag_name") or "").lstrip("v")
    rec = {"checked_at": utcnow().isoformat(), "latest": latest, "url": body.get("html_url"),
           "newer": bool(latest) and version_tuple(latest) > version_tuple(__version__)}
    with session_scope() as s:
        _kv_set(s, UPDATE_KEY, rec)
    return rec


def update_notice(s: Session) -> dict[str, Any] | None:
    """{latest, url} when a newer release is known, else None (read by the home page)."""
    from . import __version__

    row = s.get(KV, UPDATE_KEY)
    rec = (row.v or {}) if row else {}
    if rec.get("latest") and version_tuple(rec["latest"]) > version_tuple(__version__):
        return {"latest": rec["latest"], "url": rec.get("url"), "current": __version__}
    return None
