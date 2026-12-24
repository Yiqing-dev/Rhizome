# SPDX-License-Identifier: Apache-2.0
"""L1 -> L2/L3: turn current extraction rows into entities and edges (deterministic, replayable)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update

from ..config import get_settings
from ..db.models import KV, Edge, Entity, Extraction, ReviewCard, Work, utcnow
from ..external.ids import effective_database, normalize_biotools, normalize_doi, normalize_repo, normalize_zenodo
from ..i18n import _
from ..inference.cache import cached, can_ask, judged
from ..rxf import v1, v2
from ..rxf.schema import Document, parse_stored, stored_version, uses_ids
from ..text import alias_default, norm, sha256
from .canonicalize import free_key, is_user, link_contradiction, resolve_claim, resolve_free, resolve_modality, resolve_organism
from .graph import Graph, embed_texts, knn, rerank

log = logging.getLogger(__name__)


@dataclass
class Materialized:
    work: Entity
    assets: list[Entity] = field(default_factory=list)
    topics: list[Entity] = field(default_factory=list)


# ---- works ---------------------------------------------------------------------------

def work_key(openalex_id: str | None, doi: str | None, title: str) -> str:
    if openalex_id:
        return f"work:openalex:{openalex_id}"
    if doi:
        return f"work:doi:{normalize_doi(doi)}"
    return f"work:title:{sha256(norm(title))[:20]}"


def resolve_work(g: Graph, *, openalex_id: str | None, doi: str | None, title: str,
                 year: int | None) -> Entity:
    """Find the Work node; preprint and published versions collapse into one node."""
    keys = [work_key(openalex_id, None, title)] if openalex_id else []
    if doi:
        keys.append(f"work:doi:{normalize_doi(doi)}")
    for k in keys:
        e = g.by_key(k)
        if e is not None and e.type != "work":  # a stale cross-type redirect; never fold a paper into it
            e = None
        if e:
            break
    else:
        e = None
        for alias in filter(None, [openalex_id, doi and normalize_doi(doi)]):
            e = g.by_alias("work", alias)
            if e:
                break
        if e is None:
            # same normalised title, year within one: preprint <-> journal version
            for cand in g.s.execute(
                select(Entity).join(Work, Work.entity_id == Entity.id)
                .where(Entity.type == "work", func.lower(Entity.canonical_name) == title.strip().lower())
            ).scalars():
                w = g.s.get(Work, cand.id)
                if w and (year is None or w.year is None or abs(w.year - year) <= 1):
                    e = cand
                    break
    if e is None:
        e = g.create("work", work_key(openalex_id, doi, title), title,
                     external_id=openalex_id or (normalize_doi(doi) if doi else None))
    w = g.s.get(Work, e.id)
    if doi:
        g.add_alias(e, normalize_doi(doi), source="doi")
        if normalize_doi(doi) not in (w.dois or []):
            w.dois = sorted(set(w.dois or []) | {normalize_doi(doi)})
    if openalex_id:
        g.add_alias(e, openalex_id, source="openalex")
        if not w.openalex_id:
            clash = g.s.execute(select(Work).where(Work.openalex_id == openalex_id)).scalar_one_or_none()
            if clash is None:
                w.openalex_id = openalex_id
    g.add_alias(e, title)
    w.year = w.year or year
    return e


# ---- RXF -----------------------------------------------------------------------------

# What a paper says about a shared dataset or method beyond describing it: its assumptions, its limits, what
# it could validate. It stays with the paper's statement (evidence_index) and never overwrites the
# entity, which several papers share.
PER_PAPER = {f for new, old in ((v2.Dataset, v1.Dataset), (v2.Method, v1.Method))
             for f in new.model_fields if f not in old.model_fields}


def observation_key(doc: Document, text: str, evidence: str) -> str:
    """An observation is of one paper: the same words with another place, or in another paper, are
    another observation. The paper is named as its export names it, so the key does not depend on
    what else the library knows about it."""
    paper = normalize_doi(doc.paper.doi) if doc.paper.doi else norm(doc.paper.title)
    return f"observation:{sha256(chr(10).join((paper, norm(text), norm(evidence))))[:20]}"


def _strength(evidence_type: str, logic_jump: bool) -> str:
    if logic_jump or evidence_type == "speculative":
        return "weak"
    return "strong" if evidence_type == "causal" else "medium"


def materialize_rxf(g: Graph, ex: Extraction) -> Materialized:
    with g.at(ex.created_at):
        return _materialize_rxf(g, ex)


def _materialize_rxf(g: Graph, ex: Extraction) -> Materialized:
    doc = parse_stored(ex.output, ex.schema_version)
    g.alias_lang = alias_default(doc.language)  # names this export adds carry its language
    try:
        return _materialize_doc(g, ex, doc)
    finally:
        g.alias_lang = None


def _materialize_doc(g: Graph, ex: Extraction, doc: Document) -> Materialized:
    meta = ex.meta or {}
    checks: dict[str, str] = meta.get("checks", {})
    p = doc.paper
    added = meta.get("scope") == "supplement"  # entries for a paper that is there: they say nothing about it as a whole
    work = (g.by_key(ex.work_key) if added and ex.work_key else None) \
        or resolve_work(g, openalex_id=meta.get("openalex_id"), doi=p.doi, title=p.title, year=p.year)
    w = g.s.get(Work, work.id)
    w.tier = max(w.tier or 0, 1 if added else ex.tier or 1)  # T2: a deep export with the PDF attached
    was_deep = (work.attrs or {}).get("depth") == "deep"
    if added:
        pass
    elif doc.depth == "deep" or not was_deep:  # a later light export never replaces a deep one's summary
        g.update_attrs(work, tldr=doc.tldr, paper_types=p.type, venue=p.venue, authors=p.authors, url=p.url,
                       rxf_extraction=ex.id, language=doc.language)
    else:
        g.fill_attrs(work, {"paper_types": p.type, "venue": p.venue, "authors": p.authors, "url": p.url,
                            "language": doc.language})
    if not added:
        g.update_attrs(work, depth="deep" if doc.depth == "deep" or was_deep else "light")
    out = Materialized(work=work)
    eid = ex.id
    # file-local id -> library entity (None when the item was not stored, e.g. a fabricated accession)
    ids: dict[str, Entity | None] = {}
    by_id = uses_ids(doc)
    # the same by place in the file ("claims[0]"), for the evidence index: older exports have no ids
    places: dict[str, str | None] = {}

    def remember(path: str, item, ent: Entity | None) -> None:
        places[path] = ent.key if ent is not None else None
        if item.id and item.id not in ids:
            ids[item.id] = ent

    def lookup(ref: str, types: tuple[str, ...]) -> Entity | None:
        """A reference: an id of this file, or (older exports without ids) a name in the library."""
        if by_id:
            return ids.get(ref)
        return next((x for x in (g.by_alias(t, ref) for t in types) if x), None)

    def edge(src, dst, etype, **kw):
        had = g.edge(src, dst, etype) if added else None
        if had is not None and had.extraction_id not in (None, eid):  # what the paper's export says stays in front
            more = {"extraction_id": eid, "evidence": kw.get("evidence"), "confidence": kw.get("confidence", 1.0),
                    **{k: v for k, v in (kw.get("attrs") or {}).items() if k in g.EDGE_RECORD_KEYS}}
            records = [r for r in (had.attrs or {}).get("evidence_records", []) if r.get("extraction_id") != eid]
            had.attrs = {**(had.attrs or {}), "evidence_records": [*records, more]}
            return had
        return g.upsert_edge(src, dst, etype, extraction_id=eid, **kw)

    for name in p.organisms:
        edge(work, resolve_organism(g, name, meta.get("taxa")), "of_organism")
    for name in p.modalities:
        edge(work, resolve_modality(g, name), "of_modality")

    for i, t in enumerate(doc.topics):
        r = resolve_free(g, "topic", t.name, status="candidate", aliases=tuple(t.aliases))
        if r.created:
            _topic_relation_candidates(g, r.entity)
        edge(work, r.entity, t.relation)
        remember(f"topics[{i}]", t, r.entity)
        out.topics.append(r.entity)

    for i, c in enumerate(doc.claims):
        # evidence type and boundary belong to this paper's statement of the claim (the edge),
        # not to the claim entity shared by every paper that makes it
        cr = resolve_claim(g, c.text, {})
        eattrs = {"evidence_type": c.evidence_type, "boundary": c.boundary, "logic_jump": c.logic_jump,
                  "strength": _strength(c.evidence_type, c.logic_jump)}
        edge(work, cr.entity, c.stance, evidence=c.evidence, attrs=eattrs,
             confidence=0.5 if c.logic_jump else 1.0)
        if c.stance == "supports":  # a paper that contradicts this claim does not support what it entails
            for other in cr.also_supports:
                edge(work, other, "supports", evidence=c.evidence, attrs={**eattrs, "via": "nli"}, confidence=0.7)
        for other, p_contra in cr.contradicts:
            g.queue("contradiction", {"work": work.key, "claim": other.key, "claim_text": other.canonical_name,
                                      "new_claim": cr.entity.key, "new_text": c.text, "evidence": c.evidence,
                                      "stance": c.stance, "evidence_type": c.evidence_type,
                                      "strength": eattrs["strength"], "extraction_id": eid,
                                      "score": round(p_contra, 4)},
                    dedupe=f"contradiction:{work.key}|{other.key}", score=p_contra)
        remember(f"claims[{i}]", c, cr.entity)
        out.assets.append(cr.entity)
    stated = {x.key: x for x in out.assets}  # only claims so far
    for pair in g.contradict_pairs() if stated else ():
        a, b = (g.by_key(k) for k in pair) if len(pair) == 2 else (None, None)
        if a is not None and b is not None and a.id != b.id and (a.key in stated or b.key in stated):
            link_contradiction(g, a, b, work)

    for i, d in enumerate(doc.assets.datasets):
        ent = _dataset(g, d, checks, authoritative=d.role == "produces")
        remember(f"assets.datasets[{i}]", d, ent)
        if ent is None:
            continue
        edge(work, ent, d.role, evidence=d.evidence)
        if d.organism:
            edge(ent, resolve_organism(g, d.organism, meta.get("taxa")), "of_organism")
        if d.modality:
            edge(ent, resolve_modality(g, d.modality), "of_modality")
        out.assets.append(ent)

    for i, m in enumerate(doc.assets.methods):
        ent = _method(g, m, checks, authoritative=m.role == "proposes")
        remember(f"assets.methods[{i}]", m, ent)
        if ent is None:
            continue
        edge(work, ent, m.role, evidence=m.evidence)
        if m.modality:
            edge(ent, resolve_modality(g, m.modality), "of_modality")
        for parent in m.extends:
            pr = resolve_free(g, "method", parent)
            edge(ent, pr.entity, "extends")
        out.assets.append(ent)

    for i, idea in enumerate(doc.assets.ideas):
        transfer, topic = None, None
        if idea.transfer:
            transfer = idea.transfer.model_dump()
            if idea.transfer.to:
                # the file-local id (t2) or name becomes the topic's canonical name and key
                topic = ids.get(idea.transfer.to) or g.by_alias("topic", idea.transfer.to)
                if topic is not None and topic.type == "topic":
                    transfer.update(to=topic.canonical_name, to_key=topic.key)
                elif by_id and idea.transfer.to in ids:
                    transfer["to"] = None  # an id of an item that was not stored
        attrs = {"origin": idea.origin, "transfer": transfer}
        r = resolve_free(g, "idea", idea.text, attrs=attrs, origin=idea.origin)
        if idea.origin == "user" and (r.created or is_user(r.entity)):
            g.update_attrs(r.entity, origin="user")
        if transfer and (r.entity.attrs or {}).get("transfer") != transfer and topic is not None:
            g.update_attrs(r.entity, transfer=transfer)
            g.reindex(r.entity)
        edge(work, r.entity, "proposes", evidence=idea.evidence, attrs={"origin": idea.origin})
        remember(f"assets.ideas[{i}]", idea, r.entity)
        if topic is not None:
            edge(r.entity, topic, "applicable_to", attrs={"transfer_type": idea.transfer.type,
                                                          "barrier": idea.transfer.barrier})
        out.assets.append(r.entity)

    observed = []
    for i, o in enumerate(doc.observations):
        key = observation_key(doc, o.text, o.evidence)
        oe = g.by_key(key)
        about = {"origin": o.origin, **({"context": o.context} if o.context else {})}
        if oe is None:
            oe = g.create("observation", key, o.text, attrs=about)
        elif g.fill_attrs(oe, about):
            g.reindex(oe)
        edge(work, oe, "records", evidence=o.evidence, attrs={"origin": o.origin})
        remember(f"observations[{i}]", o, oe)
        observed.append((o, oe))
        out.assets.append(oe)

    # user insights: create all first, so an insight may link to another insight of the same file
    insights = []
    for i, ins in enumerate(doc.user_insights):
        r = resolve_free(g, "idea", ins.text, attrs={"origin": "user", "weight": 2.0}, origin="user")
        if r.created or is_user(r.entity):
            g.update_attrs(r.entity, origin="user", weight=2.0)
        edge(work, r.entity, "proposes", attrs={"origin": "user"}, confidence=1.0)
        remember(f"user_insights[{i}]", ins, r.entity)
        insights.append((ins, r.entity))
        out.assets.append(r.entity)
    for ins, me in insights:
        links: list[str] = []
        names: list[str] = []
        unresolved: list[str] = []
        for target in ins.links_to:
            hit = lookup(target, ("topic", "method", "dataset", "idea", "claim", "observation", "work"))
            if hit is None or hit.id == me.id:
                unresolved.append(target)
                continue
            links.append(hit.key)
            names.append(hit.canonical_name)
            # the user's own view joins the graph: to a topic as applicability, otherwise as a link
            edge(me, hit, "applicable_to" if hit.type == "topic" else "relates_to", attrs={"origin": "user"})
        g.update_attrs(me, links=sorted(set((me.attrs or {}).get("links", [])) | set(links)),
                       link_names=sorted(set((me.attrs or {}).get("link_names", [])) | set(names)),
                       links_unresolved=unresolved)
    for o, oe in observed:
        for target in o.links_to:
            hit = lookup(target, ())
            if hit is not None and hit.id != oe.id:
                edge(oe, hit, "applicable_to" if hit.type == "topic" else "relates_to", attrs={"origin": o.origin})
    # which entity each insight became, so the paper card can show and edit the current wording
    ex.meta = {**meta, "insight_keys": [me.key for _, me in insights], "item_keys": places}

    # since version 2 no cards means none: they are only added when the user asks for it (fill_cards)
    v1 = stored_version(ex.schema_version) == 1
    if not added and (doc.depth == "deep" or (doc.review_cards and not v1)):
        _make_cards(g, doc, work, out.assets if v1 else [], lookup, dropped=lambda ref: by_id and ref in ids and ids[ref] is None)
    g.reindex(work)  # attrs (tldr, depth) were attached after create(); index the final text
    return out


def items_of(doc: Document):
    """(listing, position, item) of everything in an export that becomes an entity."""
    for listing, items in (("topics", doc.topics), ("claims", doc.claims), ("assets.datasets", doc.assets.datasets),
                           ("assets.methods", doc.assets.methods), ("assets.ideas", doc.assets.ideas),
                           ("observations", doc.observations), ("user_insights", doc.user_insights)):
        for i, it in enumerate(items):
            yield listing, i, it


def locate_items(g: Graph, doc: Document, meta: dict[str, Any]) -> dict[str, str | None]:
    """Which entity each item of an export already taken in became, for exports from before that was
    recorded: the lookups materialisation starts with (id, then name, then key), nothing created and no
    neighbour asked. An item whose name is no longer known is left out."""
    checks: dict[str, str] = meta.get("checks", {})
    out: dict[str, str | None] = {}

    def free(etype: str, name: str) -> Entity | None:
        return g.by_alias(etype, name) or g.by_key(free_key(etype, name))

    for listing, i, it in items_of(doc):
        e: Entity | None
        if listing == "topics":
            e = free("topic", it.name) or next((x for x in (g.by_alias("topic", a) for a in it.aliases) if x), None)
        elif listing == "claims":
            e = free("claim", it.text)
        elif listing in ("assets.ideas", "user_insights"):
            e = free("idea", it.text)
        elif listing == "observations":
            e = g.by_key(observation_key(doc, it.text, it.evidence))
        elif listing == "assets.datasets":
            acc = (it.accession or "").strip()
            if acc and checks.get(acc) in ("not_found", "bad_format"):
                out[f"{listing}[{i}]"] = None
                continue
            if acc and effective_database(acc, it.database) == "Zenodo":
                acc = f"zenodo.{normalize_zenodo(acc)}"
            e = (g.by_key(f"dataset:{acc}") or g.by_external_id("dataset", acc)) if acc else None
            e = e or (free("dataset", it.name) if it.name else None)
        else:
            repo = normalize_repo(it.repo) if it.repo else None
            e = (g.by_key(f"method:repo:{repo}") or g.by_external_id("method", repo)) if repo else None
            e = e or free("method", it.name)
        if e is not None:
            out[f"{listing}[{i}]"] = e.key
    return out


def _dataset(g: Graph, d, checks: dict[str, str], authoritative: bool = False) -> Entity | None:
    attrs = {k: v for k, v in d.model_dump(exclude=PER_PAPER).items() if k not in ("id", "role", "evidence") and v is not None}
    if d.accession:
        raw_acc = d.accession.strip()
        if checks.get(raw_acc) in ("not_found", "bad_format"):
            return None
        db = effective_database(raw_acc, d.database)  # a mislabelled real id keeps its own database
        acc = f"zenodo.{normalize_zenodo(raw_acc)}" if db == "Zenodo" else raw_acc
        if db:
            attrs["database"] = db
        checks = {**checks, acc: checks.get(raw_acc, "unverified")}
        key = f"dataset:{acc}"
        e = g.by_key(key) or g.by_external_id("dataset", acc) or (g.by_alias("dataset", d.name) if d.name else None)
        if e is None:
            e = g.create("dataset", key, d.name or acc, external_id=acc,
                         attrs={**attrs, "verified": checks.get(acc, "unverified")},
                         aliases=(acc,) + ((d.name,) if d.name else ()))
        else:
            g.anchor(e, acc)
            g.merge_reported(e, attrs, authoritative=authoritative)
            if checks.get(acc) == "verified" and (e.attrs or {}).get("verified") != "verified":
                g.update_attrs(e, verified="verified")
            g.add_alias(e, acc)
            if d.name:
                g.add_alias(e, d.name)
            g.reindex(e)
        return e
    return resolve_free(g, "dataset", d.name, attrs=attrs).entity


def _method(g: Graph, m, checks: dict[str, str], authoritative: bool = False) -> Entity | None:
    attrs = {k: v for k, v in m.model_dump(exclude=PER_PAPER).items()
             if k not in ("id", "role", "evidence", "extends") and v not in (None, [])}
    bt = normalize_biotools(m.biotools) if m.biotools else None
    if bt:
        attrs["biotools"] = bt
    repo = normalize_repo(m.repo) if m.repo else None
    if m.repo and (repo is None or checks.get(repo) == "not_found"):
        # not a forge repository (a lab site, Hugging Face, ...) -> a free concept that keeps the
        # link; a repository the forge says does not exist -> the URL is dropped
        if repo is not None or checks.get(m.repo) != "unanchored":
            attrs.pop("repo", None)
        repo = None
    bt_alias = (f"biotools:{bt}",) if bt else ()
    if repo:
        key = f"method:repo:{repo}"
        e = (g.by_key(key) or g.by_external_id("method", repo) or (g.by_alias("method", bt_alias[0]) if bt else None)
             or g.by_alias("method", m.name))
        if e is None:
            e = g.create("method", key, m.name, external_id=repo,
                         attrs={**attrs, "verified": checks.get(repo, "unverified")}, aliases=(repo, *bt_alias))
        else:
            g.anchor(e, repo)
            g.merge_reported(e, attrs, authoritative=authoritative)
            if checks.get(repo) == "verified" and (e.attrs or {}).get("verified") != "verified":
                g.update_attrs(e, verified="verified")  # a later successful check upgrades the old 'unverified'
            g.add_alias(e, m.name)
            g.add_alias(e, repo)
            for a in bt_alias:
                g.add_alias(e, a, source="biotools")
            g.reindex(e)
        return e
    if bt:  # a bio.tools id is an anchor too: the same tool from another paper lands here
        hit = g.by_alias("method", bt_alias[0])
        if hit is not None:
            g.merge_reported(hit, attrs, authoritative=authoritative)
            g.add_alias(hit, m.name)
            return hit
    r = resolve_free(g, "method", m.name, attrs=attrs, aliases=bt_alias)
    return r.entity


def _topic_relation_candidates(g: Graph, topic: Entity) -> None:
    """Broader/narrower candidates for a new topic. Always reviewed, never auto-applied."""
    th = get_settings().thresholds
    qvec = embed_texts(g.s, [topic.canonical_name])[0]
    neighbours = [g.by_id(i) for i, _ in knn(g.s, qvec, types=["topic"], k=5, exclude={topic.id})]
    neighbours = [n for n in neighbours if n is not None]
    if not neighbours:
        return
    scores = rerank(g.s, topic.canonical_name, [n.canonical_name for n in neighbours])
    distinct = g.distinct_pairs()
    for other, sc in zip(neighbours, scores):
        if sc < th.topic_relation_min or sc >= th.merge_review or frozenset((topic.key, other.key)) in distinct:
            continue
        # remembered: a rebuild replays this for every export and must not ask the model again
        verdict = judged(g.s, "judge_breadth", topic.canonical_name, other.canonical_name)
        suggestion = verdict[0] if verdict else None
        if verdict and verdict[0] == "none":
            continue
        a, b = sorted([topic.key, other.key])
        g.queue("topic_relation", {"a": topic.key, "b": other.key, "a_name": topic.canonical_name,
                                   "b_name": other.canonical_name, "suggestion": suggestion,
                                   "score": round(sc, 4)},
                dedupe=f"topic_relation:{a}|{b}", score=sc)


# ---- review cards ---------------------------------------------------------------------

GENERATED = ("template", "local_llm")


def card_id(entity_key: str, q: str, origin: str | None = None) -> str:
    """Cards written in an export are identified by their question. Generated cards (template,
    local model) have one slot per entity: their wording follows the interface language and the
    model, and a new wording must update the card, not start a second one with no history."""
    if origin in GENERATED:
        return sha256(entity_key + "\ngenerated")[:32]
    return sha256(entity_key + "\n" + q)[:32]


def upsert_card(g: Graph, entity_key: str, q: str, a: str, origin: str, priority: int = 0) -> None:
    cid = card_id(entity_key, q, origin)
    card = g.s.get(ReviewCard, cid)
    if card is None:
        g.s.add(ReviewCard(id=cid, entity_key=entity_key, q=q, a=a, origin=origin, priority=priority))
        g.s.flush()
    else:
        if origin in GENERATED:
            card.q, card.origin = q, origin
        card.a = a
        card.priority = max(card.priority, priority)


# ---- card identity across merges and rebuilds ------------------------------------------------

def _history(s, card: ReviewCard) -> int:
    from ..db.models import ReviewLog

    return s.execute(select(func.count()).select_from(ReviewLog).where(ReviewLog.card_id == card.id)).scalar_one()


def merge_cards(s, keep: ReviewCard, drop: ReviewCard) -> None:
    """One card for one question: keep the scheduling state of the one reviewed more, move the
    review history over, then delete the other."""
    from ..db.models import ReviewLog

    if keep.id == drop.id:
        return
    if _history(s, drop) > _history(s, keep):
        keep.state, keep.due, keep.introduced_at = drop.state, drop.due, drop.introduced_at
    keep.introduced_at = keep.introduced_at or drop.introduced_at
    keep.priority = max(keep.priority or 0, drop.priority or 0)
    keep.suspended = bool(keep.suspended and drop.suspended)
    s.execute(update(ReviewLog).where(ReviewLog.card_id == drop.id).values(card_id=keep.id))
    s.delete(drop)
    s.flush()


def rekey_card(s, card: ReviewCard, entity_key: str) -> ReviewCard:
    """Move a card to another entity (a merge) under the id it would have there."""
    from ..db.models import ReviewLog

    new_id = card_id(entity_key, card.q, card.origin)
    if new_id == card.id and card.entity_key == entity_key:
        return card
    target = s.get(ReviewCard, new_id)
    if card.entity_key != entity_key:
        _remember_move(s, card, new_id, target)
    if target is not None and target is not card:
        merge_cards(s, target, card)
        return target
    clone = ReviewCard(id=new_id, entity_key=entity_key, q=card.q, a=card.a, origin=card.origin,
                       priority=card.priority, state=card.state, due=card.due, introduced_at=card.introduced_at,
                       suspended=card.suspended)
    s.execute(update(ReviewLog).where(ReviewLog.card_id == card.id).values(card_id=new_id))
    s.delete(card)
    s.flush()
    s.add(clone)
    s.flush()
    return clone


MOVED_CARDS = "cards_moved"  # KV: id a card had before a merge -> what it was then, for when the merge is taken back
_LEARNED = ("state", "due", "introduced_at", "suspended")


def _learned(card: ReviewCard) -> dict[str, Any]:
    return {k: v.isoformat() if isinstance(v := getattr(card, k), datetime) else v for k in _LEARNED}


def _set_learned(card: ReviewCard, was: dict[str, Any]) -> None:
    for k in _LEARNED:
        setattr(card, k, datetime.fromisoformat(was[k]) if k in ("due", "introduced_at") and was[k] else was[k])


def _remember_move(s, card: ReviewCard, new_id: str, target: ReviewCard | None) -> None:
    """A rebuild writes the cards of a merged asset anew and moves them again: only the first move, or one
    of a card with a history, says something."""
    from ..db.models import ReviewLog

    row = s.get(KV, MOVED_CARDS)
    moved = dict(row.v or {}) if row is not None else {}
    logs = list(s.execute(select(ReviewLog.id).where(ReviewLog.card_id == card.id)).scalars())
    if card.id in moved and not logs:
        return
    moved[card.id] = {"key": card.entity_key, "q": card.q, "a": card.a, "origin": card.origin, "priority": card.priority or 0, "to": new_id,
                      "logs": logs, "last_log": s.scalar(select(func.max(ReviewLog.id))) or 0, "was": _learned(card), "there": _learned(target) if target is not None else None}
    if row is None:
        s.add(KV(k=MOVED_CARDS, v=moved))
    else:
        row.v = moved
    s.flush()


def _undo_moves(g: Graph, live: set[str]) -> int:
    """Cards of assets that are apart again after a merge was taken back: each goes home with its own
    reviews and its own schedule, and does not stay behind under the other asset."""
    from ..db.models import ReviewLog

    s = g.s
    row = s.get(KV, MOVED_CARDS)
    if row is None or not row.v:
        return 0
    left = dict(row.v)
    back = 0
    for old, m in row.v.items():
        if m["key"] not in live or g.resolve_key(m["key"]) != m["key"]:
            continue
        del left[old]
        there = s.get(ReviewCard, m["to"])
        home = s.get(ReviewCard, old)
        if home is None:
            home = ReviewCard(id=old, entity_key=m["key"], q=m["q"], a=m["a"], origin=m["origin"], priority=m["priority"])
            s.add(home)
            s.flush()
        if _history(s, home):  # reviewed since under its own name: that counts
            continue
        alone = m["there"] is None and there is not None  # it had no counterpart there: all of it moves back
        since = there is not None and s.scalar(select(func.count()).select_from(ReviewLog).where(ReviewLog.card_id == there.id, ReviewLog.id > m["last_log"]))
        _set_learned(home, _learned(there) if alone else m["was"])
        s.execute(update(ReviewLog).where(ReviewLog.card_id == there.id if alone else ReviewLog.id.in_(m["logs"])).values(card_id=old))
        if alone:
            s.delete(there)
        elif there is not None and not since and _learned(there) == m["was"]:  # it had taken over this one's schedule
            _set_learned(there, m["there"])
        back += 1
    row.v = left
    s.flush()
    return back


ORPHANED_CARDS = "cards_orphaned"  # KV: ids of the cards suspended because their entity was gone


def reconcile_cards(g: Graph) -> dict[str, int]:
    """After a rebuild: cards follow merges, duplicates (older ids, language switches) collapse
    into one, cards whose entity disappeared (e.g. an auto-merge under different thresholds) join
    a live card with the same question or are suspended until it is back (a withdrawal undone). Views
    of vanished keys are dropped and pending queue items whose entities are gone become obsolete."""
    from ..db.models import AccessLog, ReviewItem

    s = g.s
    live = set(s.execute(select(Entity.key)).scalars())
    out = {"rekeyed": _undo_moves(g, live), "merged": 0, "suspended": 0}
    by_q: dict[str, ReviewCard] = {}
    row = s.get(KV, ORPHANED_CARDS)
    waiting = set(row.v or []) if row is not None else set()
    cards = list(s.execute(select(ReviewCard).order_by(ReviewCard.id)).scalars())
    for c in cards:
        key = g.resolve_key(c.entity_key)
        if key in live and (key != c.entity_key or c.id != card_id(key, c.q, c.origin)):
            c = rekey_card(s, c, key)
            out["rekeyed"] += 1
        if c.entity_key in live:
            by_q.setdefault(c.q, c)
            if c.id in waiting:  # suspended here, not by the user
                waiting.discard(c.id)
                c.suspended = False
    for c in list(s.execute(select(ReviewCard).order_by(ReviewCard.id)).scalars()):
        if c.entity_key in live:
            continue
        sibling = by_q.get(c.q)
        if sibling is not None and sibling.id != c.id:
            merge_cards(s, sibling, c)
            out["merged"] += 1
        elif not c.suspended:
            c.suspended = True
            waiting.add(c.id)
            out["suspended"] += 1
    if waiting or row is not None:
        if row is None:
            s.add(KV(k=ORPHANED_CARDS, v=sorted(waiting)))
        else:
            row.v = sorted(waiting)
    for row in s.execute(select(AccessLog)).scalars().all():
        if g.resolve_key(row.entity_key) not in live:
            s.delete(row)
    for it in s.execute(select(ReviewItem).where(ReviewItem.status == "pending")).scalars():
        keys = [it.payload.get(k) for k in ("a", "b", "key", "topic") if isinstance(it.payload.get(k), str)]
        if keys and any(g.resolve_key(k) not in live for k in keys):
            it.status, it.resolved_at = "obsolete", utcnow()
    s.flush()
    return out


PENDING_CARDS = "cards_pending"  # KV: [asset key, work key] pairs whose model card the make_cards job owes


def _make_cards(g: Graph, doc: Document, work: Entity, assets: list[Entity], lookup, dropped=lambda ref: False) -> None:
    """Cards the export wrote, then one per remaining asset."""
    covered: set[str] = set()
    for rc in doc.review_cards:
        target = lookup(rc.about, ("method", "dataset", "idea", "claim", "observation", "topic")) if rc.about else None
        if target is None and rc.about and dropped(rc.about):
            continue  # about a fabricated accession that was not stored: no card about the paper instead
        target = target or work
        covered.add(target.key)
        upsert_card(g, target.key, rc.q, rc.a, "rxf", priority=10 if target.attrs.get("origin") == "user" else 0)
    _generate_cards(g, work, [e for e in assets if e.key not in covered])


def export_assets(g: Graph, ex: Extraction) -> list[Entity]:
    """The assets one export brought, as they are now."""
    keys = [k for path, k in ((ex.meta or {}).get("item_keys") or {}).items() if k and not path.startswith("topics")]
    found = [e for k in keys if (e := g.by_key(k)) is not None and e.status != "rejected"]
    return list({e.id: e for e in found}.values())


def fill_cards(g: Graph, ex: Extraction) -> bool:
    """One card for each asset of this export that has none, on the user's word."""
    work = g.by_key(ex.work_key or "")
    assets = export_assets(g, ex)
    have = set(g.s.execute(select(ReviewCard.entity_key).where(ReviewCard.entity_key.in_([e.key for e in assets]),
                                                              ReviewCard.origin == "rxf")).scalars())
    if work is None:
        return False
    return _generate_cards(g, work, [e for e in assets if e.key not in have]) > 0


