# SPDX-License-Identifier: Apache-2.0
"""Read a new paper with the API: identify it, check the library for it, read it, export RXF, validate,
ingest.

This is the one place where paper text leaves the machine for more than a narrow judgement, so it is
opt-in twice: the Anthropic backend must be selected and a key stored, and every reading is started by
the user for named files. Four modes:

  legacy  one conversation: identification, the user's own deep-review prompt (deep-review-v2), RXF v1
  open    an open reading that is told nothing about the library, then RXF v2 (light)
  deep    deep-review-v3, then RXF v2 (deep)
  dual    both readings, each without knowledge of the other; a comparison against the paper; RXF v2

Each request is a stage of a run (reading_runs.py): fixed inputs, its answer kept in raw/ before it is
used, its cost counted, never sent twice without the user's word. What each stage is sent is built in
contexts.py; that every note is accounted for is checked in reconcile.py. The YAML is validated like any
inbox file and sent back once with the error report; the ingest is the ordinary one, and reports, notes
and the comparison stay with exactly the export they were written for."""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import Entity, Extraction, ReadingRun
from ..text import sha256
from . import contexts, prompts, reconcile
from . import reading_runs as runs
from .agent import FALLBACK_BETA
from .reading_runs import ReadingStopped

log = logging.getLogger(__name__)

STEPS = runs.STEPS["legacy"]
PROMPT_VERSION = "deep-review-v2"  # the user's review prompt, rhizome/data/deep-review-v2.md
VERSIONS = {"open": "open-reading-v1", "review": "deep-review-v3", "reconcile": "reconcile-v1"}
MAX_OUTPUT = 16000
LONG_OUTPUT = 32000  # streamed; thinking counts towards it
# A request may be 32 MB; an inline PDF is base64 (4/3 of its size) plus the prompts, so files above
# this go through the Files API instead (one upload, referenced by id, deleted when the read ends).
INLINE_PDF_BYTES = 22 * 1024 * 1024
REPAIR_ROUNDS = 1
RETRIES = 2  # after an answer that says the request was not processed (rate limit, overload)
MAX_WAIT = 60.0
IMAGE_TOKENS = 1600  # a PDF page is sent as an image too
OF_THIS_PAPER = ("refusal", "truncated", "empty")  # failures that say nothing about the next request


class ReaderUnavailable(RuntimeError):
    """The feature cannot run here; ``code`` says why (settings page wording keys off it)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ReaderError(RuntimeError):
    """The API refused or failed; the message never contains the key."""

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


def availability() -> dict[str, Any]:
    """Whether a read can start now: the Anthropic backend selected, the package present, a key."""
    from ..config import get_settings
    from ..secrets import get_secret
    from .anthropic_api import available

    st = get_settings()
    if st.inference_backend != "anthropic":
        return {"enabled": False, "reason": "backend"}
    if not available():
        return {"enabled": False, "reason": "sdk_missing"}
    if not get_secret("anthropic_api_key"):
        return {"enabled": False, "reason": "no_key"}
    return {"enabled": True, "reason": None, "model": st.anthropic_model}


def own_client() -> Any:
    """No retries inside the SDK: every attempt counts against the limit and is recorded."""
    import anthropic

    from ..secrets import get_secret

    return anthropic.Anthropic(api_key=get_secret("anthropic_api_key"), max_retries=0, timeout=600.0)


def slug_of(filename: str) -> str:
    stem = re.sub(r"\.pdf$", "", filename, flags=re.I)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._") or "paper"
    return stem[:80]


def _text(resp: Any) -> str:
    return "".join(b.text for b in getattr(resp, "content", []) if getattr(b, "type", None) == "text")


def _strip_fence(text: str) -> str:
    m = re.search(r"```(?:ya?ml)?\s*\n(.*?)\n```", text, flags=re.S)
    return (m.group(1) if m else text).strip() + "\n"


def find_existing(s: Session, ident: dict[str, Any]) -> Entity | None:
    """The work this paper already is in the library, by DOI, arXiv id or title."""
    from ..external.ids import normalize_doi
    from ..pipeline.graph import Graph
    from ..text import norm

    g = Graph(s)
    dois = []
    if ident.get("doi"):
        dois.append(normalize_doi(str(ident["doi"])))
    if ident.get("arxiv_id"):
        dois.append(normalize_doi(f"10.48550/arXiv.{str(ident['arxiv_id']).strip()}"))
    for d in dois:
        if not d:
            continue
        hit = g.by_key(f"work:doi:{d}") or g.by_alias("work", d) or g.by_external_id("work", d)
        if hit is not None:
            return hit
    title = (ident.get("title") or "").strip()
    if title:
        hit = g.by_alias("work", title)
        if hit is not None:
            return hit
        want = norm(title)
        if want:
            for w in s.execute(select(Entity).where(Entity.type == "work", Entity.status != "rejected")).scalars():
                if norm(w.canonical_name) == want:
                    return w
    return None


# ---- starting ----------------------------------------------------------------------------------

@dataclass
class Upload:
    """A file the user chose: ``doc`` main or the name it is cited by (si1)."""

    name: str
    data: bytes
    doc: str = "main"
    role: str = "main"


def prepare(s: Session, files: list[Upload], *, mode: str | None = None, request_id: str | None = None, force: bool = False,
            model: str | None = None, lang: str | None = None, today: date | None = None) -> ReadingRun:
    """Copies of the files in the library's folder and the run that will read them. Nothing is sent."""
    from ..config import get_settings, ui_language
    from ..pipeline.ingest import MAX_PDF_BYTES

    st = get_settings()
    main = files[0]
    if not main.data.startswith(b"%PDF"):
        raise ReaderError("not a PDF", "not_pdf")
    if any(len(f.data) > MAX_PDF_BYTES for f in files):
        raise ReaderError("PDF too large", "too_large")
    if request_id:
        run = s.execute(select(ReadingRun).where(ReadingRun.request_id == request_id)).scalar_one_or_none()
        if run is not None:
            return run
    where = runs.folder(uuid.uuid4().hex[:12])
    where.mkdir(parents=True, exist_ok=True)
    entries = []
    for f in files:
        ext = ".pdf" if f.data.startswith(b"%PDF") else re.sub(r"[^a-z0-9.]", "", ("." + f.name.rsplit(".", 1)[-1].lower())[:6])
        path = where / f"{f.doc}{ext}"
        path.write_bytes(f.data)
        entries.append(runs.file_entry(path, f.name, f.data, f.doc, f.role))
    return runs.start(s, mode=mode or st.reading_mode, files=entries, model=model or st.anthropic_model, lang=lang or ui_language(),
                      request_id=request_id, force=force, today=(today or date.today()).isoformat())


