# SPDX-License-Identifier: Apache-2.0
"""Search over what the papers themselves said (pipeline/evidence_index.py) and over the passages of
attached documents. ``find`` gives the rows of both channels (words, vectors) that still have a
source; services/search.py turns them into results, entity by entity or as passages."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable

import numpy as np
from sqlalchemy import case, func, literal, or_, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..db.models import ChunkEmbedding, DocumentChunk, DocumentLink, Edge, Entity, Extraction, ReviewCard, Work
from ..db.session import fts_unavailable, has_fts
from ..db.models import SOURCE_EDGE_TYPES as SOURCE_TYPES
from ..pipeline.evidence_index import CHUNK_VECTORS, PASSAGES, STRUCTURED, field_of, has_index, is_complete
from ..text import search_units

if TYPE_CHECKING:
    from .search import Filters

PER_CHANNEL = 200
WINDOW = 200  # candidates checked at a time: when filters drop many, the next ones are looked at
MAX_LOOKED_AT = 2000
RRF_K = 60


@dataclass
class Found:
    id: int
    kind: str
    entity_id: int  # the entity a record is about, the paper for an issue or a passage
    work_id: int
    link_status: str | None = None  # of the paper's link to the entity
    fused: float = 0.0
    rank: int = MAX_LOOKED_AT  # its best place, among words or among vectors
    by_word: bool = False


# ---- what still stands -------------------------------------------------------------------------

def valid(s: Session, ids: list[int], f: "Filters") -> dict[int, Found]:
    """Of these rows, the ones whose export is current, whose paper, entity, link and card stand, and that
    match the type and logic-jump filters. Checked here, on every search, so nothing that was
    withdrawn or rejected comes back through an index that is not refreshed yet."""
    from .cards import alive_cards

    if not ids:
        return {}
    c = DocumentChunk
    rows = s.execute(select(c.id, c.work_key, c.entity_key, c.extraction_id, c.link_key, c.source_kind, c.meta_json)
                     .where(c.id.in_(ids))).all()
    keys = {k for r in rows for k in (r.work_key, r.entity_key) if k}
    ents = {e.key: e for e in s.execute(select(Entity.id, Entity.key, Entity.type, Entity.status)
                                        .where(Entity.key.in_(keys), Entity.status != "rejected")).all()}
    exs = {r.extraction_id for r in rows if r.extraction_id is not None}
    current = set(s.execute(select(Extraction.id).where(Extraction.id.in_(exs), Extraction.is_current)).scalars()) if exs else set()
    links = {r.link_key for r in rows if r.link_key}
    active = set(s.execute(select(DocumentLink.link_key).where(DocumentLink.link_key.in_(links), DocumentLink.active))
                 .scalars()) if links else set()
    papers = {r.work_key for r in rows if r.link_key}  # a file counts while the paper has an export
    kept = set(s.execute(select(Extraction.work_key).where(Extraction.work_key.in_(papers), Extraction.kind == "rxf",
                                                           Extraction.is_current)).scalars()) if papers else set()
    cards = {r.meta_json.get("card_id") for r in rows if r.source_kind == "card"}
    alive = set(s.execute(select(ReviewCard.id).where(ReviewCard.id.in_(cards), alive_cards())).scalars()) if cards else set()
    pairs = {(ents[r.work_key].id, ents[r.entity_key].id) for r in rows
             if r.work_key in ents and r.entity_key in ents and r.entity_key != r.work_key}
    status: dict[tuple[int, int, str], str] = {}
    if pairs:
        for src, dst, etype, st in s.execute(select(Edge.src, Edge.dst, Edge.type, Edge.status).where(
                Edge.src.in_({a for a, _ in pairs}), Edge.dst.in_({b for _, b in pairs}), Edge.type.in_(SOURCE_TYPES))).all():
            status[src, dst, etype] = st
    out = {}
    for r in rows:
        w = ents.get(r.work_key)
        e = ents.get(r.entity_key) if r.entity_key else w
        meta = r.meta_json or {}
        if (w is None or e is None or e.type not in f.types
                or (r.extraction_id is not None and r.extraction_id not in current)
                or (r.link_key and (r.link_key not in active or r.work_key not in kept))
                or (f.works is not None and r.work_key not in f.works)
                or (r.source_kind == "card" and meta.get("card_id") not in alive)
                or (f.logic_jump is not None and bool(meta.get("logic_jump")) != f.logic_jump)
                or (f.logic_jump is not None and r.source_kind != "claim_statement")):
            continue
        link = None
        if e.id != w.id:
            wanted = (meta["stance"],) if meta.get("stance") else SOURCE_TYPES
            found = [status[w.id, e.id, t] for t in wanted if (w.id, e.id, t) in status]
            if not any(x != "rejected" for x in found):
                continue
            link = "confirmed" if "confirmed" in found else "auto"
        if not f.include_candidates and e.status == "candidate":
            continue
        out[r.id] = Found(r.id, r.source_kind, e.id, w.id, link)
    return out


# ---- two channels --------------------------------------------------------------------------------

def _by_words(s: Session, q: str, kinds: tuple[str, ...], offset: int, limit: int) -> list[int]:
    from .search import _fts_query

    fq = _fts_query(q)
    units, short = search_units(q)
    if fq and has_fts(s, "chunk_fts"):
        try:
            marks = ",".join(f":k{i}" for i in range(len(kinds)))
            ids = list(s.execute(text(
                "select f.rowid from chunk_fts f join document_chunk c on c.id = f.rowid "
                f"where chunk_fts match :q and c.source_kind in ({marks}) order by bm25(chunk_fts), f.rowid limit :n offset :o"),
                {"q": fq, "n": limit, "o": offset, **{f"k{i}": k for i, k in enumerate(kinds)}}).scalars())
            if ids or not short:
                return ids
        except OperationalError as e:  # no trigram tokenizer / no FTS5 in this libsqlite3
            fts_unavailable(s, e)
    # two-character words (trigrams cannot match them), and databases without this index
    terms = short if has_fts(s, "chunk_fts") else [u for u in units if len(u) >= 2] + short
    if not terms:
        return []
    return _containing(s, terms[:8], kinds, offset, limit)


def _containing(s: Session, terms: list[str], kinds: tuple[str, ...], offset: int, limit: int, *where: Any) -> list[int]:
    if not terms:
        return []
    low = func.lower(DocumentChunk.text)
    hit = [low.contains(t, autoescape=True) for t in terms]
    n = sum((case((h, 1), else_=0) for h in hit), literal(0))
    return list(s.execute(select(DocumentChunk.id).where(DocumentChunk.source_kind.in_(kinds), or_(*hit), *where)
                          .order_by(n.desc(), DocumentChunk.id).offset(offset).limit(limit)).scalars())


def find(s: Session, q: str, qvec: np.ndarray, kinds: Iterable[str], f: "Filters", k: int = PER_CHANNEL) -> list[Found]:
    """Rows of these kinds that match, best first: the ranks among words and among vectors fused. Each
    channel goes on until it has ``k`` that stand, so filters do not empty it."""
    from ..ml import get_embedder

    kinds = tuple(kinds)
    if not kinds or not has_index(s):
        return []
    seen: dict[int, Found] = {}
    looked: dict[int, Found | None] = {}

    def check(ids: list[int]) -> list[Found]:
        new = [i for i in ids if i not in looked]
        good = valid(s, new, f)
        looked.update({i: good.get(i) for i in new})
        return [x for i in ids if (x := looked[i]) is not None]

    def take(rank: int, x: Found) -> None:
        seen[x.id] = x
        x.fused += 1.0 / (RRF_K + rank + 1)
        x.rank = min(x.rank, rank)

    rank = 0
    for offset in range(0, MAX_LOOKED_AT, WINDOW):
        if f.works is None:
            ids = _by_words(s, q, kinds, offset, WINDOW)
        else:  # the rows of these papers only, not the best of all papers
            ids = _containing(s, terms_of(q)[:24], kinds, offset, WINDOW, DocumentChunk.work_key.in_(f.works))
        for x in check(ids)[:k - rank]:
            x.by_word = True
            take(rank, x)
            rank += 1
        if rank >= k or len(ids) < WINDOW:
            break
    mine = list(s.execute(select(DocumentChunk.id).where(DocumentChunk.work_key.in_(f.works))).scalars()) if f.works is not None else None
    near = CHUNK_VECTORS.nearest(s, get_embedder().name, qvec, kinds, tuple(f.types), most=MAX_LOOKED_AT, only=mine)
    rank = 0
    for start in range(0, len(near), WINDOW):
        for x in check(near[start:start + WINDOW])[:k - rank]:
            take(rank, x)
            rank += 1
        if rank >= k:
            break
    return sorted(seen.values(), key=lambda x: (-x.fused, x.id))


# ---- how a row is shown --------------------------------------------------------------------------

SNIPPET = 280
_BREAK = re.compile(r"(?<=[.!?。！？;；\n])\s*")


def terms_of(q: str) -> list[str]:
    units, short = search_units(q)
    from .search import _STOP

    return [u for u in dict.fromkeys([*units, *short]) if (len(u) >= 3 and u not in _STOP) or not u.isascii()]


def snippet(body: str, terms: list[str], width: int = SNIPPET) -> tuple[int, int]:
    """The stretch of ``body`` that holds most of the searched words, as (start, end). It is always a
    piece of the stored text, cut at a sentence where one ends near."""
    if len(body) <= width:
        return 0, len(body)
    low = body.lower()
    if len(low) != len(body):  # a few letters change length in lower case: positions would be off
        low = body
    hits = sorted((m.start(), t) for t in terms for m in re.finditer(re.escape(t), low))
    start = 0
    if hits:
        best, at, span = 0, 0, 0
        for i, (p, _t) in enumerate(hits):  # most different words; of those, where they stand closest
            seen: dict[str, int] = {}
            for q, t in hits[i:]:
                if q + len(t) > p + width:
                    break
                seen.setdefault(t, q + len(t))
            if len(seen) > best or (len(seen) == best and max(seen.values(), default=p) - p < span):
                best, at, span = len(seen), p, max(seen.values(), default=p) - p
        room = width - span  # what is before must not push the words out at the end
        cuts = [m.end() for m in _BREAK.finditer(body) if at - min(room, width // 3) <= m.end() <= at]
        start = min(cuts) if cuts else max(0, at - min(room, width // 4))
    end = min(len(body), start + width)
    if end < len(body):
        least = at + span if hits else 0
        cuts = [m.start() for m in _BREAK.finditer(body) if start + width // 2 <= m.start() <= end]
        space = body.rfind(" ", start + width // 2, end)
        end = max([c for c in cuts if c >= least] or [space if space > least else end])
    return start, end


def locator_of(row: DocumentChunk) -> dict[str, Any]:
    return {k: v for k, v in (row.locator_json or {}).items() if k not in ("path", "card")}


def verification(row: DocumentChunk, link_status: str | None, contested: bool = False) -> str:
    """``checked``: a person or a check against the paper confirmed what it says; ``disputed``: that
    found otherwise; ``located``: taken from the document itself, at a known place; else ``unverified``."""
    said = (row.meta_json or {}).get("verification")
    if said in ("checked", "disputed"):
        return said
    if link_status == "confirmed":
        return "checked"
    if said == "located" or row.source_kind in ("source", "supplement"):
        return "located"
    return "unverified"


def view(row: DocumentChunk, x: Found, work: dict[str, Any], q_terms: list[str], relevance: float | None = None) -> dict[str, Any]:
    """One piece of evidence, as every interface returns it."""
    start, end = snippet(row.text, q_terms)
    low = row.text.lower()
    meta = row.meta_json or {}
    out: dict[str, Any] = {
        "source_kind": row.source_kind, "chunk_key": row.chunk_key, "work_key": row.work_key, "work_id": x.work_id,
        "title": work["title"], "year": work["year"], "item_path": row.item_path, "locator": locator_of(row),
        "snippet": row.text[start:end], "clipped": [start > 0, end < len(row.text)],
        "terms": [t for t in q_terms if t in low], "verification": verification(row, x.link_status),
        "relevance": round(relevance, 4) if relevance is not None else None}
    if row.source_kind in STRUCTURED:
        # which part of the record has the words: a condition is shown as one
        best = max(meta.get("fields", []), key=lambda sp: (sum(t in low[sp[1]:sp[2]] for t in q_terms), -sp[1]), default=None)
        if best is not None and any(t in low[best[1]:best[2]] for t in q_terms):
            out["field"] = best[0]
        for name in ("boundary", "evidence"):
            if v := field_of(row, name):
                out[name] = v
        for name in ("evidence_type", "stance", "severity", "role", "origin", "card_id"):
            if meta.get(name) is not None:
                out[name] = meta[name]
        if row.source_kind == "claim_statement":
            out["logic_jump"] = bool(meta.get("logic_jump"))
            out["statement"] = field_of(row, "text")
        if row.source_kind == "question":
            out["question"] = row.text
            out["parent"] = meta.get("parent")
    else:
        out["role"] = meta.get("role")
        out["file"] = meta.get("name")
    return out


def parent_key(row: DocumentChunk) -> tuple[str | None, str]:
    """What a record is about inside its export: a statement and the questions it answers share it."""
    return row.source_sha, (row.meta_json or {}).get("of") or row.item_path or row.chunk_key


def add_parents(s: Session, views: list[dict[str, Any]]) -> None:
    """A question is only how an item was found. What is shown with it is the item's own words, with the
    place and the limits they were given with."""
    want = {v["parent"] for v in views if v.get("parent")}
    rows = {c.chunk_key: c for c in s.execute(select(DocumentChunk).where(DocumentChunk.chunk_key.in_(want))).scalars()} if want else {}
    for v in views:
        row = rows.get(v.get("parent"))
        if row is None:
            continue
        v["statement"] = field_of(row, "text") or row.text[:SNIPPET]
        for name in ("boundary", "evidence"):
            if x := field_of(row, name):
                v[name] = x
        if row.source_kind == "claim_statement":
            v["logic_jump"] = bool((row.meta_json or {}).get("logic_jump"))


def fields_of(row: DocumentChunk) -> list[dict[str, Any]]:
    """Every field of a record with all its values, and who it comes from (None: nobody wrote it down)."""
    meta = row.meta_json or {}
    out: dict[str, dict[str, Any]] = {}
    for name, a, b in meta.get("fields", []):
        out.setdefault(name, {"name": name, "values": [], "origin": meta.get("origins", {}).get(name)})["values"].append(row.text[a:b])
    return list(out.values())


def works_of(s: Session, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    return {i: {"title": name, "year": year, "key": key} for i, name, key, year in s.execute(
        select(Entity.id, Entity.canonical_name, Entity.key, Work.year).outerjoin(Work, Work.entity_id == Entity.id)
        .where(Entity.id.in_(set(ids)))).all()}


def rows_of(s: Session, ids: Iterable[int]) -> dict[int, DocumentChunk]:
    ids = list(ids)
    out: dict[int, DocumentChunk] = {}
    for i in range(0, len(ids), 500):
        out.update({c.id: c for c in s.execute(select(DocumentChunk).where(DocumentChunk.id.in_(ids[i:i + 500]))).scalars()})
    return out


def statements(s: Session, e: Entity) -> list[dict[str, Any]]:
    """Every place where a paper says something about this asset (for a claim: states it, or its opposite),
    each with its own fields, conditions and questions: two papers, or two passages of one, are not
    folded together and none replaces another."""
    from .search import Filters

    if not has_index(s):
        return []
    ids = list(s.execute(select(DocumentChunk.id).where(
        DocumentChunk.entity_key == e.key, DocumentChunk.source_kind.in_(("claim_statement", "asset_context", "question"))))
        .scalars())
    good = valid(s, ids, Filters(types=(e.type,)))
    rows, works = rows_of(s, good), works_of(s, [x.work_id for x in good.values()])
    asked: dict[tuple[str | None, str], list[DocumentChunk]] = defaultdict(list)
    for r in sorted((r for r in rows.values() if r.source_kind == "question"), key=lambda r: r.seq):
        asked[parent_key(r)].append(r)
    files = {(f.work_key, f.doc): {"link_key": f.link_key, "name": f.name, "mime": f.mime} for f in s.execute(select(DocumentLink).where(
        DocumentLink.work_key.in_({r.work_key for r in rows.values()}), DocumentLink.active)).scalars()} if rows else {}
    out = []
    for i, x in good.items():
        r = rows[i]
        qs = asked.get(parent_key(r), [])
        if r.source_kind == "question":
            if (r.meta_json or {}).get("parent") or r is not qs[0]:
                continue  # shown with what it asks about; an item with nothing but questions is shown once
        v = dict(view(r, x, works[x.work_id], []), via=None, fields=fields_of(r) if r.source_kind != "question" else [],
                 questions=[q.text for q in qs], item_path=(r.meta_json or {}).get("of") or r.item_path, source_sha=r.source_sha)
        v["document"] = files.get((r.work_key, v["locator"].get("doc")))
        out.append(v)
    if e.type != "claim":
        return sorted(out, key=lambda v: (-(v["year"] or 0), v["work_id"], v["item_path"]))
    direct = {(v["work_id"], v["stance"]) for v in out}
    # papers that state something else, which a model found to entail this claim (never against it)
    for ed, key, name, year in s.execute(
            select(Edge, Entity.key, Entity.canonical_name, Work.year).join(Entity, Entity.id == Edge.src)
            .outerjoin(Work, Work.entity_id == Entity.id)
            .where(Edge.dst == e.id, Edge.type.in_(("supports", "contradicts")), Edge.status != "rejected",
                   Entity.type == "work", Entity.status != "rejected")).all():
        a = ed.attrs or {}
        if a.get("via") and (ed.src, ed.type) not in direct:
            out.append({"source_kind": "claim_statement", "chunk_key": None, "work_key": key, "work_id": ed.src, "title": name,
                        "year": year, "item_path": "", "locator": {}, "statement": None, "stance": ed.type, "evidence": ed.evidence,
                        "boundary": a.get("boundary"), "evidence_type": a.get("evidence_type"), "logic_jump": bool(a.get("logic_jump")),
                        "verification": "checked" if ed.status == "confirmed" else "unverified", "via": a["via"],
                        "fields": [], "questions": [], "document": None, "source_sha": None})
    return sorted(out, key=lambda v: (v["stance"] != "supports", v["via"] is not None, -(v["year"] or 0), v["work_id"], v["item_path"]))


def status(s: Session) -> dict[str, Any]:
    """What the index covers: are the records of every paper in it, do all rows have a vector of the
    current model, and what became of the attached files."""
    from ..ml import ModelUnavailable, get_embedder

    if not has_index(s):
        return {"records": "missing", "chunks": {}, "without_vector": 0, "documents": {}}
    kinds = dict(s.execute(select(DocumentChunk.source_kind, func.count()).group_by(DocumentChunk.source_kind)).all())
    docs: dict[str, dict[str, int]] = defaultdict(dict)
    for role, st, n in s.execute(select(DocumentLink.role, DocumentLink.status, func.count()).where(DocumentLink.active)
                                 .group_by(DocumentLink.role, DocumentLink.status)).all():
        docs[role][st] = n
    try:
        model = get_embedder().name
        with_vec = s.execute(select(func.count()).select_from(ChunkEmbedding).where(ChunkEmbedding.model == model)).scalar_one()
    except ModelUnavailable:
        with_vec = 0
    return {"records": "ready" if is_complete(s) else "partial", "chunks": kinds,
            "without_vector": max(0, sum(kinds.values()) - with_vec), "documents": dict(docs)}


__all__ = ["PASSAGES", "Found", "find", "snippet", "statements", "status", "terms_of", "valid", "view"]
