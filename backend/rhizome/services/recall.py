# SPDX-License-Identifier: Apache-2.0
"""Proactive recall: "you forgot it, but it is useful now".

Ranking signal shared with synthesis and review: relevance x forgetting, where forgetting grows
with the time since the user last opened or reviewed the asset.
"""

from __future__ import annotations

import math
import re
import threading
from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db.models import AccessLog, Edge, Entity, EntityAlias, ReviewItem, utcnow
from ..ml import get_reranker
from ..pipeline.graph import Graph, embed_texts, entity_text, knn
from .questions import MAX_CHARS, shared_terms, split_questions
from .search import MAX_EVIDENCE, RERANK_TOP, Filters, search, source_works

ASSET_TYPES = ("dataset", "method", "idea", "claim")
TAU_DAYS = 30.0


# Opening a card records "seen" (it resets forgetting). Reads must not take the write lock, so views
# are buffered in memory and written in one short transaction by the worker (or at process exit for
# the CLI); a lost buffer only means slightly stale forgetting scores.
_seen: dict[tuple[str, str], tuple[datetime, int]] = {}
_seen_lock = threading.Lock()
_atexit_registered = False


def touch(s: Session, key: str, now: datetime | None = None) -> None:
    global _atexit_registered
    if s.info.get("read_only"):
        return
    db = str(s.get_bind().url)
    with _seen_lock:
        _, n = _seen.get((db, key), (None, 0))
        _seen[(db, key)] = (now or utcnow(), n + 1)
        if not _atexit_registered:
            import atexit

            atexit.register(flush_seen)
            _atexit_registered = True


def flush_seen() -> int:
    """Write buffered views (worker tick, process exit). Keeps them if the database is busy."""
    from ..db.session import session_scope

    with _seen_lock:
        pending = dict(_seen)
        _seen.clear()
    if not pending:
        return 0
    settings = get_settings()
    mine = {k: v for (db, k), v in pending.items() if db == str(_bind_url(settings))}
    other = {dk: v for dk, v in pending.items() if dk[0] != str(_bind_url(settings))}
    try:
        with session_scope() as s:
            for key, (at, n) in mine.items():
                row = s.get(AccessLog, key)
                if row is None:
                    s.add(AccessLog(entity_key=key, last_seen_at=at, count=n))
                else:
                    row.last_seen_at = max(row.last_seen_at or at, at)
                    row.count += n
    except Exception:  # noqa: BLE001 - locked or closing: try again next time
        with _seen_lock:
            for k, v in pending.items():
                if k not in _seen:
                    _seen[k] = v
        return 0
    with _seen_lock:  # views of another library (tests, a moved data dir) stay buffered for it
        for k, v in other.items():
            _seen.setdefault(k, v)
    return len(mine)


def _bind_url(settings) -> str:
    from ..db.session import get_engine

    return str(get_engine(settings).url)


def days_since_seen(s: Session, entities: list[Entity], now: datetime | None = None) -> dict[int, float]:
    """Days since you last looked at each entity (its capture, when never opened)."""
    now = now or utcnow()
    seen = {r.entity_key: r.last_seen_at for r in
            s.execute(select(AccessLog).where(AccessLog.entity_key.in_([e.key for e in entities]))).scalars()}
    db = str(s.get_bind().url)
    with _seen_lock:  # views not written yet still count
        for e in entities:
            buffered = _seen.get((db, e.key))
            if buffered and (seen.get(e.key) is None or buffered[0] > seen[e.key]):
                seen[e.key] = buffered[0]
    out = {}
    for e in entities:
        last = seen.get(e.key) or e.created_at or now
        out[e.id] = max(0.0, (now - last).total_seconds() / 86400)
    return out


def forgetting(s: Session, entities: list[Entity], now: datetime | None = None) -> dict[int, float]:
    return {i: 1.0 - math.exp(-days / TAU_DAYS) for i, days in days_since_seen(s, entities, now).items()}


