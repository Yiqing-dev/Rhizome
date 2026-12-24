# SPDX-License-Identifier: Apache-2.0
"""Hybrid asset-level search: vector kNN + keyword (FTS5 trigram / ILIKE) fused with RRF,
filtered, then the top 50 reranked. Every hit carries its source papers and evidence.

Both channels run twice: over the entities, and over what each paper said about them
(services/evidence_search.py). A record leads to the asset it is about, which then carries it in
``matched_evidence``: a condition only one paper states finds the claim, and shows which paper.
Passages of reports and papers are results of their own (``scope``)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable

from sqlalchemy import case, func, literal, or_, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db.models import ASSET_TYPES, SOURCE_EDGE_TYPES, Edge, Entity, EntityAlias, Work
from ..db.session import fts_unavailable, has_fts
from ..ml import get_reranker
from ..text import norm, search_units
from ..pipeline.graph import embed_texts, entity_text, knn

DEFAULT_TYPES = ("work", "dataset", "method", "idea", "claim", "observation", "topic")
RRF_K = 60
RERANK_TOP = 50
LEADERS = 3  # of each way of searching (words, vectors), how many the reranker reads whatever their fused place


@dataclass
class Filters:
    types: tuple[str, ...] = DEFAULT_TYPES
    edge_type: str | None = None
    organism: str | None = None
    modality: str | None = None
    year_min: int | None = None
    year_max: int | None = None
    tier: int | None = None
    topic: int | None = None  # topic entity id; its is_a subtree is included
    no_topic: bool = False  # only what has no topic, itself or through its papers
    concept: str | None = None  # key or name of a concept: only what belongs to it
    no_concept: str | None = None  # pattern | problem | principle: only assets without a concept of this kind
    works: frozenset[str] | None = None  # only what these papers have (keys)
    include_candidates: bool = True
    scope: str = "assets"  # assets | reports | source | all
    logic_jump: bool | None = None  # only claims a paper states with (True) or without (False) a logic jump
    extra: dict[str, Any] = field(default_factory=dict)


_STOP = frozenset("""the and for with from that this these those into onto over under than then there their
they them were was are been being have has had not but can could would should will may might also such
which while where when what who whom whose how why all any each few more most other some only own same
very just about above after again against before below between both during further here once out off
our ours your yours its itself his her hers him she himself herself use used using via per data based
import def return self none true false print""".split())
MAX_FTS_TERMS = 12


def _fts_query(q: str) -> str | None:
    """OR of the most specific words: deduplicated, no stopwords, at most MAX_FTS_TERMS (longest
    first). A pasted analysis plan or script would otherwise become an OR of hundreds of terms and
    take tens of seconds on a large library; the vector and rerank steps cover the rest."""
    units, _like = search_units(q)
    latin = [t for t in dict.fromkeys(u for u in units if u.isascii()) if len(t) >= 3 and t not in _STOP]
    latin = sorted(latin, key=len, reverse=True)[:MAX_FTS_TERMS]
    cjk = [u for u in units if not u.isascii()]  # 3-character windows, already capped
    terms = latin + cjk
    if not terms:
        return None
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)


def keyword_ids(s: Session, q: str, types: Iterable[str], k: int = 200) -> list[int]:
    types = list(types)
    ids: list[int] = []
    fq = _fts_query(q)
    if fq and has_fts(s):
        try:
            rows = s.execute(text(
                "select f.rowid from entity_fts f join entity e on e.id = f.rowid "
                f"where entity_fts match :q and e.type in ({','.join(':t%d' % i for i in range(len(types)))}) "
                "order by bm25(entity_fts) limit :k"),
                {"q": fq, "k": k, **{f"t{i}": t for i, t in enumerate(types)}}).all()
            ids = [r[0] for r in rows]
        except OperationalError as e:  # no trigram tokenizer / no FTS5 in this libsqlite3
            fts_unavailable(s, e)
    _units, like = search_units(q)
    if not has_fts(s):  # the Postgres backend: substring match on aliases for every term
        like = [u for u in _units if len(u) >= 2] + like
    if like and len(ids) < k:
        # 2-character Chinese terms (trigrams cannot match them): alias substring match, ranked by
        # how many of the terms an entity matches, after the full-text hits
        hits = func.sum(sum((case((EntityAlias.norm.contains(t), 1), else_=0) for t in like[:8]), literal(0)))
        rows = s.execute(
            select(Entity.id, hits.label("n")).join(EntityAlias, EntityAlias.entity_id == Entity.id)
            .where(Entity.type.in_(types), or_(*[EntityAlias.norm.contains(t) for t in like[:8]]))
            .group_by(Entity.id).order_by(hits.desc(), Entity.id).limit(k)
        ).all()
        seen = set(ids)
        ids += [i for i, _ in rows if i not in seen]
    return ids[:k]


def topic_subtree(s: Session, root_id: int) -> list[int]:
    rows = s.execute(text(
        "with recursive sub(id) as (select :r union "
        "select e.src from edge e join sub on e.dst = sub.id where e.type = 'is_a' and e.status != 'rejected') "
        "select id from sub"), {"r": root_id}).all()
    return [r[0] for r in rows]


def source_works(s: Session, ids: Iterable[int]) -> dict[int, list[dict[str, Any]]]:
    """For each entity id, the works it comes from (with edge type and evidence)."""
    ids = list(ids)
    out: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
    if not ids:
        return out
    rows = s.execute(
        select(Edge.dst, Edge.type, Edge.evidence, Entity.id, Entity.canonical_name, Work.year)
        .join(Entity, Entity.id == Edge.src).join(Work, Work.entity_id == Entity.id)
        .where(Edge.dst.in_(ids), Edge.type.in_(SOURCE_EDGE_TYPES), Edge.status != "rejected")
    ).all()
    for dst, etype, ev, wid, wname, year in rows:
        out[dst].append({"work_id": wid, "title": wname, "year": year, "edge": etype, "evidence": ev})
    return out


def papers_of(rows: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
    """The papers among ``source_works`` rows, each once: one can both support and contradict a claim."""
    return list({w["work_id"]: {"id": w["work_id"], "title": w["title"], "year": w["year"]} for w in rows}.values())[:limit]


def _entities_linked_to(s: Session, targets: set[int], edge_types: tuple[str, ...]) -> set[int]:
    if not targets:
        return set()
    return set(s.execute(select(Edge.src).where(Edge.dst.in_(targets), Edge.type.in_(edge_types),
                                                Edge.status != "rejected")).scalars())


def _named(s: Session, etype: str, name: str) -> set[int]:
    n = norm(name)
    return set(s.execute(select(Entity.id).join(EntityAlias, EntityAlias.entity_id == Entity.id)
                         .where(Entity.type == etype, EntityAlias.norm == n)).scalars())


def apply_filters(s: Session, ids: list[int], f: Filters) -> list[int]:
    if not ids:
        return ids
    ents = {e.id: e for e in s.execute(select(Entity).where(Entity.id.in_(ids))).scalars()}
    keep = [i for i in ids if i in ents and ents[i].type in f.types and ents[i].status != "rejected"
            and (f.include_candidates or ents[i].status != "candidate")]
    if f.concept:
        mine = set(s.execute(_having(s, Edge.dst == _concept_id(s, f.concept))).scalars())
        keep = [i for i in keep if i in mine]
    if f.no_concept:
        mine = set(s.execute(_having(s, Edge.dst.in_(_on_axis(s, f.no_concept)))).scalars())
        keep = [i for i in keep if i not in mine and ents[i].type in ASSET_TYPES]
    needs_sources = any(v is not None for v in (f.organism, f.modality, f.year_min, f.year_max, f.tier, f.topic, f.works)) or f.no_topic
    if not needs_sources and not f.edge_type:
        return keep
    src = source_works(s, keep)

    def works_of(i: int) -> set[int]:
        return {i} if ents[i].type == "work" else {w["work_id"] for w in src[i]}

    if f.works is not None:
        mine = set(s.execute(select(Entity.id).where(Entity.key.in_(f.works))).scalars())
        keep = [i for i in keep if works_of(i) & mine]
    if f.edge_type:
        keep = [i for i in keep if any(w["edge"] == f.edge_type for w in src[i])]
    for etype, name, rel in (("organism", f.organism, "of_organism"), ("modality", f.modality, "of_modality")):
        if name:
            targets = _named(s, etype, name)
            linked = _entities_linked_to(s, targets, (rel,))
            keep = [i for i in keep if i in linked or works_of(i) & linked]
    if f.year_min or f.year_max or f.tier:
        wids = {w for i in keep for w in works_of(i)}
        rows = {w.entity_id: w for w in s.execute(select(Work).where(Work.entity_id.in_(wids))).scalars()}

        def ok(w: int) -> bool:
            r = rows.get(w)
            if r is None:
                return False
            if f.year_min and (r.year is None or r.year < f.year_min):
                return False
            if f.year_max and (r.year is None or r.year > f.year_max):
                return False
            return not (f.tier and r.tier < f.tier)

        keep = [i for i in keep if any(ok(w) for w in works_of(i))]
    if f.topic:
        sub = set(topic_subtree(s, f.topic))
        linked = _entities_linked_to(s, sub, ("about", "applicable_to"))
        keep = [i for i in keep if i in sub or i in linked or works_of(i) & linked]
    if f.no_topic:
        linked = set(s.execute(_on_a_topic()).scalars())
        keep = [i for i in keep if ents[i].type != "topic" and i not in linked and not works_of(i) & linked]
    return keep


def _on_a_topic():
    topic = select(Entity.id).where(Entity.type == "topic", Entity.status != "rejected")
    return select(Edge.src).where(Edge.type.in_(("about", "applicable_to")), Edge.status != "rejected", Edge.dst.in_(topic))


RERANK_EVIDENCE = 25  # of the reranked results, how many are also read by their best piece of evidence
MAX_EVIDENCE = 5  # shown per result


def _bounded(f: Filters) -> bool:
    return f.no_topic or bool(f.concept or f.no_concept) or any(v is not None for v in (f.organism, f.modality, f.year_min, f.year_max, f.tier, f.topic, f.works))


def search(s: Session, q: str, f: Filters | None = None, limit: int = 20, offset: int = 0,
           rerank: bool = True, rerank_top: int = RERANK_TOP) -> list[dict[str, Any]]:
    from ..pipeline.evidence_index import SCOPES
    from . import evidence_search as ev

    f = f or Filters()
    q = q.strip()
    if not q:
        return browse(s, f, limit, offset)
    qvec = embed_texts(s, [q], persist=False)[0]
    kinds = SCOPES[f.scope]
    terms = ev.terms_of(q)
    fused: dict[int, float] = {}  # entity id -> score
    first: dict[int, int] = {}  # entity id -> its best place in any one ranking
    evidence: dict[int, list[ev.Found]] = {}
    if f.scope in ("assets", "all"):
        vec_hits = [i for i, _ in knn(s, qvec, types=f.types, k=200)]
        kw_hits = keyword_ids(s, q, f.types, k=200)
        for ranked in (vec_hits, kw_hits):
            for r, i in enumerate(ranked):
                fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + r + 1)
                first[i] = min(r, first.get(i, r))
        if f.edge_type is None or f.edge_type in SOURCE_EDGE_TYPES:
            for x in ev.find(s, q, qvec, [k for k in kinds if k not in ev.PASSAGES], f):
                if x.entity_id not in evidence:  # its best piece of evidence counts, not how many it has
                    fused[x.entity_id] = fused.get(x.entity_id, 0.0) + x.fused
                evidence.setdefault(x.entity_id, []).append(x)
                first[x.entity_id] = min(x.rank, first.get(x.entity_id, x.rank))
    names = dict(s.execute(select(Entity.id, Entity.key).where(Entity.id.in_(fused))).all())
    order = apply_filters(s, sorted((i for i in fused if i in names), key=lambda i: (-fused[i], names[i])), f)
    if f.logic_jump is not None:
        jumps = _with_jump(s, order, f)
        order = [i for i in order if i in jumps]

    # passages belong to a paper: they are results where papers are wanted
    passages: dict[int, ev.Found] = {}
    if "work" in f.types and f.edge_type is None and f.logic_jump is None and any(k in ev.PASSAGES for k in kinds):
        hits = ev.find(s, q, qvec, [k for k in kinds if k in ev.PASSAGES], f)
        if _bounded(f):
            ok = set(apply_filters(s, list({x.work_id for x in hits}), replace(f, types=("work",))))
            hits = [x for x in hits if x.work_id in ok]
        passages = {x.id: x for x in hits}

    # one list of both, by fused score; ("e", entity id) or ("p", row id)
    units = sorted([("e", i) for i in order] + [("p", i) for i in passages],
                   key=lambda u: (-(fused[u[1]] if u[0] == "e" else passages[u[1]].fused), u[0], names.get(u[1], u[1]) if u[0] == "e" else u[1]))
    if rerank:
        units = _with_leaders(units, rerank_top, lambda u: first[u[1]] if u[0] == "e" else passages[u[1]].rank)
    head = units if passages else units[:max(rerank_top, offset + limit)]  # neighbours are folded below
    ents = {e.id: e for e in s.execute(select(Entity).where(Entity.id.in_([i for t, i in head if t == "e"]))).scalars()}
    head = [u for u in head if u[0] == "p" or u[1] in ents]
    scores = {u: fused[u[1]] if u[0] == "e" else passages[u[1]].fused for u in head}
    relevance: dict[tuple[str, int], float] = {}
    read: dict[int, float] = {}  # row id -> its own relevance
    rows: dict[int, Any] = {}
    if rerank and head:
        top = head[:rerank_top]
        # aliases count: people search by other names (a Chinese name, an abbreviation)
        aliases: dict[int, list[str]] = {}
        for eid, alias in s.execute(select(EntityAlias.entity_id, EntityAlias.alias)
                                    .where(EntityAlias.entity_id.in_([i for t, i in top if t == "e"]))).all():
            aliases.setdefault(eid, []).append(alias)
        lead = {i: next((x for x in evidence[i] if x.rank < LEADERS), evidence[i][0]) for t, i in top if t == "e" and i in evidence}
        best = {i: lead[i].id for i in sorted(lead, key=lambda i: (lead[i].rank >= LEADERS, -lead[i].fused))[:max(1, rerank_top * RERANK_EVIDENCE // RERANK_TOP)]}
        rows = ev.rows_of(s, [*best.values(), *(i for t, i in top if t == "p")])
        docs = [entity_text(ents[i]) + "\n" + "\n".join(aliases.get(i, [])[:20]) if t == "e" else _passage_text(rows[i])
                for t, i in top] + [rows[c].text for c in best.values()]
        rr = get_reranker().score(q, docs)
        for u, sc in zip(top, rr):
            relevance[u] = sc
        least = get_settings().thresholds.recall_min
        for (i, c), sc in zip(best.items(), rr[len(top):]):
            read[c] = sc
            low = rows[c].text.lower()
            if sc >= least or any(t in low for t in terms):  # evidence that would not be shown moves nothing
                relevance["e", i] = max(relevance["e", i], sc)
        for u in top:
            scores[u] = 1.0 + relevance[u]  # reranked results always above the un-reranked tail
        place = {u: n for n, u in enumerate(top)}
        head = sorted(top, key=lambda u: (-scores[u], place[u])) + head[rerank_top:]
    if passages:
        # like evidence under an asset: a passage is shown for its words or its meaning, not for being
        # the least distant one (every paper has some passage)
        rows.update(ev.rows_of(s, [i for t, i in head if t == "p" and i not in rows]))
        least = get_settings().thresholds.recall_min
        head = [u for u in head if u[0] == "e" or relevance.get(u, 0.0) >= least or any(t in rows[u[1]].text.lower() for t in terms)]
        head, folded = _fold(head, rows, terms)
    else:
        folded = {}
    page = head[offset:offset + limit]
    ids = [i for t, i in page if t == "e"]
    src = source_works(s, ids)
    shown = _matching(s, {i: evidence[i] for i in ids if i in evidence}, rows, read, terms)
    works = ev.works_of(s, [x.work_id for found in shown.values() for x in found] + [passages[i].work_id for t, i in page if t == "p"])
    out = []
    for u in page:
        t, i = u
        rel = round(relevance[u], 4) if u in relevance else None
        if t == "e":
            out.append(dict(summarize(ents[i], scores[u], src.get(i, [])), relevance=rel, matched_evidence=[
                ev.view(rows[x.id], x, works[x.work_id], terms, read.get(x.id)) for x in shown.get(i, [])]))
        else:
            v = ev.view(rows[i], passages[i], works[passages[i].work_id], terms)
            out.append(dict(v, kind="passage", result_key=f"passage:{v['chunk_key']}", score=round(scores[u], 4), relevance=rel,
                            folded=folded.get(i, [])))
    ev.add_parents(s, [v for h in out for v in h.get("matched_evidence", [])])
    return out


def _with_leaders(units: list[tuple[str, int]], window: int, rank: Callable[[tuple[str, int]], int]) -> list[tuple[str, int]]:
    """``units`` with the first of each ranking inside the window the reranker reads, in place of its last
    ones. In a large library hundreds of passages do fairly well by words and by meaning, and the only one
    that has the rare word asked for, first by words and nowhere by meaning, would come after them."""
    late = sorted((u for u in units[window:] if rank(u) < LEADERS), key=rank)[:window // 4]
    room = [u for u in units[:window] if rank(u) >= LEADERS]
    late = late[:len(room)]
    moved = {*late, *room[len(room) - len(late):]}
    return ([u for u in units[:window] if u not in moved] + late
            + [u for u in units[:window] if u in moved] + [u for u in units[window:] if u not in moved])


def _passage_text(row: Any) -> str:
    from ..pipeline.evidence_index import embed_input

    return embed_input(row.locator_json, row.text)


def _with_jump(s: Session, ids: list[int], f: Filters) -> set[int]:
    """The claims among ``ids`` that some paper states with (or only without) a logic jump."""
    flagged: set[int] = set()
    stated: set[int] = set()
    for dst, attrs in s.execute(select(Edge.dst, Edge.attrs).where(Edge.dst.in_(ids), Edge.type.in_(("supports", "contradicts")),
                                                                   Edge.status != "rejected")).all():
        records = [attrs or {}, *(attrs or {}).get("evidence_records", [])]
        stated.add(dst)
        if any(r.get("logic_jump") for r in records):
            flagged.add(dst)
    flagged |= _jumps(s, ids)
    return flagged if f.logic_jump else stated - flagged


def _jumps(s: Session, ids: list[int]) -> set[int]:
    """The same from the statements: one paper may state a claim twice, once with and once without."""
    from ..db.models import DocumentChunk
    from ..pipeline.evidence_index import has_index
    from .evidence_search import valid

    if not ids or not has_index(s):
        return set()
    keys = select(Entity.key).where(Entity.id.in_(ids), Entity.type == "claim")
    rows = list(s.execute(select(DocumentChunk.id).where(DocumentChunk.entity_key.in_(keys),
                                                         DocumentChunk.source_kind == "claim_statement")).scalars())
    return {x.entity_id for x in valid(s, rows, Filters(types=("claim",), logic_jump=True)).values()}


def _matching(s: Session, evidence: dict[int, list[Any]], rows: dict[int, Any], read: dict[int, float],
              terms: list[str]) -> dict[int, list[Any]]:
    """The evidence worth showing for each result: records that have the searched words, without those
    that have only a part of what another one has (of two papers with one claim, the one whose
    condition was asked for); by meaning alone, the best one when the reranker found it relevant."""
    from .evidence_search import parent_key, rows_of

    rows.update(rows_of(s, [x.id for found in evidence.values() for x in found[:4 * MAX_EVIDENCE] if x.id not in rows]))
    th = get_settings().thresholds.recall_min
    out = {}
    for i, found in evidence.items():
        found = [x for x in found if x.id in rows]
        has = {x.id: frozenset(t for t in terms if t in rows[x.id].text.lower()) for x in found}
        full = [x for x in found if has[x.id] and not any(has[x.id] < has[y.id] for y in found)]
        full.sort(key=lambda x: (-len(has[x.id]), -read.get(x.id, 0.0), -x.fused, x.id))
        seen: set[Any] = set()  # a statement and the questions it answers are one piece of evidence
        full = [x for x in full if not ((k := parent_key(rows[x.id])) in seen or seen.add(k))]
        out[i] = full[:MAX_EVIDENCE] or [x for x in found[:1] if read.get(x.id, 0.0) >= th]
    return out


def _fold(head: list[tuple[str, int]], rows: dict[int, Any], terms: list[str]) -> tuple[list[tuple[str, int]], dict[int, list[str]]]:
    """Neighbouring passages of one document stand for one place: the best stays, the others are named.
    So do the parts of a table whose words were found only in its header, which stands in each of them."""

    def header_only(row: Any) -> str | None:
        top, _, rest = row.text.partition("\n")
        if not (row.locator_json or {}).get("table") or not rest or any(t in rest.lower() for t in terms):
            return None
        return top if any(t in top.lower() for t in terms) else None

    kept: dict[tuple[str | None, int | str], int] = {}
    folded: dict[int, list[str]] = {}
    out = []
    for u in head:
        if u[0] == "p":
            row = rows[u[1]]
            top = header_only(row)
            places: list[int | str] = [row.seq - 1, row.seq + 1, *([top] if top else [])]
            near = next((kept[row.link_key, n] for n in places if (row.link_key, n) in kept), None)
            if near is not None:
                folded.setdefault(near, []).append(row.chunk_key)
                continue
            kept[row.link_key, row.seq] = u[1]
            if top:
                kept[row.link_key, top] = u[1]
        out.append(u)
    return out, folded


def _having(s: Session, *cond):
    """Ids of what belongs to a concept."""
    return select(Edge.src).where(Edge.type == "has_concept", Edge.status != "rejected", *cond)


def _concept_id(s: Session, key: str) -> int:
    from ..pipeline.graph import Graph

    c = Graph(s).resolve_ref(key)
    return c.id if c is not None and c.type == "concept" else -1


def _on_axis(s: Session, axis: str) -> list[int]:
    return [i for i, a in s.execute(select(Entity.id, Entity.attrs).where(Entity.type == "concept", Entity.status != "rejected"))
            if (a or {}).get("axis") == axis]


def _browse_query(s: Session, f: Filters):
    """The browse filters as one SQL query over entity ids (an exact count and a page at any
    offset, instead of filtering the 500 newest ids in Python)."""
    from sqlalchemy import and_, exists, or_

    q = select(Entity.id).where(Entity.type.in_(f.types), Entity.status != "rejected")
    if f.logic_jump is not None:
        jump = Edge.attrs["logic_jump"].as_boolean()
        stated = select(Edge.id).where(Edge.dst == Entity.id, Edge.type.in_(("supports", "contradicts")), Edge.status != "rejected")
        q = q.where(Entity.type == "claim", exists(stated.where(jump)) if f.logic_jump else and_(exists(stated), ~exists(stated.where(jump))))
    if not f.include_candidates:
        q = q.where(Entity.status != "candidate")
    if f.concept:
        q = q.where(Entity.id.in_(_having(s, Edge.dst == _concept_id(s, f.concept))))
    if f.no_concept:
        q = q.where(Entity.type.in_(ASSET_TYPES), Entity.id.notin_(_having(s, Edge.dst.in_(_on_axis(s, f.no_concept)))))

    def via_work(cond):
        """``cond(work_id)`` holds for the entity itself (a work) or for one of its source papers."""
        own = and_(Entity.type == "work", cond(Entity.id))
        other = exists(select(Edge.id).where(Edge.dst == Entity.id, Edge.type.in_(SOURCE_EDGE_TYPES),
                                             Edge.status != "rejected", cond(Edge.src)))
        return or_(own, other)

    if f.edge_type:
        q = q.where(exists(select(Edge.id).where(Edge.dst == Entity.id, Edge.type == f.edge_type,
                                                 Edge.status != "rejected")))
    for etype, name, rel in (("organism", f.organism, "of_organism"), ("modality", f.modality, "of_modality")):
        if name:
            targets = _named(s, etype, name) or {-1}

            def linked(x, _t=tuple(targets), _rel=rel):
                return exists(select(Edge.id).where(Edge.src == x, Edge.dst.in_(_t), Edge.type == _rel,
                                                    Edge.status != "rejected"))
            q = q.where(or_(linked(Entity.id), via_work(linked)))
    if f.year_min or f.year_max or f.tier:
        def year_ok(x):
            conds = [Work.entity_id == x]
            if f.year_min:
                conds.append(Work.year >= f.year_min)
            if f.year_max:
                conds.append(Work.year <= f.year_max)
            if f.tier:
                conds.append(Work.tier >= f.tier)
            return exists(select(Work.entity_id).where(*conds))
        q = q.where(via_work(year_ok))
    if f.topic:
        sub = tuple(topic_subtree(s, f.topic)) or (-1,)

        def on_topic(x):
            return exists(select(Edge.id).where(Edge.src == x, Edge.dst.in_(sub), Edge.type.in_(("about", "applicable_to")),
                                                Edge.status != "rejected"))
        q = q.where(or_(Entity.id.in_(sub), on_topic(Entity.id), via_work(on_topic)))
    if f.no_topic:
        q = q.where(Entity.type != "topic", Entity.id.notin_(_on_a_topic()), ~via_work(lambda x: x.in_(_on_a_topic())))
    return q


def browse(s: Session, f: Filters, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
    """No query: newest entities of the requested types (home-page tiles), same filters and shape."""
    return browse_page(s, f, limit, offset)["results"]


def browse_page(s: Session, f: Filters, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    q = _browse_query(s, f)
    total = s.execute(select(func.count()).select_from(q.subquery())).scalar_one()
    ids = list(s.execute(q.order_by(Entity.id.desc()).offset(offset).limit(limit)).scalars())
    ents = {e.id: e for e in s.execute(select(Entity).where(Entity.id.in_(ids))).scalars()}
    src = source_works(s, ids)
    return {"results": [summarize(ents[i], None, src.get(i, [])) for i in ids if i in ents],
            "total": total, "offset": offset, "has_more": offset + limit < total}


def search_page(s: Session, q: str, f: Filters | None = None, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """``search`` plus paging facts: an exact total when browsing, ``has_more`` for text search
    (one result beyond the page is fetched, never a count over a fused ranking)."""
    f = f or Filters()
    if not q.strip():
        return browse_page(s, f, limit, offset)
    from .evidence_search import status

    rows = search(s, q, f, limit=limit + 1, offset=offset)
    return {"results": rows[:limit], "offset": offset, "has_more": len(rows) > limit, "index": status(s)}


def summarize(e: Entity, score: float | None = None, sources: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    a = e.attrs or {}
    return {
        "kind": "entity", "result_key": e.key,
        "id": e.id, "key": e.key, "type": e.type, "name": e.canonical_name, "status": e.status,
        "external_id": e.external_id, "score": round(score, 4) if score is not None else None,
        "origin": a.get("origin"), "sources": sources or [],
    }
