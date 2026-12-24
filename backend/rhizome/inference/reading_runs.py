# SPDX-License-Identifier: Apache-2.0
"""Readings as records: what was asked for, which requests were sent, what each cost and answered.

A run is fixed when it starts (files by hash, mode, model, language, limits). Every request is a stage
with a hash of what goes into it; its answer is stored in raw/ before anything reads it. Running a run
again takes every finished stage from there and sends only what is missing, so an interrupted reading is
not paid for twice. A request whose end nobody saw is not repeated on its own: the user decides."""

from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import rawstore
from ..config import get_settings
from ..db.models import DocumentLink, Entity, Extraction, Job, RawObject, ReadingRun, ReadingStage, ReviewItem, utcnow

MODES = ("legacy", "open", "deep", "dual")
# What a run goes through, in order. ``open`` and ``review`` are the readings; the rest is around them.
STEPS: dict[str, tuple[str, ...]] = {
    "legacy": ("identify", "dedupe", "review", "export", "validate", "ingest"),
    "open": ("identify", "dedupe", "open", "export", "validate", "ingest"),
    "deep": ("identify", "dedupe", "review", "export", "validate", "ingest"),
    "dual": ("identify", "dedupe", "open", "review", "reconcile", "export", "validate", "ingest"),
    "reread": ("reread",),  # chosen passages of a paper that is in the library (inference/reread.py)
}
CALLS = {"legacy": 3, "open": 3, "deep": 3, "dual": 5}  # requests when nothing has to be corrected
FINISHED = ("done", "needs_review", "duplicate")
CAN_GO_ON = ("partial", "failed", "unknown_outcome", "cancelled", "invalid")
USAGE = ("calls", "input", "output", "cache_read", "cache_write")


class ReadingStopped(RuntimeError):
    """The run cannot go on now; ``code`` says why. What is finished stays."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


# ---- starting ----------------------------------------------------------------------------------

def file_entry(path: Path, name: str, data: bytes, doc: str = "main", role: str = "main") -> dict[str, Any]:
    return {"doc": doc, "role": role, "name": name, "path": str(path), "sha": rawstore.sha256(data), "size": len(data)}


def start(s: Session, *, mode: str, files: list[dict[str, Any]], model: str, lang: str, request_id: str | None = None,
          force: bool = False, budget: dict[str, int] | None = None, today: str | None = None) -> ReadingRun:
    """The run for a request; the same ``request_id`` again is the same run."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    request_id = request_id or uuid.uuid4().hex
    run = s.execute(select(ReadingRun).where(ReadingRun.request_id == request_id)).scalar_one_or_none()
    if run is not None:
        return run
    st = get_settings()
    run = ReadingRun(
        run_id=uuid.uuid4().hex, request_id=request_id, mode=mode, input_manifest={"files": files},
        prompt_versions={}, params={"model": model, "lang": lang, "force": force, "today": today or utcnow().date().isoformat()},
        status="queued", usage={}, budget=budget or {"max_calls": st.reading_max_calls, "max_tokens": st.reading_max_tokens})
    s.add(run)
    s.flush()
    return run


def again(s: Session, run: ReadingRun, request_id: str | None = None) -> ReadingRun:
    """Read the same files the same way although the library has the paper: a run of its own."""
    return start(s, mode=run.mode, files=run.input_manifest["files"], model=run.params["model"], lang=run.params["lang"],
                 request_id=request_id, force=True, budget=run.budget)


def go_on(s: Session, run: ReadingRun, only: str | None = None) -> None:
    """The user wants the rest of a stopped run. Requests without a known end may be sent again now.
    ``only`` = open or review: finish a dual reading with the one that succeeded."""
    if run.status not in CAN_GO_ON:
        raise ReadingStopped("not_stopped")
    if only is not None:
        if run.mode != "dual" or only not in ("open", "review") or done(s, run, only) is None:
            raise ReadingStopped("no_such_reading")
        run.params = {**run.params, "only": only, "reduced": run.error_code or run.status}
    for st in stages(s, run):
        if st.status in ("running", "unknown_outcome"):
            st.status, st.error_code = "unknown_outcome", "accepted"
    run.status, run.error_code, run.result = "queued", None, None
    s.flush()


