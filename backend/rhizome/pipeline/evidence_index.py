# SPDX-License-Identifier: Apache-2.0
"""What each paper itself said, as records that can be searched on their own.

A claim, dataset or method is one entity shared by every paper that has it; its text says nothing
about the conditions one paper stated. Those live in the export (L1) and, folded together, on the
edge. Here every statement of every current export becomes one ``document_chunk`` row with the paper,
the place in the export and the limits it was given with, next to the entities and never inside
their text, so they cannot steer which entities are merged. Issues, review cards and the passages of
attached documents (services/documents.py) are rows of the same table and share its two indexes:
``chunk_fts`` (trigram words) and ``chunk_embedding`` (vectors, by model).

Everything here is derived: ``rebuild_records`` recomputes it from L1 after the human decisions were
applied, and only what really changed is written or embedded again."""

from __future__ import annotations

import logging
import re
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator

import numpy as np
from sqlalchemy import delete, func, inspect, select, text, update
from sqlalchemy.orm import Session

from ..db.models import (
    KV,
    ChunkEmbedding,
    DocumentChunk,
    DocumentLink,
    SOURCE_EDGE_TYPES as SOURCE_TYPES,
    Edge,
    Entity,
    Extraction,
    HumanDecision,
    ReviewCard,
)
from ..db.session import has_fts
from ..rxf.schema import Document, parse_stored
from ..text import sha256
from .graph import Graph, index_model

log = logging.getLogger(__name__)

RECORDS_VERSION = 1  # what the records are made of; a higher number has every library derive them again
RECORDS_PARSER = "records-1"  # part of every record's key: only for a change that cuts exports up differently
STATE_KEY = "evidence_index"  # KV: {"version", "cursor", "complete"} of the first pass over an older library
VERSION_KEY = "chunk_version"  # KV: counted up on every change, so other processes drop their vectors

RECORD_KINDS = ("claim_statement", "asset_context", "issue", "question")  # derived from one export
STRUCTURED = (*RECORD_KINDS, "card")
PASSAGES = ("report", "source", "supplement")
SCOPES = {"assets": STRUCTURED, "reports": ("report",), "source": ("source", "supplement"),
          "all": STRUCTURED + PASSAGES, "passages": PASSAGES}  # "passages": recall's, not offered outside
PUBLIC_SCOPES = ("assets", "reports", "source", "all")


# ---- full text ------------------------------------------------------------------------------
# External content: the text itself stays in document_chunk only; removing a row from the index
# needs the text it was indexed with.
FTS_DDL = ("create virtual table chunk_fts using fts5(text, content='document_chunk', content_rowid='id', "
           "tokenize='trigram')")


def create_fts(conn) -> None:
    conn.execute(text(FTS_DDL))


def drop_fts(conn) -> None:
    conn.execute(text("drop table if exists chunk_fts"))


def rebuild_fts(conn) -> None:
    """Every row again from document_chunk (snapshots, repairs)."""
    conn.execute(text("insert into chunk_fts(chunk_fts) values ('rebuild')"))


def _fts_remove(s: Session, rows: Iterable[tuple[int, str]]) -> None:
    rows = [{"i": i, "t": t} for i, t in rows]
    if rows:
        s.execute(text("insert into chunk_fts(chunk_fts, rowid, text) values ('delete', :i, :t)"), rows)


def _fts_add(s: Session, rows: Iterable[tuple[int, str]]) -> None:
    rows = [{"i": i, "t": t} for i, t in rows]
    if rows:
        s.execute(text("insert into chunk_fts(rowid, text) values (:i, :t)"), rows)


def has_index(s: Session) -> bool:
    """False for a snapshot made before there was one: search then works as it did."""
    if not s.info.get("read_only"):
        return True  # opening a library upgrades it first
    if "has_index" not in s.info:
        s.info["has_index"] = inspect(s.connection()).has_table("document_chunk")
    return s.info["has_index"]


# ---- records of one export ----------------------------------------------------------------------

@dataclass
class Record:
    chunk_key: str
    work_key: str
    source_kind: str
    item_path: str
    text: str
    entity_key: str | None = None
    extraction_id: int | None = None
    link_key: str | None = None
    source_sha: str | None = None
    seq: int = 0
    locator: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)
    parser_version: str = RECORDS_PARSER

    @property
    def text_hash(self) -> str:
        return sha256(embed_input(self.locator, self.text))

    @property
    def locator_json(self) -> dict[str, Any]:  # the row's name for it: embed_rows takes both
        return self.locator


