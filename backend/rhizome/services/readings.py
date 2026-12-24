# SPDX-License-Identifier: Apache-2.0
"""Starting, continuing and showing readings (inference/reader.py) for the interfaces: which files belong
to which paper, one run and one job per paper, and what the user may do with a run that stopped."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import jobs
from ..config import get_settings
from ..db.models import Job, ReadingRun
from ..inference import reading_runs as runs
from ..inference.reader import ReaderError, Upload, prepare

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")
TEXT_FORMATS = (".md", ".markdown", ".txt", ".csv", ".tsv", ".tab")


class ReadingRefused(ValueError):
    """``code`` for the interface; ``status``: 422 for a request that makes no sense, 409 for one that does
    not fit the state of things."""

    def __init__(self, code: str, status: int = 422, **detail: Any):
        super().__init__(code)
        self.code, self.status, self.detail = code, status, detail


def papers_of(manifest: Any, files: list[tuple[str, bytes]]) -> list[tuple[int, list[Upload]]]:
    """(index of the main file, files) per paper. Files are named by their place in the request: names can
    be the same."""
    papers = manifest.get("papers") if isinstance(manifest, dict) else None
    if not isinstance(papers, list) or not papers:
        raise ReadingRefused("bad_manifest")

    def file(i: Any) -> tuple[str, bytes]:
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(files):
            raise ReadingRefused("no_such_file", index=i if isinstance(i, int) else None)
        return files[i]

    out: list[tuple[int, list[Upload]]] = []
    mains: set[int] = set()
    used: set[int] = set()
    for p in papers:
        if not isinstance(p, dict):
            raise ReadingRefused("bad_manifest")
        name, data = file(p.get("main"))
        if p["main"] in mains:
            raise ReadingRefused("main_twice", file=name)
        mains.add(p["main"])
        used.add(p["main"])
        entry = [Upload(name, data)]
        for a in p.get("attachments") or []:
            if not isinstance(a, dict) or a.get("role", "supplement") != "supplement":
                raise ReadingRefused("bad_role")
            aname, adata = file(a.get("file"))
            if a["file"] == p["main"] or adata == data:
                raise ReadingRefused("is_the_paper", file=aname)
            doc = a.get("doc") or f"si{len(entry)}"
            if not isinstance(doc, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", doc):
                raise ReadingRefused("bad_doc", file=aname)
            if doc in {u.doc for u in entry}:
                raise ReadingRefused("doc_taken", file=aname, doc=doc)
            if not adata.startswith(b"%PDF") and not aname.lower().endswith(TEXT_FORMATS):
                raise ReadingRefused("attachment_format", file=aname)
            used.add(a["file"])
            entry.append(Upload(aname, adata, doc, "supplement"))
        out.append((p["main"], entry))
    left = [files[i][0] for i in range(len(files)) if i not in used]
    if left:
        raise ReadingRefused("not_assigned", files=left)
    return out


def start(s: Session, files: list[tuple[str, bytes]], *, mode: str | None = None, force: bool = False, request_id: str | None = None,
          manifest: Any = None) -> dict[str, Any]:
    """One run and job per paper. Without a manifest every PDF is a paper of its own. The same
    ``request_id`` again gives the same jobs."""
    st = get_settings()
    mode = mode or st.reading_mode
    if mode not in runs.MODES:
        raise ReadingRefused("bad_mode")
    if request_id is not None and not _REQUEST_ID.match(request_id):
        raise ReadingRefused("bad_request_id")
    if runs.CALLS[mode] > st.reading_max_calls:
        raise ReadingRefused("budget_calls", 409, needed=runs.CALLS[mode], limit=st.reading_max_calls)
    skipped: list[str] = []
    if manifest is None:
        papers = []
        for i, (name, data) in enumerate(files):
            if data.startswith(b"%PDF"):
                papers.append((i, [Upload(name, data)]))
            else:
                skipped.append(name)
        if not papers:
            raise ReadingRefused("not_pdf", skipped=skipped)
    else:
        papers = papers_of(manifest, files)
        wrong = [u[0].name for _i, u in papers if not u[0].data.startswith(b"%PDF")]
        if wrong:
            raise ReadingRefused("not_pdf", skipped=wrong)
    out = []
    try:
        for i, uploads in papers:
            run = prepare(s, uploads, mode=mode, force=force, request_id=f"{request_id}:{i}" if request_id else None)
            out.append(job_of(s, run) or enqueue(s, run))
    except ReaderError as e:
        raise ReadingRefused(e.code) from e
    return {"jobs": [jobs.job_view(j) for j in out], "skipped": skipped, "mode": mode}


def enqueue(s: Session, run: ReadingRun) -> Job:
    main = run.input_manifest["files"][0]
    return jobs.enqueue(s, "read_paper", {"run": run.run_id, "path": main["path"], "name": main["name"], "mode": run.mode,
                                          "force": bool(run.params.get("force"))})


def job_of(s: Session, run: ReadingRun) -> Job | None:
    """The newest job of a run."""
    return s.execute(select(Job).where(Job.kind == "read_paper", Job.payload["run"].as_string() == run.run_id)
                     .order_by(Job.id.desc()).limit(1)).scalar_one_or_none()


def run_of(s: Session, job: Job) -> ReadingRun | None:
    rid = (job.payload or {}).get("run")
    return s.get(ReadingRun, rid) if rid else None


def read_again(s: Session, job: Job) -> Job:
    """Read a paper the library already has, the same way and with the same files. Asked twice for the
    same reading, it is done once."""
    run = run_of(s, job)
    if run is None or not runs.files_present(run):
        raise ReadingRefused("staged_file_gone", 409)
    fresh = runs.again(s, run, request_id=f"again:{run.run_id}")
    return job_of(s, fresh) or enqueue(s, fresh)


def go_on(s: Session, job: Job, only: str | None = None) -> Job:
    """The rest of a stopped reading; what is finished is not paid for again. ``only``: settle for the one
    reading that succeeded (open or deep)."""
    run = run_of(s, job)
    if run is None or not runs.files_present(run):
        raise ReadingRefused("staged_file_gone", 409)
    if only not in (None, "open", "deep"):
        raise ReadingRefused("bad_mode")
    try:
        runs.go_on(s, run, {"deep": "review"}.get(only or "", only))
    except runs.ReadingStopped as e:
        raise ReadingRefused(e.code, 409) from e
    return enqueue(s, run)


def dismiss(s: Session, job: Job) -> None:
    """The user gives a stopped reading up: its waiting files go. What was written stays in raw/."""
    run = run_of(s, job)
    if run is None:
        raise ReadingRefused("staged_file_gone", 409)
    last = job_of(s, run)
    if last is not None and last.status in ("queued", "running"):
        raise ReadingRefused("not_stopped", 409)
    if run.status not in ("done", "needs_review"):
        run.status = "dismissed"
        s.flush()
    runs.drop_files(s, run)


def options() -> dict[str, Any]:
    """What the interface shows before anything is sent."""
    st = get_settings()
    return {"mode": st.reading_mode, "modes": [{"mode": m, "steps": list(runs.STEPS[m]), "calls": runs.CALLS[m]} for m in runs.MODES],
            "budget": {"max_calls": st.reading_max_calls, "max_tokens": st.reading_max_tokens}}
