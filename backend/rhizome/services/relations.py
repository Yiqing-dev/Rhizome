# SPDX-License-Identifier: Apache-2.0
"""Relations between the findings of different papers: an open point here and a method there, data that
could test a claim, two methods resting on one assumption.

The scan is local. It does not compare two names but two *statements*: what one paper needs (the test it
asks for, when its method fails, what its data lack) with what another offers (what its data are good
for, what its method does), each kind of pair for the relation it could be (``RULES``). Being alike is only a
reason to ask: every find is a question (``ReviewItem(kind="relation")``) with the words of both papers, and
an edge comes only from the user's yes (``decisions.relate``).

Every new source is looked at (services/discovery_state.py), whatever number of questions is shown at a
time: what is found beyond that is kept with its source (status ``held``) and comes up when there is room."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db.models import (
    ASSET_TYPES,
    RELATION_TYPES,
    SOURCE_EDGE_TYPES,
    DiscoveryState,
    DocumentChunk,
    Edge,
    Entity,
    EntityAlias,
    ReviewItem,
    utcnow,
)
from ..i18n import _
from ..ml import ModelUnavailable, get_embedder
from ..pipeline import decisions
from ..pipeline import relation_rules as rules
from ..pipeline.evidence_index import CHUNK_VECTORS
from ..pipeline.graph import Graph, embed_texts, entity_text
from ..text import norm
from . import discovery_state as state
from .discovery_state import best_first

log = logging.getLogger(__name__)

TASK = "relations"
KINDS = ("claim_statement", "asset_context", "issue")
BATCH = 32  # sources read together
LOOKED_AT = 12  # per statement, how many of the nearest that qualify are read closely
KEPT = 12  # finds kept per source ...
PER_TYPE = 3  # ... and per relation
PER_RUN = 20  # questions added at a time
PER_SOURCE = 3  # ... of them about one source
MAX_WAITING = 60  # questions waiting for an answer
REFS = 3  # places quoted per side
JUDGED = 25  # questions a model is asked about in one go
PROMPT_VERSION = "relation-review-v1"

Fields = dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class Rule:
    """``need`` and ``offer``: which statements of what are compared; the relation runs from ``start``."""
    name: str
    type: str
    need: Fields
    offer: Fields
    start: str = "offer"
    status: str = "tentative"


DATA = ("unique_properties", "experimental_design")
RULES = (
    # an open point (or a question several papers share), and what could settle it
    Rule("problem", "solves", {"work": ("test", "text"), "concept": ("definition", "name")}, {"method": ("io", "name"), "idea": ("text", "abstraction")}),
    # what a claim or method still needs to be tested with, and data that have it
    Rule("validation", "validates", {"claim": ("doubt", "alternative_explanations"), "method": ("assumptions",)},
         {"dataset": ("validation_value", *DATA)}, status="potential"),
    Rule("assumption", "shares_assumption", {"method": ("assumptions",), "claim": ("boundary",)}, {"method": ("assumptions",), "claim": ("boundary",)}),
    Rule("violation", "violates_assumption", {"method": ("failure_conditions", "assumptions"), "claim": ("boundary",)},
         {"dataset": ("limitations", *DATA), "observation": ("text", "context")}),
    Rule("same_task", "alternative_to", {"method": ("io",)}, {"method": ("io",)}),
    Rule("same_principle", "alternative_to", {"idea": ("abstraction",)}, {"idea": ("abstraction",)}),
    Rule("prerequisite", "requires", {"idea": ("prerequisites",)}, {"dataset": (*DATA, "name"), "method": ("io", "name")}, start="need"),
    Rule("explanation", "explains", {"observation": ("text",), "claim": ("alternative_explanations",)}, {"claim": ("reasoning", "text"), "idea": ("text",)}),
    Rule("gap", "complements", {"dataset": ("limitations",), "method": ("failure_conditions",)}, {"dataset": DATA, "method": ("io",), "idea": ("text",)}),
    Rule("broader", "generalizes", {"claim": ("text",)}, {"claim": ("text",)}),
)
# compared like with like: the words do not say which of the two is the start, so a pair is asked about once
UNSURE_WAY = tuple(r.type for r in RULES if r.need == r.offer and r.type not in rules.SYMMETRIC_RELATIONS)
# a paper that names something of another paper: field -> the relation this may be
NAMES = {"original_context": "inspired_by", "text": "inspired_by", "components": "requires", "prerequisites": "requires"}

Progress = Callable[[str, int, int], None]


# ---- what there is to compare with -------------------------------------------------------------------------

@dataclass
class Entry:
    """One record as it speaks for one entity (an issue speaks for its paper and for the claims it doubts)."""
    key: str
    type: str
    chunk: str
    at: int  # its row in the matrix
    fields: list[tuple[str, int, int]]  # name, from, to


@dataclass
class Pool:
    s: Session
    entries: list[Entry] = field(default_factory=list)
    by_key: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    papers: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    known: dict[tuple[str, str, str], set[str]] = field(default_factory=lambda: defaultdict(set))
    vectors: np.ndarray | None = None
    names: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    said: Mentions | None = None
    _text: dict[str, str] = field(default_factory=dict)
    _sides: dict[tuple[str, str], np.ndarray] = field(default_factory=dict)

    def words(self, e: Entry, a: int, b: int) -> str:
        return self.text(e.chunk)[a:b]

    def text(self, chunk: str) -> str:
        if chunk not in self._text:
            self.load([chunk])
        return self._text.get(chunk, "")

    def load(self, chunks: Iterable[str]) -> None:
        want = [c for c in dict.fromkeys(chunks) if c not in self._text]
        for i in range(0, len(want), 500):
            self._text.update(self.s.execute(select(DocumentChunk.chunk_key, DocumentChunk.text).where(
                DocumentChunk.chunk_key.in_(want[i:i + 500]))).all())

    def side(self, rule: Rule, which: str) -> np.ndarray:
        """Which entries can stand on this side of a rule."""
        if (rule.name, which) not in self._sides:
            fields: Fields = getattr(rule, which)
            self._sides[rule.name, which] = np.array(
                [any(f in fields.get(e.type, ()) for f, _a, _b in e.fields) for e in self.entries], dtype=bool)
        return self._sides[rule.name, which]


def pool(s: Session) -> Pool:
    """Every statement of a live asset, claim or open point with its vector, the names of assets and
    papers, and the relations answered already. Read once per run."""
    out, g = Pool(s), Graph(s)
    alive = {k: t for k, t in s.execute(select(Entity.key, Entity.type).where(Entity.type.in_((*ASSET_TYPES, "work")), Entity.status != "rejected"))}
    at: dict[int, int] = {}
    for row, chunk, key, kind, meta in s.execute(select(DocumentChunk.id, DocumentChunk.chunk_key, DocumentChunk.entity_key,
                                                        DocumentChunk.source_kind, DocumentChunk.meta_json)
                                                 .where(DocumentChunk.source_kind.in_(KINDS)).order_by(DocumentChunk.id)):
        if key not in alive:
            continue
        spans = [(f, a, b) for f, a, b in (meta or {}).get("fields", [])]
        at[row] = len(at)
        out.entries.append(Entry(key, alive[key], chunk, at[row], spans))
        for claim in {g.resolve_key(k) for k in (meta or {}).get("affects", [])} if kind == "issue" else ():
            if alive.get(claim) == "claim":  # a doubt about a claim: the test it asks for is what the claim needs
                test = [("doubt", a, b) for f, a, b in spans if f == "test"] or [("doubt", a, b) for f, a, b in spans if f == "text"]
                out.entries.append(Entry(claim, "claim", chunk, at[row], test))
    vecs: list[tuple[np.ndarray, np.ndarray]] = []
    for ids, _kinds, _types, mat in CHUNK_VECTORS.blocks(s, get_embedder().name, "records"):
        keep = [i for i, x in enumerate(ids) if int(x) in at]
        if keep:
            vecs.append((np.array([at[int(ids[i])] for i in keep]), mat[keep]))
    problems = [c for c in s.execute(select(Entity).where(Entity.type == "concept", Entity.status != "rejected").order_by(Entity.id)).scalars()
                if (c.attrs or {}).get("axis") == "problem"]
    n = len(at)
    dim = vecs[0][1].shape[1] if vecs else get_embedder().dim
    out.vectors = np.zeros((n + len(problems), dim), dtype=np.float16)
    for where, mat in vecs:
        out.vectors[where] = mat
    for i, c in enumerate(problems):
        body = entity_text(c)
        out._text[f"concept:{c.key}"] = body
        out.entries.append(Entry(c.key, "concept", f"concept:{c.key}", n + i, [("definition", 0, len(body))]))
        out.vectors[n + i] = embed_texts(s, [body])[0]
    for i, e in enumerate(out.entries):
        out.by_key[e.key].append(i)
    w, a = Entity.__table__.alias("w"), Entity.__table__.alias("a")
    for asset, work in s.execute(select(a.c.key, w.c.key).select_from(Edge.__table__.join(w, w.c.id == Edge.src).join(a, a.c.id == Edge.dst)).where(
            Edge.type.in_(SOURCE_EDGE_TYPES), Edge.status != "rejected", w.c.status != "rejected")):
        out.papers[asset].add(work)
    for k, t in alive.items():
        if t == "work":
            out.papers[k].add(k)
    out.known = answered(s, g)
    for key, alias in s.execute(select(Entity.key, EntityAlias.alias).join(Entity, Entity.id == EntityAlias.entity_id).where(
            Entity.type.in_(("dataset", "method", "work")), Entity.status != "rejected")):
        name = norm(alias)
        if _telling(name):
            out.names[name].add(key)
    return out


def answered(s: Session, g: Graph) -> dict[tuple[str, str, str], set[str]]:
    """(type, start, end) -> the evidence the user has seen for it, whatever the answer was."""
    out: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for it in _items(s, "resolved", "skipped", "pending"):
        p = it.payload
        for ends in _ways(p["type"], g.resolve_key(p["src"]), g.resolve_key(p["dst"])):
            out[ends] |= set(p.get("evidence") or [])
    a, b = Entity.__table__.alias("a"), Entity.__table__.alias("b")
    for t, src, dst, attrs in s.execute(select(Edge.type, a.c.key, b.c.key, Edge.attrs).join(a, a.c.id == Edge.src).join(b, b.c.id == Edge.dst)
                                        .where(Edge.type.in_(RELATION_TYPES))):
        for basis in (attrs or {}).get("bases") or []:
            for ends in _ways(t, src, dst):
                out[ends] |= rules.evidence_ids(basis)
    return out


def _ways(etype: str, src: str, dst: str) -> list[tuple[str, str, str]]:
    """What an answer about these two is also an answer to."""
    return [(etype, src, dst), (etype, dst, src)] if etype in UNSURE_WAY else [(etype, src, dst)]


def _items(s: Session, *status: str) -> list[ReviewItem]:
    return list(s.execute(select(ReviewItem).where(ReviewItem.kind == "relation", ReviewItem.status.in_(status)).order_by(ReviewItem.id)).scalars())


def _telling(name: str) -> bool:
    """A name that means something where it turns up in a sentence."""
    from .search import _STOP

    words = name.split()
    return len(name) >= 4 and not name.isdigit() and not all(w in _STOP or w.isdigit() for w in words)


# ---- the scan -------------------------------------------------------------------------------------------------

def bar() -> float:
    return get_settings().thresholds.relation_sim


def due(s: Session) -> bool:
    """Something new to look at, or finds kept back that there is room for now."""
    c = state.counts(s, TASK)
    if c["held"] and waiting(s) < MAX_WAITING:
        return True
    return state.collect(s, TASK) > 0


def waiting(s: Session) -> int:
    return s.execute(select(func.count()).select_from(ReviewItem).where(ReviewItem.kind == "relation", ReviewItem.status == "pending")).scalar_one()


def discover(s: Session, *, full: bool = False, stop: Callable[[], str | None] = lambda: None,
             progress: Progress = lambda *_a: None) -> dict[str, Any]:
    """Go through what is new (``full``: everything once more), then ask about the best finds. A batch is
    committed as it is done: a stopped or failed run goes on with the sources it did not finish."""
    total = state.collect(s, TASK, full)
    s.commit()
    out: dict[str, Any] = {"status": "done", "scanned": 0, "filtered": 0, "found": 0, "failed": 0, "queued": 0}
    tried: set[int] = set()
    if total:
        p = pool(s)
        while rows := state.take(s, TASK, BATCH, tried):
            if out["scanned"] and (why := stop()):  # a slice does at least one batch
                out["status"] = why
                break
            tried |= {r.id for r in rows}
            for k, n in _scan(s, p, rows).items():
                out[k] += n
            s.commit()
            progress("relations", out["scanned"] + out["failed"], total)
    if out["status"] != "cancelled":
        out["queued"] = push(s)
        s.commit()
    c = state.counts(s, TASK)
    return {**out, "left": c["pending"], "held": c["held"]}


def _scan(s: Session, p: Pool, rows: list[DiscoveryState]) -> Counter:
    """One batch. If it fails its sources are tried one by one, so that one of them does not hold up the rest."""
    try:
        with s.begin_nested():
            return _look(p, rows)
    except (DBAPIError, ModelUnavailable, MemoryError):  # nothing to do with these sources: the run ends here
        raise
    except Exception as e:
        if len(rows) > 1:
            return sum((_scan(s, p, [r]) for r in rows), Counter())
        log.warning("relations of %s not looked at: %s", rows[0].source_key, e)
        state.fail(s, rows[0], f"{type(e).__name__}: {e}")
        return Counter(failed=1)


@dataclass
class Find:
    type: str
    src: str
    dst: str
    rule: str
    status: str
    score: float
    src_refs: list[tuple[float, str, str, int, int]]  # score, chunk, field, from, to
    dst_refs: list[tuple[float, str, str, int, int]]

    def packed(self) -> dict[str, Any]:
        return {"type": self.type, "src": self.src, "dst": self.dst, "rule": self.rule, "status": self.status, "score": round(self.score, 4),
                "src_refs": [list(r[1:]) for r in self.src_refs], "dst_refs": [list(r[1:]) for r in self.dst_refs]}


def _look(p: Pool, rows: list[DiscoveryState]) -> Counter:
    asked: list[tuple[str, Rule, str, Entry, tuple[str, int, int]]] = []  # source, rule, its side, entry, field
    for r in rows:
        for i in p.by_key.get(r.source_key, ()):
            e = p.entries[i]
            for rule in RULES:
                sides = ("need",) if rule.need == rule.offer else ("need", "offer")
                for side in sides:
                    asked += [(r.source_key, rule, side, e, f) for f in e.fields if f[0] in getattr(rule, side).get(e.type, ())]
    p.load(e.chunk for _k, _r, _s, e, _f in asked)
    texts = [p.words(e, f[1], f[2]) for _k, _r, _s, e, f in asked]
    finds: dict[str, dict[tuple[str, str, str], Find]] = defaultdict(dict)
    filtered = 0
    if texts and p.vectors is not None and len(p.vectors):
        own = embed_texts(p.s, texts)
        sims = own @ p.vectors.astype(np.float32).T if own.shape[1] == p.vectors.shape[1] else np.zeros((len(texts), len(p.vectors)))
        row_of = np.array([e.at for e in p.entries])
        close: list[tuple[int, int]] = []  # question, entry
        floor = bar() * 0.5
        for q, (key, rule, side, _e, _f) in enumerate(asked):
            sim = np.where(p.side(rule, "offer" if side == "need" else "need"), sims[q][row_of], -1.0)
            taken = 0
            for j in best_first(sim, floor):  # as far down as it takes: what does not qualify uses up no place
                if not _qualifies(p, key, p.entries[j].key):
                    filtered += 1
                    continue
                close.append((q, j))
                taken += 1
                if taken >= LOOKED_AT:
                    break
        filtered += _read_closely(p, asked, own, close, finds)
    for r in rows:
        _named(p, r.source_key, finds[r.source_key])
        best = _kept(p, finds[r.source_key].values())
        r.status, r.result_ref = ("held", {"held": [f.packed() for f in best]}) if best else ("done", None)
    return Counter(scanned=len(rows), filtered=filtered, found=sum(len(finds[r.source_key]) for r in rows))


def _qualifies(p: Pool, key: str, other: str) -> bool:
    """Two different things that no paper brings together already."""
    return key != other and not (p.papers.get(key, set()) & p.papers.get(other, set()))


def _read_closely(p: Pool, asked: list, own: np.ndarray, close: list[tuple[int, int]], finds: dict[str, dict]) -> int:
    """Compare statement with statement, not with the whole record it stands in."""
    p.load(p.entries[j].chunk for _q, j in close)
    parts: list[tuple[int, int, tuple[str, int, int]]] = []
    for q, j in close:
        _key, rule, side, _e, _f = asked[q]
        wanted = getattr(rule, "offer" if side == "need" else "need").get(p.entries[j].type, ())
        parts += [(q, j, f) for f in p.entries[j].fields if f[0] in wanted]
    if not parts:
        return 0
    distinct = {t: i for i, t in enumerate(dict.fromkeys(p.words(p.entries[j], f[1], f[2]) for _q, j, f in parts))}
    vecs = embed_texts(p.s, list(distinct))
    least, dropped = bar(), 0
    for q, j, f in parts:
        key, rule, side, e, mine = asked[q]
        other = p.entries[j]
        score = float(own[q] @ vecs[distinct[p.words(other, f[1], f[2])]])
        if score < least:
            dropped += 1
            continue
        here, there = (score, e.chunk, *mine), (score, other.chunk, *f)
        (src, a), (dst, b) = ((key, here), (other.key, there)) if side == rule.start else ((other.key, there), (key, here))
        _add(finds[key], rule.type, src, dst, rule.name, rule.status, score, a, b)
    return dropped


def _add(finds: dict[tuple[str, str, str], Find], etype: str, src: str, dst: str, rule: str, status: str, score: float, a: tuple, b: tuple) -> None:
    if etype in (*rules.SYMMETRIC_RELATIONS, *UNSURE_WAY) and dst < src:
        src, dst, a, b = dst, src, b, a
    f = finds.get((etype, src, dst))
    if f is None:
        finds[etype, src, dst] = Find(etype, src, dst, rule, status, score, [a], [b])
        return
    f.score = max(f.score, score)
    for refs, x in ((f.src_refs, a), (f.dst_refs, b)):
        same = next((i for i, y in enumerate(refs) if y[1:] == x[1:]), None)
        if same is None:
            refs.append(x)
        elif refs[same][0] < x[0]:
            refs[same] = x
        refs.sort(key=lambda y: (-y[0], y[1], y[3]))
        del refs[REFS:]


def _named(p: Pool, key: str, finds: dict[tuple[str, str, str], Find]) -> None:
    """Assets and papers of others that this one's text names, and texts of others that name this one."""
    said = mentions(p)
    for i, span, other in [*said.by_text.get(key, ()), *said.by_name.get(key, ())]:
        e = p.entries[i]
        etype = NAMES[span[0]]
        if not _qualifies(p, e.key, other) or etype == "requires" and other.startswith("work:"):
            continue
        had = finds.get((etype, e.key, other))
        where = (1.0, e.chunk, *span)
        theirs = p.entries[p.by_key[other][0]] if p.by_key.get(other) else None
        first = [(1.0, theirs.chunk, *x) for x in theirs.fields[:1]] if theirs else []
        # being named says more than being alike, whatever was found before
        finds[etype, e.key, other] = Find(etype, e.key, other, "named", "tentative", 1.0,
                                          [where, *(r for r in (had.src_refs if had else ()) if r[1:] != where[1:])][:REFS],
                                          had.dst_refs if had and had.dst_refs else first)