def embed_input(locator: dict[str, Any], body: str) -> str:
    """What the embedder reads: a passage together with the headings it stands under, and a table's caption."""
    at = locator or {}
    heads = [h for h in (*(at.get("heading") or []), at.get("caption")) if h and not body.startswith(h)]
    return " › ".join(heads) + "\n" + body if heads else body


def source_sha(ex: Extraction) -> str:
    return ex.input_hashes[0] if ex.input_hashes else sha256(repr(sorted((ex.output or {}).items(), key=str)))


def make_key(*parts: Any) -> str:
    return sha256("\n".join(str(p) for p in parts))[:40]


# a field that says only this says nothing: it must not be found as if it were a finding
_PLACEHOLDERS = frozenset("""未报告 未提及 未说明 不适用 无 暂无 n/a na none null not_reported not_stated not_applicable
unreported - -- — tbd""".split())


def _compose(fields: list[tuple[str, Any]]) -> tuple[str, list[list[Any]]]:
    """One line per value that says something, and where each field is in the text."""
    lines: list[str] = []
    spans: list[list[Any]] = []
    at = 0
    for name, value in fields:
        for v in value if isinstance(value, (list, tuple)) else [value]:
            line = " ".join(str(v).split()) if v not in (None, "") else ""
            if not line or line.casefold().rstrip(".。").replace(" ", "_") in _PLACEHOLDERS:
                continue
            spans.append([name, at, at + len(line)])
            lines.append(line)
            at += len(line) + 1
    return "\n".join(lines), spans


def field_of(row: DocumentChunk, name: str) -> str | None:
    """A field of a record, cut from its text (several values joined)."""
    found = [row.text[a:b] for n, a, b in (row.meta_json or {}).get("fields", []) if n == name]
    return "; ".join(found) or None


# the fields of each kind of item that go into its record, in reading order; the first ones only name it
_FIELDS: dict[str, tuple[int, tuple[str, ...]]] = {
    "claims": (0, ("text", "boundary", "reasoning", "alternative_explanations", "evidence", "evidence_type")),
    "observations": (0, ("text", "context", "significance", "evidence")),
    "assets.datasets": (2, ("name", "accession", "organism", "tissue", "modality", "scale", "experimental_design",
                            "unique_properties", "validation_value", "limitations", "evidence")),
    "assets.methods": (1, ("name", "io", "modality", "assumptions", "failure_conditions", "components", "complexity", "evidence")),
    "assets.ideas": (1, ("text", "barrier", "original_context", "abstraction", "prerequisites", "evidence")),
    "issues": (0, ("text", "test", "location", "severity")),
}
# inferences nobody signed are the model's: a paper does not say what else its data could be used for
_INFERRED = ("validation_value", "alternative_explanations", "abstraction", "barrier")


def _values(listing: str, it: Any) -> list[tuple[str, Any]]:
    out = []
    for name in _FIELDS[listing][1]:
        v = getattr(it.transfer, "barrier", None) if name == "barrier" else getattr(it, name)
        out.append((name, None if listing == "assets.datasets" and name == "name" and v == it.accession else v))
    return out


def _origins(listing: str, it: Any, said: Iterable[str]) -> dict[str, str]:
    """Who each field of an item comes from, where that is known."""
    given = {"barrier" if k == "transfer" else k: v for k, v in it.field_origins.items()}
    if listing == "observations" and it.interpretation_origin:
        given.setdefault("significance", it.interpretation_origin)
    own = it.origin if listing in ("observations", "assets.ideas") else None
    out = {}
    for name in dict.fromkeys(said):
        o = given.get(name) or ("model" if name in _INFERRED else own if name == "text" else None)
        if o:
            out[name] = o
    return out


def place_of(it: Any) -> dict[str, Any]:
    """``source_ref`` as a locator: the file, the page and what is on it."""
    ref = getattr(it, "source_ref", None)
    if ref is None:
        return {}
    label = ", ".join(x for x in (ref.section, ref.figure, ref.table) if x)
    return {k: v for k, v in (("doc", ref.doc or "main"), ("pages", [ref.page, ref.page] if ref.page else None),
                              ("label", label)) if v}