def recall(s: Session, context: str, limit: int | None = None, types: tuple[str, ...] = ASSET_TYPES + ("work",),
           min_relevance: float | None = None) -> list[dict[str, Any]]:
    th = get_settings().thresholds
    limit = limit or th.recall_limit
    min_rel = th.recall_min if min_relevance is None else min_relevance
    if not context or not context.strip():
        return []  # an empty context is not a query (search would fall back to browsing)
    hits = search(s, context[:4000], Filters(types=types, include_candidates=False), limit=50)
    if not hits:
        return []
    ents = {e.id: e for e in s.execute(select(Entity).where(Entity.id.in_([h["id"] for h in hits]))).scalars()}
    days = days_since_seen(s, list(ents.values()))
    forget = {i: 1.0 - math.exp(-d / TAU_DAYS) for i, d in days.items()}
    out = []
    for h in hits:
        rel = h.get("relevance") or 0.0
        if rel < min_rel:
            continue
        weight = 2.0 if h.get("origin") == "user" else 1.0
        h = dict(h, relevance=round(rel, 4), forgetting=round(forget.get(h["id"], 0.0), 4),
                 seen_days=round(days.get(h["id"], 0.0)),  # the Home page says "last seen N days ago"
                 score=round(rel * (0.5 + 0.5 * forget.get(h["id"], 0.0)) * weight, 4))
        out.append(h)
    out.sort(key=lambda h: -h["score"])
    return out[:limit]


PAIRS = 96  # texts read by the reranker, over all questions: about what one long text costs
MIN_CANDIDATES = 8
PER_QUESTION = 3
MAX_RESULTS = 20
MAX_SOURCES = 5
MAX_UNREVIEWED = 2  # per claim: the model's guesses must not outnumber what you decided


