# SPDX-License-Identifier: Apache-2.0
"""Review queue (audit): list pending items and turn answers into human decisions."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..db.models import SOURCE_EDGE_TYPES, DocumentLink, Edge, Entity, EntityAlias, Extraction, ReviewItem, Work, utcnow
from ..i18n import _
from ..pipeline import decisions
from ..pipeline.graph import Graph

ACTIONS = {
    "merge": ("merge", "distinct", "skip"),
    "topic_relation": ("merge", "a_is_a_b", "b_is_a_a", "distinct", "skip"),
    "contradiction": ("accept", "reject", "skip"),
    "retro_tag": ("about", "applicable_to", "none", "skip"),
    "synthesis": ("useful", "useless", "skip"),
    "suggestion": ("apply", "skip"),  # an edit proposed by the topic organiser: one decision
    "evidence_review": ("observation", "idea", "reject", "skip"),  # a point a reading could not settle
    "concept": ("accept", "merge", "reject", "skip"),  # what several assets may have in common (services/concepts.py)
    "relation": ("accept", "reject", "skip"),  # what findings of two papers may have to do with each other (services/relations.py)
    "reread": ("accept", "reject", "skip"),  # what reading a passage again brought up (inference/reread.py)
}
IN_LIBRARY_ACTIONS = ("keep", "reject", "skip")  # the point is in the paper's export already
# Two claims: a wrong merge mixes the evidence of two findings, so the first (default) choice keeps
# them apart, and "they contradict" is an answer too.
CLAIM_ACTIONS = ("distinct", "contradict", "merge", "skip")


def actions_for(it: ReviewItem) -> tuple[str, ...]:
    if it.kind == "merge" and (it.payload or {}).get("type") == "claim":
        return CLAIM_ACTIONS
    if it.kind == "evidence_review" and (it.payload or {}).get("entities"):
        return IN_LIBRARY_ACTIONS
    if it.kind == "concept" and (it.payload or {}).get("mode") == "members":
        return tuple(a for a in ACTIONS["concept"] if a != "merge")
    return ACTIONS.get(it.kind, ("skip",))


def list_items(s: Session, kind: str | None = None, limit: int = 50, offset: int = 0, first: int | None = None) -> dict[str, Any]:
    """``first``: the item a link points to, ahead of the others."""
    q = select(ReviewItem).where(ReviewItem.status == "pending")
    cq = select(func.count()).select_from(ReviewItem).where(ReviewItem.status == "pending")
    if kind:
        q, cq = q.where(ReviewItem.kind == kind), cq.where(ReviewItem.kind == kind)
    items = s.execute(q.order_by(*([(ReviewItem.id == first).desc()] if first else []), ReviewItem.score.desc(), ReviewItem.id).offset(offset).limit(limit)).scalars()
    g = Graph(s)
    out = []
    for it in items:
        d = {"id": it.id, "kind": it.kind, "payload": it.payload, "score": it.score,
             "actions": actions_for(it), "created_at": it.created_at.isoformat()}
        d["context"] = _context(g, it)
        out.append(d)
    return {"items": out, "total": s.execute(cq).scalar_one(), "agent": agent_summary(s)}


APPLY_MIN = 0.8  # default confidence for "apply the agent's suggestions"


def _agent_items(s: Session) -> list[ReviewItem]:
    """Items Claude has an opinion on: topic and claim questions, and the organiser's suggestions."""
    from ..inference.agent import ACTIONS, eligible

    kinds = (*ACTIONS, "suggestion")
    return [it for it in s.execute(select(ReviewItem).where(ReviewItem.status == "pending",
                                                            ReviewItem.kind.in_(kinds))).scalars()
            if it.kind == "suggestion" or eligible(it)]


def _applicable(it: ReviewItem, min_confidence: float) -> bool:
    v = (it.payload or {}).get("agent") or {}
    if v.get("action") == "merge" and actions_for(it) == CLAIM_ACTIONS:
        return False  # one claim out of two findings: the user confirms each of these
    return (v.get("action") not in (None, "skip") and v.get("action") in actions_for(it)
            and float(v.get("confidence") or 0) >= min_confidence)