def _generate_cards(g: Graph, work: Entity, assets: list[Entity]) -> int:
    """A remembered model answer, else a template now and the model later (the ``make_cards`` job), so
    an import never waits on it. Returns how many assets have or will have one."""
    made: set[str] = set()
    deferred: list[list[str]] = []
    ask = can_ask()
    for e in assets:
        if e.type in ("claim", "observation") or (e.attrs or {}).get("no_cards"):
            continue
        prio = _card_priority(e)
        qa = cached(g.s, "make_card", _card_context(e, work))
        if qa:
            upsert_card(g, e.key, qa[0], qa[1], "local_llm", priority=prio)
            made.add(e.key)
            continue
        qa = template_card(e, work)
        if qa:
            upsert_card(g, e.key, qa[0], qa[1], "template", priority=prio)
        if qa or ask:
            made.add(e.key)
        if ask:
            deferred.append([e.key, work.key])
    if deferred:
        from .. import jobs

        _set_pending_cards(g.s, _pending_cards(g.s) + [d for d in deferred if d not in _pending_cards(g.s)])
        jobs.enqueue(g.s, "make_cards", {})
    return len(made)


def _card_priority(e: Entity) -> int:
    return 10 if (e.attrs or {}).get("origin") == "user" else 0  # your ideas first, whoever wrote the card