@dataclass
class Mentions:
    by_text: dict[str, list[tuple[int, tuple[str, int, int], str]]] = field(default_factory=lambda: defaultdict(list))
    by_name: dict[str, list[tuple[int, tuple[str, int, int], str]]] = field(default_factory=lambda: defaultdict(list))


def mentions(p: Pool) -> Mentions:
    """Which idea or method names which asset or paper in its own words. Read through once per run."""
    if p.said is None:
        p.said = Mentions()
        starts: dict[str, list[list[str]]] = defaultdict(list)
        for name in p.names:
            words = name.split()
            starts[words[0]].append(words)
        texts = [(i, e, f) for i, e in enumerate(p.entries) if e.type in ("idea", "method") for f in e.fields
                 if f[0] in NAMES and not (e.type == "method" and f[0] == "text")]
        p.load(e.chunk for _i, e, _f in texts)
        for i, e, f in texts:
            words = norm(p.words(e, f[1], f[2])).split()
            for at, w in enumerate(words):
                for name in starts.get(w, ()):
                    if words[at:at + len(name)] == name:
                        for other in p.names[" ".join(name)]:
                            p.said.by_text[e.key].append((i, f, other))
                            p.said.by_name[other].append((i, f, other))
    return p.said


def _kept(p: Pool, finds: Iterable[Find]) -> list[Find]:
    per, out = Counter(), []
    for f in sorted(finds, key=lambda f: (-f.score, f.type, f.src, f.dst)):
        seen = p.known.get((f.type, f.src, f.dst))
        if seen and all(rules.ref_id(_ref(p.s, r[1:])) in seen for r in (*f.src_refs, *f.dst_refs)):
            continue  # answered on this evidence
        # what many ideas share is a concept's business (services/concepts.py), not one of every two of them
        if per[f.type] < (1 if f.rule == "same_principle" else PER_TYPE) and len(out) < KEPT:
            per[f.type] += 1
            out.append(f)
    return out


