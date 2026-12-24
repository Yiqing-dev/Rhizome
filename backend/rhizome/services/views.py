# SPDX-License-Identifier: Apache-2.0
"""Read models for the UI: entity cards, local graphs, topic pages, the topic map.

The full paper graph is never sent to the client; every view caps elements (~300)."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from itertools import combinations
from typing import Any

from sqlalchemy import case, func, literal, select
from sqlalchemy.orm import Session

from .. import rawstore
from ..db.models import ASSET_TYPES, HUB_TYPES, RELATION_TYPES, Edge, Entity, EntityAlias, Extraction, HumanDecision, ReviewItem, Work, utcnow
from ..inference.reading_runs import of_work as readings_of
from ..pipeline.evidence_index import has_index
from .documents import documents_of
from .evidence_search import statements
from .recall import touch
from .search import SOURCE_EDGE_TYPES, source_works, summarize, topic_subtree

log = logging.getLogger(__name__)

MAX_ELEMENTS = 300


def _edge_view(ed: Edge, other: Entity, direction: str) -> dict[str, Any]:
    return {"id": ed.id, "type": ed.type, "direction": direction, "status": ed.status,
            "confidence": ed.confidence, "evidence": ed.evidence, "attrs": ed.attrs or {},
            "other": {"id": other.id, "key": other.key, "type": other.type, "name": other.canonical_name,
                      "status": other.status}}


EDGES_PER_TYPE = 50


def _edges_page(s: Session, entity_id: int, direction: str, etype: str | None, offset: int, limit: int):
    """(Edge, other Entity) rows of one direction; per type when etype is None (window function)."""
    me, other_col = (Edge.src, Edge.dst) if direction == "out" else (Edge.dst, Edge.src)
    rank_order = (case((Edge.status == "confirmed", 0), (Edge.status == "auto", 1), else_=2), Edge.id)
    if etype is not None:
        return s.execute(select(Edge, Entity).join(Entity, Entity.id == other_col)
                         .where(me == entity_id, Edge.type == etype).order_by(*rank_order)
                         .offset(offset).limit(limit)).all()
    rn = func.row_number().over(partition_by=Edge.type, order_by=rank_order).label("rn")
    ranked = select(Edge.id.label("eid"), rn).where(me == entity_id).subquery()
    return s.execute(select(Edge, Entity).join(ranked, ranked.c.eid == Edge.id)
                     .join(Entity, Entity.id == other_col)
                     .where(ranked.c.rn > offset, ranked.c.rn <= offset + limit).order_by(Edge.type, ranked.c.rn)).all()


def _name_papers(s: Session, views: list[dict[str, Any]]) -> None:
    """``papers`` on a relation: the paper each quotation it rests on is from."""
    refs = {id(v): {r["work"] for b in v["attrs"].get("bases") or [] for k in ("source_refs", "target_refs") for r in b.get(k) or [] if r.get("work")}
            for v in views if v["type"] in RELATION_TYPES}
    if not any(refs.values()):
        return
    names = _named(s, set().union(*refs.values()))
    for v in views:
        if refs.get(id(v)):
            v["papers"] = {k: names[k] for k in sorted(refs[id(v)]) if k in names}


def _named(s: Session, keys: set[str]) -> dict[str, dict[str, Any]]:
    """What stands behind keys now: something merged away is what it went into."""
    from ..pipeline.graph import Graph

    g, out = Graph(s), {}
    for k in sorted(keys):
        if (e := g.by_key(k)) is not None:
            out[k] = {"id": e.id, "name": e.canonical_name, "type": e.type}
    return out


NAMING = ("from", "into", "key", "src", "dst", "a", "b", "work", "topic", "concept", "claim", "parent", "members", "add", "reject")


def decision_list(s: Session, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """What the user decided, newest first, with the names of what it is about (``names``)."""
    rows = s.execute(select(HumanDecision).order_by(HumanDecision.id.desc()).offset(offset).limit(limit)).scalars().all()
    said = [d.payload.get(f) for d in rows for f in NAMING]
    keys = {k for v in said for k in (v if isinstance(v, list) else [v]) if isinstance(k, str) and ":" in k}
    return {"decisions": [{"id": d.id, "op": d.op, "payload": d.payload, "created_at": d.created_at.isoformat(),
                           "revoked_at": d.revoked_at.isoformat() if d.revoked_at else None} for d in rows],
            "names": _named(s, keys), "total": s.execute(select(func.count()).select_from(HumanDecision)).scalar_one(), "offset": offset}


def entity_edges(s: Session, entity_id: int, etype: str, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    """One edge type of an entity, both directions, paged (the card shows the first ones)."""
    out = [_edge_view(ed, o, "out") for ed, o in _edges_page(s, entity_id, "out", etype, 0, offset + limit)]
    inn = [_edge_view(ed, o, "in") for ed, o in _edges_page(s, entity_id, "in", etype, 0, offset + limit)]
    both = (out + inn)[offset:offset + limit]
    _name_papers(s, both)
    total = sum(s.execute(select(func.count()).where(col == entity_id, Edge.type == etype)).scalar_one()
                for col in (Edge.src, Edge.dst))
    return {"type": etype, "edges": both, "total": total, "offset": offset}


def entity_card(s: Session, entity_id: int, touch_access: bool = True) -> dict[str, Any] | None:
    e = s.get(Entity, entity_id)
    if e is None:
        return None
    aliases = s.execute(select(EntityAlias).where(EntityAlias.entity_id == e.id)).scalars().all()
    edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
    # a hub (an organism, a popular method) has thousands of edges: per type, the first
    # EDGES_PER_TYPE (confirmed first) and the total; entity_edges() pages through the rest
    for direction in ("out", "in"):
        for ed, other in _edges_page(s, e.id, direction, None, 0, EDGES_PER_TYPE):
            edges[ed.type].append(_edge_view(ed, other, direction))
    _name_papers(s, [v for vs in edges.values() for v in vs])
    counts: Counter = Counter()
    for col in (Edge.src, Edge.dst):
        for etype, n in s.execute(select(Edge.type, func.count()).where(col == e.id).group_by(Edge.type)).all():
            counts[etype] += n
    card: dict[str, Any] = {
        **summarize(e), "attrs": e.attrs or {}, "created_at": e.created_at.isoformat() if e.created_at else None,
        "aliases": [{"alias": a.alias, "lang": a.lang, "source": a.source} for a in aliases],
        "edges": dict(edges), "edge_counts": dict(counts),
    }
    if e.type == "work":
        w = s.get(Work, e.id)
        card["work"] = {"openalex_id": w.openalex_id, "dois": w.dois, "year": w.year, "tier": w.tier} if w else None
        exports = []
        for ex in s.execute(select(Extraction).where(Extraction.work_key == e.key, Extraction.kind == "rxf",
                                                     Extraction.is_current).order_by(Extraction.id)).scalars():
            raw = rawstore.read(ex.input_hashes[0], "rxf") if ex.input_hashes else None
            o = ex.output
            exports.append({
                "extraction_id": ex.id, "scope": (ex.meta or {}).get("scope") or "paper", "source": (ex.meta or {}).get("source"),
                "depth": o.get("depth"), "prompt_version": ex.prompt_version,
                "schema_version": ex.schema_version, "created_at": ex.created_at.isoformat(),
                "tldr": o.get("tldr", []), "claims": o.get("claims", []), "issues": o.get("issues", []),
                "observations": _placed(s, ex, "observations"), "user_insights": _insight_views(s, ex), "suspect": (ex.meta or {}).get("suspect", []),
                "sha": (ex.input_hashes or [None])[0], "without_cards": without_cards(s, ex),
                "raw": raw.decode("utf-8") if raw else None,
                "has_pdf": len(ex.input_hashes or []) > 1,
                "report": _report_text(ex),
                "reader": (ex.meta or {}).get("reader"),
                **({"added": _added(s, ex)} if (ex.meta or {}).get("scope") == "supplement" else {}),
            })
        card["exports"] = exports
        card["documents"] = documents_of(s, e.key) if has_index(s) else []
        card["readings"] = readings_of(s, e.key) if has_index(s) else []
    elif e.type in ASSET_TYPES:
        if e.type == "claim":
            card["balance"] = claim_balance(s, e)
        card["statements"] = statements(s, e)
    if touch_access:
        touch(s, e.key)
    return card


STRENGTHS = {"strong": 0, "medium": 1, "weak": 2}


def claim_balance(s: Session, claim: Entity) -> dict[str, Any]:
    """The papers for and against a claim, each with its year, evidence, strength and stated limits,
    and the claims a human said contradict it. A paper against it names the opposing claim it
    states (``states``), when there is one."""
    opposing = opposing_claims(s, [claim]).get(claim.id, [])
    rows = s.execute(select(Edge, Entity, Work.year).join(Entity, Entity.id == Edge.src)
                     .outerjoin(Work, Work.entity_id == Entity.id)
                     .where(Edge.dst == claim.id, Edge.type.in_(("supports", "contradicts")), Entity.type == "work",
                            Entity.status != "rejected")).all()
    stated: dict[int, int] = {}
    if opposing:
        for ed in s.execute(select(Edge).where(Edge.dst.in_([c.id for c in opposing]), Edge.type == "supports",
                                               Edge.status != "rejected").order_by(Edge.id.desc())).scalars():
            if not (ed.attrs or {}).get("via"):
                stated[ed.src] = ed.dst
    rows.sort(key=lambda r: (r[0].status == "rejected", STRENGTHS.get((r[0].attrs or {}).get("strength"), 3),
                             -(r[2] or 0), r[0].id))
    out: dict[str, Any] = {"supports": [], "contradicts": [], "opposing": [summarize(c) for c in opposing]}
    for ed, w, year in rows:
        a = ed.attrs or {}
        out[ed.type].append({
            "edge_id": ed.id, "status": ed.status, "work_id": w.id, "work_key": w.key, "paper": w.canonical_name,
            "year": year, "evidence": ed.evidence, "inferred": bool(a.get("via")), "logic_jump": bool(a.get("logic_jump")),
            **{k: a.get(k) for k in ("evidence_type", "strength", "boundary")},
            "states": stated.get(w.id) if ed.type == "contradicts" else None})
    return out


def opposing_claims(s: Session, claims: list[Entity]) -> dict[int, list[Entity]]:
    """claim id -> the claims a human said contradict it (merges since then are followed)."""
    from ..pipeline.graph import Graph

    g = Graph(s)
    mine = {c.id for c in claims}
    out: dict[int, list[Entity]] = defaultdict(list)
    for pair in g.contradict_pairs():
        ends = [g.by_key(g.resolve_key(k)) for k in pair]
        if len(ends) != 2 or None in ends or ends[0].id == ends[1].id or "rejected" in (ends[0].status, ends[1].status):
            continue
        for a, b in (ends, ends[::-1]):
            if a.id in mine and b not in out[a.id]:
                out[a.id].append(b)
    return out


def _insight_views(s: Session, ex: Extraction) -> list[dict[str, Any]]:
    """The export's user insights with the entity each became: its key (to edit it) and its current
    wording (edit_text changes the entity; the export text stays as written)."""
    from ..pipeline.graph import Graph

    g = Graph(s)
    keys = (ex.meta or {}).get("insight_keys") or []
    out = []
    for i, ins in enumerate(ex.output.get("user_insights", [])):
        e = g.by_key(keys[i]) if i < len(keys) else g.by_alias("idea", ins.get("text", ""))
        view = dict(ins)
        if e is not None:
            view.update(key=e.key, entity_id=e.id, name=e.canonical_name, edited=bool((e.attrs or {}).get("edited")))
        out.append(view)
    return out


def neighbors(s: Session, entity_id: int, hops: int = 1, edge_types: list[str] | None = None,
              limit: int = MAX_ELEMENTS, offset: int = 0, include_rejected: bool = False) -> dict[str, Any]:
    """The local graph, paged in SQL: node ids of one or two hops are a subquery (never a Python
    list bound into IN, which Windows SQLite caps), hubs (organism, modality, concept: everything is
    two hops away through them) are not expanded, and only the edges among the page's nodes are read.

    The page keeps the most relevant nodes: direct neighbours first, then those that share the most
    of them with the centre (``links``), newer papers first among equals. A third of it is kept for
    the second hop: a method in 2,000 papers still shows what it is used with."""
    from sqlalchemy import union_all

    hops = max(1, min(hops, 2))

    def edge_filter(q):
        if edge_types:
            q = q.where(Edge.type.in_(edge_types))
        if not include_rejected:
            q = q.where(Edge.status != "rejected")
        return q

    def adjacent(frontier):
        return union_all(edge_filter(select(Edge.dst.label("id"), Edge.src.label("via")).where(Edge.src.in_(frontier))),
                         edge_filter(select(Edge.src.label("id"), Edge.dst.label("via")).where(Edge.dst.in_(frontier))))

    hop1 = adjacent(select(literal(entity_id))).subquery("hop1")
    reach = select(hop1.c.id, literal(1).label("hop"), literal(0).label("links")).group_by(hop1.c.id)
    if hops == 2:
        expand = select(hop1.c.id).join(Entity, Entity.id == hop1.c.id).where(
            Entity.type.notin_(HUB_TYPES), hop1.c.id != entity_id)
        if not include_rejected:  # nothing is reached through a rejected entity
            expand = expand.where(Entity.status != "rejected")
        hop2 = adjacent(expand).subquery("hop2")
        reach = union_all(reach, select(hop2.c.id, literal(2), func.count(func.distinct(hop2.c.via)))
                          .where(hop2.c.id.notin_(select(hop1.c.id))).group_by(hop2.c.id))
    r = reach.subquery("reach")
    ids_q = (select(r.c.id, r.c.hop, r.c.links).join(Entity, Entity.id == r.c.id)
             .outerjoin(Work, Work.entity_id == r.c.id).where(r.c.id != entity_id))
    if not include_rejected:  # rejected assets (hallucinated, wrong) stay out of the graph view
        ids_q = ids_q.where(Entity.status != "rejected")
    total = s.execute(select(func.count()).select_from(ids_q.subquery())).scalar_one() + 1
    budget = max(1, limit // 2)
    best = (r.c.links.desc(), func.coalesce(Work.year, 0).desc(), r.c.id)
    ranked = ids_q.add_columns(func.row_number().over(partition_by=r.c.hop, order_by=best).label("nth")).subquery("ranked")
    tier = case(((ranked.c.hop == 1) & (ranked.c.nth <= max(1, budget * 2 // 3)), 0), (ranked.c.hop == 2, 1), else_=2)
    page = s.execute(select(ranked.c.id, ranked.c.hop, ranked.c.links).order_by(tier, ranked.c.nth)
                     .offset(offset).limit(budget - 1)).all()
    place = {entity_id: (0, 0), **{i: (hop, links) for i, hop, links in page}}
    ents = {e.id: e for e in s.execute(select(Entity).where(Entity.id.in_(place))).scalars()}
    years = dict(s.execute(select(Work.entity_id, Work.year).where(Work.entity_id.in_(place))).all())
    # links of the centre are never the ones cut
    page_edges = list(s.execute(edge_filter(select(Edge).where(Edge.src.in_(place), Edge.dst.in_(place)))
                                .order_by(case(((Edge.src == entity_id) | (Edge.dst == entity_id), 0), else_=1), Edge.id)
                                .limit(limit * 2)).scalars())
    return {
        "center": entity_id,
        "nodes": [{"id": i, "key": ents[i].key, "type": ents[i].type, "name": ents[i].canonical_name,
                   "status": ents[i].status, "year": years.get(i), "hop": hop, "links": links}
                  for i, (hop, links) in place.items() if i in ents],
        "edges": [{"id": ed.id, "src": ed.src, "dst": ed.dst, "type": ed.type, "status": ed.status}
                  for ed in page_edges if ed.src in ents and ed.dst in ents],
        "total_nodes": total, "offset": offset, "has_more": offset + budget < total,
    }


def without_cards(s: Session, ex: Extraction) -> bool:
    """An export that brought no review cards and for which none were asked for since (version 2 on)."""
    from ..rxf.schema import stored_version

    if stored_version(ex.schema_version) == 1 or ex.output.get("review_cards"):
        return False
    sha = (ex.input_hashes or [None])[0]
    return not any(p.get("sha") == sha for p in s.execute(select(HumanDecision.payload).where(
        HumanDecision.op == "make_cards", HumanDecision.revoked_at.is_(None))).scalars())


def _added(s: Session, ex: Extraction) -> list[dict[str, Any]]:
    """What an entry added to a paper brought, each item with the entity it is now."""
    from ..pipeline.graph import Graph
    from ..pipeline.materialize import items_of
    from ..rxf.schema import parse_stored

    g = Graph(s)
    keys = (ex.meta or {}).get("item_keys") or {}
    out = []
    for listing, i, it in items_of(parse_stored(ex.output, ex.schema_version)):
        e = g.by_key(keys[p]) if keys.get(p := f"{listing}[{i}]") else None
        if e is not None and e.status != "rejected":
            out.append({"path": p, "type": e.type, "entity_id": e.id, "name": e.canonical_name, "evidence": getattr(it, "evidence", None)})
    return out


def _placed(s: Session, ex: Extraction, listing: str) -> list[dict[str, Any]]:
    """The items of one list of an export, each with the entity it is now (none when it was rejected)."""
    from ..pipeline.graph import Graph

    g = Graph(s)
    keys = (ex.meta or {}).get("item_keys") or {}
    out = []
    for i, it in enumerate(ex.output.get(listing) or []):
        e = g.by_key(keys[p]) if keys.get(p := f"{listing}[{i}]") else None
        found = e is not None and e.status != "rejected"
        out.append({**it, "key": e.key if found else None, "entity_id": e.id if found else None})
    return out


PER_COLUMN = 150
TOPIC_COLUMNS = (*ASSET_TYPES, "work")


TOPIC_SCOPES = ("about", "applicable", "all")


def _topic_works(sub_ids: list[int], scope: str = "all", year: int | None = None):
    """Ids of the papers on a topic subtree: ``about`` it, only ``applicable`` to it (nothing in the
    paper says it is about the topic), or both."""
    def linked(*types: str):
        return select(Edge.src).join(Entity, Entity.id == Edge.src).where(
            Edge.dst.in_(sub_ids), Edge.type.in_(types), Edge.status != "rejected",
            Entity.type == "work", Entity.status != "rejected")

    if scope == "about":
        q = linked("about")
    elif scope == "applicable":
        q = linked("applicable_to").where(Edge.src.notin_(linked("about")))
    else:
        q = linked("about", "applicable_to")
    if year is not None:
        q = q.where(Edge.src.in_(select(Work.entity_id).where(Work.year == year)))
    return q


def _topic_members(sub_ids: list[int], scope: str = "all", year: int | None = None):
    """(entity id, role, via work) rows for a topic subtree, as a SQL subquery: entities linked to
    the topic directly, and assets of the papers on the topic. Never materialised as a Python id
    list (a broad topic has tens of thousands of members: SQLite caps bound variables)."""
    from sqlalchemy import union_all

    types = {"about": ("about",), "applicable": ("applicable_to",)}.get(scope, ("about", "applicable_to"))
    works = _topic_works(sub_ids, scope, year)
    direct = select(Edge.src.label("eid"), Edge.type.label("role"), literal(None).label("via")).where(
        Edge.dst.in_(sub_ids), Edge.type.in_(types), Edge.status != "rejected")
    if year is not None:  # an asset has no year of its own: only what the papers of that year brought
        direct = direct.where(Edge.src.in_(works))
    elif scope == "applicable":
        direct = direct.where(Edge.src.notin_(_topic_works(sub_ids, "about")))
    via = select(Edge.dst.label("eid"), Edge.type.label("role"), Edge.src.label("via")).where(
        Edge.src.in_(works), Edge.type.in_(SOURCE_EDGE_TYPES), Edge.status != "rejected")
    return union_all(direct, via).subquery()


def _resolve_scope(s: Session, sub_ids: list[int], scope: str | None) -> str:
    """``auto``: the papers about the topic when there are any, else everything linked to it."""
    if scope == "auto":
        return "about" if s.execute(_topic_works(sub_ids, "about").limit(1)).first() else "all"
    return scope if scope in TOPIC_SCOPES else "all"


def topic_assets(s: Session, topic_id: int, role: str | None = None, column: str | None = None,
                 offset: int = 0, limit: int = PER_COLUMN, scope: str | None = None,
                 year: int | None = None) -> dict[str, Any] | None:
    """Topic page: data / methods / ideas / claims / papers under a topic subtree, aggregated in
    SQL; each column returns at most ``limit`` items plus its total (``column`` + ``offset`` page
    one column). ``scope`` and ``year`` narrow it to some of the topic's papers."""
    from sqlalchemy import and_, case, distinct, exists

    topic = s.get(Entity, topic_id)
    if topic is None or topic.type != "topic":
        return None
    sub = topic_subtree(s, topic_id)
    scope = _resolve_scope(s, sub, scope)
    m = _topic_members(sub, scope, year)
    roles = func.group_concat(distinct(m.c.role)).label("roles")
    nworks = func.count(distinct(m.c.via)).label("works")
    agg = select(m.c.eid, roles, nworks).group_by(m.c.eid)
    if role:
        agg = agg.having(func.sum(case((m.c.role == role, 1), else_=0)) > 0)
    agg = agg.subquery()
    contested = exists().where(and_(Edge.dst == Entity.id, Edge.type == "contradicts", Edge.status != "rejected"))
    base = (select(Entity, agg.c.roles, agg.c.works, Work.year, contested.label("contested"))
            .join(agg, agg.c.eid == Entity.id).outerjoin(Work, Work.entity_id == Entity.id)
            .where(Entity.status != "rejected"))
    totals = dict(s.execute(select(Entity.type, func.count()).join(agg, agg.c.eid == Entity.id)
                            .where(Entity.status != "rejected", Entity.type.in_(TOPIC_COLUMNS))
                            .group_by(Entity.type)).all())
    order = {"claim": (contested.desc(), agg.c.works.desc(), Entity.canonical_name),
             "work": (Work.year.desc(), Entity.canonical_name)}
    columns: dict[str, list[dict[str, Any]]] = {c: [] for c in TOPIC_COLUMNS}
    for col in ([column] if column in TOPIC_COLUMNS else TOPIC_COLUMNS):
        rows = s.execute(base.where(Entity.type == col)
                         .order_by(*order.get(col, (agg.c.works.desc(), Entity.canonical_name)))
                         .offset(offset if column else 0).limit(limit)).all()
        for e, rs, works, year, is_contested in rows:
            item = summarize(e)
            item.update(roles=sorted((rs or "").split(",")) if rs else [],
                        works=works or (1 if e.type == "work" else 0), contested=bool(is_contested), year=year)
            columns[col].append(item)
    if columns["claim"]:  # how many papers in the library speak for and against each
        sides: dict[int, Counter] = defaultdict(Counter)
        for dst, etype, n in s.execute(
                select(Edge.dst, Edge.type, func.count()).join(Entity, Entity.id == Edge.src)
                .where(Edge.dst.in_([c["id"] for c in columns["claim"]]), Edge.type.in_(("supports", "contradicts")),
                       Edge.status != "rejected", Entity.type == "work", Entity.status != "rejected")
                .group_by(Edge.dst, Edge.type)).all():
            sides[dst][etype] = n
        for c in columns["claim"]:
            c["supports"], c["contradicts"] = sides[c["id"]]["supports"], sides[c["id"]]["contradicts"]
    children = s.execute(select(Entity).join(Edge, Edge.src == Entity.id).where(
        Edge.dst == topic_id, Edge.type == "is_a", Edge.status != "rejected")).scalars().all()
    parents = s.execute(select(Entity).join(Edge, Edge.dst == Entity.id).where(
        Edge.src == topic_id, Edge.type == "is_a", Edge.status != "rejected")).scalars().all()
    touch(s, topic.key)
    return {"topic": {**summarize(topic), "attrs": topic.attrs or {}},
            "children": [summarize(c) for c in children], "parents": [summarize(p) for p in parents],
            "subtree_size": len(sub), "scope": scope, "columns": columns,
            "totals": {c: int(totals.get(c, 0)) for c in TOPIC_COLUMNS}, "limit": limit}