def _pending_cards(s) -> list[list[str]]:
    row = s.get(KV, PENDING_CARDS)
    return [list(x) for x in (row.v or [])] if row is not None else []


def _set_pending_cards(s, pairs: list[list[str]]) -> None:
    row = s.get(KV, PENDING_CARDS)
    if row is None:
        s.add(KV(k=PENDING_CARDS, v=pairs))
    else:
        row.v = pairs  # a new list: JSON columns only notice reassignment
    s.flush()


def make_pending_cards(s, limit: int = 500) -> dict[str, Any]:
    """The ``make_cards`` job: ask the model for the cards imports deferred, newest last. Each answer
    replaces the asset's template card (same generated slot) and is remembered, so a rebuild finds
    it in the cache. A declined asset keeps its template. With no model backend the list waits."""
    from .. import jobs

    from .evidence_index import refresh_cards

    pairs = _pending_cards(s)
    if not pairs:
        return {"made": 0, "declined": 0, "left": 0}
    if not can_ask():
        return {"skipped": "no model backend", "left": len(pairs)}
    g = Graph(s)
    total, made, declined = len(pairs), 0, 0
    batch = pairs[:limit]
    for i, (key, wkey) in enumerate(batch, 1):
        e, w = g.by_key(key), g.by_key(wkey)
        if e is not None and w is not None and not (e.attrs or {}).get("no_cards"):
            qa = judged(s, "make_card", _card_context(e, w))
            if qa:
                upsert_card(g, e.key, qa[0], qa[1], "local_llm", priority=_card_priority(e))
                refresh_cards(g, [e.key])
                made += 1
            else:
                declined += 1
        if i % 10 == 0 or i == len(batch):  # each answer was paid for: keep it even if a later one fails
            _set_pending_cards(s, [x for x in _pending_cards(s) if x not in batch[:i]])
            s.commit()
            jobs.set_progress(jobs.CURRENT_JOB.get(), {"done": i, "total": total})
    left = len(_pending_cards(s))
    if left:
        jobs.enqueue(s, "make_cards", {})
    return {"made": made, "declined": declined, "left": left}