# ---- asking ------------------------------------------------------------------------------------------------------

def _ref(s: Session, at: Iterable[Any]) -> dict[str, Any]:
    """The words a find rests on, as they are in the library now ({}: gone)."""
    chunk, name, a, b = at
    if chunk.startswith("concept:"):
        c = Graph(s).by_key(chunk.split(":", 1)[1])
        return {} if c is None else {"key": c.key, "field": "definition", "text": entity_text(c)[:1000]}
    row = s.execute(select(DocumentChunk).where(DocumentChunk.chunk_key == chunk)).scalar_one_or_none()
    if row is None:
        return {}
    return {"work": row.work_key, "rxf": row.source_sha, "path": row.item_path, "field": "test" if name == "doubt" and _is(row, "test", a) else
            "text" if name == "doubt" else name, "text": row.text[a:b], "chunk_key": chunk,
            "locator": {k: v for k, v in (row.locator_json or {}).items() if k in ("evidence", "pages", "label", "doc")}}


def _is(row: DocumentChunk, name: str, at: int) -> bool:
    return any(f == name and a == at for f, a, _b in (row.meta_json or {}).get("fields", []))


def push(s: Session, most: int | None = None) -> int:
    """Ask about the best finds there is room for; the others stay with their sources."""
    room = min(most or PER_RUN, MAX_WAITING - waiting(s))
    rows = list(s.execute(select(DiscoveryState).where(DiscoveryState.task == TASK, DiscoveryState.status == "held").order_by(DiscoveryState.id)).scalars())
    if not rows or room <= 0:
        return 0
    finds = sorted(((f, r) for r in rows for f in r.result_ref["held"]), key=lambda x: (-x[0]["score"], x[1].id, x[0]["type"], x[0]["src"], x[0]["dst"]))
    g, asked, per = Graph(s), 0, Counter()
    used: set[int] = set()
    together = _together(s, g)
    for f, r in finds:
        if asked >= room:
            break
        if f["rule"] == "same_principle" and any({f["src"], f["dst"]} <= grp for grp in together):
            used.add(id(f))
            continue
        if per[r.id] >= PER_SOURCE:
            continue
        used.add(id(f))
        if _ask(g, f):
            asked += 1
            per[r.id] += 1
    for r in rows:
        left = [f for f in r.result_ref["held"] if id(f) not in used]
        r.status, r.result_ref = ("held", {"held": left}) if left else ("done", None)
    s.flush()
    return asked