MATRIX_SIZE = 12
METHOD_ROLES = ("proposes", "uses", "evaluates")
DATASET_ROLES = ("uses", "produces")


def topic_overview(s: Session, topic_id: int, scope: str | None = None, year: int | None = None) -> dict[str, Any] | None:
    """The figures of a topic page: papers per year (about the topic / only applicable to it), which
    methods and datasets occur in the same papers, and the claims under it that papers disagree on.
    ``year`` narrows everything but the timeline, which is what the year is picked from."""
    topic = s.get(Entity, topic_id)
    if topic is None or topic.type != "topic":
        return None
    sub = topic_subtree(s, topic_id)
    scope = _resolve_scope(s, sub, scope)
    years: dict[int | None, Counter] = defaultdict(Counter)
    for kind in ("about", "applicable"):
        for y, n in s.execute(select(Work.year, func.count()).where(Work.entity_id.in_(_topic_works(sub, kind)))
                              .group_by(Work.year)).all():
            years[y][kind] += n
    papers = {k: sum(c[k] for y, c in years.items() if year in (None, y)) for k in ("about", "applicable")}
    undated = years.pop(None, Counter())
    works = _topic_works(sub, scope, year)
    return {
        "scope": scope, "year": year, "papers": {**papers, "all": sum(papers.values())},
        "timeline": [{"year": y, "about": years[y]["about"], "applicable": years[y]["applicable"]} for y in sorted(years)],
        "undated": {k: undated[k] for k in ("about", "applicable")},
        "matrix": _method_dataset(s, works), "disagreements": _disagreements(s, works),
    }