def _card_context(e: Entity, work: Entity) -> str:
    from .graph import entity_text

    return f"{entity_text(e)}\n(source: {work.canonical_name})"


def template_card(e: Entity, work: Entity) -> tuple[str, str] | None:
    a = e.attrs or {}
    title = work.canonical_name
    if e.type == "dataset" and e.external_id:
        ans = " / ".join(str(a[k]) for k in ("organism", "modality", "tissue") if a.get(k))
        return (_("card.dataset_q", accession=e.external_id), ans or e.canonical_name) if ans else None
    if e.type == "method" and a.get("io"):
        return _("card.method_q", io=a["io"], title=title), e.canonical_name
    if e.type == "idea":
        # the question needs a cue beyond the paper's title, or every idea of a paper gets the
        # same question with the answer in the card's header
        to = (a.get("transfer") or {}).get("to")
        if to:
            return _("card.idea_transfer_q", title=title, to=to), e.canonical_name
        links = a.get("link_names") or []
        if links:
            return _("card.linked_idea_q", items=" ↔ ".join(x[:80] for x in links[:3])), e.canonical_name
        if a.get("origin") == "user":
            return _("card.user_idea_q", title=title), e.canonical_name
        return None
    return None


# ---- OpenAlex (T0) -----------------------------------------------------------------------