def item_at(output: dict[str, Any], path: str) -> dict[str, Any] | None:
    """``assets.methods[2]`` of a stored export."""
    m = re.fullmatch(r"([a-z_.]+)\[(\d+)\]", path)
    cur: Any = output
    for part in m.group(1).split(".") if m else ():
        cur = cur.get(part) if isinstance(cur, dict) else None
    items = cur if m and isinstance(cur, list) else []
    return items[int(m.group(2))] if m and int(m.group(2)) < len(items) else None


def iter_records(ex: Extraction, resolved_items: dict[str, str], doc: Document | None = None,
                 questions: Callable[[str, str | None], list[str] | None] = lambda path, key: None) -> Iterator[Record]:
    """The records of one export: what it says about each item, and one per question an item answers.
    ``resolved_items`` says which entity each item became (``claims[0]`` -> its key); an item that is not
    there was not stored, or its link was rejected, and has none. ``questions``: the user's own."""
    from .materialize import items_of

    doc = doc or parse_stored(ex.output, ex.schema_version)
    sha, work = source_sha(ex), ex.work_key or ""
    claim_keys = {c.id: resolved_items.get(f"claims[{i}]") for i, c in enumerate(doc.claims) if c.id}
    for listing, i, it in [*items_of(doc), *(("issues", i, x) for i, x in enumerate(doc.issues))]:
        path = f"{listing}[{i}]"
        entity = work if listing == "issues" else resolved_items.get(path)
        if entity is None or listing == "topics":
            continue
        evidence = it.location if listing == "issues" else getattr(it, "evidence", None)
        where: dict[str, Any] = {"path": path, **({"id": it.id} if it.id else {}), **({"evidence": evidence} if evidence else {}),
                                 **place_of(it)}
        about: dict[str, Any] = {}
        if listing == "claims":
            about = {"evidence_type": it.evidence_type, "logic_jump": bool(it.logic_jump), "stance": it.stance}
        elif listing == "issues":
            about = {"severity": it.severity, "affects": [k for c in it.affected_claims if (k := claim_keys.get(c))]}
        elif listing == "observations":
            about = {"role": "records", "origin": it.origin}
        elif listing in ("assets.ideas", "user_insights"):
            about = {"role": "proposes", "origin": getattr(it, "origin", "user")}
        else:
            about = {"role": it.role}

        def record(kind: str, at: str, body: str, spans: list[list[Any]], seq: int = 0, **meta: Any) -> Record:
            return Record(
                chunk_key=make_key(kind, sha, at, RECORDS_PARSER), work_key=work, source_kind=kind, item_path=at, text=body,
                entity_key=entity, extraction_id=ex.id, source_sha=sha, seq=seq, locator={**where, "path": at},
                meta={"fields": spans, **{k: v for k, v in {**about, **meta}.items() if v not in (None, "", [], {})}})

        parent = None
        if listing in _FIELDS:
            naming, _names = _FIELDS[listing]
            body, spans = _compose(_values(listing, it))
            said = [n for n, _a, _b in spans]
            if body and (naming == 0 or any(n not in _FIELDS[listing][1][:naming] for n in said)):
                kind = {"claims": "claim_statement", "issues": "issue"}.get(listing, "asset_context")
                r = record(kind, path, body, spans, origins=_origins(listing, it, said))
                parent = r.chunk_key
                yield r
        mine = questions(path, entity if listing != "issues" else None)
        for n, q in enumerate(it.retrieve_when if mine is None else mine):
            r = record("question", f"{path}.retrieve_when[{n}]", q, [["question", 0, len(q)]], seq=n,
                       of=path, parent=parent, edited=mine is not None)
            yield r


# ---- which entity an item is now ------------------------------------------------------------------

EDGE_OF = {"claims": lambda it: it.stance, "assets.datasets": lambda it: it.role, "assets.methods": lambda it: it.role,
           "assets.ideas": lambda it: "proposes", "user_insights": lambda it: "proposes", "observations": lambda it: "records"}


Questions = dict[tuple[str, str], list[str]]


def question_edits(g: Graph) -> Questions:
    """What the user made of the questions items are found by: by export and place, and by paper and
    entity, so a corrected export of the paper keeps them."""
    out: Questions = {}
    for d in g.s.execute(select(HumanDecision).where(HumanDecision.op == "set_questions", HumanDecision.revoked_at.is_(None))
                         .order_by(HumanDecision.id)).scalars():
        p = d.payload
        out[p["sha"], p["path"]] = p["questions"]
        if p.get("key"):
            out[g.resolve_key(p["work"]), g.resolve_key(p["key"])] = p["questions"]
    return out