def _method_dataset(s: Session, works) -> dict[str, Any]:
    """How many of the papers have both a method and a dataset. It says what was seen together, not
    that the method was run on that data: exports do not link the two."""
    roles = {"method": METHOD_ROLES, "dataset": DATASET_ROLES}
    names: dict[int, str] = {}
    papers: dict[str, dict[int, set[int]]] = {"method": defaultdict(set), "dataset": defaultdict(set)}
    # counted here: with the asset's type in the WHERE clause SQLite starts from every method and
    # tries it against every paper
    for w, a, role, kind, name in s.execute(
            select(Edge.src, Edge.dst, Edge.type, Entity.type, Entity.canonical_name).join(Entity, Entity.id == Edge.dst)
            .where(Edge.src.in_(works), Edge.status != "rejected", Entity.status != "rejected")).all():
        if role in roles.get(kind, ()):
            names[a] = name
            papers[kind][a].add(w)

    def top(kind: str) -> list[int]:
        return sorted(papers[kind], key=lambda i: (-len(papers[kind][i]), names[i]))[:MATRIX_SIZE]

    methods, datasets = top("method"), top("dataset")
    cells = [{"method": m, "dataset": d, "papers": n} for m in methods for d in datasets
             if (n := len(papers["method"][m] & papers["dataset"][d]))]
    return {"methods": [{"id": i, "name": names[i], "papers": len(papers["method"][i])} for i in methods],
            "datasets": [{"id": i, "name": names[i], "papers": len(papers["dataset"][i])} for i in datasets],
            "cells": cells, "total_methods": len(papers["method"]), "total_datasets": len(papers["dataset"])}