def materialize_openalex(g: Graph, ex: Extraction) -> Entity:
    with g.at(ex.created_at):
        return _materialize_openalex(g, ex)


def _materialize_openalex(g: Graph, ex: Extraction) -> Entity:
    o = ex.output
    work = resolve_work(g, openalex_id=o["id"], doi=o.get("doi"), title=o.get("title") or o["id"],
                        year=o.get("year"))
    w = g.s.get(Work, work.id)
    w.year = o.get("year") or w.year
    g.update_attrs(work, abstract=o.get("abstract"), venue=o.get("venue"), authors=o.get("authors"),
                   oa_url=o.get("oa_url"), openalex_type=o.get("type"))
    g.reindex(work)
    return work


def link_citations(g: Graph, only_work_ids: set[int] | None = None) -> int:
    """cites edges among works in the library, from stored OpenAlex reference lists. With
    ``only_work_ids`` (one ingest) only those papers' own reference lists and the records that
    cite them are read (a JSON query), not every OpenAlex record in the library."""
    by_oa = {w.openalex_id: w.entity_id for w in g.s.execute(select(Work).where(Work.openalex_id.isnot(None))).scalars()}
    n = 0
    if only_work_ids:
        oa_ids = [oid for oid, wid in by_oa.items() if wid in only_work_ids]
        keys = {g.by_id(w).key for w in only_work_ids if g.by_id(w) is not None}
        rows = list(g.s.execute(select(Extraction).where(Extraction.kind == "openalex", Extraction.is_current,
                                                         Extraction.work_key.in_(keys))).scalars())
        if oa_ids and g.s.get_bind().dialect.name == "sqlite":
            from sqlalchemy import text as sql

            marks = ",".join(f":o{i}" for i in range(len(oa_ids)))
            ids = g.s.execute(sql(
                "select distinct e.id from extraction e, json_each(e.output, '$.referenced_works') r "
                f"where e.kind = 'openalex' and e.is_current and r.value in ({marks})"),
                {f"o{i}": o for i, o in enumerate(oa_ids)}).scalars().all()
            seen = {x.id for x in rows}
            rows += [x for x in g.s.execute(select(Extraction).where(Extraction.id.in_(ids))).scalars() if x.id not in seen]
        elif oa_ids:  # other dialects: the full scan, as before
            rows = list(g.s.execute(select(Extraction).where(Extraction.kind == "openalex", Extraction.is_current)).scalars())
    else:
        rows = list(g.s.execute(select(Extraction).where(Extraction.kind == "openalex", Extraction.is_current)).scalars())
    for ex in rows:
        src_id = by_oa.get(ex.output.get("id"))
        if src_id is None:
            continue
        for ref in ex.output.get("referenced_works", []):
            dst_id = by_oa.get(ref)
            if dst_id is None or (only_work_ids and src_id not in only_work_ids and dst_id not in only_work_ids):
                continue
            src, dst = g.by_id(src_id), g.by_id(dst_id)
            if g.upsert_edge(src, dst, "cites", extraction_id=ex.id) is not None:
                n += 1
    return n


