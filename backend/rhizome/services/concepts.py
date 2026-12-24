# SPDX-License-Identifier: Apache-2.0
"""What assets of different topics have in common, found in the assets themselves.

Topics say what a paper is about. A concept says what an asset shares with others wherever they come
from, on one of three independent axes: ``pattern`` (a line of thought), ``problem`` (a scientific
question) and ``principle`` (how something works in general). An asset may have none, one or several.

The scan is local. For each axis every asset is read by the part of its record that speaks about it (the
questions it answers, the abstraction behind an idea, what a claim or an observation says), each new
one is compared with its nearest neighbours, and close ones are grouped. A group is only a question
(``ReviewItem(kind="concept")``): the user names it, puts it with a concept that exists, or turns it down.
Without a model the group has no name yet; with a local one it gets a suggestion; one that costs money is
asked only when the user says so. What ends up in no group stays as it is and can be listed."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any, Callable, Iterable

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db.models import ASSET_TYPES, CONCEPT_AXES, SOURCE_EDGE_TYPES, DocumentChunk, Edge, Entity, HumanDecision, ReviewItem
from ..i18n import _
from ..pipeline import decisions
from ..pipeline.graph import Graph, embed_texts, entity_text
from ..text import lex_tokens, sha256
from . import discovery_state as state
from .communities import partition

TASK = "concepts"
WORKS_PER_SCAN = 100  # new papers after which the nightly run looks for shared ideas
NEIGHBOURS = 8
MIN_MEMBERS, MIN_WORKS = 3, 2  # fewer say little: they stay unclassified
MAX_MEMBERS = 40
MATCHES = 20  # candidates asked about at once for a concept that exists
MAX_WAITING = 40  # questions in the queue; the rest waits its turn
BATCH = 64
TEXT_CHARS = 600
PROMPT_VERSION = "concept-v1"

# the part of a record each axis reads, by type of asset; in order, the first that says something counts
READS: dict[str, dict[str, tuple[str, ...]]] = {
    "pattern": {"idea": ("abstraction", "text"), "method": ("io", "components")},
    "problem": {"idea": ("barrier",), "dataset": ("validation_value",), "method": ("failure_conditions",)},
    "principle": {"idea": ("abstraction",), "claim": ("reasoning", "text"), "observation": ("significance", "text")},
}

Progress = Callable[[str, int, int], None]


# ---- what is compared -------------------------------------------------------------------------------

def readings(s: Session, keys: Iterable[str] | None = None) -> dict[str, dict[str, str]]:
    """axis -> asset -> the words it is compared by. An asset with nothing to say on an axis is not on it."""
    ents = select(Entity).where(Entity.type.in_(ASSET_TYPES), Entity.status != "rejected")
    if keys is not None:
        ents = ents.where(Entity.key.in_(list(keys)))
    assets = {e.key: e for e in s.execute(ents.order_by(Entity.id)).scalars()}
    fields: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    rows = select(DocumentChunk.entity_key, DocumentChunk.source_kind, DocumentChunk.text, DocumentChunk.meta_json).where(
        DocumentChunk.source_kind.in_(("claim_statement", "asset_context", "question")), DocumentChunk.entity_key.isnot(None))
    if keys is not None:
        rows = rows.where(DocumentChunk.entity_key.in_(list(keys)))
    for key, kind, body, meta in s.execute(rows.order_by(DocumentChunk.id)):
        if key not in assets:
            continue
        for name, a, b in (meta or {}).get("fields", []):
            if body[a:b] not in fields[key][name]:
                fields[key][name].append(body[a:b])
    out: dict[str, dict[str, str]] = {axis: {} for axis in CONCEPT_AXES}
    for key, e in assets.items():
        said = fields.get(key, {})
        for axis, reads in READS.items():
            parts = said.get("question", []) if axis == "problem" else []
            for name in reads.get(e.type, ()):
                parts = parts or said.get(name) or ([e.canonical_name] if name == "text" else [])
            if not parts and axis == "pattern" and e.type == "method" and (e.attrs or {}).get("io"):
                parts = [str(e.attrs["io"])]
            if parts:
                out[axis][key] = "\n".join(parts)[:TEXT_CHARS]
    return out


def cached_texts(s: Session) -> set[str]:
    """The texts whose vectors the next scan needs again (a rebuild must not throw them away)."""
    if s.execute(select(Entity.id).where(Entity.type == "concept").limit(1)).first() is None and state.counts(s, TASK)["done"] == 0:
        return set()
    return {t for on_axis in readings(s).values() for t in on_axis.values()}


def _vectors(s: Session, texts: list[str], stop: Callable[[], str | None], progress: Progress, commit: bool = True) -> np.ndarray | None:
    """Vectors of all texts, kept as they are made; None when it is time to stop."""
    out = []
    for i in range(0, len(texts), BATCH):
        if stop():
            return None
        out.append(embed_texts(s, texts[i:i + BATCH]))
        if commit:
            s.commit()
        progress("vectors", min(i + BATCH, len(texts)), len(texts))
    return np.concatenate(out) if out else np.zeros((0, 1), dtype=np.float32)


def _bar() -> float:
    return get_settings().thresholds.synthesis_sim


# ---- the scan ----------------------------------------------------------------------------------------

def due(s: Session) -> bool:
    """Enough new papers for a scan, or one that did not get to its end."""
    return len(state.new_works(s)) >= WORKS_PER_SCAN or _unfinished(s)


def _unfinished(s: Session) -> bool:
    return state.waiting(s, TASK) > 0 and waiting(s) < MAX_WAITING


def waiting(s: Session) -> int:
    return s.execute(select(func.count()).select_from(ReviewItem).where(ReviewItem.kind == "concept", ReviewItem.status == "pending")).scalar_one()


def discover(s: Session, *, full: bool = False, ask: bool = False, stop: Callable[[], str | None] = lambda: None,
             progress: Progress = lambda *_a: None) -> dict[str, Any]:
    """Look at what is new (``full``: at everything) and put groups and possible members up for review.
    Vectors are kept as they are made; the grouping is one transaction, so after a failure the same
    sources are still on the list and nothing was asked twice. ``ask``: the chosen model may be asked for
    names although it costs money."""
    papers = state.new_works(s)
    state.collect(s, TASK, full)
    state.count_works(s, papers)
    s.commit()
    out: dict[str, Any] = {"status": "done", "papers": len(papers), "scanned": 0, "groups": 0, "members": 0, "named": 0, "held_back": 0}
    rows = {r.source_key: r for r in state.take(s, TASK, 1_000_000)}
    said = readings(s)
    vecs: dict[str, np.ndarray] = {}
    if rows:
        for axis, texts in said.items():
            v = _vectors(s, list(texts.values()), stop, progress)
            if v is None:
                return {**out, "status": stop() or "partial", "left": len(rows)}
            vecs[axis] = v
    held: set[str] = set()
    for axis, texts in said.items() if rows else ():
        keys = list(texts)
        seeds = [i for i, k in enumerate(keys) if k in rows]
        if seeds:
            made, members, back = _on_axis(s, axis, keys, texts, vecs[axis], seeds)
            out["groups"], out["members"], held = out["groups"] + made, out["members"] + members, held | back
    state.finish(s, [r for k, r in rows.items() if k not in held])
    out.update(scanned=len(rows) - len(held), held_back=len(held))
    s.commit()
    out["named"] = name_groups(s, ask=ask, stop=stop)
    return out


def _on_axis(s: Session, axis: str, keys: list[str], texts: dict[str, str], vecs: np.ndarray, seeds: list[int]) -> tuple[int, int, set[str]]:
    g, bar = Graph(s), _bar()
    known = _concepts(s, axis)
    at = {k: i for i, k in enumerate(keys)}
    # what belongs to a concept that exists already
    members = 0
    if known:
        cvecs = embed_texts(s, [entity_text(c) for c in known])
        for n, c in enumerate(known):
            mine = _membership(s, c)
            score = _closeness(vecs, cvecs[n], [at[k] for k, st in mine.items() if st == "confirmed" and k in at])
            close = [(float(score[i]), keys[i]) for i in seeds if score[i] >= bar and keys[i] not in mine]
            members += _queue_members(g, c, texts, close)
    # what is close to each other: the new ones, their neighbours, and theirs
    edges: dict[tuple[int, int], float] = {}
    frontier, seen = list(seeds), set(seeds)
    for _hop in range(2):
        nxt: set[int] = set()
        for i in range(0, len(frontier), 256):  # never the whole library against itself at once
            part = frontier[i:i + 256]
            sims = vecs[part] @ vecs.T
            sims[np.arange(len(part)), part] = -np.inf
            k = min(NEIGHBOURS, len(keys) - 1)
            if k < 1:
                break
            for r, row in enumerate(part):
                for j in np.argpartition(-sims[r], k - 1)[:k]:
                    if sims[r, j] >= bar:
                        edges[min(row, int(j)), max(row, int(j))] = float(sims[r, j])
                        nxt.add(int(j))
        frontier = sorted(nxt - seen)
        seen |= nxt
    labels: dict[int, list[int]] = defaultdict(list)
    for node, lab in partition({n for e in edges for n in e}, list(edges), edges).items():
        labels[lab].append(node)
    new = set(seeds)
    groups = sorted((_ordered(vecs, nodes) for nodes in labels.values() if len(nodes) >= MIN_MEMBERS and new & set(nodes)),
                    key=lambda x: (-len(x), keys[x[0][1]]))
    papers = _papers(g, [keys[i] for grp in groups for _f, i in grp])
    made, held = 0, set()
    full = waiting(s)
    for grp in groups:
        names = [keys[i] for _f, i in grp]
        works = {w for k in names for w in papers.get(k, ())}
        if len(works) < MIN_WORKS:
            continue
        share = Counter(c.key for c in known for k, st in _membership(s, c).items() if st == "confirmed" and k in set(names))
        if share and share.most_common(1)[0][1] * 2 >= len(names):  # that is a concept there is: do the others belong to it?
            c = next(c for c in known if c.key == share.most_common(1)[0][0])
            mine = _membership(s, c)
            members += _queue_members(g, c, texts, [(f, keys[i]) for f, i in grp if keys[i] not in mine and i in new])
            continue
        if full + made >= MAX_WAITING:
            held |= {k for k in names if at[k] in new}
            continue
        made += _queue_group(g, axis, grp, keys, texts, vecs, known, len(works))
    return made, members, held


def _ordered(vecs: np.ndarray, nodes: list[int]) -> list[tuple[float, int]]:
    """The members with how well each fits, the most typical first."""
    centre = vecs[nodes].mean(axis=0)
    centre = centre / (np.linalg.norm(centre) or 1.0)
    return sorted(((float(vecs[n] @ centre), n) for n in nodes), key=lambda x: (-x[0], x[1]))[:MAX_MEMBERS]


def _closeness(vecs: np.ndarray, concept: np.ndarray, members: list[int]) -> np.ndarray:
    """How close every asset is to a concept: to its definition, or to several confirmed members."""
    score = vecs @ concept if vecs.shape[1] == concept.shape[0] else np.zeros(len(vecs), dtype=np.float32)
    if len(members) >= 2:
        near = np.sort(vecs @ vecs[members[:200]].T, axis=1)[:, -3:]
        score = np.maximum(score, near.mean(axis=1))
    return score


def _concepts(s: Session, axis: str) -> list[Entity]:
    return [c for c in s.execute(select(Entity).where(Entity.type == "concept", Entity.status != "rejected").order_by(Entity.id)).scalars()
            if (c.attrs or {}).get("axis") == axis]


def _membership(s: Session, concept: Entity) -> dict[str, str]:
    """asset -> confirmed | rejected; a no under an older definition does not count any more."""
    out = {}
    for key, status, attrs in s.execute(select(Entity.key, Edge.status, Edge.attrs).join(Edge, Edge.src == Entity.id).where(
            Edge.dst == concept.id, Edge.type == "has_concept")):
        if status != "rejected" or (attrs or {}).get("version") == (concept.attrs or {}).get("version"):
            out[key] = "rejected" if status == "rejected" else "confirmed"
    return out


def _papers(g: Graph, keys: list[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    src, dst = Entity.__table__.alias("w"), Entity.__table__.alias("a")
    for i in range(0, len(keys), 500):
        for a, w in g.s.execute(select(dst.c.key, src.c.key).select_from(Edge.__table__.join(src, src.c.id == Edge.src).join(dst, dst.c.id == Edge.dst)).where(
                dst.c.key.in_(keys[i:i + 500]), Edge.type.in_(SOURCE_EDGE_TYPES), Edge.status != "rejected", src.c.status != "rejected")):
            out[a].add(w)
    return out


# ---- questions for the user ---------------------------------------------------------------------------

def _member(g: Graph, key: str, fit: float, why: str) -> dict[str, Any]:
    e = g.by_key(key)
    return {"key": key, "name": (e.canonical_name if e else key)[:300], "type": e.type if e else key.split(":", 1)[0],
            "fit": round(fit, 4), "why": why[:300]}


def _items(s: Session, *status: str) -> list[ReviewItem]:
    return list(s.execute(select(ReviewItem).where(ReviewItem.kind == "concept", ReviewItem.status.in_(status))).scalars())


def _alike(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 0.0


def _queue_group(g: Graph, axis: str, grp: list[tuple[float, int]], keys: list[str], texts: dict[str, str], vecs: np.ndarray,
                 known: list[Entity], works: int) -> int:
    names = {keys[i] for _f, i in grp}
    for it in _items(g.s, "pending", "resolved", "skipped"):
        p = it.payload
        if p.get("mode") != "group" or p.get("axis") != axis:
            continue
        same = _alike(names, {g.resolve_key(m["key"]) for m in p["members"]})
        if it.status != "pending" and same >= 0.6:
            return 0  # answered already
        if it.status == "pending" and same >= 0.5:  # the same question, with the assets there are now
            it.payload = {**p, "members": [_member(g, keys[i], f, texts[keys[i]]) for f, i in grp], "works": works, "words": _words(grp, keys, texts)}
            return 0
    bar = _bar()
    centre = vecs[[i for _f, i in grp]].mean(axis=0)
    centre = centre / (np.linalg.norm(centre) or 1.0)
    near = []
    if known:
        for c, v in zip(known, embed_texts(g.s, [entity_text(c) for c in known])):
            sim = float(v @ centre)
            if sim >= bar * 0.9:
                near.append({"key": c.key, "name": c.canonical_name, "similarity": round(sim, 4)})
        near = sorted(near, key=lambda x: -x["similarity"])[:3]
    score = sum(f for f, _i in grp) / len(grp)
    item = g.queue("concept", {
        "mode": "group", "axis": axis, "members": [{**_member(g, keys[i], f, texts[keys[i]]), "weak": f < bar} for f, i in grp], "works": works,
        "words": _words(grp, keys, texts), "near": near, "suggestion": "merge" if near and near[0]["similarity"] >= bar else None,
        "proposal": None, "generated_by": "local", "score": round(score, 4)},
        dedupe=f"concept:{axis}:{sha256(chr(10).join(sorted(names)))[:32]}", score=score)
    return int(item is not None)


def _queue_members(g: Graph, concept: Entity, texts: dict[str, str], close: list[tuple[float, str]], more: int = 0) -> int:
    """One question per concept: which of these belong to it?"""
    if not close:
        return 0
    s, version = g.s, (concept.attrs or {}).get("version", 1)
    found = [_member(g, k, sc, texts[k]) for sc, k in sorted(close, key=lambda x: (-x[0], x[1]))]
    for it in _items(s, "pending"):
        if it.payload.get("mode") == "members" and g.resolve_key(it.payload["concept"]) == concept.key:
            have = {m["key"] for m in it.payload["members"]}
            add = [m for m in found if m["key"] not in have]
            room = max(0, MAX_MEMBERS - len(have))
            it.payload = {**it.payload, "members": [*it.payload["members"], *add[:room]], "more": more or it.payload.get("more", 0) + len(add) - len(add[:room])}
            return len(add[:room])
    shown = found[:MATCHES]
    item = g.queue("concept", {
        "mode": "members", "axis": (concept.attrs or {}).get("axis"), "concept": concept.key, "concept_name": concept.canonical_name,
        "version": version, "members": shown, "more": more + len(found) - len(shown), "generated_by": "local", "score": round(shown[0]["fit"], 4)},
        dedupe=f"concept-members:{concept.key}:{version}:{sha256(chr(10).join(sorted(m['key'] for m in shown)))[:24]}", score=shown[0]["fit"])
    return len(shown) if item is not None else 0


def _words(grp: list[tuple[float, int]], keys: list[str], texts: dict[str, str], n: int = 5) -> list[str]:
    """What at least half of the members say: something to recognise a group without a name by."""
    from .search import _STOP

    said = [set(lex_tokens(texts[keys[i]])) for _f, i in grp]
    count = Counter(w for ws in said for w in ws if (len(w) > 3 and w not in _STOP) or not w.isascii())
    return [w for w, c in sorted(count.items(), key=lambda x: (-x[1], -len(x[0]), x[0])) if c * 2 >= len(said)][:n]


def match(s: Session, key: str, *, stop: Callable[[], str | None] = lambda: None, progress: Progress = lambda *_a: None) -> dict[str, Any]:
    """Who in the library may belong to this concept: the closest first, a batch at a time, for the user to
    confirm."""
    g = Graph(s)
    c = g.by_key(key)
    if c is None or c.type != "concept" or c.status == "rejected":
        return {"status": "done", "members": 0}
    texts = readings(s)[(c.attrs or {}).get("axis") or "pattern"]
    keys = list(texts)
    vecs = _vectors(s, [*texts.values(), entity_text(c)], stop, progress)
    if vecs is None:
        return {"status": stop() or "partial", "members": 0}
    vecs, own = vecs[:-1], vecs[-1]
    mine = _membership(s, c)
    at = {k: i for i, k in enumerate(keys)}
    score = _closeness(vecs, own, [at[k] for k, st in mine.items() if st == "confirmed" and k in at])
    bar = _bar()
    close = sorted(((float(score[i]), k) for i, k in enumerate(keys) if score[i] >= bar and k not in mine), key=lambda x: (-x[0], x[1]))
    return {"status": "done", "members": _queue_members(g, c, texts, close[:MATCHES], more=max(0, len(close) - MATCHES))}


# ---- names ------------------------------------------------------------------------------------------

def name_groups(s: Session, *, ask: bool, item_ids: list[int] | None = None, stop: Callable[[], str | None] = lambda: None) -> int:
    """Name, definition and rules for groups that have none. A model on this computer is asked; one that is
    paid for only when the user started this (``ask``), at most as many times as the settings allow."""
    from ..inference import get_backend
    from ..inference.cache import judged

    backend = get_backend()
    if backend.name == "queue" or not hasattr(backend, "propose_concept") or (backend.name != "local" and not ask):
        return 0
    n = 0
    for it in _items(s, "pending"):
        p = it.payload
        if p.get("mode") != "group" or p.get("proposal") or (item_ids and it.id not in item_ids):
            continue
        if n >= get_settings().agent_review_limit or stop():
            break
        members = json.dumps([{"type": m["type"], "text": m["why"]} for m in p["members"][:12]], ensure_ascii=False, indent=1)
        got = judged(s, "propose_concept", p["axis"], members, backend=backend)
        if got:
            name, definition, include, exclude, examples, counter = got
            it.payload = {**p, "proposal": {"name": name, "definition": definition, "include": list(include), "exclude": list(exclude),
                                            "examples": list(examples), "counter_examples": list(counter),
                                            "model": getattr(backend, "model", backend.name), "prompt_version": PROMPT_VERSION}}
            n += 1
        s.commit()  # an answer that was paid for is kept
    return n


# ---- answers -------------------------------------------------------------------------------------------

def settle(s: Session, g: Graph, it: ReviewItem, p: dict[str, Any], action: str, note: str | None, data: dict[str, Any]) -> HumanDecision:
    """``data``: name, definition, include, exclude, examples, counter_examples, members (those that belong;
    all by default) and, to merge, ``into``. A note alone is the name, or the key to merge into."""
    there = [m for m in p["members"] if (e := g.by_key(m["key"])) is not None and e.status != "rejected" and e.type in ASSET_TYPES]
    if not there:
        raise decisions.DecisionError("the assets of this question are not found any more")
    known = {g.resolve_key(m["key"]) for m in there}
    if data.get("members") is not None:
        picked = [g.resolve_key(k) for k in data["members"]]
        if [k for k in picked if k not in known]:
            raise ValueError(_("concept.not_offered"))
    else:
        picked = [g.resolve_key(m["key"]) for m in there if not m.get("weak")] or sorted(known)
    if action == "reject":
        if p["mode"] == "members":
            return decisions.record(g, "tag_concept", {"concept": p["concept"], "add": [], "reject": sorted(known), "item": it.dedupe_key})
        return decisions.record(g, "reject_candidate", {"item": it.dedupe_key, "kind": "concept", "axis": p["axis"],
                                                        "names": [m["name"][:80] for m in there[:5]]})
    if not picked:
        raise ValueError(_("concept.no_members"))
    if p["mode"] == "members":
        concept = g.by_key(p["concept"])
        if concept is None or concept.status == "rejected":
            raise decisions.DecisionError(f"{p['concept']} not found")
        made = decisions.record(g, "tag_concept", {"concept": concept.key, "add": picked, "reject": sorted(known - set(picked)), "item": it.dedupe_key})
        if p.get("more"):
            _queue_match(s, concept.key)
        return made
    if action == "merge":
        into = g.by_key((data.get("into") or note or (p["near"][0]["key"] if p.get("near") else "")).strip())
        if into is None or into.type != "concept" or into.status == "rejected" or (into.attrs or {}).get("axis") != p["axis"]:
            raise ValueError(_("concept.merge_target"))
        return decisions.record(g, "tag_concept", {"concept": into.key, "add": picked, "reject": [], "item": it.dedupe_key})
    offered = p.get("proposal") or {}
    fields = {k: data[k] if data.get(k) is not None else offered.get(k) for k in decisions.CONCEPT_FIELDS}
    name = (data.get("name") or note or offered.get("name") or "").strip()
    if not name:
        raise ValueError(_("concept.needs_name"))
    papers = _papers(g, picked)
    untouched = bool(offered) and name == offered.get("name") and fields["definition"] == offered.get("definition")
    made = decisions.record(g, "create_concept", {
        "axis": p["axis"], "name": name, **{k: v for k, v in fields.items() if v}, "members": picked,
        "sources": sorted({w for ws in papers.values() for w in ws}), "generated_by": "model" if untouched else "user",
        **({"model": offered["model"], "prompt_version": offered["prompt_version"]} if offered else {}), "item": it.dedupe_key})
    _queue_match(s, made.payload["key"])
    return made


def _queue_match(s: Session, key: str) -> None:
    from .. import jobs

    jobs.enqueue(s, "discover_concepts", {"concept": key})


def follow_decision(s: Session, d: HumanDecision) -> None:
    """A concept made or redefined by hand: look for what in the library may belong to it, as after an accepted
    question. Local; every find is asked about."""
    if d.op in ("create_concept", "edit_concept"):
        _queue_match(s, d.payload["key"])


def follow_library(s: Session) -> int:
    """After a rebuild: questions about concepts or assets that are gone leave the queue."""
    from ..db.models import utcnow

    g, n = Graph(s), 0
    for it in _items(s, "pending"):
        p = it.payload
        alive = [m for m in p.get("members", []) if (e := g.by_key(m["key"])) is not None and e.status != "rejected"]
        concept = g.by_key(p["concept"]) if p.get("mode") == "members" else None
        stale = p.get("mode") == "members" and (concept is None or concept.status == "rejected"
                                                or (concept.attrs or {}).get("version", 1) != p.get("version"))
        if stale or len(alive) < (1 if p.get("mode") == "members" else 2):
            it.status, it.resolved_at = "obsolete", utcnow()
            n += 1
        elif len(alive) != len(p["members"]):
            it.payload = {**p, "members": alive}
    s.flush()
    return n


# ---- showing ---------------------------------------------------------------------------------------------

def overview(s: Session) -> dict[str, Any]:
    """The concepts of every axis with their size, what no concept has yet, and where the scan stands."""
    from ..jobs import active_jobs

    live = select(Entity.id).where(Entity.type.in_(ASSET_TYPES), Entity.status != "rejected")
    size = dict(s.execute(select(Edge.dst, func.count()).where(Edge.type == "has_concept", Edge.status != "rejected", Edge.src.in_(live))
                          .group_by(Edge.dst)).all())
    old: Counter = Counter()
    found = list(s.execute(select(Entity).where(Entity.type == "concept", Entity.status != "rejected").order_by(Entity.canonical_name)).scalars())
    version = {c.id: (c.attrs or {}).get("version", 1) for c in found}
    for dst, attrs in s.execute(select(Edge.dst, Edge.attrs).where(Edge.type == "has_concept", Edge.status != "rejected", Edge.src.in_(live))):
        old[dst] += (attrs or {}).get("version", 1) != version.get(dst)
    total = s.execute(select(func.count()).select_from(live.subquery())).scalar_one()
    axes = {}
    for axis in CONCEPT_AXES:
        mine = [c for c in found if (c.attrs or {}).get("axis") == axis]
        having = s.execute(select(func.count(func.distinct(Edge.src))).where(
            Edge.type == "has_concept", Edge.status != "rejected", Edge.dst.in_([c.id for c in mine]), Edge.src.in_(live))).scalar_one() if mine else 0
        axes[axis] = {"concepts": [{"id": c.id, "key": c.key, "name": c.canonical_name, "definition": (c.attrs or {}).get("definition"),
                                    "members": size.get(c.id, 0), "older_definition": old[c.id]} for c in mine],
                      "unclassified": total - having}
    active = next((j for j in active_jobs(s) if j.kind == "discover_concepts"), None)
    return {"axes": axes, "assets": total, "waiting": waiting(s), "scan": state.counts(s, TASK), "new_papers": len(state.new_works(s)),
            "papers_per_scan": WORKS_PER_SCAN, "job": active.id if active else None}