MAX_DISAGREEMENTS = 20


def _disagreements(s: Session, works) -> list[dict[str, Any]]:
    """Claims these papers state that others contradict. Each entry has the claim, the opposing
    claim when there is one, and the strength of the evidence of every paper on each side."""
    stances = ("supports", "contradicts")
    contested = select(Edge.dst).where(Edge.type == "contradicts", Edge.status != "rejected")
    claims = {c.id: c for c in s.execute(
        select(Entity).where(Entity.type == "claim", Entity.status != "rejected", Entity.id.in_(contested),
                             Entity.id.in_(select(Edge.dst).where(Edge.src.in_(works), Edge.status != "rejected",
                                                                  Edge.type.in_(stances))))
        .order_by(Entity.id)).scalars()}
    if not claims:
        return []
    opposing = opposing_claims(s, list(claims.values()))
    others = {o.id: o for found in opposing.values() for o in found}
    # one read for every claim: a broad topic has hundreds of contested ones
    papers: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for dst, etype, a, wid, name, year in s.execute(
            select(Edge.dst, Edge.type, Edge.attrs, Entity.id, Entity.canonical_name, Work.year)
            .join(Entity, Entity.id == Edge.src).outerjoin(Work, Work.entity_id == Entity.id)
            .where(Edge.type.in_(stances), Edge.status != "rejected", Entity.type == "work", Entity.status != "rejected",
                   Edge.dst.in_(contested) | Edge.dst.in_(others))).all():
        if dst in claims or dst in others:
            papers[dst, etype].append({"work_id": wid, "paper": name, "year": year,
                                       "strength": (a or {}).get("strength"), "via": (a or {}).get("via")})

    def together(*parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        found = {x["work_id"]: {k: x[k] for k in ("work_id", "paper", "year", "strength")} for p in parts for x in p}
        return sorted(found.values(), key=lambda x: (STRENGTHS.get(x["strength"], 3), -(x["year"] or 0), x["work_id"]))

    def direct(claim_id: int) -> list[dict[str, Any]]:
        # a paper that argues against a claim without stating the opposing one
        return [x for x in papers[claim_id, "contradicts"] if x["via"] != "contradiction"]

    out, seen = [], set()
    for c in claims.values():
        if not opposing.get(c.id):
            out.append({"claim": summarize(c), "opposing": None, "for": together(papers[c.id, "supports"]),
                        "against": together(papers[c.id, "contradicts"])})
        for o in opposing.get(c.id, []):
            if frozenset((c.id, o.id)) in seen:
                continue
            seen.add(frozenset((c.id, o.id)))
            out.append({"claim": summarize(c), "opposing": summarize(o),
                        "for": together(papers[c.id, "supports"], direct(o.id)),
                        "against": together(papers[o.id, "supports"], direct(c.id))})
    # most evenly argued first, then the most papers
    out.sort(key=lambda d: (-min(len(d["for"]), len(d["against"])), -len(d["for"]) - len(d["against"])))
    return out[:MAX_DISAGREEMENTS]


def topic_papers(s: Session, topic_id: int, having: list[int], scope: str | None = None,
                 year: int | None = None, limit: int = 50) -> dict[str, Any] | None:
    """The topic's papers that have every one of the given assets, with what each does with them
    (the papers behind one cell of the method and dataset table)."""
    topic = s.get(Entity, topic_id)
    if topic is None or topic.type != "topic":
        return None
    sub = topic_subtree(s, topic_id)
    q = (select(Entity, Work.year).outerjoin(Work, Work.entity_id == Entity.id)
         .where(Entity.id.in_(_topic_works(sub, _resolve_scope(s, sub, scope), year))))
    for i in having:
        q = q.where(Entity.id.in_(select(Edge.src).where(Edge.dst == i, Edge.status != "rejected",
                                                         Edge.type.in_(SOURCE_EDGE_TYPES))))
    total = s.execute(select(func.count()).select_from(q.subquery())).scalar_one()
    rows = s.execute(q.order_by(func.coalesce(Work.year, 0).desc(), Entity.canonical_name).limit(limit)).all()
    roles: dict[int, dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
    for src, dst, etype in s.execute(select(Edge.src, Edge.dst, Edge.type).where(
            Edge.src.in_([e.id for e, _ in rows]), Edge.dst.in_(having), Edge.status != "rejected",
            Edge.type.in_(SOURCE_EDGE_TYPES)).order_by(Edge.type)).all():
        roles[src][dst].append(etype)
    return {"papers": [{"id": e.id, "name": e.canonical_name, "year": y, "roles": {str(k): v for k, v in roles[e.id].items()}}
                       for e, y in rows], "total": total}


SHARED_MIN = 2     # papers two topics must share to be linked on the map
SHARED_PER_TOPIC = 3


def topic_map(s: Session, include_candidates: bool = False) -> dict[str, Any]:
    """Topic layer only, aggregated on the server: what the papers about each topic and its
    sub-topics bring (``counts``), the is_a edges, and the topics that share papers."""
    q = select(Entity).where(Entity.type == "topic", Entity.status != "rejected")
    if not include_candidates:
        q = q.where(Entity.status == "active")
    topics = {t.id: t for t in s.execute(q).scalars()}
    counts = _subtree_counts(s) if topics else {}
    size = {t: counts[t]["work"] + counts[t]["applicable"] if t in counts else 0 for t in topics}
    ranked = sorted(topics, key=lambda t: (-size[t], topics[t].canonical_name))[:MAX_ELEMENTS - 50]
    keep = set(ranked)
    # family: the connected component of the is_a forest among the drawn topics, numbered by size; a
    # topic with no parent or child has none. This needs no nightly run and matches what the
    # organiser builds, unlike the whole-graph communities, which collapse into one blob once
    # papers share assets.
    is_a = list(s.execute(select(Edge).where(Edge.type == "is_a", Edge.src.in_(keep), Edge.dst.in_(keep),
                                           Edge.status != "rejected")).scalars())
    parent = {t: t for t in keep}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for ed in is_a:
        a, b = find(ed.src), find(ed.dst)
        if a != b:
            parent[a] = b
    comp = {t: find(t) for t in keep}
    sizes = Counter(comp.values())
    order = {c: i for i, (c, n) in enumerate(sizes.most_common()) if n >= 2}
    nodes = [{"id": t, "key": topics[t].key, "name": topics[t].canonical_name, "status": topics[t].status,
              "counts": {c: counts[t][c] for c in ("work", "applicable", *ASSET_TYPES)}
              if t in counts else {}, "size": size[t], "family": order.get(comp[t])} for t in ranked]
    edges = [{"src": ed.src, "dst": ed.dst, "status": ed.status} for ed in is_a]
    return {"nodes": nodes, "edges": edges, "shared": _shared_papers(s, keep, is_a), "total_topics": len(topics)}


def _subtree_counts(s: Session) -> dict[int, Counter]:
    """topic id -> papers about it or its sub-topics, papers it only applies to, and the distinct
    assets of the papers about it. Counted here, not in SQL: a paper or an asset counts once per
    topic however many sub-topics it comes through."""
    children: dict[int, list[int]] = defaultdict(list)
    for child, parent in s.execute(select(Edge.src, Edge.dst).where(Edge.type == "is_a", Edge.status != "rejected")).all():
        children[parent].append(child)
    works: dict[str, dict[int, set[int]]] = {"about": defaultdict(set), "applicable_to": defaultdict(set)}
    alive = select(Entity.id).where(Entity.type == "work", Entity.status != "rejected")
    for w, topic, etype in s.execute(select(Edge.src, Edge.dst, Edge.type).where(
            Edge.type.in_(tuple(works)), Edge.status != "rejected", Edge.src.in_(alive))).all():
        works[etype][topic].add(w)
    kind = dict(s.execute(select(Entity.id, Entity.type).where(Entity.type.in_(ASSET_TYPES), Entity.status != "rejected")).all())
    assets: dict[int, set[int]] = defaultdict(set)
    for w, a in s.execute(select(Edge.src, Edge.dst).where(Edge.type.in_(SOURCE_EDGE_TYPES), Edge.status != "rejected")).all():
        if a in kind:
            assets[w].add(a)
    out: dict[int, Counter] = {}
    for t in s.execute(select(Entity.id).where(Entity.type == "topic", Entity.status != "rejected")).scalars():
        sub, todo = {t}, [t]
        while todo:
            fresh = [c for c in children[todo.pop()] if c not in sub]
            sub.update(fresh)
            todo += fresh
        about = set().union(*(works["about"][x] for x in sub))
        applicable = set().union(*(works["applicable_to"][x] for x in sub)) - about
        out[t] = Counter(kind[a] for a in set().union(*(assets[w] for w in about)))
        out[t].update(work=len(about), applicable=len(applicable))
    return out


def _shared_papers(s: Session, keep: set[int], is_a: list[Edge]) -> list[dict[str, int]]:
    """The topics that share the most papers, strongest first; a parent and its child always do."""
    topics: dict[int, set[int]] = defaultdict(set)
    alive = select(Entity.id).where(Entity.type == "work", Entity.status != "rejected")
    for w, topic in s.execute(select(Edge.src, Edge.dst).where(
            Edge.type.in_(("about", "applicable_to")), Edge.status != "rejected", Edge.src.in_(alive))).all():
        if topic in keep:
            topics[w].add(topic)
    pairs = Counter(p for found in topics.values() for p in combinations(sorted(found), 2))
    family = {tuple(sorted((ed.src, ed.dst))) for ed in is_a}
    used: Counter = Counter()
    out = []
    for (x, y), n in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0])):
        # an edge stays when it is among the strongest of either end
        if n < SHARED_MIN or (x, y) in family or (used[x] >= SHARED_PER_TOPIC and used[y] >= SHARED_PER_TOPIC):
            continue
        used[x] += 1
        used[y] += 1
        out.append({"a": x, "b": y, "papers": n})
    return out[:MAX_ELEMENTS]