def recall_plan(s: Session, context: str, limit: int | None = None, scope: str = "assets") -> dict[str, Any]:
    """Recall for a pasted plan, paragraph or script: every question in it is searched on its own.

    ``questions`` are the parts that were searched, each with its number of results. Every result says
    which of them it answers and why (``matches``: the words in common, or none when only the meaning
    is close), and what in the library speaks against it (``conflicts``). With a ``scope`` beyond the
    assets, ``passages`` lists what reports, papers and supplements say, best first."""
    questions = split_questions(context or "")
    out: dict[str, Any] = {"questions": [], "results": [], "read": min(len(context or ""), MAX_CHARS)}
    if not questions:
        return out
    th = get_settings().thresholds
    total = max(1, limit) if limit else min(MAX_RESULTS, max(th.recall_limit, 2 * len(questions)))
    # an asset is read by its own text, every second one also by its best piece of evidence
    each = max(MIN_CANDIDATES, min(RERANK_TOP, PAIRS * 2 // 3 // len(questions)))
    embed_texts(s, questions, persist=False)  # in one batch; search finds them remembered
    f = Filters(types=ASSET_TYPES + ("work", "topic"), include_candidates=False)
    found: dict[int, dict[str, Any]] = {}
    relevance: list[dict[int, float]] = []  # per question
    evidence: list[dict[int, list[dict[str, Any]]]] = []  # what a paper said that matches the question
    for q in questions:
        hits = {h["id"]: h for h in search(s, q, f, limit=each, rerank_top=each) if (h.get("relevance") or 0.0) >= th.recall_min}
        relevance.append({i: h["relevance"] for i, h in hits.items()})
        evidence.append({i: h["matched_evidence"] for i, h in hits.items()})
        found.update(hits)
    ents = {e.id: e for e in s.execute(select(Entity).where(Entity.id.in_(found))).scalars()}
    days = days_since_seen(s, list(ents.values()))

    def score(i: int, rel: float) -> float:
        own = 2.0 if found[i].get("origin") == "user" else 1.0  # your own ideas come first
        return rel * (1.0 - 0.5 * math.exp(-days.get(i, 0.0) / TAU_DAYS)) * own

    # the best result of every question, then the second best of every question, ...
    ranked = [sorted(r, key=lambda i: (-score(i, r[i]), i)) for r in relevance]
    keep: list[int] = []
    for nth in range(total if len(questions) == 1 else PER_QUESTION):
        row = {r[nth]: score(r[nth], rel[r[nth]]) for r, rel in zip(ranked, relevance) if nth < len(r)}
        keep += [i for i in sorted(row, key=lambda i: (-row[i], i)) if i not in keep]
    keep = keep[:total]

    aliases: dict[int, list[str]] = defaultdict(list)
    for i, alias in s.execute(select(EntityAlias.entity_id, EntityAlias.alias).where(EntityAlias.entity_id.in_(keep))).all():
        aliases[i].append(alias)
    against = _conflicts(s, [ents[i] for i in keep if ents[i].type == "claim"])
    for i in keep:
        best = max(r.get(i, 0.0) for r in relevance)
        matches = []
        for n, r in enumerate(relevance):
            if i in r:
                said = evidence[n].get(i) or []
                shared = shared_terms(questions[n], "\n".join([entity_text(ents[i]), *aliases[i], *(v["snippet"] for v in said)]))
                # found under another name: say which
                other = None if not shared or shared_terms(questions[n], entity_text(ents[i])) else next(
                    (a for a in aliases[i] if shared_terms(questions[n], a)), None)
                matches.append({"question": questions[n], "n": n, "relevance": round(r[i], 4), "shared": shared, "alias": other,
                                "evidence": said[0]["chunk_key"] if said else None})
        matches.sort(key=lambda m: (-m["relevance"], m["n"]))
        sources = sorted(found[i]["sources"], key=lambda w: -(w["year"] or 0))
        out["results"].append(dict(
            found[i], relevance=round(best, 4), good=best >= th.recall_good, score=round(score(i, best), 4),
            forgetting=round(1.0 - math.exp(-days.get(i, 0.0) / TAU_DAYS), 4), seen_days=round(days.get(i, 0.0)),
            matches=matches[:PER_QUESTION],
            matched_evidence=list({v["chunk_key"]: v for by in evidence for v in by.get(i, [])}.values())[:MAX_EVIDENCE],
            sources=sources[:MAX_SOURCES], sources_total=len({w["work_id"] for w in sources}),
            conflicts=[dict(c, in_results=c["id"] in keep) for c in against.get(i, [])]))
    out["results"].sort(key=lambda h: -h["score"])
    out["questions"] = [{"text": q, "results": sum(i in r for i in keep)} for q, r in zip(questions, relevance)]
    if scope != "assets":
        out["passages"] = _passages(s, questions, {"all": "passages"}.get(scope, scope), total, th.recall_min)
        if scope != "all":
            out["results"] = []
    return out


def _passages(s: Session, questions: list[str], scope: str, limit: int, least: float) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for n, q in enumerate(questions):
        for h in search(s, q, Filters(types=("work",), scope=scope), limit=limit, rerank_top=max(MIN_CANDIDATES, PAIRS // 3 // len(questions))):
            if (h["relevance"] or 0.0) >= least and (h["result_key"] not in found or h["relevance"] > found[h["result_key"]]["relevance"]):
                found[h["result_key"]] = dict(h, n=n)
    return sorted(found.values(), key=lambda h: (-h["relevance"], h["result_key"]))[:limit]


def _conflicts(s: Session, claims: list[Entity]) -> dict[int, list[dict[str, Any]]]:
    """What the library holds against these claims: claims you said contradict them, claims waiting in
    the review queue as a possible contradiction (``unreviewed``), and papers that argue against a
    claim without stating an opposing one (no ``id``)."""
    if not claims:
        return {}
    from .views import opposing_claims

    g = Graph(s)
    mine = {c.id for c in claims}
    pairs = [(a, b, "confirmed") for a, found in opposing_claims(s, claims).items() for b in found]
    guesses: dict[int, int] = defaultdict(int)
    for (p,) in s.execute(select(ReviewItem.payload).where(ReviewItem.kind == "contradiction", ReviewItem.status == "pending")
                          .order_by(ReviewItem.score.desc(), ReviewItem.id)):
        ends = [g.by_key(g.resolve_key(p[k])) if p.get(k) else None for k in ("claim", "new_claim")]
        if None in ends or ends[0].id == ends[1].id or "rejected" in (ends[0].status, ends[1].status):
            continue
        for a, b in (ends, ends[::-1]):
            if a.id in mine and guesses[a.id] < MAX_UNREVIEWED and not any(x == a.id and y.id == b.id for x, y, _ in pairs):
                guesses[a.id] += 1
                pairs.append((a.id, b, "unreviewed"))
    papers = source_works(s, mine | {b.id for _, b, _ in pairs})

    def side(claim_id: int, stance: str) -> dict[str, Any]:
        rows = sorted((w for w in papers[claim_id] if w["edge"] == stance), key=lambda w: -(w["year"] or 0))
        return {"papers": rows[:3], "papers_total": len(rows)}

    out: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for a, b, status in pairs:
        out[a].append({"id": b.id, "key": b.key, "name": b.canonical_name, "status": status, **side(b.id, "supports")})
    for i in mine:
        direct = side(i, "contradicts")
        if direct["papers"] and not any(c["status"] == "confirmed" for c in out[i]):
            out[i].append({"id": None, "key": None, "name": None, "status": "confirmed", **direct})
    return out


# ---- recall for code files (HPC) ----------------------------------------------------

_PY_IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w., ]+))", re.M)
_R_LIB = re.compile(r"(?:library|require)\(\s*['\"]?([\w.]+)['\"]?\s*\)")
_COMMENT = re.compile(r"(?:^|\s)(?:#|//|%)\s?(.+)$", re.M)


_SCHEDULER = re.compile(r"^\s*#\s*(?:SBATCH|PBS|\$|BSUB)\b.*$", re.M | re.I)


def _notebook_text(source: str) -> str | None:
    """A Jupyter notebook (.ipynb JSON): its code and markdown cells as plain text."""
    import json

    try:
        nb = json.loads(source)
    except ValueError:
        return None
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        return None
    parts = []
    for c in nb["cells"]:
        src = c.get("source", "") if isinstance(c, dict) else ""
        text = "".join(src) if isinstance(src, list) else str(src)
        if c.get("cell_type") == "markdown":
            text = "\n".join("# " + ln for ln in text.splitlines())  # prose counts like comments
        parts.append(text)
    return "\n".join(parts)


def context_from_code(source: str) -> str:
    nb = _notebook_text(source) if source.lstrip().startswith("{") else None
    if nb is not None:
        source = nb
    source = _SCHEDULER.sub("", source)  # #SBATCH / #PBS directives are not about the analysis
    libs: list[str] = []
    for a, b in _PY_IMPORT.findall(source):
        libs += [x.strip().split(" as ")[0].split(".")[0] for x in (a or b).split(",") if x.strip()]
    libs += _R_LIB.findall(source)
    comments = [c.strip() for c in _COMMENT.findall(source) if len(c.strip()) > 3 and not c.startswith("!")]
    std = {"os", "sys", "re", "json", "math", "time", "typing", "pathlib", "collections", "itertools",
           "functools", "subprocess", "argparse", "logging", "datetime", "random", "glob", "shutil"}
    libs = [lib for lib in dict.fromkeys(libs) if lib not in std]
    out = (" ".join(libs) + "\n" + "\n".join(comments[:80])).strip()
    if not out:  # no imports or comments: the code itself is the best context we have
        out = source.strip()[:4000]
    return out


# ---- recall on ingest: which papers you read relate to the new one, and along which dimension

def related_to_work(s: Session, work_id: int, limit: int = 5) -> list[dict[str, Any]]:
    g = Graph(s)
    work = g.by_id(work_id)
    if work is None:
        return []
    mine = list(s.execute(select(Entity).join(Edge, Edge.dst == Entity.id)
                          .where(Edge.src == work_id, Entity.type.in_(ASSET_TYPES),
                                 Entity.status != "rejected", Edge.status != "rejected")).scalars())
    own_ids = {work_id, *[e.id for e in mine]}
    scores: dict[int, float] = defaultdict(float)
    dims: dict[int, list[dict[str, str]]] = defaultdict(list)
    # the best semantic match per (other paper, dimension): ten weak neighbours of one kind must
    # not outrank one strong shared dataset
    best_sem: dict[tuple[int, str], tuple[float, dict[str, str]]] = {}

    # semantic: nearest assets from other works
    rr = get_reranker()
    th = get_settings().thresholds
    for e in [work, *mine]:
        qv = embed_texts(s, [entity_text(e)], persist=False)[0]
        for nid, sim in knn(s, qv, types=ASSET_TYPES + ("work",), k=8, exclude=own_ids):
            if sim < th.code_sim_min:
                continue
            other = g.by_id(nid)
            if other is None or other.status == "rejected":
                continue
            rel = rr.score(entity_text(e), [entity_text(other)])[0]
            if rel < th.code_rel_min:
                continue
            owners = [other.id] if other.type == "work" else [w["work_id"] for w in source_works(s, [nid])[nid]]
            for w in owners:
                if w == work_id:
                    continue
                cur = best_sem.get((w, other.type))
                if cur is None or rel > cur[0]:
                    best_sem[(w, other.type)] = (rel, {"dimension": other.type, "mine": e.canonical_name[:200],
                                                       "theirs": other.canonical_name[:200]})
    for (w, _dim), (rel, d) in best_sem.items():
        scores[w] += rel
        dims[w].append(d)

    # structural: shared topics / datasets / methods, each counted once per other paper and damped
    # by how many papers share it (an organism everyone works on says nothing)
    shared_rows = s.execute(
        select(Edge.src, Edge.type, Entity.id, Entity.type, Entity.canonical_name)
        .join(Entity, Entity.id == Edge.dst)
        .where(Edge.dst.in_(select(Edge.dst).where(Edge.src == work_id, Edge.status != "rejected")),
               Edge.src != work_id, Edge.status != "rejected",
               Entity.type.in_(("topic", "dataset", "method")))
    ).all()
    degree: dict[int, int] = defaultdict(int)
    for _src, _etype, did, _dtype, _dname in shared_rows:
        degree[did] += 1
    seen_pairs: set[tuple[int, int]] = set()
    for src, etype, did, dtype, dname in shared_rows:
        if (src, did) in seen_pairs:
            continue
        seen_pairs.add((src, did))
        src_ent = g.by_id(src)
        if src_ent is None or src_ent.type != "work" or src_ent.status == "rejected":
            continue
        scores[src] += 0.5 / math.log(2 + degree[did])
        dims[src].append({"dimension": dtype, "mine": dname, "theirs": dname, "edge": etype})

    # papers you have not opened for a long time come first among equals
    others = [g.by_id(w) for w in scores]
    forget = forgetting(s, [e for e in others if e is not None])
    for w in list(scores):
        scores[w] *= 0.5 + 0.5 * forget.get(w, 0.0)
    ranked = sorted(scores, key=lambda w: (-round(scores[w], 6), w))[:limit]
    out = []
    for w in ranked:
        e = g.by_id(w)
        uniq = list({(d["dimension"], d["mine"], d["theirs"]): d for d in dims[w]}.values())[:6]
        out.append({"work_id": w, "key": e.key, "title": e.canonical_name, "score": round(scores[w], 3),
                    "via": uniq})
    return out