# ---- stages --------------------------------------------------------------------------------------

def input_hash(**parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def stages(s: Session, run: ReadingRun) -> list[ReadingStage]:
    return list(s.execute(select(ReadingStage).where(ReadingStage.run_id == run.run_id).order_by(ReadingStage.id)).scalars())


def done(s: Session, run: ReadingRun, stage: str, digest: str | None = None) -> str | None:
    """The answer of a finished stage, from raw/."""
    q = select(ReadingStage).where(ReadingStage.run_id == run.run_id, ReadingStage.stage == stage, ReadingStage.status == "done")
    if digest is not None:
        q = q.where(ReadingStage.input_hash == digest)
    st = s.execute(q.order_by(ReadingStage.id.desc()).limit(1)).scalar_one_or_none()
    found = stored(st.artifact_sha) if st is not None else None
    return found["text"] if found is not None else None


def stored(sha: str | None) -> Any:
    """A JSON record of a run in raw/ (read from the file: a recovered library has no row for it)."""
    data = rawstore.read(sha, "json") if sha else None
    return json.loads(data) if data is not None else None


def keep(s: Session, record: dict[str, Any], name: str) -> str:
    return rawstore.put(s, json.dumps(record, ensure_ascii=False, indent=1).encode("utf-8"), "json", name)


def spent(s: Session, run: ReadingRun) -> dict[str, int]:
    total = dict.fromkeys(USAGE, 0)
    for st in stages(s, run):
        for k in USAGE:
            total[k] += (st.usage or {}).get(k, 0)
    return total


def begin(s: Session, run: ReadingRun, stage: str, digest: str) -> ReadingStage:
    """Reserve an attempt before the request is sent. The row is committed first: if this process dies
    now, the next one sees that a request may have been made."""
    rows = [st for st in stages(s, run) if st.stage == stage and st.input_hash == digest]
    last = rows[-1] if rows else None
    if last is not None and last.status == "running":
        last.status, last.error_code, last.finished_at = "unknown_outcome", "interrupted", utcnow()
        s.commit()
    if last is not None and last.status == "unknown_outcome" and last.error_code != "accepted":
        raise ReadingStopped("unknown_outcome", stage)
    st = ReadingStage(run_id=run.run_id, stage=stage, input_hash=digest, attempt=len(rows) + 1, status="running",
                      usage={"calls": 1}, started_at=utcnow())
    s.add(st)
    run.status, run.usage = "running", {**spent(s, run)}
    s.commit()
    return st


def end(s: Session, run: ReadingRun, st: ReadingStage, *, text: str | None = None, usage: dict[str, int] | None = None,
        request_id: str | None = None, status: str = "done", code: str | None = None) -> None:
    """The answer and the cost, in one commit. The answer is kept inside a record of its run: the same
    words are later stored on their own as a report or an export, under another kind."""
    if text is not None:
        st.artifact_sha = keep(s, {"run": run.run_id, "stage": st.stage, "attempt": st.attempt, "text": text},
                               f"{run.run_id[:12]}-{st.stage}.json")
    st.status, st.error_code, st.finished_at = status, code, utcnow()
    st.usage = {"calls": 1, **(usage or {})}
    st.provider_request_id = (request_id or "")[:128] or None
    s.flush()
    run.usage = spent(s, run)
    s.commit()


def refuse(s: Session, run: ReadingRun, stage: str, code: str) -> None:
    """The stage was answered, but the answer is of no use. Going on asks again instead of reading the same
    words from raw/ once more."""
    for st in stages(s, run):
        if st.stage == stage and st.status == "done":
            st.status, st.error_code = "failed", code
    s.commit()


def close(s: Session, run: ReadingRun, status: str, *, code: str | None = None, result: dict[str, Any] | None = None) -> None:
    run.status, run.error_code, run.usage = status, code, spent(s, run)
    if result is not None:
        run.result = result
    s.commit()


# ---- files waiting to be read ----------------------------------------------------------------------

def folder(run_id: str) -> Path:
    return get_settings().data_dir / "reads" / run_id


def files_of(run: ReadingRun) -> list[tuple[dict[str, Any], bytes]]:
    """The files of a run, checked: inside the library's own folder and unchanged since they were chosen."""
    root = (get_settings().data_dir / "reads").resolve()
    out = []
    for f in run.input_manifest["files"]:
        p = Path(f["path"]).resolve()
        if root not in p.parents or not p.is_file():
            raise ReadingStopped("staged_file_gone", f["name"])
        data = p.read_bytes()
        if rawstore.sha256(data) != f["sha"]:
            raise ReadingStopped("staged_file_changed", f["name"])
        out.append((f, data))
    return out


def files_present(run: ReadingRun) -> bool:
    return all(Path(f["path"]).is_file() for f in run.input_manifest["files"])


def drop_files(s: Session, run: ReadingRun) -> None:
    """The waiting copies, once the paper is in the library or the user gave the reading up; not while
    another run still needs them."""
    paths = {f["path"] for f in run.input_manifest["files"]}
    for other in s.execute(select(ReadingRun).where(ReadingRun.run_id != run.run_id, ReadingRun.status.notin_(("done", "needs_review", "dismissed"))))\
            .scalars():
        paths -= {f["path"] for f in other.input_manifest["files"]}
    root = (get_settings().data_dir / "reads").resolve()
    for p in map(Path, paths):
        if root in p.resolve().parents:
            p.unlink(missing_ok=True)
            if p.parent.resolve() != root and p.parent.is_dir() and not any(p.parent.iterdir()):
                shutil.rmtree(p.parent, ignore_errors=True)


# ---- showing --------------------------------------------------------------------------------------

def view(s: Session, run: ReadingRun) -> dict[str, Any]:
    """The run without texts or paths."""
    rows = stages(s, run)
    return {
        "run_id": run.run_id, "mode": run.mode, "status": run.status, "error_code": run.error_code, "work_key": run.work_key,
        "files": [{k: f[k] for k in ("doc", "role", "name", "size")} for f in run.input_manifest["files"]],
        "model": run.params.get("model"), "only": run.params.get("only"), "reduced": run.params.get("reduced"),
        "prompt_versions": run.prompt_versions, "budget": run.budget, "usage": spent(s, run), "steps": list(STEPS[run.mode]),
        "finished": list(dict.fromkeys(st.stage for st in rows if st.status == "done")),
        "stages": [{"stage": st.stage, "attempt": st.attempt, "status": st.status, "error_code": st.error_code, "usage": st.usage,
                    "seconds": round((st.finished_at - st.started_at).total_seconds(), 1) if st.finished_at else None} for st in rows],
        "can_go_on": run.status in CAN_GO_ON and files_present(run),
        "single": [x for x in ("open", "review") if done(s, run, x) is not None] if run.mode == "dual" and run.status == "partial" else [],
        **({"query": run.input_manifest["query"], "counts": (run.result or {}).get("counts") or {}} if run.mode == "reread" else {}),
        "extraction_id": run.output_extraction_id, "created_at": run.created_at.isoformat(), "updated_at": run.updated_at.isoformat(),
    }


def details(s: Session, run: ReadingRun) -> dict[str, Any]:
    """The run with what each reading wrote and the comparison (the run's own page)."""
    if run.mode == "reread":
        from .reread import view as round_of

        return round_of(s, run)
    texts = {"open": done(s, run, "open"), "review": done(s, run, "review")}
    ex = s.get(Extraction, run.output_extraction_id) if run.output_extraction_id else None
    return {**view(s, run), **_contents(s, texts, stored((run.result or {}).get("comparison_sha")), run.run_id, run.mode, run.work_key, ex)}


def details_of_export(s: Session, run_id: str) -> dict[str, Any] | None:
    """The same for a run whose record is gone (a library recovered from raw/): what its export carries."""
    ex = s.execute(select(Extraction).where(Extraction.kind == "rxf", Extraction.meta["reader"]["run_id"].as_string() == run_id)
                   .order_by(Extraction.id).limit(1)).scalar_one_or_none()
    if ex is None:
        return None
    reader = ex.meta["reader"]
    texts = {}
    for stage, role in (("open", "open_notes"), ("review", "report")):
        link = s.execute(select(DocumentLink).where(DocumentLink.run_id == run_id, DocumentLink.role == role)).scalars().first()
        obj = s.get(RawObject, link.raw_sha) if link is not None else None
        data = rawstore.read(obj.sha256, obj.kind) if obj is not None else None
        texts[stage] = data.decode("utf-8", "replace") if data is not None else None
    return {"run_id": run_id, "mode": reader.get("mode"), "status": "done", "error_code": None, "work_key": ex.work_key, "files": [],
            "model": reader.get("model"), "prompt_versions": {}, "usage": reader.get("usage"), "stages": [], "steps": [], "finished": [],
            "can_go_on": False, "single": [], "extraction_id": ex.id, "created_at": reader.get("at"),
            **_contents(s, texts, stored(reader.get("comparison_sha")), run_id, reader.get("mode"), ex.work_key, ex)}


def _contents(s: Session, texts: dict[str, str | None], comparison: Any, run_id: str, mode: str | None, work_key: str | None,
              ex: Extraction | None) -> dict[str, Any]:
    from .reconcile import open_notes, report_notes

    work = s.execute(select(Entity).where(Entity.key == work_key)).scalar_one_or_none() if work_key else None
    if comparison is not None:
        _destinations(s, comparison, run_id, ex)
    return {"texts": texts, "comparison": comparison,
            "notes": {"open": open_notes(texts["open"]) if texts["open"] else None,
                      "review": report_notes(texts["review"]) if texts["review"] and mode in ("deep", "dual") else None},
            "work": {"id": work.id, "key": work.key, "name": work.canonical_name} if work is not None else None}


def _destinations(s: Session, comparison: dict[str, Any], run_id: str, ex: Extraction | None) -> None:
    """Where every point of a comparison went: an entry of the library, a question, the user's answer."""
    from ..pipeline.graph import Graph
    from .reconcile import paths_by_id

    g = Graph(s)
    keys = ((ex.meta or {}).get("item_keys") or {}) if ex is not None else {}
    items = paths_by_id(ex.output) if ex is not None else {}
    asked = {it.dedupe_key.split(":", 2)[2]: it for it in s.execute(select(ReviewItem).where(
        ReviewItem.kind == "evidence_review", ReviewItem.dedupe_key.startswith(f"evidence:{run_id}:", autoescape=True))).scalars()}

    def entity(o: dict[str, Any]) -> dict[str, Any] | None:
        key = keys.get(items.get((o["path"], o["id"]), ""))
        e = g.by_key(key) if key else None
        return {"id": e.id, "name": e.canonical_name, "type": e.type, "status": e.status} if e is not None else None

    def question(name: str) -> dict[str, Any] | None:
        it = asked.get(name)
        return {"id": it.id, "status": it.status, "answer": (it.payload or {}).get("answer")} if it is not None else None

    for gr in comparison["groups"]:
        gr["outputs"] = [{**o, "entity": entity(o)} for o in gr.get("outputs") or []]
        gr["question"] = question(gr["group_id"])
    comparison["unmapped"] = [{**x, "entity": entity(x), "question": question(f"{x['path']}:{x['id']}")} for x in comparison.get("unmapped") or []]


def of_work(s: Session, work_key: str) -> list[dict[str, Any]]:
    return [view(s, r) for r in s.execute(select(ReadingRun).where(ReadingRun.work_key == work_key, ReadingRun.status != "duplicate")
                                          .order_by(ReadingRun.created_at.desc())).scalars()]


def recent_jobs(s: Session, limit: int = 30) -> list[Job]:
    """What the reading panel shows after a reload: readings under way, those that need the user, and what
    finished today. Of several jobs of one run the last one counts."""
    since = utcnow() - timedelta(hours=24)
    out, seen = [], set()
    for j in s.execute(select(Job).where(Job.kind == "read_paper").order_by(Job.id.desc()).limit(200)).scalars():
        key = (j.payload or {}).get("run") or (j.payload or {}).get("path")
        if key in seen:
            continue
        seen.add(key)
        run = s.get(ReadingRun, key) if (j.payload or {}).get("run") else None
        if run is not None and run.status == "dismissed":
            continue
        settled = j.status == "done" and (j.result or {}).get("status") in ("done", "needs_review")
        if j.status in ("queued", "running") or not settled or (j.finished_at and j.finished_at > since):
            out.append(j)
        if len(out) >= limit:
            break
    return out