def topic_changes(s: Session, topic_id: int, since: datetime) -> dict[str, Any]:
    """New/changed material under a topic since a date (monthly digest input for Claude)."""
    sub = topic_subtree(s, topic_id)
    new_edges = s.execute(select(Edge, Entity).join(Entity, Entity.id == Edge.src).where(
        Edge.dst.in_(sub), Edge.created_at >= since, Edge.status != "rejected")).all()
    works = [e.id for ed, e in new_edges if e.type == "work"]
    assets = s.execute(select(Edge, Entity).join(Entity, Entity.id == Edge.dst).where(
        Edge.src.in_(works), Edge.type.in_(SOURCE_EDGE_TYPES), Edge.status != "rejected")).all()
    contradictions = [ed for ed, _ in assets if ed.type == "contradicts"]
    topic = s.get(Entity, topic_id)
    total_works = s.execute(select(func.count(func.distinct(Edge.src))).join(Entity, Entity.id == Edge.src).where(
        Edge.dst.in_(sub), Edge.status != "rejected", Entity.type == "work")).scalar_one()

    def work_row(e: Entity) -> dict[str, Any]:
        a = e.attrs or {}
        return dict(summarize(e), year=a.get("year"), tldr=a.get("tldr") or [], depth=a.get("depth"))

    return {
        "topic_id": topic_id, "topic": summarize(topic) if topic else None, "since": since.isoformat(),
        "subtree_size": len(sub), "works_total": total_works,
        "new_works": [work_row(e) for ed, e in new_edges if e.type == "work"],
        "new_assets": [dict(summarize(e), edge=ed.type) for ed, e in assets],
        "new_direct": [dict(summarize(e), edge=ed.type) for ed, e in new_edges if e.type != "work"],
        "contradictions": len(contradictions),
    }


