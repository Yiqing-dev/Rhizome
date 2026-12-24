# SPDX-License-Identifier: Apache-2.0
"""What the background scans still have to look at.

A scan (shared ideas, relations between papers, the weekly pairs) goes through sources: assets, or
papers with issues. Each source is named by its key and by a hash of what it says, and waits in
``discovery_state`` until it was really processed. Nothing is skipped because of a clock or a page
limit, a scan that stops half-way goes on where it was, and a source is looked at again only when it says
something new. What was in the library before these scans existed is marked ``old``: only a full scan
the user starts reads it."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Iterable

import numpy as np
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ..db.models import ASSET_TYPES, KV, DiscoveryState, DocumentChunk, Entity, Extraction
from ..pipeline.graph import Graph, entity_text
from ..text import sha256

TASKS = ("concepts", "relations", "synthesis")
WORKS = "works"  # papers counted towards the next scan for shared ideas
MAX_RETRIES = 3
BASELINE = "discovery_baseline"  # KV, written by migration 0008 for a library that was there before


def baseline(s: Session, task: str) -> datetime | None:
    """Assets from before this time are left to a full scan (None: a library without a past)."""
    row = s.get(KV, BASELINE)
    v = (row.v or {}) if row is not None else {}
    if not v.get("at"):
        return None
    at = datetime.fromisoformat(v["at"])
    if task == "synthesis":  # the weekly pairs go on where they were
        return datetime.fromisoformat(v["synthesis"]) if v.get("synthesis") else at - timedelta(days=7)
    return at


def sources(s: Session, task: str) -> dict[str, tuple[str, datetime]]:
    """Every live source of a scan: key -> (hash of what it says, when it came)."""
    types = (*ASSET_TYPES, "work", "concept") if task == "relations" else ASSET_TYPES
    said: dict[str, list[str]] = defaultdict(list)
    if task != "synthesis":
        for key, kind, h in s.execute(select(DocumentChunk.entity_key, DocumentChunk.source_kind, DocumentChunk.text_hash).where(
                DocumentChunk.source_kind.in_(("claim_statement", "asset_context", "issue", "question")),
                DocumentChunk.entity_key.isnot(None))):
            if kind != "question" or task == "concepts":
                said[key].append(h)
    out = {}
    for e in s.execute(select(Entity).where(Entity.type.in_(types), Entity.status != "rejected")
                       .order_by(Entity.created_at, Entity.id)).scalars():
        if e.type == "work" and e.key not in said:
            continue  # nothing it leaves open is recorded
        if e.type == "concept" and (e.attrs or {}).get("axis") != "problem":
            continue
        rev = "1" if task == "synthesis" else sha256("\n".join([entity_text(e) if e.type != "work" else "", *sorted(said.get(e.key, []))]))[:40]
        out[e.key] = (rev, e.created_at)
    return out


def collect(s: Session, task: str, full: bool = False) -> int:
    """Put every source that says something new on the list. ``full``: everything, once more. Returns how
    many are waiting."""
    since = baseline(s, task)
    rows = list(s.execute(select(DiscoveryState).where(DiscoveryState.task == task)).scalars())
    known = {(r.source_key, r.source_revision): r for r in rows}
    seen = {r.source_key for r in rows}
    now = sources(s, task)
    for key, (rev, created) in now.items():
        r = known.get((key, rev))
        if r is None:
            past = since is not None and created is not None and created <= since and key not in seen
            s.add(DiscoveryState(task=task, source_key=key, source_revision=rev, status="old" if past and not full else "pending",
                                 retry_count=0))
        elif full and r.status not in ("pending", "held"):
            r.status, r.retry_count = "pending", 0
    for (key, rev), r in known.items():  # what it said before, or a source that is gone: nothing to look at
        if r.status != "done" and (key not in now or now[key][0] != rev):
            s.delete(r)
    s.flush()
    return waiting(s, task)


def again(s: Session, task: str, since: datetime) -> None:
    """Sources that came after ``since`` go back on the list although they were looked at."""
    young = select(Entity.key).where(Entity.created_at >= since)
    s.execute(update(DiscoveryState).where(DiscoveryState.task == task, DiscoveryState.status == "done", DiscoveryState.source_key.in_(young))
              .values(status="pending").execution_options(synchronize_session="fetch"))


def take(s: Session, task: str, limit: int, skip: Iterable[int] = ()) -> list[DiscoveryState]:
    """The next sources, those that came first first; one that failed before goes behind the others."""
    q = select(DiscoveryState).where(DiscoveryState.task == task, DiscoveryState.status == "pending")
    skip = list(skip)
    rows = s.execute(q.order_by(DiscoveryState.retry_count, DiscoveryState.id).limit(limit + len(skip))).scalars()
    left = set(skip)
    return [r for r in rows if r.id not in left][:limit]


def finish(s: Session, rows: Iterable[DiscoveryState], result: dict[str, Any] | None = None) -> None:
    for r in rows:
        r.status, r.result_ref = "done", result


def fail(s: Session, row: DiscoveryState, why: str) -> None:
    """It stays on the list for the next scans, and is given up after MAX_RETRIES."""
    row.retry_count = (row.retry_count or 0) + 1
    row.result_ref = {"error": why[:200]}
    if row.retry_count >= MAX_RETRIES:
        row.status = "failed"


def waiting(s: Session, task: str) -> int:
    return counts(s, task)["pending"]


def counts(s: Session, task: str) -> dict[str, int]:
    found = dict(s.execute(select(DiscoveryState.status, func.count()).where(DiscoveryState.task == task)
                           .group_by(DiscoveryState.status)).all())
    return {k: int(found.get(k, 0)) for k in ("pending", "done", "held", "failed", "old")}


# ---- papers that count towards the next scan ---------------------------------------------------------

def valid_works(s: Session) -> dict[str, datetime]:
    """Papers with an export of their own in force, and when the first one came. Entries added to a paper
    later do not make it a new one."""
    first: dict[str, datetime] = {}
    live: set[str] = set()
    for key, at, current, scope in s.execute(select(
            Extraction.work_key, Extraction.created_at, Extraction.is_current, Extraction.meta["scope"].as_string()).where(
            Extraction.kind == "rxf", Extraction.work_key.isnot(None))):
        if scope == "supplement":
            continue
        first[key] = min(first.get(key, at), at)
        if current:
            live.add(key)
    return {k: at for k, at in first.items() if k in live}


def new_works(s: Session) -> list[str]:
    """Papers added since the last scan (each counts once, whatever is imported for it again)."""
    g = Graph(s)
    since = baseline(s, WORKS)
    counted = {g.resolve_key(k) for k in s.execute(select(DiscoveryState.source_key).where(DiscoveryState.task == WORKS)).scalars()}
    return sorted(k for k, at in valid_works(s).items() if k not in counted and not (since and at <= since))


def count_works(s: Session, keys: Iterable[str]) -> None:
    for k in keys:
        s.add(DiscoveryState(task=WORKS, source_key=k, source_revision="1", status="done", retry_count=0))
    s.flush()


def forget(s: Session, task: str, keys: Iterable[str]) -> None:
    """Look at these again although nothing about them changed (a concept was taken back)."""
    keys = list(keys)
    for i in range(0, len(keys), 500):
        s.execute(delete(DiscoveryState).where(DiscoveryState.task == task, DiscoveryState.source_key.in_(keys[i:i + 500])))


# ---- going through what is near ---------------------------------------------------------------------------

def best_first(sim: np.ndarray, floor: float) -> Iterable[int]:
    """Indices above the floor from the best down, sorted a stretch at a time."""
    ok = np.nonzero(sim >= floor)[0]
    done = 0
    while done < len(ok):
        n = min(len(ok), max(64, done * 4))
        top = ok[np.argpartition(-sim[ok], n - 1)[:n]] if n < len(ok) else ok
        top = top[np.lexsort((top, -np.round(sim[top], 4)))]
        yield from (int(i) for i in top[done:])
        done = n