# ---- retro-tagging results accepted by the local model ------------------------------

def materialize_retro(g: Graph, ex: Extraction) -> None:
    topic = g.by_key(ex.output["topic"])
    if topic is None:
        return
    with g.at(ex.created_at):
        for a in ex.output.get("assignments", []):
            e = g.by_key(a["key"])
            if e is not None:
                g.upsert_edge(e, topic, a["relation"], confidence=a["confidence"], extraction_id=ex.id,
                              attrs={"via": "retro_tag"})


# ---- topics ----------------------------------------------------------------------------------

def promote_topics(g: Graph, only: list[Entity] | None = None) -> int:
    """candidate -> active once linked to >= N works (confirmed topics are already active). One
    GROUP BY over the candidates (or only the given ones, after a single ingest)."""
    from sqlalchemy.orm import aliased

    need = get_settings().thresholds.topic_promote_works
    W = aliased(Entity)
    q = (select(Entity, func.count(func.distinct(Edge.src)).label("works"))
         .join(Edge, Edge.dst == Entity.id).join(W, W.id == Edge.src)
         .where(Entity.type == "topic", Entity.status == "candidate", Edge.type.in_(("about", "applicable_to")),
                Edge.status != "rejected", W.type == "work")
         .group_by(Entity.id).having(func.count(func.distinct(Edge.src)) >= need))
    if only is not None:
        ids = [t.id for t in only if t.status == "candidate"]
        if not ids:
            return 0
        q = q.where(Entity.id.in_(ids))
    n = 0
    for t, _works in g.s.execute(q).all():
        t.status = "active"
        n += 1
    return n


def materialize(g: Graph, ex: Extraction) -> Any:
    if ex.kind == "rxf":
        return materialize_rxf(g, ex)
    if ex.kind == "openalex":
        return materialize_openalex(g, ex)
    if ex.kind == "retro_tag":
        return materialize_retro(g, ex)
    raise ValueError(f"unknown extraction kind {ex.kind}")