def read_paper(s: Session, pdf: bytes, filename: str, *, force: bool = False, client: Any = None,
               model: str | None = None, lang: str | None = None, today: date | None = None,
               progress: Callable[[str], None] | None = None, mode: str = "legacy", attachments: list[Upload] | None = None,
               request_id: str | None = None) -> dict[str, Any]:
    """Read one PDF now. Returns ``{"status": ...}``: duplicate, done, invalid, needs_review, partial or
    unknown_outcome; raises ReaderUnavailable / ReaderError. ``client`` and ``model`` are for tests and
    the CLI."""
    run = prepare(s, [Upload(filename, pdf), *(attachments or [])], mode=mode, request_id=request_id, force=force, model=model,
                  lang=lang, today=today)
    return read_run(s, run, client=client, progress=progress)


def read_run(s: Session, run: ReadingRun, *, client: Any = None, progress: Callable[[str], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Start a run, or go on with it: finished stages are taken from raw/, only the rest is sent. A file
    up to INLINE_PDF_BYTES travels inline; bigger ones are uploaded once with the Files API, referenced
    by id, and deleted when the read ends however it ends."""
    if run.result and run.status not in ("queued", "running"):  # it ended before the job could say so
        if run.status == "failed":
            raise ReaderError(str(run.error_code), str(run.error_code))
        return dict(run.result)
    try:
        files = runs.files_of(run)
    except ReadingStopped as e:
        runs.close(s, run, "failed", code=e.code)
        raise ReaderError(f"{e.code}: {e}", e.code) from e
    if client is None:
        avail = availability()
        if not avail["enabled"]:
            raise ReaderUnavailable(avail["reason"])
        client = own_client()
    s.commit()
    reading = _Reading(s, run, files, client, progress or (lambda _s: None), cancelled or (lambda: False))
    try:
        out = reading.legacy() if run.mode == "legacy" else reading.go()
    except ReadingStopped as e:
        s.rollback()
        finished = [x for x in ("open", "review") if runs.done(s, run, x) is not None]
        status = e.code if e.code in ("unknown_outcome", "cancelled") else "partial" if finished else "failed"
        out = {"status": status, "run_id": run.run_id, "mode": run.mode, "error_code": e.code, "finished": finished,
               "paper": reading.ident, "usage": runs.spent(s, run), "model": reading.model}
        runs.close(s, run, status, code=e.code[:32], result=out)
        if status == "failed":
            raise ReaderError(str(e), e.code) from e
        return out
    except Exception:
        s.rollback()
        runs.close(s, run, "failed", code="error")
        raise
    finally:
        reading.clean_up()
    if out["status"] in ("done", "needs_review"):
        runs.drop_files(s, run)
    return out


# ---- one run ---------------------------------------------------------------------------------------

@dataclass
class Answer:
    text: str
    content: Any  # as the conversation goes on with it


class Requests:
    """The requests of one run: counted, kept, never sent twice (also those of inference/reread.py)."""

    s: Session
    run: ReadingRun
    client: Any
    cancelled: Callable[[], bool]
    model: str
    shas: list[Any]  # what the run reads, by hash: part of every request's identity

    def _size(self) -> float:
        """Tokens that go along with every request beyond its words."""
        return 0.0

    def ask(self, stage: str, messages: Callable[[], list[dict[str, Any]]], *, inputs: dict[str, Any], effort: str, max_tokens: int,
            system: Any, schema: dict[str, Any] | None = None, stream: bool = True) -> Answer:
        """One stage: its stored answer when these inputs were answered before, else one request."""
        from ..pipeline.chunking import tokens

        digest = runs.input_hash(stage=stage, model=self.model, files=self.shas, **inputs)
        known = runs.done(self.s, self.run, stage, digest)
        if known is not None:
            return Answer(known, [{"type": "text", "text": known}])
        msgs = messages()
        size = tokens(_words(system, msgs)) + self._size()
        config: dict[str, Any] = {"effort": effort, **({"format": {"type": "json_schema", "schema": schema}} if schema else {})}
        tries = 0
        while True:
            if self.cancelled():
                raise ReadingStopped("cancelled")
            self._afford(size + max_tokens)
            st = runs.begin(self.s, self.run, stage, digest)
            try:
                resp = _send(self.client, stream, model=self.model, max_tokens=max_tokens, system=system, messages=msgs, output_config=config)
            except _Failure as e:
                runs.end(self.s, self.run, st, status="unknown_outcome" if e.code == "unknown_outcome" else "failed", code=e.code,
                         request_id=e.request_id)
                if e.again and tries < RETRIES:
                    tries += 1
                    time.sleep(min(MAX_WAIT, e.wait or 5.0 * tries))
                    continue
                raise ReadingStopped(e.code, str(e)) from e
            except BaseException:
                runs.end(self.s, self.run, st, status="unknown_outcome", code="interrupted")
                raise
            text = _text(resp).strip()
            cost, rid = _usage(resp), getattr(resp, "_request_id", None)
            code = {"end_turn": None if text else "empty", "stop_sequence": None if text else "empty", "refusal": "refusal",
                    "max_tokens": "truncated", "model_context_window_exceeded": "truncated"}.get(resp.stop_reason or "", "bad_answer")
            if code:  # an answer cut short is not used even when it can be read
                runs.end(self.s, self.run, st, status="failed", code=code, usage=cost, request_id=rid)
                if code == "bad_answer" and tries < 1:
                    tries += 1
                    continue
                raise ReadingStopped(code, code if code == "refusal" else f"{stage} {code}")
            runs.end(self.s, self.run, st, text=text, usage=cost, request_id=rid)
            return Answer(text, resp.content)

    def _afford(self, size: float) -> None:
        used, limit = runs.spent(self.s, self.run), self.run.budget
        if used["calls"] + 1 > limit["max_calls"]:
            raise ReadingStopped("budget_calls", f"{used['calls']} of {limit['max_calls']} requests used")
        have = used["input"] + used["output"] + used["cache_read"] + used["cache_write"]
        if have + size > limit["max_tokens"]:
            raise ReadingStopped("budget_tokens", f"{have} of {limit['max_tokens']} tokens used, about {int(size)} more needed")


@dataclass
class _Reading(Requests):
    s: Session
    run: ReadingRun
    files: list[tuple[dict[str, Any], bytes]]
    client: Any
    step: Callable[[str], None]
    cancelled: Callable[[], bool]
    ident: dict[str, Any] | None = None
    _uploaded: list[str] = field(default_factory=list)
    _sources: list[tuple[str, dict[str, Any]]] | None = None
    _texts: reconcile.Texts | None = None

    def __post_init__(self) -> None:
        p = self.run.params
        self.model, self.lang, self.force = p["model"], p["lang"], bool(p.get("force"))
        self.pdf = self.files[0][1]
        self.slug = slug_of(self.files[0][0]["name"])
        self.shas = [[f["doc"], f["sha"]] for f, _d in self.files]

    # ---- the files ----

    @property
    def sources(self) -> list[tuple[str, dict[str, Any]]]:
        """Made when the first request needs them: a run that only finishes its last step uploads nothing."""
        if self._sources is None:
            pdfs = sum(len(d) for _f, d in self.files if d.startswith(b"%PDF"))
            out = []
            for f, data in self.files:
                if not data.startswith(b"%PDF"):
                    source: dict[str, Any] = {"type": "text", "media_type": "text/plain", "data": _decode(data)}
                elif pdfs > INLINE_PDF_BYTES:
                    self._uploaded.append(_upload(self.client, data, f"{f['doc']}.pdf" if self.run.mode != "legacy" else f["name"]))
                    source = {"type": "file", "file_id": self._uploaded[-1]}
                else:
                    source = {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(data).decode("ascii")}
                out.append((f["doc"], source))
            self._sources = out
        return self._sources

    def clean_up(self) -> None:
        for file_id in self._uploaded:
            _delete_quietly(self.client, file_id)

    @property
    def texts(self) -> reconcile.Texts:
        """The words of the files, read here, to check places against."""
        if self._texts is None:
            from ..pipeline.pdf import read_pages

            self._texts = reconcile.Texts({f["doc"]: read_pages(d).pages if d.startswith(b"%PDF") else [_decode(d)] for f, d in self.files})
        return self._texts

    def _size(self) -> float:
        from ..pipeline.chunking import tokens

        total = 0.0
        for f, data in self.files:
            pages = self.texts.pages[f["doc"]]
            total += sum(tokens(p) for p in pages) + (IMAGE_TOKENS * len(pages) if data.startswith(b"%PDF") else 0)
            if not pages:
                total += len(data) / 20  # not readable here: a rough guess from its size
        return total

    # ---- what all modes share ----

    def known_already(self, answer: str) -> dict[str, Any] | None:
        try:
            self.ident = json.loads(answer)
        except json.JSONDecodeError:
            self.ident = None
        if not isinstance(self.ident, dict):
            self.ident = None
            runs.refuse(self.s, self.run, "identify", "bad_answer")
            raise ReadingStopped("bad_answer", "unparseable identification")
        self.step("dedupe")
        existing = find_existing(self.s, self.ident)
        if existing is None or self.force:
            return None
        self.run.work_key = existing.key
        out = {**self.outcome("duplicate"), "work": {"id": existing.id, "key": existing.key, "name": existing.canonical_name}}
        runs.close(self.s, self.run, "duplicate", result=out)
        return out

    def outcome(self, status: str) -> dict[str, Any]:
        return {"status": status, "run_id": self.run.run_id, "mode": self.run.mode, "paper": self.ident,
                "usage": runs.spent(self.s, self.run), "model": self.model, "transport": "file" if self._uploaded else "inline"}

    def store(self, yaml_text: str, reports: list[tuple[str, str, str]], groups: list[dict[str, Any]], unmapped: list[dict[str, str]],
              comparison: dict[str, Any] | None, versions: dict[str, str]) -> dict[str, Any]:
        """Export, reports, attachments, open questions and the end of the run, in one transaction: after a
        crash all of it is there or none."""
        from .. import jobs
        from ..pipeline.graph import Graph
        from ..pipeline.ingest import ingest_text
        from ..services import documents

        self.step("ingest")
        s, run = self.s, self.run
        run.prompt_versions = versions
        sha = runs.keep(s, comparison, f"{self.slug}.comparison.json") if comparison else None
        reader = {"model": self.model, "prompt_version": versions.get("review") or versions.get("open"), "usage": runs.spent(s, run),
                  "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "run_id": run.run_id, "mode": run.mode, **({"comparison_sha": sha} if sha else {})}
        report = next((text for role, _n, text in reports if role == "report"), None)
        not_attached: list[dict[str, str]] = []
        extra = {"reader": reader, **({"report_sha": sha256(report.encode("utf-8"))} if report else {})}
        out = ingest_text(s, yaml_text, f"{self.slug}.yaml", self.pdf, extra=extra)
        if not out.ok:
            s.rollback()
            runs.refuse(s, run, "export", "invalid")
            done = {**self.outcome("invalid"), "errors": out.report}
            runs.close(s, run, "invalid", code="invalid", result=done)
            return done
        ex = s.get(Extraction, out.extraction_id) if out.extraction_id is not None else None
        g = Graph(s)
        work = g.by_key(ex.work_key) if ex is not None and ex.work_key else None
        if ex is not None and work is not None:
            for role, name, text in reports:
                link = documents.attach(s, work, text.encode("utf-8"), role=role, name=name, extraction=ex, run_id=run.run_id)
                documents.index_link(s, link)
            for f, data in self.files[1:]:
                have = {d["doc"]: d["sha256"] for d in documents.documents_of(s, work.key)}
                free = f["doc"] if have.get(f["doc"], f["sha"]) == f["sha"] else None
                try:
                    documents.attach(s, work, data, role=f["role"], name=f["name"], doc=free, run_id=run.run_id)
                except documents.DocumentError as e:  # the reading itself is good; the file can be added by hand
                    not_attached.append({"file": f["name"], "code": e.code})
            if len(self.files) > 1:
                jobs.enqueue(s, "index_documents", {})
        queued = queue_open_points(g, ex, run, groups, unmapped) if ex is not None else 0
        run.work_key, run.output_extraction_id = out.work_key, out.extraction_id
        done = {**self.outcome("needs_review" if queued else "done"), "ingest": out.to_dict(),
                "work": {"id": out.work_id, "key": out.work_key}, **({"review_items": queued} if queued else {}),
                **({"comparison_sha": sha} if sha else {}), **({"not_attached": not_attached} if not_attached else {})}
        runs.close(s, run, done["status"], result=done)
        return done

    # ---- legacy ----

    def legacy(self) -> dict[str, Any]:
        from ..rxf.guide import instructions
        from ..rxf.loader import error_report, load_rxf
        from ..services.vocab import export_vocab

        language = contexts.language_of(self.lang)
        rules = instructions(self.lang) + "\n\nThe library vocabulary (rhizome-vocab.yaml):\n\n" + export_vocab(self.s)
        system = [
            {"type": "text", "text": prompts.READER_SYSTEM.format(language=prompts.LANGUAGE_NAME[language])},
            {"type": "text", "text": "The RXF export instructions the user's chat Project holds (follow them when asked to export):\n\n" + rules,
             "cache_control": {"type": "ephemeral"}},
        ]
        history: list[dict[str, Any]] = []

        def turn(text: str, answer: Answer | None = None) -> Callable[[], list[dict[str, Any]]]:
            """The conversation so far with this as the next thing said."""
            if answer is not None:
                history.append({"role": "assistant", "content": answer.content})
            history.append({"role": "user", "content": text})

            def build() -> list[dict[str, Any]]:
                block = {"type": "document", "source": self.sources[0][1], "title": self.files[0][0]["name"],
                         "cache_control": {"type": "ephemeral"}}
                return [{"role": "user", "content": [block, {"type": "text", "text": history[0]["content"]}]}, *history[1:]]

            return build

        self.step("identify")
        first = self.ask("identify", turn(prompts.READER_IDENTIFY), inputs={"prompt": "identify-1"}, effort="low", max_tokens=1024,
                         system=system, schema=prompts.READER_IDENTITY_SCHEMA, stream=False)
        duplicate = self.known_already(first.text)
        if duplicate:
            return duplicate
        self.step("review")
        report = self.ask("review", turn(prompts.review_prompt(), first), inputs={"prompt": PROMPT_VERSION, "lang": language}, effort="high",
                          max_tokens=MAX_OUTPUT, system=system, stream=False)
        said: Answer = report
        text = prompts.READER_EXPORT.format(today=self.run.params["today"], language=language, prompt_version=PROMPT_VERSION)
        yaml_text, res = "", None
        for attempt in range(REPAIR_ROUNDS + 1):
            self.step("export")
            said = self.ask("export", turn(text, said), effort="medium", max_tokens=MAX_OUTPUT, system=system, stream=False,
                            inputs={"report": sha256(report.text.encode()), "rules": sha256(rules.encode()), "ask": sha256(text.encode())})
            yaml_text = _strip_fence(said.text)
            self.step("validate")
            res = load_rxf(yaml_text)
            if res.ok or attempt == REPAIR_ROUNDS:
                break
            text = prompts.READER_REPAIR.format(report=error_report(f"{self.slug}.yaml", res.problems))
        assert res is not None
        if not res.ok:
            runs.refuse(self.s, self.run, "export", "invalid")
            out = {**self.outcome("invalid"), "report": report.text, "rxf": yaml_text,
                   "errors": error_report(f"{self.slug}.yaml", res.problems)}
            runs.close(self.s, self.run, "invalid", code="invalid", result=out)
            return out
        out = self.store(yaml_text, [("report", f"{self.slug}.md", report.text)], [], [], None, {"review": PROMPT_VERSION})
        return {**out, "report": report.text, "rxf": yaml_text} if out["status"] == "invalid" else out

    # ---- open, deep, dual ----

    def go(self) -> dict[str, Any]:
        system = contexts.system(self.lang)
        language = contexts.language_of(self.lang)
        self.step("identify")
        ident = self.ask("identify", lambda: contexts.identify(self.sources), inputs={"prompt": "identify-1"}, effort="low", max_tokens=4096,
                         system=system, schema=prompts.READER_IDENTITY_SCHEMA)
        duplicate = self.known_already(ident.text)
        if duplicate:
            return duplicate

        only = self.run.params.get("only")
        wanted = [only] if only else {"open": ["open"], "deep": ["review"], "dual": ["open", "review"]}[self.run.mode]
        ask_for = {"open": contexts.open_reading, "review": contexts.deep_review}
        answers: dict[str, Answer] = {}
        failed: ReadingStopped | None = None
        for stage in wanted:
            build = ask_for[stage]
            self.step(stage)
            prompt = prompts.template(VERSIONS[stage], language)
            try:
                answers[stage] = self.ask(stage, lambda build=build: build(self.sources, self.lang), system=system, effort="high",
                                          max_tokens=LONG_OUTPUT, inputs={"prompt": sha256(prompt.encode())})
            except ReadingStopped as e:
                if e.code not in OF_THIS_PAPER:
                    raise
                failed = failed or e  # the other reading does not depend on this one
        if failed is not None:
            raise failed

        opened = reconcile.open_notes(answers["open"].text) if "open" in answers else None
        reviewed = reconcile.report_notes(answers["review"].text) if "review" in answers else None
        notes = [*(opened["items"] if opened else []), *(reviewed["items"] if reviewed else [])]
        groups: list[dict[str, Any]] = []
        not_covered: list[str] = []
        talk: Callable[[str], list[dict[str, Any]]]
        if opened and reviewed:
            groups, not_covered, talk = self.compare(notes, system)
        elif opened:
            groups = reconcile.settle(reconcile.alone(notes), notes)
            talk = lambda text: contexts.then(contexts.open_reading(self.sources, self.lang), answers["open"].content, text)  # noqa: E731
        else:
            talk = lambda text: contexts.then(contexts.deep_review(self.sources, self.lang), answers["review"].content, text)  # noqa: E731
        reconcile.check_places(groups, self.texts)

        yaml_text, unmapped, problems = self.export(talk, groups if opened else None, notes, system, "deep" if reviewed else "light")
        if yaml_text is None:
            runs.refuse(self.s, self.run, "export", "invalid")
            out = {**self.outcome("invalid"), "errors": problems}
            runs.close(self.s, self.run, "invalid", code="invalid", result=out)
            return out
        versions = {x: VERSIONS[x] for x in (*answers, *(["reconcile"] if opened and reviewed else []))}
        comparison = None
        if opened:
            reconcile.finish(groups)
            comparison = {"version": 1, "run_id": self.run.run_id, "mode": self.run.mode, "only": only, "groups": groups, "unmapped": unmapped,
                          "not_covered": not_covered, "notes": {x["id"]: x for x in notes},
                          "coverage": {"open": opened["coverage"], "deep": reviewed["coverage"] if reviewed else None},
                          "open_ends": reviewed["open_ends"] if reviewed else [],
                          "unreadable": [d for d in self.texts.pages if not self.texts.readable(d)]}
        reports = [("open_notes", f"{self.slug}.open.md", answers["open"].text)] if opened else []
        if reviewed:
            reports.append(("report", f"{self.slug}.md", answers["review"].text))
        return self.store(yaml_text, reports, groups, unmapped, comparison, versions)

    def compare(self, notes: list[dict[str, Any]], system: Any) -> tuple[list[dict[str, Any]], list[str], Callable[[str], list[dict[str, Any]]]]:
        """Both sets of notes against each other and the paper, in a context of its own."""
        self.step("reconcile")
        prompt = sha256(contexts.reconcile([], [], self.lang)[0]["content"][-1]["text"].encode())
        parts = reconcile.batches(notes)
        proposed: list[dict[str, Any]] = []
        gaps: list[str] = []
        last: Any = None
        for part in parts:
            shown = reconcile.for_model(part)
            answer, problems = None, []
            for attempt in range(REPAIR_ROUNDS + 1):
                def build(answer=answer, problems=problems, shown=shown):
                    first = contexts.reconcile(self.sources, shown, self.lang)
                    return first if answer is None else contexts.then(first, answer.content, prompts.RECONCILE_REPAIR.format(
                        problems="\n".join(f"- {p}" for p in problems)))

                before = answer
                answer = self.ask("reconcile", build, system=system, effort="high", max_tokens=LONG_OUTPUT, schema=prompts.GROUP_SCHEMA,
                                  inputs={"prompt": prompt, "notes": shown, "problems": problems})
                try:
                    found = json.loads(answer.text)
                    groups = [gr for gr in found.get("groups", []) if isinstance(gr, dict)]
                except (json.JSONDecodeError, AttributeError):
                    found, groups = {}, []
                problems = reconcile.group_problems(groups, part)
                if not problems or attempt == REPAIR_ROUNDS:
                    break
            proposed += groups
            gaps += [str(x) for x in found.get("not_covered", [])]
            last = (shown, before, answer)
        if len(parts) > 1:
            gaps.append(f"The notes were compared in {len(parts)} parts; notes in different parts were not compared with each other.")

        def talk(text: str) -> list[dict[str, Any]]:
            if len(parts) == 1 and last[1] is None:
                return contexts.then(contexts.reconcile(self.sources, last[0], self.lang), last[2].content, text)
            return contexts.fresh(self.sources, text)

        return reconcile.settle(proposed, notes), gaps, talk

    def export(self, talk: Callable[[str], list[dict[str, Any]]], groups: list[dict[str, Any]] | None, notes: list[dict[str, Any]], system: Any,
               depth: str) -> tuple[str | None, list[dict[str, str]], str]:
        """The RXF file, checked by the validator and against the groups, corrected once. What is still not
        accounted for then goes to the user; a file that does not validate is not used."""
        from ..rxf.guide import instructions
        from ..rxf.loader import ValidationProblem, error_report, load_rxf
        from ..services.vocab import export_vocab

        rules, vocabulary = instructions(self.lang, version=2), export_vocab(self.s)
        entries = reconcile.entries_for(groups, {x["id"]: x for x in notes}) if groups is not None else None
        first = contexts.export_request(lang=self.lang, today=self.run.params["today"], depth=depth, instructions=rules, vocabulary=vocabulary,
                                        prompt_version=VERSIONS["review"] if depth == "deep" else VERSIONS["open"], entries=entries)
        said: list[tuple[Answer, str]] = []
        unmapped: list[dict[str, str]] = []
        for attempt in range(REPAIR_ROUNDS + 1):
            def build(said=tuple(said)):
                msgs = talk(first)
                for answer, reply in said:
                    msgs = contexts.then(msgs, answer.content, reply)
                return msgs

            self.step("export")
            answer = self.ask("export", build, system=system, effort="medium", max_tokens=LONG_OUTPUT,
                              inputs={"ask": sha256(first.encode()), "corrections": [r for _a, r in said]})
            self.step("validate")
            yaml_text, mapping = _blocks(answer.text)
            res = load_rxf(yaml_text)
            problems = list(res.problems)
            if res.ok and res.doc is not None:
                if res.doc.rxf_version != 2:
                    problems.append(ValidationProblem("rxf_version", "must be 2", "other", "rxf_version"))
                problems += user_items(res.doc)
            report = error_report(f"{self.slug}.yaml", problems, version=2) if problems else ""
            missing: list[str] = []
            if not problems and groups is not None:
                missing, unmapped = reconcile.output_problems(groups, mapping, res.doc)
            if not problems and not missing:
                return yaml_text, unmapped, ""
            if attempt == REPAIR_ROUNDS:
                return (None, [], report) if problems else (yaml_text, unmapped, "")
            said.append((answer, prompts.EXPORT_REPAIR.format(report="\n".join([report, *(f"- {m}" for m in missing)]).strip())))
        raise AssertionError("unreachable")


# ---- after the export ------------------------------------------------------------------------------

def user_items(doc: Any) -> list[Any]:
    """Nobody talked with the model: whatever it says is the user's is made up."""
    from ..rxf.loader import ValidationProblem

    out = [ValidationProblem(f"user_insights[{i}]", "nobody discussed this paper: leave user_insights out", "other", "user_insights")
           for i in range(len(doc.user_insights))]
    for (path, _id), item in reconcile.items_in(doc).items():
        named = {"origin": getattr(item, "origin", None), "interpretation_origin": getattr(item, "interpretation_origin", None),
                 **(getattr(item, "field_origins", None) or {})}
        out += [ValidationProblem(f"{path} {_id} · {k}", "nobody discussed this paper: the origin is paper or model", "other", k)
                for k, v in named.items() if v == "user"]
    return out


def queue_open_points(g: Any, ex: Extraction, run: ReadingRun, groups: list[dict[str, Any]], unmapped: list[dict[str, str]]) -> int:
    """What the reading could not settle, one question each: notes in conflict, places that were not
    found, notes missing from the export, items of the export that come from no note."""
    keys = (ex.meta or {}).get("item_keys") or {}
    items = reconcile.paths_by_id(ex.output)
    source = runs.done(g.s, run, "open"), runs.done(g.s, run, "review")
    notes = {x["id"]: x for text, parse in zip(source, (reconcile.open_notes, reconcile.report_notes)) if text for x in parse(text)["items"]}
    n = 0
    for gr in groups:
        if not gr.get("review_required"):
            continue
        entities = [{"key": keys[p], "path": p} for o in gr["outputs"] if (p := items.get((o["path"], o["id"]))) and keys.get(p)]
        g.queue("evidence_review", {
            "work": ex.work_key, "run": run.run_id, "extraction_id": ex.id, "group": gr["group_id"], "verdict": gr["verdict"],
            "coverage": gr["coverage"], "reasons": gr["reasons"], "statement": gr["statement"], "basis": gr["basis"],
            "source_refs": gr["source_refs"], "entities": entities,
            "notes": [{k: notes[x].get(k) for k in ("id", "text", "locator", "context", "interpretation") if notes[x].get(k)} for x in gr["inputs"]],
        }, dedupe=f"evidence:{run.run_id}:{gr['group_id']}", score=0.9 if gr["verdict"] == "conflict" else 0.6)
        n += 1
    for x in unmapped:
        p = items.get((x["path"], x["id"]))
        found = g.by_key(keys[p]) if p and keys.get(p) else None
        if found is None:
            continue
        g.queue("evidence_review", {"work": ex.work_key, "run": run.run_id, "extraction_id": ex.id, "group": f"{x['path']}:{x['id']}",
                                    "verdict": "kept", "coverage": None, "reasons": ["no_source"], "statement": found.canonical_name, "basis": "",
                                    "source_refs": [], "notes": [], "entities": [{"key": found.key, "path": p}]},
                dedupe=f"evidence:{run.run_id}:{x['path']}:{x['id']}", score=0.7)
        n += 1
    return n


# ---- talking to the API ------------------------------------------------------------------------------

class _Failure(RuntimeError):
    """A request without a usable answer. ``again``: it was certainly not processed, so sending it once
    more costs nothing twice."""

    def __init__(self, code: str, message: str, again: bool = False, wait: float | None = None, request_id: str | None = None):
        super().__init__(message)
        self.code, self.again, self.wait, self.request_id = code, again, wait, request_id


def _send(client: Any, stream: bool, **kw: Any) -> Any:
    import anthropic

    api = client.beta.messages
    try:
        if not stream:
            return api.create(betas=[FALLBACK_BETA], fallbacks="default", **kw)
        with api.stream(betas=[FALLBACK_BETA], fallbacks="default", **kw) as got:
            resp = got.get_final_message()
        if resp.stop_reason is None:  # the stream ended early without an error: this is only the beginning of the answer
            raise _Failure("unknown_outcome", "the answer broke off")
        return resp
    except anthropic.APIConnectionError as e:
        sent = type(e.__cause__).__name__ not in ("ConnectError", "ConnectTimeout", "ProxyError", "UnsupportedProtocol")
        raise _Failure("unknown_outcome" if sent else "connection", _said(e), again=not sent) from e
    except anthropic.APIStatusError as e:
        code = {401: "auth", 403: "permission", 404: "model_not_found", 413: "too_large", 429: "rate_limit"}.get(
            e.status_code, "server" if e.status_code >= 500 else "bad_request")
        raise _Failure(code, _said(e), again=code in ("rate_limit", "server"), wait=_retry_after(e), request_id=getattr(e, "request_id", None)) from e
    except Exception as e:
        if any(c.__module__.split(".")[0] in ("httpx", "httpx2", "httpcore") for c in type(e).__mro__):  # cut off while streaming
            raise _Failure("unknown_outcome", f"{type(e).__name__}") from e
        raise


def _said(e: Any) -> str:
    return f"{type(e).__name__}: {getattr(e, 'message', None) or e}"[:300]


def _retry_after(e: Any) -> float | None:
    try:
        return float(e.response.headers.get("retry-after"))
    except (AttributeError, TypeError, ValueError):
        return None


def _usage(resp: Any) -> dict[str, int]:
    u = getattr(resp, "usage", None)
    return {"input": getattr(u, "input_tokens", 0) or 0, "output": getattr(u, "output_tokens", 0) or 0,
            "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0, "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}


def _words(system: Any, messages: list[dict[str, Any]]) -> str:
    """The text of a request without its files."""
    out = [b["text"] for b in system]
    for m in messages:
        c = m["content"]
        out += [c] if isinstance(c, str) else [t for b in c if isinstance(t := (b.get("text") if isinstance(b, dict) else getattr(b, "text", None)), str)]
    return "\n".join(out)


def _decode(data: bytes) -> str:
    from ..services.documents import _decode as decode

    return decode(data) or ""


def _blocks(text: str) -> tuple[str, Any]:
    """The YAML block and, if there is one, the JSON block after it."""
    m = re.search(r"```json\s*\n(.*?)\n\s*```", text, flags=re.S)
    try:
        mapping = json.loads(m[1]) if m else None
    except json.JSONDecodeError:
        mapping = None
    return _strip_fence(text[:m.start()] if m else text), mapping


def _upload(client: Any, pdf: bytes, filename: str) -> str:
    import anthropic

    try:
        return client.files.upload(file=(filename, pdf, "application/pdf")).id
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        raise ReadingStopped("upload", f"upload: {_said(e)}") from e


def _delete_quietly(client: Any, file_id: str) -> None:
    try:
        client.files.delete(file_id)
    except Exception as e:  # the read is done either way; a leftover file only costs storage
        log.warning("could not delete uploaded file %s: %s", file_id, type(e).__name__)
