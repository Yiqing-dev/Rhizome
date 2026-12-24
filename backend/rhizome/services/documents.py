# SPDX-License-Identifier: Apache-2.0
"""Files that belong to a paper: its PDF, supplements, reading reports.

The bytes are kept once in raw/ (L0). ``document_link`` says which paper a file belongs to and as
what; the same file can belong to several papers. Every link is also written next to the file as an
immutable ``*.links.json`` record, so raw/ alone can restore it (``rhz recover --from-raw``). The text
is cut into passages (pipeline/chunking.py) and joins the evidence index; a file that cannot be
read keeps its link, with the reason."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Callable, Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import rawstore
from ..db.models import KV, ChunkEmbedding, DocumentChunk, DocumentLink, Entity, Extraction, RawObject, utcnow
from ..db.session import has_fts
from ..pipeline import chunking, pdf
from ..pipeline import evidence_index as ix
from ..pipeline.graph import Graph, index_model

log = logging.getLogger(__name__)

ROLES = ("main", "supplement", "report", "open_notes", "comparison")
KIND_OF_ROLE = {"main": "source", "supplement": "supplement", "report": "report", "open_notes": "report", "comparison": "report"}
BOUND_TO_EXPORT = ("report", "open_notes", "comparison")  # gone when the export they were written with is withdrawn
MIME = {"pdf": "application/pdf", "report": "text/markdown", "text": "text/plain", "csv": "text/csv",
        "tsv": "text/tab-separated-values", "bin": "application/octet-stream"}
MAX_BYTES = 200_000_000
MAX_TEXT_BYTES = 50_000_000
LINKS_KEY = "document_links"  # KV: {"complete": true} once older files got their links
_DOC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")


class DocumentError(ValueError):
    """The file cannot be attached; ``code`` for the interface."""

    def __init__(self, code: str, message: str = "", file: str | None = None):
        super().__init__(message or code)
        self.code = code
        self.file = file


# ---- attaching -------------------------------------------------------------------------------

def raw_kind(data: bytes, name: str, role: str) -> str:
    """How the bytes are stored, by content first: a file name proves nothing."""
    if data.startswith(b"%PDF"):
        return "pdf"
    suffix = Path(name).suffix.lower()
    if role in BOUND_TO_EXPORT or suffix in (".md", ".markdown"):
        return "report" if _decode(data) is not None else "bin"
    kind = {".csv": "csv", ".tsv": "tsv", ".txt": "text", ".tab": "tsv"}.get(suffix)
    return kind if kind and _decode(data) is not None else "bin"


def _decode(data: bytes) -> str | None:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "gb18030"):
        try:
            text = data.decode(enc)
        except UnicodeDecodeError:
            continue
        return None if "\x00" in text[:4096] else text
    return None


def _same(s: Session, work_key: str, role: str, sha: str) -> DocumentLink | None:
    """This file in this role is with the paper already (perhaps since before a merge)."""
    return s.execute(select(DocumentLink).where(DocumentLink.work_key == work_key, DocumentLink.role == role, DocumentLink.active,
                                                DocumentLink.raw_sha == sha).limit(1)).scalar_one_or_none()


def link_key(owner_key: str, role: str, raw_sha: str) -> str:
    return ix.make_key("link", owner_key, role, raw_sha)


def attach(s: Session, work: Entity, data: bytes, *, role: str, name: str, doc: str | None = None,
           extraction: Extraction | None = None, run_id: str | None = None, parent_sha: str | None = None,
           created_at: Any = None) -> DocumentLink:
    """Keep a file for a paper. Attaching the same file in the same role again changes nothing. The
    passages follow with ``index_link`` or the ``index_documents`` job."""
    if role not in ROLES:
        raise DocumentError("bad_role", f"role: {', '.join(ROLES)}")
    if work.type != "work":
        raise DocumentError("not_a_paper")
    if not data:
        raise DocumentError("empty")
    if len(data) > MAX_BYTES:
        raise DocumentError("too_large")
    name = Path(name.replace("\\", "/")).name[:200] or "file"
    kind = raw_kind(data, name, role)
    if role == "main" and kind != "pdf":
        raise DocumentError("main_not_pdf")
    if doc is not None and not _DOC_RE.match(doc):
        raise DocumentError("bad_doc")
    owner = extraction.work_key if extraction is not None and extraction.work_key else work.key
    sha = rawstore.sha256(data)
    key = link_key(owner, role, sha)
    link = _same(s, work.key, role, sha) or s.execute(select(DocumentLink).where(DocumentLink.link_key == key)).scalar_one_or_none()
    if link is not None and link.active:
        if extraction is not None and role in BOUND_TO_EXPORT and link.extraction_id != extraction.id:
            link.extraction_id, link.rxf_sha = extraction.id, ix.source_sha(extraction)  # the same text for a newer export
            link.status = "pending"
        return link
    taken = {d: h for d, h in s.execute(select(DocumentLink.doc, DocumentLink.raw_sha).where(
        DocumentLink.work_key == work.key, DocumentLink.active)).all()}
    if role == "supplement" and any(h == sha for h in s.execute(select(DocumentLink.raw_sha).where(
            DocumentLink.work_key == work.key, DocumentLink.active, DocumentLink.role == "main")).scalars()):
        raise DocumentError("is_the_paper")  # a paper is not its own supplement
    if doc is None:
        doc = _free_name(role, taken)
    elif doc in taken:
        raise DocumentError("doc_taken")
    rawstore.put(s, data, kind, name, work.key)
    if link is None:
        link = DocumentLink(link_key=key, owner_key=owner, work_key=work.key, raw_sha=sha, role=role, doc=doc, name=name, detail={})
        s.add(link)
    link.active, link.work_key, link.doc, link.name, link.status, link.detail = True, work.key, doc, name, "pending", {}
    link.mime, link.run_id, link.parent_sha = MIME.get(kind), run_id, parent_sha
    link.extraction_id = extraction.id if extraction is not None else None
    link.rxf_sha = ix.source_sha(extraction) if extraction is not None else None
    link.created_at = created_at or utcnow()
    s.flush()
    rawstore.write_link(link_record(link, kind))
    return link


def attach_files(s: Session, work: Entity, files: list[tuple[str, bytes]], role: str, doc: str | None = None) -> list[str]:
    """Several files at once, all or none (the caller rolls back). Returns their link keys."""
    if not files:
        raise DocumentError("no_files")
    if doc is not None and len(files) > 1:
        raise DocumentError("doc_for_one")
    out = []
    for name, data in files:
        try:
            out.append(attach(s, work, data, role=role, name=name, doc=doc).link_key)
        except DocumentError as e:
            e.file = Path(name).name
            raise
    return out


def companions(export: str, names: Iterable[str]) -> dict[str, tuple[str, str | None]]:
    """Files that were put beside an export to go with it, by their names: ``lin.pdf`` is the paper of
    ``lin.yaml``, ``lin.md`` its report, ``lin.si1.pdf`` or ``lin.tableS2.csv`` a supplement of that name,
    ``lin.open.md`` an independent reading. {name: (role, doc)}. A name that only looks alike (``lin_S1.pdf``)
    is not taken for one: nothing is guessed."""
    stem = Path(export).stem.lower()
    out: dict[str, tuple[str, str | None]] = {}
    for name in names:
        p = Path(name)
        own, suffix = p.stem, p.suffix.lower()
        if name == export or suffix not in (".pdf", ".md", ".markdown", ".txt", ".csv", ".tsv"):
            continue
        if own.lower() == stem:
            if role := {".pdf": "main", ".md": "report", ".markdown": "report", ".csv": "supplement", ".tsv": "supplement"}.get(suffix):
                out[name] = (role, None)
        elif own.lower().startswith(stem + ".") and _DOC_RE.match(tag := own[len(stem) + 1:]):
            role = {"report": "report", "review": "report", "open": "open_notes", "notes": "open_notes"}.get(tag.lower(), "supplement")
            if role == "supplement" or suffix in (".md", ".markdown", ".txt"):
                out[name] = (role, tag if role == "supplement" else None)
    return out


def attach_beside(s: Session, work_id: int, files: list[tuple[str, bytes, str, str | None]]) -> list[dict[str, Any]]:
    """The files that came with an export: (name, bytes, role, doc). Each on its own: one that cannot be
    kept is reported with its reason and the others go on."""
    from .. import jobs

    out: list[dict[str, Any]] = []
    work = s.get(Entity, work_id)
    for name, data, role, doc in files if work is not None else []:
        try:
            with s.begin_nested():
                link = attach(s, work, data, role=role, name=name, doc=doc)
            out.append({"name": name, "role": role, "doc": link.doc, "ok": True})
        except DocumentError as e:
            out.append({"name": name, "role": role, "doc": doc, "ok": False, "code": e.code})
    if any(x["ok"] for x in out):
        jobs.enqueue(s, "index_documents", {})
    return out


def _free_name(role: str, taken: dict[str, str]) -> str:
    stem = {"supplement": "si", "open_notes": "notes"}.get(role, role)
    if stem not in taken and role != "supplement":
        return stem
    n = 1 if role == "supplement" else 2
    while f"{stem}{n}" in taken:
        n += 1
    return f"{stem}{n}"


def link_record(link: DocumentLink, kind: str) -> dict[str, Any]:
    return {"link_key": link.link_key, "owner_key": link.owner_key, "rxf_sha": link.rxf_sha, "raw_sha": link.raw_sha,
            "kind": kind, "role": link.role, "doc": link.doc, "name": link.name, "mime": link.mime, "parent_sha": link.parent_sha,
            "run_id": link.run_id, "active": link.active, "created_at": link.created_at.isoformat()}


def detach(s: Session, link: DocumentLink) -> None:
    """The file stays in raw/; it no longer belongs to the paper."""
    ix.remove(s, ix._rows(s, DocumentChunk.link_key == link.link_key))
    link.active, link.status = False, "pending"
    obj = s.get(RawObject, link.raw_sha)
    rawstore.write_link({**link_record(link, obj.kind if obj else "bin"), "at": utcnow().isoformat()})


# ---- reading and indexing ------------------------------------------------------------------------

def parse(data: bytes, kind: str) -> chunking.Parsed:
    """The passages of a file, or why there are none. What goes beyond ``MAX_PASSAGES`` is left out, and
    ``detail.left_out`` says so."""
    if kind == "pdf":
        parsed = pdf.parse(data)
    elif kind in ("report", "text", "csv", "tsv"):
        text = _decode(data)
        if text is None or len(data) > MAX_TEXT_BYTES:
            return chunking.Parsed("unsupported", detail={"reason": "not_text" if text is None else "too_large"})
        parsed = chunking.delimited(text, kind == "tsv") if kind in ("csv", "tsv") else chunking.markdown(text, headings=kind == "report")
    else:
        return chunking.Parsed("unsupported", detail={"reason": "format"})
    if len(parsed.passages) > chunking.MAX_PASSAGES:
        parsed.passages = parsed.passages[:chunking.MAX_PASSAGES]
        parsed.detail["left_out"] = True
    return parsed


def parser_for(kind: str) -> str:
    return {"pdf": pdf.PDF_PARSER, "csv": chunking.TABLE_PARSER, "tsv": chunking.TABLE_PARSER}.get(kind, chunking.TEXT_PARSER)


READ = ("ready", "unsupported", "needs_ocr", "encrypted", "damaged")  # what a newer parser may read differently
MAX_ATTEMPTS = 2


class Stopped(Exception):
    """It is time to end, in the middle of a file; the vectors made so far are kept."""


def _records(link: DocumentLink, parsed: chunking.Parsed, parser: str) -> list[ix.Record]:
    kind = KIND_OF_ROLE[link.role]
    return [ix.Record(
        chunk_key=ix.make_key(link.link_key, parser, i), work_key=link.work_key, source_kind=kind, item_path=f"{link.doc}#{i}",
        text=p.text, entity_key=link.work_key, extraction_id=link.extraction_id if link.role in BOUND_TO_EXPORT else None,
        link_key=link.link_key, source_sha=link.raw_sha, seq=i, locator={"doc": link.doc, **p.locator},
        meta={"role": link.role, "name": link.name}, parser_version=parser) for i, p in enumerate(parsed.passages)]


def index_link(s: Session, link: DocumentLink, commit: bool = False, force: bool = False,
               stopped: Callable[[], bool] | None = None, counts: dict[str, int] | None = None) -> str:
    """Take the text of one file into the index. The old passages stay until the new ones are complete:
    they are swapped in one transaction. ``commit`` (background jobs): vectors are kept batch by batch,
    so a stopped run goes on where it was, and the write lock is held only for the swap. A file that
    brings the program down while it is read is not tried a third time."""
    obj = s.get(RawObject, link.raw_sha)
    kind = obj.kind if obj is not None else "bin"
    data = rawstore.read(link.raw_sha, kind)
    if data is None:
        link.status, link.detail = "missing", {"reason": "file_missing"}
        s.flush()
        return link.status
    parser = parser_for(kind)
    tried = int((link.detail or {}).get("tried", 0)) if link.status == "pending" else 0
    if commit:
        link.detail = {"tried": tried + 1}
        s.commit()
    try:
        parsed = parse(data, kind) if tried < MAX_ATTEMPTS else chunking.Parsed("error", detail={"reason": "crashed"})
    except Exception as e:  # noqa: BLE001 - one broken file must not stop the others
        log.warning("could not read %s: %s", link.name, type(e).__name__)
        parsed = chunking.Parsed("error", detail={"reason": "unreadable", "error": type(e).__name__})
    del data
    records = _records(link, parsed, parser)
    if commit and records:
        link.detail = {}  # it could be read
        s.commit()

        def after_batch(done: int) -> None:
            s.commit()
            if counts is not None:
                counts[link.link_key] = done
            if stopped is not None and done < len(records) and stopped():
                raise Stopped()

        ix.embed_rows(s, records, commit=after_batch)  # type: ignore[arg-type]
    old = ix._rows(s, DocumentChunk.link_key == link.link_key)
    changed = ix.store(s, records, old)
    link.status, link.parser_version = parsed.status, parser
    link.detail = {**parsed.detail, "passages": len(records)}
    if changed["changed"] or changed["removed"] or force:
        link.generation = (link.generation or 0) + 1
    s.flush()
    return link.status


def mark_linked(s: Session) -> None:
    """No older files are waiting for a link: a new library from the start, an older one after a look."""
    row = s.get(KV, LINKS_KEY)
    if row is None:
        s.add(KV(k=LINKS_KEY, v={"complete": True}))
    else:
        row.v = {"complete": True}
    s.flush()


def backfill_links(s: Session) -> dict[str, int]:
    """Links for the files an older library already has: the PDF stored with an export and the report
    named in its record. Files nothing points at are counted, not guessed by name."""
    row = s.get(KV, LINKS_KEY)
    made = 0
    if row is None or not (row.v or {}).get("complete"):
        g = Graph(s)
        for ex in s.execute(select(Extraction).where(Extraction.kind == "rxf").order_by(Extraction.id)).scalars():
            work = g.by_key(ex.work_key) if ex.work_key else None
            if work is None:
                continue
            pdf = ex.input_hashes[1] if len(ex.input_hashes or []) > 1 else None
            for sha, role in ((pdf, "main"), ((ex.meta or {}).get("report_sha"), "report")):
                if sha:
                    made += _adopt(s, work, ex, sha, role)
        mark_linked(s)
    loose = s.execute(select(func.count()).select_from(RawObject).where(
        RawObject.kind.in_(("pdf", "report")), RawObject.sha256.notin_(select(DocumentLink.raw_sha)))).scalar_one()
    return {"linked": made, "unlinked": loose}


def _adopt(s: Session, work: Entity, ex: Extraction, sha: str, role: str) -> int:
    owner = ex.work_key or work.key
    key = link_key(owner, role, sha)
    if _same(s, work.key, role, sha) or s.execute(select(DocumentLink.id).where(DocumentLink.link_key == key)).first():
        return 0
    obj = s.get(RawObject, sha)
    kind = obj.kind if obj is not None else ("pdf" if role == "main" else "report")
    taken = dict(s.execute(select(DocumentLink.doc, DocumentLink.raw_sha).where(DocumentLink.work_key == work.key, DocumentLink.active)).all())
    link = DocumentLink(link_key=key, owner_key=owner, work_key=work.key, raw_sha=sha, role=role, doc=_free_name(role, taken),
                        name=(obj.uri if obj is not None and obj.uri else f"{role}.{'pdf' if kind == 'pdf' else 'md'}"),
                        mime=MIME.get(kind), extraction_id=ex.id, rxf_sha=ix.source_sha(ex), status="pending", detail={},
                        created_at=ex.created_at or utcnow())
    s.add(link)
    s.flush()
    rawstore.write_link(link_record(link, kind))
    return 1


def pending(s: Session) -> list[int]:
    """Links whose file was not read yet, or was read by an older parser. A file waits while its paper,
    or the export it was written with, is withdrawn."""
    kinds = dict(s.execute(select(RawObject.sha256, RawObject.kind).where(RawObject.sha256.in_(
        select(DocumentLink.raw_sha)))).all())
    current = select(Extraction.id).where(Extraction.kind == "rxf", Extraction.is_current)
    papers = select(Extraction.work_key).where(Extraction.kind == "rxf", Extraction.is_current)
    out = []
    for i, sha, st, parser in s.execute(select(DocumentLink.id, DocumentLink.raw_sha, DocumentLink.status, DocumentLink.parser_version)
                                        .where(DocumentLink.active, DocumentLink.work_key.in_(papers),
                                               DocumentLink.role.notin_(BOUND_TO_EXPORT) | DocumentLink.extraction_id.is_(None)
                                               | DocumentLink.extraction_id.in_(current))
                                        .order_by(DocumentLink.id)).all():
        if st == "pending" or (st in READ and parser != parser_for(kinds.get(sha, "bin"))):
            out.append(i)
    return out


def _without_vector(s: Session) -> Any:
    from ..ml import get_embedder

    return select(DocumentChunk.id).where(DocumentChunk.chunk_key.notin_(
        select(ChunkEmbedding.chunk_key).where(ChunkEmbedding.model == get_embedder().name)))


def due(s: Session) -> bool:
    """Is there anything for ``index_all`` to do? Passages wait while a change of model is due: the
    rebuild that applies it queues the job again."""
    from ..ml import ModelUnavailable, get_embedder

    row = s.get(KV, LINKS_KEY)
    if not ix.is_complete(s) or pending(s) or (not (row and (row.v or {}).get("complete"))
                                               and s.execute(select(Extraction.id).where(Extraction.kind == "rxf").limit(1)).first()):
        return True
    try:
        if index_model(s) not in (None, get_embedder().name):
            return False
        return s.execute(_without_vector(s).limit(1)).first() is not None
    except ModelUnavailable:
        return False


def index_all(s: Session, progress: Callable[[str, int, int], None] | None = None,
              stop: Callable[[], str | None] | None = None, scope: str = "missing", work_key: str | None = None,
              only: list[str] | None = None) -> dict[str, Any]:
    """The ``index_documents`` job: records of an older library, links of its files, the files not read
    yet, vectors still missing. Every step commits as it goes; a stopped run loses nothing.
    ``scope`` = all: read every file again and derive every record again (of ``work_key``, or all); what
    comes out the same is neither written nor embedded again. ``stop`` answers ``cancelled`` or
    ``partial`` when it is time to end. ``only`` these links (just attached): nothing else is looked at."""
    from ..ml import get_embedder

    tell = progress or (lambda *_a: None)
    ended: list[str] = []

    def stopped() -> bool:
        if not ended and stop is not None and (why := stop()):
            ended.append(why)
        return bool(ended)

    if only is not None:
        ids = s.execute(select(DocumentLink.id).where(DocumentLink.link_key.in_(only), DocumentLink.status == "pending")).scalars()
        return {"status": "done", "files": _index_files(s, list(ids), stopped, tell)}
    if scope == "all":
        q = select(DocumentLink).where(DocumentLink.active)
        for link in s.execute(q.where(DocumentLink.work_key == work_key) if work_key else q).scalars():
            link.status, link.detail = "pending", {}
        if work_key is None:
            ix.set_state(s, {"version": ix.RECORDS_VERSION, "cursor": 0, "complete": False})
            if has_fts(s, "chunk_fts"):
                ix.rebuild_fts(s.connection())
        s.commit()
    out: dict[str, Any] = {f"records_{k}": v for k, v in ix.backfill(s, lambda d, t: tell("records", d, t), stopped).items()}
    if work_key is not None:
        g = Graph(s)
        if (work := g.by_key(work_key)) is not None:
            ix.refresh_work(g, work)
    out["links"] = backfill_links(s)
    s.commit()
    made: dict[str, int] = {}
    out["files"] = _index_files(s, pending(s), stopped, tell, made)
    ids = list(s.execute(_without_vector(s).order_by(DocumentChunk.id)).scalars()) if index_model(s) in (
        None, get_embedder().name) else []
    done = 0
    for a in range(0, len(ids), 256):
        if stopped():
            break
        rows = ix._rows(s, DocumentChunk.id.in_(ids[a:a + 256]))
        ix.embed_rows(s, rows, commit=lambda _n: s.commit())
        done += len(rows)
        tell("vectors", done, len(ids))
    if done:
        ix.bump(s)
    out["vectors"] = done + sum(made.values())
    if not ended:  # it would also drop the vectors of a file that is not finished
        ix.remove_inactive(Graph(s))
    s.commit()
    return {"status": ended[0] if ended else "done", **out}


def _index_files(s: Session, todo: list[int], stopped: Callable[[], bool], tell: Callable[[str, int, int], None],
                 made: dict[str, int] | None = None) -> dict[str, int]:
    files: dict[str, int] = {}
    for n, i in enumerate(todo):
        if n and stopped():  # the first one is begun in any case, so that every run gets further
            break
        tell("files", n, len(todo))
        link = s.get(DocumentLink, i)
        if link is None:
            continue
        try:
            st = index_link(s, link, commit=True, stopped=stopped, counts=made)
            s.commit()
        except Stopped:
            break
        except Exception as e:  # noqa: BLE001 - one file must not stop the others
            log.exception("indexing document %s failed", i)
            s.rollback()
            link = s.get(DocumentLink, i)
            if link is not None:
                link.status, link.detail = "error", {"reason": "failed", "error": type(e).__name__}
                s.commit()
            st = "error"
        files[st] = files.get(st, 0) + 1
    return files


# ---- what a paper has ---------------------------------------------------------------------------------

def documents_of(s: Session, work_key: str) -> list[dict[str, Any]]:
    """The files of a paper with what the index has of each."""
    rows = s.execute(select(DocumentLink).where(DocumentLink.work_key == work_key, DocumentLink.active)
                     .order_by(DocumentLink.id)).scalars().all()
    order = {r: i for i, r in enumerate(ROLES)}
    kinds = dict(s.execute(select(RawObject.sha256, RawObject.kind).where(RawObject.sha256.in_([d.raw_sha for d in rows]))).all())
    return [{"link_key": d.link_key, "role": d.role, "doc": d.doc, "name": d.name, "mime": d.mime, "sha256": d.raw_sha,
             "status": d.status, "detail": d.detail or {},
             # its text may still be searchable when the file itself was moved or deleted since
             "original": rawstore.path_for(d.raw_sha, kinds.get(d.raw_sha, "bin")).is_file(), "extraction_id": d.extraction_id, "run_id": d.run_id,
             # written outside the app: nobody checked what else that conversation had seen
             **({"isolation": "unverified"} if d.role in ("report", "open_notes") and d.run_id is None else {}),
             "created_at": d.created_at.isoformat() if d.created_at else None}
            for d in sorted(rows, key=lambda d: (order.get(d.role, 9), d.id))]


def relink_from_raw(s: Session) -> dict[str, Any]:
    """Restore links from the ``*.links.json`` records (``rhz recover --from-raw``). What cannot be placed
    is reported: the paper's export may be missing, or the file itself."""
    g = Graph(s)
    latest: dict[str, dict[str, Any]] = {}
    for rec in rawstore.list_links():
        latest[rec["link_key"]] = rec
    by_sha = {h[0]: i for i, h in s.execute(select(Extraction.id, Extraction.input_hashes).where(Extraction.kind == "rxf")).all() if h}
    out: dict[str, Any] = {"linked": 0, "present": 0, "problems": []}
    for rec in latest.values():
        have = s.execute(select(DocumentLink).where(DocumentLink.link_key == rec["link_key"])).scalar_one_or_none()
        if have is not None or not rec.get("active", True):
            out["present"] += have is not None
            continue
        ex = s.get(Extraction, by_sha[rec["rxf_sha"]]) if rec.get("rxf_sha") in by_sha else None
        if rec.get("rxf_sha") and ex is None:
            out["problems"].append({"file": rec["name"], "role": rec["role"], "error": "its export is not in the library"})
            continue
        work = g.by_key(ex.work_key if ex is not None else rec["owner_key"])
        data = rawstore.read(rec["raw_sha"], rec["kind"])
        if work is None or data is None:
            out["problems"].append({"file": rec["name"], "role": rec["role"],
                                    "error": "paper not in the library" if work is None else "file missing"})
            continue
        from datetime import datetime

        rawstore.put(s, data, rec["kind"], rec["name"], work.key)
        s.add(DocumentLink(link_key=rec["link_key"], owner_key=rec["owner_key"], work_key=work.key, raw_sha=rec["raw_sha"],
                           role=rec["role"], doc=rec["doc"], name=rec["name"], mime=rec.get("mime"), parent_sha=rec.get("parent_sha"),
                           run_id=rec.get("run_id"), extraction_id=ex.id if ex is not None else None, rxf_sha=rec.get("rxf_sha"),
                           status="pending", detail={}, created_at=datetime.fromisoformat(rec["created_at"])))
        if ex is not None and rec["role"] == "report" and not (ex.meta or {}).get("report_sha"):
            ex.meta = {**(ex.meta or {}), "report_sha": rec["raw_sha"]}
        s.flush()
        out["linked"] += 1
    return out