def _report_text(ex: Extraction) -> str | None:
    sha = (ex.meta or {}).get("report_sha")
    data = rawstore.read(sha, "report") if sha else None
    return data.decode("utf-8", errors="replace") if data else None


RECENT_WORKS = 5
WEEK_DAYS = 7


def recent_works(s: Session, limit: int = RECENT_WORKS) -> list[dict[str, Any]]:
    """The newest papers for the Home page: when each was captured, how (an RXF export or
    Claude's reader), at which depth, and how many assets of each type it brought."""
    works = s.execute(select(Entity).where(Entity.type == "work", Entity.status != "rejected")
                      .order_by(Entity.id.desc()).limit(limit)).scalars().all()
    if not works:
        return []
    ids = [w.id for w in works]
    counts: dict[int, Counter] = defaultdict(Counter)
    rows = s.execute(select(Edge.src, Entity.type, func.count()).join(Entity, Entity.id == Edge.dst)
                     .where(Edge.src.in_(ids), Edge.type.in_(SOURCE_EDGE_TYPES), Edge.status != "rejected")
                     .group_by(Edge.src, Entity.type)).all()
    for src, etype, n in rows:
        counts[src][etype] += n
    exports: dict[str, Extraction] = {}
    for ex in s.execute(select(Extraction).where(Extraction.work_key.in_([w.key for w in works]),
                                                 Extraction.kind == "rxf", Extraction.is_current)
                        .order_by(Extraction.id)).scalars():
        if (ex.meta or {}).get("scope") != "supplement":
            exports[ex.work_key or ""] = ex  # the latest current export wins
    out = []
    for w in works:
        ex = exports.get(w.key)
        out.append({
            "id": w.id, "key": w.key, "name": w.canonical_name,
            "created_at": w.created_at.isoformat() if w.created_at else None,
            "depth": (ex.output or {}).get("depth") if ex else None,
            "via": "reader" if ex and (ex.meta or {}).get("reader") else "rxf",
            "counts": dict(counts.get(w.id, {})),
        })
    return out