def _splits(g: Graph) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for d in g.s.execute(select(HumanDecision).where(HumanDecision.op == "split", HumanDecision.revoked_at.is_(None))).scalars():
        if d.payload.get("new_key"):
            out[g.resolve_key(d.payload["key"])].append(d.payload["new_key"])
    return out


def resolve_items(g: Graph, ex: Extraction, doc: Document, work: Entity,
                  splits: dict[str, list[str]] | None = None) -> dict[str, str]:
    """``claims[0]`` -> key of the entity it is now: what it became when the export was taken in, then
    merges and splits since. Only items whose link from the paper stands and whose entity is not rejected."""
    from .materialize import items_of, locate_items

    keys = (ex.meta or {}).get("item_keys")
    if keys is None:  # taken in before places were recorded
        keys = locate_items(g, doc, ex.meta or {})
    splits = _splits(g) if splits is None else splits
    links = {(dst, etype) for dst, etype in g.s.execute(select(Edge.dst, Edge.type).where(
        Edge.src == work.id, Edge.type.in_(SOURCE_TYPES), Edge.status != "rejected")).all()}
    out: dict[str, str] = {}
    for listing, i, it in items_of(doc):
        path = f"{listing}[{i}]"
        key = keys.get(path)
        if not key or listing not in EDGE_OF:
            continue
        want = EDGE_OF[listing](it)
        for k in (key, *splits.get(g.resolve_key(key), [])):
            e = g.by_key(k)
            if e is not None and e.status != "rejected" and (e.id, want) in links:
                out[path] = e.key
                break
    return out


def _records_of_work(g: Graph, work: Entity, splits: dict[str, list[str]] | None = None,
                     edits: Questions | None = None) -> tuple[list[Record], set[str]]:
    """(records, keys of the entities the paper brought) from its current exports."""
    asked = question_edits(g) if edits is None else edits
    out: list[Record] = []
    keys = {work.key}
    for ex in g.s.execute(select(Extraction).where(Extraction.work_key == work.key, Extraction.kind == "rxf",
                                                   Extraction.is_current).order_by(Extraction.id)).scalars():
        doc = parse_stored(ex.output, ex.schema_version)
        found = resolve_items(g, ex, doc, work, splits)
        keys.update(found.values())
        sha = source_sha(ex)
        out += iter_records(ex, found, doc, lambda path, key: asked.get((sha, path), asked.get((work.key, key or ""))))
    return out, keys


def _card_records(g: Graph, keys: Iterable[str]) -> list[Record]:
    """One record per live review card about these entities. A card the export wrote points at its place
    there; a generated one belongs to the first paper that has the asset."""
    from ..services.cards import alive_cards

    s = g.s
    keys = list(keys)
    cards: list[ReviewCard] = []
    for i in range(0, len(keys), 500):
        cards += s.execute(select(ReviewCard).where(ReviewCard.entity_key.in_(keys[i:i + 500]), alive_cards())
                           .order_by(ReviewCard.id)).scalars().all()
    if not cards:
        return []
    ents = {e.key: e for e in _by_keys(s, {c.entity_key for c in cards})}
    papers: dict[int, list[str]] = defaultdict(list)
    ids = [e.id for e in ents.values() if e.type != "work"]
    for i in range(0, len(ids), 500):
        for dst, wkey in s.execute(select(Edge.dst, Entity.key).join(Entity, Entity.id == Edge.src).where(
                Edge.dst.in_(ids[i:i + 500]), Edge.type.in_(SOURCE_TYPES), Edge.status != "rejected",
                Entity.type == "work", Entity.status != "rejected").order_by(Entity.id)).all():
            papers[dst].append(wkey)
    written: dict[tuple[str, str], tuple[Extraction, int]] = {}
    want = {w for p in papers.values() for w in p} | {k for k, e in ents.items() if e.type == "work"}
    if any(c.origin == "rxf" for c in cards):
        want = list(want)
        for i in range(0, len(want), 500):
            for ex in s.execute(select(Extraction).where(Extraction.work_key.in_(want[i:i + 500]), Extraction.kind == "rxf",
                                                         Extraction.is_current).order_by(Extraction.id)).scalars():
                for n, rc in enumerate((ex.output or {}).get("review_cards") or []):
                    written.setdefault((ex.work_key or "", str(rc.get("q", "")).strip()), (ex, n))
    out = []
    for c in cards:
        e = ents.get(c.entity_key)
        if e is None:
            continue
        mine = [e.key] if e.type == "work" else papers[e.id]
        ex_n = next((written[w, c.q.strip()] for w in mine if (w, c.q.strip()) in written), None) if c.origin == "rxf" else None
        body, spans = _compose([("question", c.q), ("answer", c.a)])
        if not mine or not body:
            continue  # your own idea with no paper behind it: found by its text already
        if c.origin == "rxf" and ex_n is None:
            continue  # the paper that wrote it is withdrawn: no other paper says it
        path = f"review_cards[{ex_n[1]}]" if ex_n else "review_card"
        out.append(Record(
            chunk_key=make_key("card", c.id), work_key=ex_n[0].work_key if ex_n else mine[0], source_kind="card", item_path=path,
            text=body, entity_key=e.key, extraction_id=ex_n[0].id if ex_n else None, source_sha=source_sha(ex_n[0]) if ex_n else None,
            locator={"path": path, "card": c.id}, meta={"fields": spans, "card_id": c.id, "origin": c.origin}))
    return out