def _together(s: Session, g: Graph) -> list[set[str]]:
    """Assets under one concept, or in one question about a possible concept."""
    out: dict[int, set[str]] = defaultdict(set)
    a = Entity.__table__.alias("a")
    for concept, key in s.execute(select(Edge.dst, a.c.key).join(a, a.c.id == Edge.src).where(Edge.type == "has_concept", Edge.status != "rejected")):
        out[concept].add(key)
    waiting_ = s.execute(select(ReviewItem.payload).where(ReviewItem.kind == "concept", ReviewItem.status == "pending")).scalars()
    return [*out.values(), *({g.resolve_key(m["key"]) for m in p["members"]} for p in waiting_ if p.get("mode") == "group")]


def _ask(g: Graph, f: dict[str, Any]) -> bool:
    """One question, or more evidence for one that is waiting. False: there is nothing (new) to ask."""
    s = g.s
    a, b = g.by_key(f["src"]), g.by_key(f["dst"])
    if a is None or b is None or "rejected" in (a.status, b.status) or not rules.legal(f["type"], a, b):
        return False
    a2, b2 = rules.orient(f["type"], a, b)
    src_refs, dst_refs = ([x for r in f[k] if (x := _ref(s, r))] for k in ("src_refs", "dst_refs"))
    if a2 is not a:
        a, b, src_refs, dst_refs = a2, b2, dst_refs, src_refs
    if not src_refs or (not dst_refs and f["rule"] != "named"):
        return False  # what it rested on is not there any more
    ids = {rules.ref_id(r) for r in (*src_refs, *dst_refs)}
    seen = answered_for(s, g, f["type"], a.key, b.key)
    if ids <= seen:
        return False
    for it in _items(s, "pending"):
        p = it.payload
        ends = (p["type"], g.resolve_key(p["src"]), g.resolve_key(p["dst"]))
        if ends in _ways(f["type"], a.key, b.key):
            if ends[1] != a.key:
                src_refs, dst_refs = dst_refs, src_refs
            p = dict(p)
            for k, refs in (("source_refs", src_refs), ("target_refs", dst_refs)):
                have = {rules.ref_id(r) for r in p[k]}
                p[k] = [*p[k], *(r for r in refs if rules.ref_id(r) not in have)][:2 * REFS]
            p["evidence"] = sorted({*p["evidence"], *ids})
            p.pop("judgement", None)  # it was given on less
            it.payload = p
            return False
    item = g.queue("relation", {
        "type": f["type"], "src": a.key, "dst": b.key, "src_name": a.canonical_name[:300], "dst_name": b.canonical_name[:300],
        "source_refs": src_refs, "target_refs": dst_refs, "evidence": sorted(ids), "rule": f["rule"], "status_of_evidence": f["status"],
        "options": rules.options(a, b), "more_evidence": bool(seen), "generated_by": "local", "score": f["score"]},
        dedupe=f"relation:{f['type']}:{rules.sha256(a.key + '|' + b.key)[:32]}:{rules.sha256('|'.join(sorted(ids)))[:16]}", score=f["score"])
    return item is not None


