# SPDX-License-Identifier: Apache-2.0
"""Weekly synthesis: asset pairs that are semantically close, have no path within 2 hops and
sit in different communities - cross-field links you have not made yet. Explanations are written
by Claude through MCP, not generated locally. Typed relations between statements of two papers are
services/relations.py; the digest shows both."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db.models import ASSET_TYPES, HUB_TYPES, KV, DiscoveryState, Edge, Entity, ReviewItem, utcnow
from ..ml import get_embedder
from ..pipeline.graph import VECTORS, Graph
from . import discovery_state as state
from . import relations
from .discovery_state import best_first
from .search import summarize

ASSETS = ASSET_TYPES


def _two_hop(s: Session, entity_id: int) -> set[int]:
    seen = {entity_id}
    frontier = {entity_id}
    for _ in range(2):
        rows = s.execute(select(Edge.src, Edge.dst).where(
            ((Edge.src.in_(frontier)) | (Edge.dst.in_(frontier))), Edge.status != "rejected")).all()
        nxt = {n for r in rows for n in r} - seen
        # do not walk through hubs (organism, modality, concept): everything is 2 hops via "human"
        hubs = set(s.execute(select(Entity.id).where(Entity.id.in_(nxt), Entity.type.in_(HUB_TYPES)))
                   .scalars())
        seen |= nxt
        frontier = nxt - hubs
    return seen


DELTA_KEY = "synthesis_delta"   # {embedder: learned offset} on top of thresholds.synthesis_sim
MAX_DELTA = 0.15
TARGET_USEFUL = 0.2             # the bar settles where about 1 in 5 suggested pairs is useful
STEP = 0.02


def _delta(s: Session) -> float:
    row = s.get(KV, DELTA_KEY)
    d = ((row.v or {}) if row else {}).get(get_embedder().name, 0.0)
    return max(-MAX_DELTA, min(MAX_DELTA, float(d or 0.0)))


def current_threshold(s: Session) -> float:
    """The configured similarity bar plus what feedback has taught it, per embedder (scores of two
    models are not comparable) and bounded, so it can neither drift to 0.95 nor hide the setting."""
    return round(get_settings().thresholds.synthesis_sim + _delta(s), 4)


def tune_threshold(s: Session, useful: bool) -> float:
    """Feedback on a suggested pair: useful lowers the bar, useless raises it, weighted so the
    bar is stable when TARGET_USEFUL of the suggestions are useful."""
    d = _delta(s) + (-STEP * (1 - TARGET_USEFUL) if useful else STEP * TARGET_USEFUL)
    d = max(-MAX_DELTA, min(MAX_DELTA, d))
    row = s.get(KV, DELTA_KEY)
    v = dict(row.v or {}) if row else {}
    v[get_embedder().name] = round(d, 4)
    if row is None:
        s.add(KV(k=DELTA_KEY, v=v))
    else:
        row.v = v
    return current_threshold(s)


def reset_threshold(s: Session) -> float:
    row = s.get(KV, DELTA_KEY)
    if row is not None:
        v = dict(row.v or {})
        v.pop(get_embedder().name, None)
        row.v = v
    return current_threshold(s)


TASK = "synthesis"
PER_SOURCE = 2
CHUNK = 256


def generate_candidates(s: Session, days: int = 7, max_items: int = 20, since: datetime | None = None) -> int:
    """Pairs (new asset, any asset) above the similarity bar, in different communities and not within two
    hops, at most PER_SOURCE per new asset. Every new asset is looked at, however many there are
    (services/discovery_state.py): for each one the nearest are gone through until enough qualify. The best
    ``max_items`` become questions now; the others are kept with their asset for the next weeks.
    Those of the last ``days`` are looked at once more: communities and the bar move while they are new.
    ``since``: only assets added after it."""
    state.collect(s, TASK)
    if since is None:
        state.again(s, TASK, utcnow() - timedelta(days=days))
    s.commit()
    known = {e.id: e for e in s.execute(select(Entity).where(Entity.type.in_(ASSETS), Entity.status != "rejected")).scalars()}
    by_key = {e.key: e for e in known.values()}
    young = None if since is None else {e.key for e in known.values() if e.created_at and e.created_at >= since}
    _scan(s, known, by_key, young)
    return _push(s, by_key, young, max_items)


def _dedupe(e: Entity, other: Entity) -> str:
    a, b = sorted([e.key, other.key])
    return f"synthesis:{a}|{b}"


def _scan(s: Session, known: dict[int, Entity], by_key: dict[str, Entity], young: set[str] | None) -> None:
    th = current_threshold(s)
    comm = (s.get(KV, "communities") or KV(v={})).v or {}
    ids, types, mat = VECTORS.get(s, get_embedder().name)
    pos = {int(i): k for k, i in enumerate(ids)}
    usable = np.array([int(i) in known for i in ids], dtype=bool)
    asked = set(s.execute(select(ReviewItem.dedupe_key).where(ReviewItem.kind == "synthesis")).scalars())
    tried: set[int] = set()
    while rows := state.take(s, TASK, CHUNK, tried):
        tried |= {r.id for r in rows}
        rows = [r for r in rows if young is None or r.source_key in young]
        here = [(r, e, pos[e.id]) for r in rows if (e := by_key.get(r.source_key)) is not None and e.id in pos]
        sims = mat[[at for _r, _e, at in here]] @ mat.T if here else np.zeros((0, len(ids)))
        sims[:, ~usable] = -np.inf
        for n, (r, e, at) in enumerate(here):
            sims[n, at] = -np.inf
            found: list[dict[str, Any]] = []
            near: set[int] | None = None
            for j in best_first(sims[n], th):
                other = known[int(ids[j])]
                if _dedupe(e, other) in asked:
                    continue
                if comm and comm.get(e.key) is not None and comm.get(e.key) == comm.get(other.key):
                    continue
                near = _two_hop(s, e.id) if near is None else near
                if other.id in near:
                    continue
                found.append({"other": other.key, "score": round(float(sims[n, j]), 4)})
                if len(found) >= PER_SOURCE:
                    break
            r.status, r.result_ref = ("held", {"held": found}) if found else ("done", None)
        for r in rows:
            if r.source_key not in {e.key for _r, e, _at in here}:
                state.fail(s, r, "no vector")
        s.commit()


def _push(s: Session, by_key: dict[str, Entity], young: set[str] | None, max_items: int) -> int:
    rows = [r for r in s.execute(select(DiscoveryState).where(DiscoveryState.task == TASK, DiscoveryState.status == "held")
                                 .order_by(DiscoveryState.id)).scalars() if young is None or r.source_key in young]
    finds = sorted(((f, r) for r in rows for f in r.result_ref["held"]), key=lambda x: (-x[0]["score"], x[1].id, x[0]["other"]))
    g, made, used = Graph(s), 0, set()
    for f, r in finds:
        if made >= max_items:
            break
        used.add(id(f))
        e, other = by_key.get(r.source_key), by_key.get(g.resolve_key(f["other"]))
        if e is None or other is None or e.id == other.id:
            continue
        if g.queue("synthesis", {"a": e.key, "b": other.key, "a_name": e.canonical_name[:300], "b_name": other.canonical_name[:300],
                                 "a_type": e.type, "b_type": other.type, "score": f["score"]}, dedupe=_dedupe(e, other), score=f["score"]):
            made += 1
    for r in rows:
        left = [f for f in r.result_ref["held"] if id(f) not in used]
        r.status, r.result_ref = ("held", {"held": left}) if left else ("done", None)
    s.flush()
    return made


ACK_KEY = "digest_ack"


def ack_digest(s: Session) -> str:
    """'Mark read': disputes and pairs shown so far stop counting as new."""
    now = utcnow().isoformat()
    row = s.get(KV, ACK_KEY)
    if row is None:
        s.add(KV(k=ACK_KEY, v={"at": now}))
    else:
        row.v = {"at": now}
    return now


def weekly_digest(s: Session, days: int = 7) -> dict[str, Any]:
    ack_row = s.get(KV, ACK_KEY)
    ack = datetime.fromisoformat(ack_row.v["at"]) if ack_row and ack_row.v and ack_row.v.get("at") else None
    since = utcnow() - timedelta(days=days)
    if ack is not None:
        since = min(since, ack)  # everything since you last read the digest, at least a week
    pairs = s.execute(select(ReviewItem).where(ReviewItem.kind == "synthesis", ReviewItem.status == "pending")
                      .order_by(ReviewItem.score.desc()).limit(30)).scalars().all()
    contra = s.execute(select(Edge).where(Edge.type == "contradicts", Edge.created_at >= since,
                                          Edge.status != "rejected")).scalars().all()
    pending_contra = s.execute(select(ReviewItem).where(ReviewItem.kind == "contradiction",
                                                        ReviewItem.status == "pending")).scalars().all()
    g = Graph(s)
    pairs_out = []
    for it in pairs:
        a, b = g.by_key(it.payload["a"]), g.by_key(it.payload["b"])
        if a and b:
            pairs_out.append({"item_id": it.id, "score": it.score, "a": summarize(a), "b": summarize(b)})
    contested = []
    for ed in contra:
        w, c = g.by_id(ed.src), g.by_id(ed.dst)
        if w and c:
            contested.append({"work": summarize(w), "claim": summarize(c), "evidence": ed.evidence})
    last = s.get(KV, "last_synthesis")
    return {"relations": relations.summary(s, since), "since": since.isoformat(), "ack_at": ack.isoformat() if ack else None, "threshold": current_threshold(s),
            "threshold_default": get_settings().thresholds.synthesis_sim,
            "last_synthesis": (last.v or {}).get("at") if last else None, "pairs": pairs_out,
            "contradictions": contested,
            "contradictions_pending_review": [{"item_id": i.id, **i.payload} for i in pending_contra]}