def _by_keys(s: Session, keys: Iterable[str]) -> list[Entity]:
    keys = list(keys)
    out: list[Entity] = []
    for i in range(0, len(keys), 500):
        out += s.execute(select(Entity).where(Entity.key.in_(keys[i:i + 500]))).scalars().all()
    return out


# ---- writing ------------------------------------------------------------------------------------

COPIED = ("work_key", "entity_key", "extraction_id", "link_key", "source_kind", "source_sha", "item_path", "seq",
          "parser_version")


def store(s: Session, records: list[Record], within: Iterable[DocumentChunk] = (), embed: bool = True) -> dict[str, int]:
    """Make the index hold exactly ``records`` where it held ``within``. Rows that did not change are not
    written, and a text that was embedded before is not embedded again."""
    want = {r.chunk_key: r for r in records}
    rows = {c.chunk_key: c for c in within}
    missing = [k for k in want if k not in rows]
    for i in range(0, len(missing), 500):  # e.g. one that belonged to another paper before a merge was undone
        for c in s.execute(select(DocumentChunk).where(DocumentChunk.chunk_key.in_(missing[i:i + 500]))).scalars():
            rows[c.chunk_key] = c
    fts = has_fts(s, "chunk_fts")
    gone = [c for k, c in rows.items() if k not in want]
    unindex: list[tuple[int, str]] = []
    index: list[DocumentChunk] = []
    changed = 0
    for k, r in want.items():
        c = rows.get(k)
        if c is None:
            c = DocumentChunk(chunk_key=k, generation=0, text="")
            s.add(c)
            index.append(c)
        elif c.text != r.text:
            unindex.append((c.id, c.text))
            index.append(c)
        values = {n: getattr(r, n) for n in COPIED} | {"locator_json": r.locator, "meta_json": r.meta, "text": r.text,
                                                       "text_hash": r.text_hash}
        diff = {n: v for n, v in values.items() if getattr(c, n) != v}
        if diff:
            for n, v in diff.items():
                setattr(c, n, v)
            c.generation = (c.generation or 0) + 1
            changed += 1
            rows[k] = c
    if fts:
        _fts_remove(s, unindex)
    remove(s, gone, bump=False)
    s.flush()
    if fts:
        _fts_add(s, [(c.id, c.text) for c in index])
    vectors = embed_rows(s, [rows[k] for k in want]) if embed else 0
    if changed or gone or vectors:
        bump(s)
    return {"records": len(want), "changed": changed, "removed": len(gone), "embedded": vectors}


def remove(s: Session, rows: Iterable[DocumentChunk], bump: bool = True) -> int:
    rows = list(rows)
    if not rows:
        return 0
    if has_fts(s, "chunk_fts"):
        _fts_remove(s, [(c.id, c.text) for c in rows])
    for i in range(0, len(rows), 500):
        part = rows[i:i + 500]
        s.execute(delete(ChunkEmbedding).where(ChunkEmbedding.chunk_key.in_([c.chunk_key for c in part])))
        s.execute(delete(DocumentChunk).where(DocumentChunk.id.in_([c.id for c in part]))
                  .execution_options(synchronize_session="fetch"))
    s.flush()
    if bump:
        globals()["bump"](s)
    return len(rows)


def bump(s: Session) -> None:
    row = s.get(KV, VERSION_KEY)
    v = int((row.v or {}).get("v", 0)) + 1 if row else 1
    if row is None:
        s.add(KV(k=VERSION_KEY, v={"v": v}))
    else:
        row.v = {"v": v}