def answered_for(s: Session, g: Graph, etype: str, src: str, dst: str) -> set[str]:
    out: set[str] = set()
    for it in _items(s, "resolved", "skipped"):
        p = it.payload
        if (p["type"], g.resolve_key(p["src"]), g.resolve_key(p["dst"])) in _ways(etype, src, dst):
            out |= set(p.get("evidence") or [])
    for _t, x, y in _ways(etype, src, dst):
        a, b = g.by_key(x), g.by_key(y)
        ed = g.edge(a, b, etype) if a is not None and b is not None else None
        for basis in ((ed.attrs or {}).get("bases") or []) if ed is not None else ():
            out |= rules.evidence_ids(basis)
    return out


# ---- a model's opinion (only when the user asks for it) -------------------------------------------------------------

def judge(s: Session, *, item_ids: list[int] | None = None, limit: int = JUDGED, stop: Callable[[], str | None] = lambda: None) -> dict[str, Any]:
    """Claude reads both sides of waiting questions and says whether the relation holds, as which kind and
    under which conditions. Its answer stays with the question for the user to weigh; it settles nothing."""
    from importlib import resources

    from ..inference import agent

    judge_, why = agent.ready_agent()
    if judge_ is None:
        return {"judged": 0, "skipped": why}
    todo = [it for it in _items(s, "pending") if (it.id in item_ids if item_ids else not it.payload.get("judgement"))]
    todo = sorted(todo, key=lambda it: (-(it.score or 0), it.id))[:limit]
    out: dict[str, Any] = {"judged": 0, "failed": 0, "remaining": 0}
    if not todo:
        return out
    system = resources.files("rhizome").joinpath("data", f"{PROMPT_VERSION}.md").read_text("utf-8")
    for n, it in enumerate(todo):
        if stop():
            out["remaining"] = len(todo) - n
            break
        try:
            got = agent.run_agent(judge_.client, judge_.model, system, [], agent.LibraryTools(s), _question(s, it.payload), _answer_schema(it.payload), max_turns=1)
        except agent.AgentStopped as e:
            out.update(stopped=str(e), remaining=len(todo) - n)
            break
        if got.get("error") or got.get("type") not in {o["type"] for o in it.payload["options"]}:
            out["failed"] += 1
            continue
        fields = ("holds", "type", "rationale", "conditions", "counterevidence", "status_of_evidence", "dependency", "confidence")
        it.payload = {**it.payload, "judgement": {**{k: got.get(k) for k in fields}, "model": judge_.model, "prompt_version": PROMPT_VERSION,
                                                  "at": utcnow().isoformat()}}
        out["judged"] += 1
        s.commit()  # it was paid for
    return out