def agent_summary(s: Session) -> dict[str, Any]:
    from ..config import get_settings

    st = get_settings()
    if st.inference_backend != "anthropic":
        return {"enabled": False}
    items = _agent_items(s)
    return {"enabled": True, "unjudged": sum(1 for it in items if it.kind != "suggestion" and not (it.payload or {}).get("agent")),
            "applicable": sum(1 for it in items if _applicable(it, APPLY_MIN)), "min_confidence": APPLY_MIN,
            "limit": st.agent_review_limit}


def apply_agent(s: Session, min_confidence: float = APPLY_MIN) -> dict[str, Any]:
    """Resolve every question whose verdict from Claude reaches `min_confidence` with that verdict, as
    if the user had pressed the button: ordinary decisions, listed and undoable in Decisions. Merging
    two claims is left to the user."""
    applied: dict[str, int] = {}
    for it in _agent_items(s):
        if not _applicable(it, min_confidence):
            continue
        action = it.payload["agent"]["action"]
        r = resolve(s, it.id, action, note=f"agent: {it.payload['agent'].get('reason', '')}"[:500])
        if r.get("status") == "resolved":
            applied[action] = applied.get(action, 0) + 1
    return {"applied": sum(applied.values()), "by_action": applied}


def _context(g: Graph, it: ReviewItem) -> dict[str, Any]:
    """Both sides' aliases, definition and three representative connections (cheap queries: a
    queue page asks for this for every item, and a side may be a hub with thousands of edges)."""
    ctx: dict[str, Any] = {}
    if it.kind == "evidence_review":
        return _reading_context(g, it)
    if it.kind == "concept":
        return _concept_context(g, it)
    if it.kind == "reread":
        return _reread_context(g, it)
    if it.kind == "relation":
        return _relation_context(g, it)
    for side in ("a", "b", "key", "claim", "topic", "new_claim"):
        key = it.payload.get(side)
        if not isinstance(key, str):
            continue
        e = g.by_key(key)
        if e is None:
            continue
        aliases = g.s.execute(select(EntityAlias.alias).where(EntityAlias.entity_id == e.id)
                              .order_by(EntityAlias.id).limit(8)).scalars().all()
        conns = []
        for ed in g.s.execute(select(Edge).where(or_(Edge.src == e.id, Edge.dst == e.id), Edge.status != "rejected")
                              .order_by(Edge.id).limit(3)).scalars():
            out = ed.src == e.id
            other = g.s.get(Entity, ed.dst if out else ed.src)
            if other is not None:
                conns.append({"type": ed.type, "direction": "out" if out else "in", "name": other.canonical_name})
        ctx[side] = {"id": e.id, "name": e.canonical_name, "type": e.type, "aliases": list(aliases),
                     "definition": (e.attrs or {}).get("definition"), "connections": conns}
        if e.type == "claim":
            ctx[side]["statements"] = claim_statements(g, e)
    return ctx


def _reading_context(g: Graph, it: ReviewItem) -> dict[str, Any]:
    """The paper and what the point became in it, if anything."""
    work = g.by_key(it.payload.get("work") or "")
    found = [e for x in it.payload.get("entities") or [] if (e := g.by_key(x["key"])) is not None and e.status != "rejected"]
    return {"work": {"id": work.id, "name": work.canonical_name} if work is not None else None,
            "entities": [{"id": e.id, "name": e.canonical_name, "type": e.type} for e in found]}


def _reread_context(g: Graph, it: ReviewItem) -> dict[str, Any]:
    """The paper, the file the passage is from, and the entry the finding was compared with as it is now."""
    work = g.by_key(it.payload["work"])
    f = it.payload["finding"]
    known = g.by_key((f.get("known") or {}).get("entity") or "")
    link = g.s.execute(select(DocumentLink).where(DocumentLink.work_key == work.key, DocumentLink.raw_sha == f["passage"]["source_sha"],
                                                  DocumentLink.active).limit(1)).scalar_one_or_none() if work is not None else None
    return {"work": {"id": work.id, "name": work.canonical_name} if work is not None else None,
            "known": {"id": known.id, "name": known.canonical_name, "type": known.type, "status": known.status} if known is not None else None,
            "file": {"link_key": link.link_key, "name": link.name, "doc": link.doc, "mime": link.mime} if link is not None else None}


