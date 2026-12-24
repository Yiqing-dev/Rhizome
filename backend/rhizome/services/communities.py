# SPDX-License-Identifier: Apache-2.0
"""Community detection for the nightly batch. Uses graspologic's Leiden (MIT) when installed,
otherwise a deterministic label-propagation fallback. (igraph/leidenalg are GPL: not used.)"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import HUB_TYPES, KV, Edge, Entity

log = logging.getLogger(__name__)


def _graph(s: Session) -> tuple[dict[int, str], list[tuple[int, int]]]:
    keys = dict(s.execute(select(Entity.id, Entity.key).where(Entity.type.notin_(HUB_TYPES))).all())
    edges = [(a, b) for a, b in s.execute(select(Edge.src, Edge.dst).where(Edge.status != "rejected")).all()
             if a in keys and b in keys]
    return keys, edges


def _label_propagation(nodes: list[int], edges: list[tuple[int, int]], iters: int = 30) -> dict[int, int]:
    adj: dict[int, list[int]] = defaultdict(list)
    for a, b in edges:
        adj[a].append(b)
        adj[b].append(a)
    label = {n: n for n in nodes}
    for _ in range(iters):
        changed = False
        for n in nodes:
            if not adj[n]:
                continue
            c = Counter(label[m] for m in adj[n])
            top = max(c.values())
            best = min(lbl for lbl, v in c.items() if v == top)
            if best != label[n]:
                label[n] = best
                changed = True
        if not changed:
            break
    return label


def partition(nodes: Iterable[int], edges: list[tuple[int, int]], weights: dict[tuple[int, int], float] | None = None) -> dict[int, int]:
    """Node -> label of its community; the same input always gives the same answer."""
    nodes = sorted(nodes)
    edges = sorted(edges)
    try:
        from graspologic.partition import leiden

        part = leiden([(str(a), str(b), (weights or {}).get((a, b), 1.0)) for a, b in edges], random_seed=42) if edges else {}
        return {n: int(part.get(str(n), -n - 1)) for n in nodes}
    except ImportError:
        return _label_propagation(nodes, edges)


def detect(s: Session) -> dict[str, int]:
    keys, edges = _graph(s)
    nodes = sorted(keys)
    label = partition(nodes, edges)
    # renumber by size
    sizes = Counter(label.values())
    order = {lbl: i for i, (lbl, _) in enumerate(sizes.most_common())}
    result = {keys[n]: order[label[n]] for n in nodes}
    row = s.get(KV, "communities")
    if row is None:
        s.add(KV(k="communities", v=result))
    else:
        row.v = result
    return result