def _question(s: Session, p: dict[str, Any]) -> str:
    """Names, the quoted statements and the legal relations: nothing else of the library is sent."""
    import json

    def side(key: str, name: str, refs: list[dict[str, Any]]) -> dict[str, Any]:
        return {"kind": key.split(":", 1)[0], "name": name, "statements": [{"field": r.get("field"), "text": r.get("text")} for r in refs]}

    return json.dumps({"A": side(p["src"], p["src_name"], p["source_refs"]), "B": side(p["dst"], p["dst_name"], p["target_refs"]),
                       "suggested": {"type": p["type"], "from": "A", "to": "B"},
                       "possible": [{"type": o["type"], "from": "A" if o["src"] == p["src"] else "B"} for o in p["options"]]}, ensure_ascii=False, indent=1)


def _answer_schema(p: dict[str, Any]) -> dict[str, Any]:
    text = {"type": "string"}
    return {"type": "object", "properties": {
        "holds": {"type": "string", "enum": ["yes", "no", "cannot_tell"]},
        "type": {"type": "string", "enum": sorted({o["type"] for o in p["options"]})},
        "rationale": text, "conditions": text, "counterevidence": text,
        "status_of_evidence": {"type": "string", "enum": list(rules.STRENGTH)},
        "dependency": {"type": "string", "enum": [*rules.DEPENDENCY, "not_applicable"]},
        "confidence": {"type": "number"}},
        "required": ["holds", "type", "rationale", "conditions", "counterevidence", "status_of_evidence", "dependency", "confidence"],
        "additionalProperties": False}