def _relation_context(g: Graph, it: ReviewItem) -> dict[str, Any]:
    """Both sides as they are now, with their papers, and the title of the paper each quotation is from."""
    from .search import papers_of, source_works

    p = it.payload
    ends = {k: e for k in ("src", "dst") if (e := g.by_key(p[k])) is not None}
    papers = source_works(g.s, [e.id for e in ends.values()])
    out: dict[str, Any] = {k: {"id": e.id, "key": e.key, "name": e.canonical_name, "type": e.type, "status": e.status,
                               "papers": papers_of(papers.get(e.id, []))} for k, e in ends.items()}
    works = {r["work"]: w for side in ("source_refs", "target_refs") for r in p.get(side) or [] if r.get("work") and (w := g.by_key(r["work"])) is not None}
    out["works"] = {k: {"id": w.id, "title": w.canonical_name} for k, w in works.items()}
    return out


def _concept_context(g: Graph, it: ReviewItem) -> dict[str, Any]:
    """The assets as they are now with their papers, and the concepts they could go to instead."""
    from .search import papers_of, source_works

    found = {m["key"]: e for m in it.payload.get("members") or [] if (e := g.by_key(m["key"])) is not None and e.status != "rejected"}
    papers = source_works(g.s, [e.id for e in found.values()])
    axis, version = it.payload.get("axis"), None
    concept = g.by_key(it.payload["concept"]) if it.payload.get("concept") else None
    if concept is not None:
        a = concept.attrs or {}
        version = {"id": concept.id, "name": concept.canonical_name, **{k: a.get(k) for k in decisions.CONCEPT_FIELDS}}
    return {"members": {k: {"id": e.id, "name": e.canonical_name, "type": e.type,
                            "papers": papers_of(papers.get(e.id, []))} for k, e in found.items()},
            "concept": version,
            "concepts": [{"id": c.id, "key": c.key, "name": c.canonical_name} for c in g.s.execute(select(Entity).where(
                Entity.type == "concept", Entity.status != "rejected").order_by(Entity.canonical_name)).scalars()
                if (c.attrs or {}).get("axis") == axis] if concept is None else []}


def claim_statements(g: Graph, claim: Entity, limit: int = 3) -> list[dict[str, Any]]:
    """What the papers behind a claim say: year, evidence, kind and strength of the evidence and the
    limits they state. Whether two claims agree cannot be told from their wording alone."""
    rows = g.s.execute(select(Edge, Entity, Work.year).join(Entity, Entity.id == Edge.src)
                       .outerjoin(Work, Work.entity_id == Entity.id)
                       .where(Edge.dst == claim.id, Edge.type.in_(("supports", "contradicts")),
                              Edge.status != "rejected", Entity.type == "work").order_by(Edge.id)).all()
    rows.sort(key=lambda r: bool((r[0].attrs or {}).get("via")))  # the papers' own statements first
    return [{"work_id": w.id, "paper": w.canonical_name, "year": year, "stance": ed.type, "evidence": ed.evidence,
             "inferred": bool((ed.attrs or {}).get("via")),
             **{k: (ed.attrs or {}).get(k) for k in ("evidence_type", "strength", "boundary")}}
            for ed, w, year in rows[:limit]]