def home_stats(s: Session) -> dict[str, Any]:
    from ..config import get_settings

    st = get_settings()
    by_type = dict(s.execute(select(Entity.type, func.count()).group_by(Entity.type)).all())
    since = utcnow() - timedelta(days=WEEK_DAYS)
    week = dict(s.execute(select(Entity.type, func.count())
                          .where(Entity.created_at >= since, Entity.status != "rejected")
                          .group_by(Entity.type)).all())
    queue = s.execute(select(func.count()).select_from(ReviewItem).where(ReviewItem.status == "pending")).scalar_one()
    by_kind = dict(s.execute(select(ReviewItem.kind, func.count()).where(ReviewItem.status == "pending")
                             .group_by(ReviewItem.kind)).all())
    from ..inference.reader import availability as reader_availability
    from .readings import options as reading_options
    from ..jobs import update_notice
    from .vocab import vocab_status
    from .cards import due_count

    from .. import inbox

    return {
        "reader": {**reader_availability(), **reading_options()}, "entities": by_type, "edges": s.query(Edge).count(), "review_queue": queue,
        "review_queue_by_kind": by_kind, "cards_due": due_count(s), "inbox": inbox.status(),
        "update": update_notice(s), "vocab": vocab_status(s),
        "week": week, "week_days": WEEK_DAYS, "recent": recent_works(s),
        "inference": {"backend": st.inference_backend, "infer_on_import": st.infer_on_import}}


def work_sources(s: Session, entity_id: int) -> list[dict[str, Any]]:
    return source_works(s, [entity_id]).get(entity_id, [])