# ---- answers -------------------------------------------------------------------------------------------------------

def settle(s: Session, g: Graph, it: ReviewItem, p: dict[str, Any], action: str, note: str | None, data: dict[str, Any]):
    """``data``: type and reverse (another relation than the suggested one), rationale, conditions,
    counterevidence, status_of_evidence, dependency. A note alone is the rationale."""
    if action == "reject":
        return decisions.record(g, "reject_candidate", {"item": it.dedupe_key, "kind": "relation", "type": p["type"], "src": p["src"], "dst": p["dst"],
                                                        "names": [p["src_name"][:80], p["dst_name"][:80]]})
    opinion = p.get("judgement") or {}
    etype = data.get("type") or p["type"]
    src, dst, a, b = p["src"], p["dst"], p["source_refs"], p["target_refs"]
    # the direction the two can have in this relation; both are possible: as suggested, unless turned round
    ways = [(o["src"], o["dst"]) for o in p["options"] if o["type"] == etype]
    if not ways:
        raise ValueError(_("relation.not_possible"))
    if (dst, src) in ways and ((src, dst) not in ways or data.get("reverse")):
        src, dst, a, b = dst, src, b, a
    refs = {"source_refs": a, "target_refs": b}
    given = {k: data[k] if data.get(k) is not None else opinion.get(k) or None for k in ("conditions", "counterevidence", "dependency")}
    if given["dependency"] == "not_applicable":
        given["dependency"] = None
    rationale = (data.get("rationale") or note or opinion.get("rationale") or "").strip()
    suggested = p["status_of_evidence"] if etype == p["type"] else None
    basis = {**refs, **given, "rationale": rationale or _("relation.rule_" + p["rule"]),
             "status_of_evidence": data.get("status_of_evidence") or opinion.get("status_of_evidence") or suggested,
             "generated_by": "model" if opinion else "local", "reviewed_by": "user", "score": p.get("score"),
             **({"model": opinion["model"], "prompt_version": opinion["prompt_version"]} if opinion else {})}
    return decisions.record(g, "relate", {"src": src, "dst": dst, "type": etype, "basis": basis, "item": it.dedupe_key})