def resolve(s: Session, item_id: int, action: str, note: str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """``data``: what goes with the answer beyond one line of text (which of the assets, a definition)."""
    it = s.get(ReviewItem, item_id)
    if it is None:
        raise LookupError(item_id)
    if it.status != "pending":
        return {"id": it.id, "status": it.status}
    if action not in actions_for(it):
        raise ValueError(f"action {action} not valid for {it.kind}")
    g = Graph(s)
    if not _still_stands(s, it):
        it.status, it.resolved_at = "obsolete", utcnow()
        return {"id": it.id, "status": it.status, "decision_id": None}
    p = dict(it.payload)
    # keys in the payload may have been merged since the item was queued: follow redirects, and
    # drop the item if both sides already ended up as one entity
    for k in ("a", "b", "key", "topic", "claim", "new_claim", "work"):
        if isinstance(p.get(k), str):
            p[k] = g.resolve_key(p[k])
    if it.kind in ("merge", "topic_relation") and p["a"] == p["b"]:
        it.status, it.resolved_at = "obsolete", utcnow()
        return {"id": it.id, "status": it.status, "decision_id": None}
    try:
        made = _apply(s, g, it, p, action, note, data or {})
    except decisions.DecisionError as e:
        if "not found" not in str(e):
            raise
        # an entity of this item no longer exists (merged away, rejected, rebuilt differently):
        # the question is moot, not an error for the user
        it.status, it.resolved_at = "obsolete", utcnow()
        return {"id": it.id, "status": it.status, "decision_id": None}
    if it.status == "pending":
        it.status = "resolved"
    it.resolved_at = utcnow()
    if it.kind in OF_AN_EXPORT:
        it.payload = {**it.payload, "answer": action}  # shown next to the point it was about
    if isinstance(made, dict):  # entries added to a paper: taken back by withdrawing them
        return {"id": it.id, "status": it.status, "decision_id": None, **made}
    return {"id": it.id, "status": it.status, "decision_id": made.id if made else None}


OF_AN_EXPORT = ("evidence_review", "reread")  # questions about one export or file: they wait while it is withdrawn


def _still_stands(s: Session, it: ReviewItem) -> bool:
    if it.kind not in OF_AN_EXPORT:
        return True
    if it.kind == "reread":
        from ..inference.reread import stands

        return stands(s, Graph(s), it.payload)
    ex = s.get(Extraction, (it.payload or {}).get("extraction_id") or 0)
    return ex is not None and ex.is_current


def follow_exports(s: Session) -> int:
    """Questions about a withdrawn export or a file that was taken off its paper leave the queue and come back
    with it."""
    n = 0
    for it in s.execute(select(ReviewItem).where(ReviewItem.kind.in_(OF_AN_EXPORT),
                                                 ReviewItem.status.in_(("pending", "withdrawn")))).scalars():
        status = "pending" if _still_stands(s, it) else "withdrawn"
        n += it.status != status
        it.status = status
    s.flush()
    return n


def _settle_reading(s: Session, g: Graph, it: ReviewItem, p: dict[str, Any], action: str, note: str | None) -> Any:
    """What the user makes of a point a reading left open: an entry of the paper in its own right, or
    nothing. What the export already says stays or is taken out of the graph."""
    from ..pipeline import supplement

    work = g.by_key(p["work"])
    if work is None:
        raise decisions.DecisionError(f"{p['work']} not found")
    if action == "keep":
        return None
    if action == "reject":
        made = None
        for x in p.get("entities") or []:
            e = g.by_key(x["key"])
            if e is None or e.status == "rejected":
                continue
            edges = s.execute(select(Edge).where(Edge.dst == e.id, Edge.type.in_(SOURCE_EDGE_TYPES), Edge.status != "rejected")).scalars().all()
            if all(ed.src == work.id for ed in edges):  # nobody else has it
                made = decisions.record(g, "reject_entity", {"key": e.key})
            else:
                for ed in edges:
                    if ed.src == work.id:
                        made = decisions.record(g, "edge_status", {"src": work.key, "dst": e.key, "type": ed.type, "status": "rejected"})
        return made
    text = (note or "").strip() or p["statement"]
    places = list(dict.fromkeys(r["locator"] for r in p.get("source_refs") or [] if r.get("locator")))
    who = "user" if text != p["statement"] else "paper" if action == "observation" else "model"
    context = "; ".join(dict.fromkeys(n["context"] for n in p.get("notes") or [] if n.get("context"))) or None
    if action == "observation":
        entry: dict[str, Any] = {"id": "o1", "text": text, "evidence": "; ".join(places) or _("review.no_place"), "origin": who,
                                 **({"context": context} if context else {})}
    else:
        entry = {"id": "i1", "text": text, "origin": who, **({"evidence": "; ".join(places)} if places else {}),
                 **({"original_context": context} if context else {})}
    ref = _checked_ref(p.get("source_refs") or [])
    if ref:
        entry["source_ref"] = ref
    ex = s.get(Extraction, p["extraction_id"])
    out = supplement.add(s, work, {"observations" if action == "observation" else "ideas": [entry]},
                         language=(ex.output or {}).get("language") or "en" if ex is not None else "en",
                         prompt_version=ex.prompt_version if ex is not None else None,
                         source={"review_item": it.id, "run": p.get("run"), "group": p.get("group"), "verdict": p.get("verdict"), "action": action})
    if not out.ok:
        raise decisions.DecisionError(out.report or "the entry was not accepted")
    it.payload = {**it.payload, "added": out.extraction_id}
    return {"extraction_id": out.extraction_id, "work_id": work.id, "new_entities": out.new_entities}


def _checked_ref(refs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first place that was found in the paper's own text."""
    r = next((r for r in refs if r.get("check") == "located"), None)
    return {"doc": r["doc"], **({"page": r["page"]} if r.get("page") else {})} if r else None


def _apply(s: Session, g: Graph, it: ReviewItem, p: dict[str, Any], action: str, note: str | None, data: dict[str, Any]):
    made = None
    if action == "skip":
        it.status = "skipped"
    elif it.kind == "concept":
        from . import concepts

        made = concepts.settle(s, g, it, p, action, note, data)
    elif it.kind == "relation":
        from . import relations

        made = relations.settle(s, g, it, p, action, note, data)
    elif it.kind == "evidence_review":
        made = _settle_reading(s, g, it, p, action, note)
    elif it.kind == "reread":
        from ..inference import reread

        made = reread.settle(s, g, it, p, action, note, data)
    elif it.kind == "merge":
        if action == "merge":
            made = decisions.record(g, "merge", {"from": p["a"], "into": p["b"]})
        else:  # distinct | contradict
            made = decisions.record(g, action, {"a": p["a"], "b": p["b"]})
    elif it.kind == "topic_relation":
        if action == "merge":
            made = decisions.record(g, "merge", {"from": p["a"], "into": p["b"]})
        elif action == "a_is_a_b":
            made = decisions.record(g, "add_edge", {"src": p["a"], "dst": p["b"], "type": "is_a"})
        elif action == "b_is_a_a":
            made = decisions.record(g, "add_edge", {"src": p["b"], "dst": p["a"], "type": "is_a"})
        else:
            made = decisions.record(g, "distinct", {"a": p["a"], "b": p["b"]})
    elif it.kind == "contradiction":
        new = p.get("new_claim")
        if action == "accept" and p.get("stance") != "contradicts" and new and new != p["claim"] and g.by_key(new):
            made = decisions.record(g, "contradict", {"a": new, "b": p["claim"]})
        elif action == "accept":
            # the paper's claim contradicts the existing one; when the paper itself argued *against*
            # its claim, it is on the existing claim's side
            etype = "supports" if p.get("stance") == "contradicts" else "contradicts"
            attrs = {k: p[k] for k in ("evidence_type", "strength") if p.get(k)}
            made = decisions.record(g, "add_edge", {"src": p["work"], "dst": p["claim"], "type": etype,
                                                    "evidence": p.get("evidence"),
                                                    "extraction_id": p.get("extraction_id"),
                                                    "attrs": {**attrs, "via": "nli"}})
    elif it.kind == "retro_tag":
        if action in ("about", "applicable_to"):
            rel = action if p.get("type") == "work" else "applicable_to"
            made = decisions.record(g, "add_edge", {"src": p["key"], "dst": p["topic"], "type": rel})
    elif it.kind == "suggestion":
        if action == "apply":
            steps = p.get("ops") or [{"op": p.get("op"), "args": p.get("args")}]
            for step in steps:
                args = dict(step.get("args") or {})
                for k in ("key", "from", "into", "src", "dst"):  # merged since it was proposed: follow
                    if isinstance(args.get(k), str):
                        args[k] = g.resolve_key(args[k])
                if step["op"] == "merge" and args.get("from") == args.get("into"):
                    it.status = "obsolete"
                    continue
                made = decisions.record(g, step["op"], args)
    elif it.kind == "synthesis":
        from .synthesis import tune_threshold

        tune_threshold(s, useful=action == "useful")
        if action == "useful":
            text = note or f"{p.get('a_name')} ↔ {p.get('b_name')}"
            made = decisions.record(g, "create_idea", {"text": text, "links": [p["a"], p["b"]]})
    return made


def dismiss(s: Session, kind: str, topic: str | None = None) -> int:
    """Skip every pending item of a kind at once (optionally only those about one topic): a
    retro-tagging run without a local judge can queue dozens of weak candidates."""
    from sqlalchemy import update

    q = update(ReviewItem).where(ReviewItem.status == "pending", ReviewItem.kind == kind)
    if topic:
        q = q.where(ReviewItem.payload["topic"].as_string() == topic)
    return s.execute(q.values(status="skipped", resolved_at=utcnow())).rowcount or 0