EMBED_BATCH = 64


def pack(vec: np.ndarray) -> bytes:
    return vec.astype(np.float16).tobytes()


def embed_rows(s: Session, rows: "list[DocumentChunk] | list[Record]", commit: Callable[[int], None] | None = None,
               force: bool = False) -> int:
    """Vectors for the rows that have none of their current text. Returns how many texts the model read.
    ``commit`` is called after every batch with the number done (background jobs keep their work).
    ``force``: for a model the library is about to switch to (a rebuild)."""
    from ..ml import get_embedder

    if not rows:
        return 0
    emb = get_embedder()
    if not force and index_model(s) not in (None, emb.name):
        return 0  # a rebuild is due: words still find them
    have: dict[str, str] = {}
    keys = [c.chunk_key for c in rows]
    for i in range(0, len(keys), 500):
        have.update(s.execute(select(ChunkEmbedding.chunk_key, ChunkEmbedding.text_hash).where(
            ChunkEmbedding.model == emb.name, ChunkEmbedding.chunk_key.in_(keys[i:i + 500]))).all())
    todo = [c for c in rows if have.get(c.chunk_key) != c.text_hash]
    known: dict[str, bytes] = {}  # the same text elsewhere (a file attached to two papers)
    hashes = list({c.text_hash for c in todo})
    for i in range(0, len(hashes), 500):
        known.update(s.execute(select(ChunkEmbedding.text_hash, ChunkEmbedding.vec).where(
            ChunkEmbedding.model == emb.name, ChunkEmbedding.text_hash.in_(hashes[i:i + 500]))).all())
    asked = 0
    for i in range(0, len(todo), EMBED_BATCH):
        part = todo[i:i + EMBED_BATCH]
        new = {c.text_hash: embed_input(c.locator_json, c.text) for c in part if c.text_hash not in known}
        if new:
            for h, v in zip(new, emb.embed(list(new.values()))):
                known[h] = pack(v)
            asked += len(new)
        for c in part:
            s.merge(ChunkEmbedding(chunk_key=c.chunk_key, model=emb.name, text_hash=c.text_hash,
                                   dim=len(known[c.text_hash]) // 2, vec=known[c.text_hash]))
        s.flush()
        if commit:
            commit(min(i + EMBED_BATCH, len(todo)))
    return asked


# ---- keeping it current ---------------------------------------------------------------------------

def _rows(s: Session, *where: Any) -> list[DocumentChunk]:
    return list(s.execute(select(DocumentChunk).where(*where)).scalars())


def refresh_work(g: Graph, work: Entity) -> dict[str, int]:
    """After a paper was taken in, merged or split: its own records, and the cards about its assets."""
    records, keys = _records_of_work(g, work)
    out = store(g.s, records, _rows(g.s, DocumentChunk.work_key == work.key, DocumentChunk.source_kind.in_(RECORD_KINDS)))
    cards = refresh_cards(g, keys)
    return {k: out[k] + cards[k] for k in out}


def refresh_cards(g: Graph, keys: Iterable[str]) -> dict[str, int]:
    keys = list(keys)
    rows: list[DocumentChunk] = []
    for i in range(0, len(keys), 500):
        rows += _rows(g.s, DocumentChunk.source_kind == "card", DocumentChunk.entity_key.in_(keys[i:i + 500]))
    return store(g.s, _card_records(g, keys), rows)


def follow_merge(s: Session, src: Entity, into: Entity) -> None:
    """An entity was folded into another: what is about it, or belongs to it, goes along."""
    s.execute(update(DocumentChunk).where(DocumentChunk.entity_key == src.key).values(entity_key=into.key))
    if src.type == "work":
        s.execute(update(DocumentChunk).where(DocumentChunk.work_key == src.key).values(work_key=into.key))
        s.execute(update(DocumentLink).where(DocumentLink.work_key == src.key).values(work_key=into.key))


def _place_links(g: Graph) -> None:
    """Files follow the paper they were attached to: into a merge, and back out of an undone one."""
    s = g.s
    works = dict(s.execute(select(Extraction.id, Extraction.work_key)).all())
    for link in s.execute(select(DocumentLink)).scalars():
        owner = g.by_key(works.get(link.extraction_id) or link.owner_key)
        key = owner.key if owner is not None else link.owner_key
        if link.work_key != key:
            link.work_key = key
            s.execute(update(DocumentChunk).where(DocumentChunk.link_key == link.link_key).values(work_key=key, entity_key=key))
    s.flush()


def rebuild_records(g: Graph) -> dict[str, int]:
    """Every record again from the current exports, once entities, decisions and cards are final.
    Passages of attached files stay: they are cut from files, not from the graph."""
    s = g.s
    splits, edits = _splits(g), question_edits(g)
    records: list[Record] = []
    works = s.execute(select(Entity).where(Entity.type == "work", Entity.status != "rejected").order_by(Entity.id)).scalars().all()
    for w in works:
        records += _records_of_work(g, w, splits, edits)[0]
    records += _card_records(g, s.execute(select(ReviewCard.entity_key).distinct()).scalars().all())
    out = store(s, records, _rows(s, DocumentChunk.source_kind.in_(STRUCTURED)))
    _place_links(g)
    set_state(s, {"version": RECORDS_VERSION, "complete": True})
    return out


def remove_inactive(g: Graph) -> int:
    """Drop what no longer has a source: records of withdrawn exports and of papers that are gone, and
    vectors of other models or of rows that no longer exist. Search leaves them out anyway."""
    from ..ml import get_embedder

    s = g.s
    live = select(Entity.key).where(Entity.type == "work", Entity.status != "rejected")
    current = select(Extraction.id).where(Extraction.is_current)
    gone = _rows(s, (DocumentChunk.work_key.notin_(live)) | (DocumentChunk.extraction_id.isnot(None)
                                                             & DocumentChunk.extraction_id.notin_(current)))
    links = {c.link_key for c in gone if c.link_key}
    if links:  # read again if the paper comes back (services/documents.pending waits for that)
        s.execute(update(DocumentLink).where(DocumentLink.link_key.in_(links)).values(status="pending"))
    n = remove(s, gone)
    s.execute(delete(ChunkEmbedding).where((ChunkEmbedding.model != get_embedder().name)
                                           | ChunkEmbedding.chunk_key.notin_(select(DocumentChunk.chunk_key))))
    return n


# ---- the first pass over an older library -------------------------------------------------------------

def state(s: Session) -> dict[str, Any]:
    row = s.get(KV, STATE_KEY)
    return dict(row.v) if row is not None and row.v else {}


def set_state(s: Session, v: dict[str, Any]) -> None:
    row = s.get(KV, STATE_KEY)
    if row is None:
        s.add(KV(k=STATE_KEY, v=v))
    else:
        row.v = v
    s.flush()


def is_complete(s: Session) -> bool:
    st = state(s)
    if st:
        return bool(st.get("complete")) and st.get("version") == RECORDS_VERSION
    return s.execute(select(Extraction.id).where(Extraction.kind == "rxf").limit(1)).first() is None


def note_first_paper(s: Session, extraction_id: int) -> bool:
    """A library whose first export is being taken in has nothing older to go through. True when this is it."""
    if not state(s) and s.execute(select(Extraction.id).where(Extraction.kind == "rxf", Extraction.id != extraction_id)
                                  .limit(1)).first() is None:
        set_state(s, {"version": RECORDS_VERSION, "complete": True})
        return True
    return False


BACKFILL_BATCH = 20


def backfill(s: Session, progress: Callable[[int, int], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Derive the records of an older library (or an older shape of them), some papers at a time, each
    batch committed: stopped anywhere, the next run goes on from there."""
    if is_complete(s):
        return {"papers": 0, "complete": True}
    st = state(s)
    cursor = int(st.get("cursor") or 0) if st.get("version") == RECORDS_VERSION else 0
    q = select(func.count()).select_from(Entity).where(Entity.type == "work", Entity.status != "rejected", Entity.id > cursor)
    total, done = s.execute(q).scalar_one(), 0
    while not (cancelled and cancelled()):
        works = s.execute(select(Entity).where(Entity.type == "work", Entity.status != "rejected", Entity.id > cursor)
                          .order_by(Entity.id).limit(BACKFILL_BATCH)).scalars().all()
        g = Graph(s)
        for w in works:
            refresh_work(g, w)
        cursor = works[-1].id if works else cursor
        done += len(works)
        complete = len(works) < BACKFILL_BATCH
        set_state(s, {"version": RECORDS_VERSION, "cursor": cursor, "complete": complete})
        s.commit()
        if progress:
            progress(done, total)
        if complete:
            return {"papers": done, "complete": True}
    return {"papers": done, "complete": False}


# ---- vectors ------------------------------------------------------------------------------------------

GROUPS: dict[str, tuple[str, ...]] = {"records": STRUCTURED, "reports": ("report",), "source": ("source", "supplement")}


class _ChunkVectors:
    """Brute-force cosine over chunk vectors, a block at a time. Blocks are kept in memory (as stored,
    16-bit) up to ``BUDGET`` bytes per process; what does not fit is read from the database on every
    search, so a library of any size never has all its vectors in memory."""

    BLOCK = 4096
    BUDGET = 256 * 1024 * 1024

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # (db, model, group) -> [version, blocks, id of the last cached row, everything cached]
        self._data: dict[tuple[str, str, str], list] = {}
        self.reads = 0  # blocks read from the database (tests, diagnostics)

    def _used(self) -> int:
        return sum(b[-1].nbytes for d in self._data.values() for b in d[1])

    def blocks(self, s: Session, model: str, group: str) -> Iterator[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
        """(row ids, source kinds, entity types, vectors) of one group, in row order."""
        row = s.get(KV, VERSION_KEY)
        version = int((row.v or {}).get("v", 0)) if row else 0
        key = (str(s.get_bind().url), model, group)
        with self._lock:
            hit = self._data.get(key)
            if hit is None or hit[0] != version:
                hit = self._data[key] = [version, [], 0, False]
            cached, last, whole = list(hit[1]), hit[2], hit[3]
        yield from cached
        while not whole:
            block = self._read(s, model, group, last)
            if block is None:
                with self._lock:
                    if self._data.get(key) is hit and last == hit[2]:
                        hit[3] = True
                return
            with self._lock:
                if self._data.get(key) is hit and last == hit[2] and self._used() + block[-1].nbytes <= self.BUDGET:
                    hit[1].append(block)
                    hit[2] = int(block[0][-1])
            last = int(block[0][-1])
            yield block

    def _read(self, s: Session, model: str, group: str, after: int):
        self.reads += 1
        rows = s.execute(select(DocumentChunk.id, DocumentChunk.source_kind, DocumentChunk.entity_key, ChunkEmbedding.vec)
                         .join(ChunkEmbedding, (ChunkEmbedding.chunk_key == DocumentChunk.chunk_key) & (ChunkEmbedding.model == model))
                         .where(DocumentChunk.source_kind.in_(GROUPS[group]), DocumentChunk.id > after)
                         .order_by(DocumentChunk.id).limit(self.BLOCK)).all()
        if not rows:
            return None
        dim = len(rows[0].vec) // 2
        mat = np.zeros((len(rows), dim), dtype=np.float16)
        for i, r in enumerate(rows):
            if len(r.vec) == dim * 2:
                mat[i] = np.frombuffer(r.vec, dtype=np.float16)
        return (np.array([r.id for r in rows], dtype=np.int64), np.array([r.source_kind for r in rows]),
                np.array([(r.entity_key or "work:").split(":", 1)[0] for r in rows]), mat)

    def nearest(self, s: Session, model: str, qvec: np.ndarray, kinds: tuple[str, ...], types: tuple[str, ...] | None = None,
                most: int = 2000, only: list[int] | None = None) -> list[int]:
        """Row ids by similarity, best first (ties by id), of these source kinds and entity types; ``only``: among
        these rows."""
        ids, sims = [], []
        for group, members in GROUPS.items():
            if not set(members) & set(kinds):
                continue
            for bid, bkind, btype, mat in self.blocks(s, model, group):
                if mat.shape[1] != qvec.shape[0]:
                    continue
                keep = np.ones(len(bid), dtype=bool)
                if not set(members) <= set(kinds):
                    keep &= np.isin(bkind, list(kinds))
                if types is not None:
                    keep &= np.isin(btype, list(types))
                if only is not None:
                    keep &= np.isin(bid, only)
                if keep.any():
                    # rounded: the last digits depend on how many rows are multiplied at once, ties must not
                    sim = np.round(mat.astype(np.float32) @ qvec, 4)
                    ids.append(bid[keep])
                    sims.append(sim[keep])
        if not ids:
            return []
        all_ids, all_sims = np.concatenate(ids), np.concatenate(sims)
        if len(all_ids) > most:
            top = np.argpartition(-all_sims, most - 1)[:most]
            all_ids, all_sims = all_ids[top], all_sims[top]
        return [int(i) for i in all_ids[np.lexsort((all_ids, -all_sims))]]

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


CHUNK_VECTORS = _ChunkVectors()