def follow_library(s: Session) -> int:
    """After a rebuild: questions whose two sides became one, or whose words are gone, leave the queue."""
    g, n = Graph(s), 0
    pending = _items(s, "pending")
    chunks = {r["chunk_key"] for it in pending for k in ("source_refs", "target_refs") for r in it.payload[k] if r.get("chunk_key")}
    there = set(s.execute(select(DocumentChunk.chunk_key).where(DocumentChunk.chunk_key.in_(chunks))).scalars()) if chunks else set()
    for it in pending:
        p = it.payload
        a, b = g.by_key(p["src"]), g.by_key(p["dst"])
        live = {k: [r for r in p[k] if not r.get("chunk_key") or r["chunk_key"] in there] for k in ("source_refs", "target_refs")}
        gone = any(p[k] and not live[k] for k in live)
        if a is None or b is None or "rejected" in (a.status, b.status) or gone or not rules.legal(p["type"], *rules.orient(p["type"], a, b)):
            it.status, it.resolved_at = "obsolete", utcnow()
            n += 1
        elif any(len(live[k]) != len(p[k]) for k in live):
            it.payload = {**p, **live}
    s.flush()
    return n


# ---- showing --------------------------------------------------------------------------------------------------------

def summary(s: Session, since: Any, limit: int = 12) -> dict[str, Any]:
    """For the weekly digest: the best questions waiting, and the relations confirmed since. What data could
    test is kept apart from what they were shown to support."""
    from .search import papers_of, source_works, summarize

    g = Graph(s)
    pending = sorted(_items(s, "pending"), key=lambda it: (-(it.score or 0), it.id))
    shown = []
    for it in pending[:limit]:
        a, b = g.by_key(it.payload["src"]), g.by_key(it.payload["dst"])
        if a is not None and b is not None:
            shown.append((it, a, b))
    papers = source_works(s, {e.id for _it, a, b in shown for e in (a, b)})

    def side(e: Entity, refs: list[dict[str, Any]]) -> dict[str, Any]:
        return {**summarize(e), "papers": papers_of(papers.get(e.id, []), 2),
                "refs": [{k: r.get(k) for k in ("field", "text", "chunk_key")} for r in refs[:2]]}

    confirmed: dict[str, list[dict[str, Any]]] = {"shown": [], "potential": [], "tentative": []}
    for ed in s.execute(select(Edge).where(Edge.type.in_(RELATION_TYPES), Edge.status != "rejected", Edge.created_at >= since)
                        .order_by(Edge.created_at.desc(), Edge.id.desc()).limit(50)).scalars():
        a, b = g.by_id(ed.src), g.by_id(ed.dst)
        bases = (ed.attrs or {}).get("bases") or []
        if a is not None and b is not None and bases:
            confirmed[strongest(bases)].append({"type": ed.type, "src": summarize(a), "dst": summarize(b), "rationale": bases[-1].get("rationale"),
                                                "conditions": bases[-1].get("conditions"), "counterevidence": bases[-1].get("counterevidence")})
    return {"pending": [{"item_id": it.id, "type": it.payload["type"], "rule": it.payload["rule"], "score": it.score,
                         "status_of_evidence": it.payload["status_of_evidence"], "judgement": it.payload.get("judgement"),
                         "src": side(a, it.payload["source_refs"]), "dst": side(b, it.payload["target_refs"])} for it, a, b in shown],
            "waiting": len(pending), "held": state.counts(s, TASK)["held"], "confirmed": confirmed}


def strongest(bases: list[dict[str, Any]]) -> str:
    return next((k for k in rules.STRENGTH if any(b.get("status_of_evidence") == k for b in bases)), "tentative")
