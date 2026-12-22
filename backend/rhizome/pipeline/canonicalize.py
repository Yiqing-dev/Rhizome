# SPDX-License-Identifier: Apache-2.0
"""Entity canonicalisation.

Anchored entities (Work, Dataset with accession, Method with repo, Organism, Modality) align by
external ID. Free concepts (Topic, Idea, Claim, Method without repo, Dataset without accession)
go through: exact alias -> vector top-5 -> reranker -> thresholds
(>= merge_auto: merge; [merge_review, merge_auto): new entity + review item; below: new entity).
Claims are read by the contradiction model when it is enabled, in both directions, and it must be
sure both ways: each entails the other = same; contradiction both ways -> review queue, never
auto-written; one-way entailment = support for the more general claim. What stays unclear but close
is a question for the user, and a pair the user has decided is never asked about again.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any

import numpy as np
import yaml

from ..config import get_settings
from ..db.models import Entity
from ..external.organisms import SCIENTIFIC
from ..ml import get_nli
from ..ml.base import CONTRADICTS, ENTAILS
from ..text import norm, sha256
from .graph import Graph, embed_texts, entity_text, knn, nli_both_ways, rerank


@dataclass
class Resolution:
    entity: Entity
    created: bool
    score: float | None = None  # best similarity to an existing entity when created


def free_key(etype: str, name: str) -> str:
    n = norm(name)
    if etype in ("idea", "claim") or len(n) > 120:
        return f"{etype}:{sha256(n)[:20]}"
    return f"{etype}:{n}"


def is_user(e: Entity | None) -> bool:
    return bool(e is not None and (e.attrs or {}).get("origin") == "user")


def resolve_free(g: Graph, etype: str, name: str, *, attrs: dict[str, Any] | None = None,
                 status: str = "active", aliases: tuple[str, ...] = (), auto_merge: bool = True,
                 origin: str | None = None) -> Resolution:
    """``auto_merge=False``: even a very close neighbour only produces a merge *review* item (used
    for claims without NLI, where similar wording can still mean the opposite). ``origin``
    ("user" | "model"): a user's idea and a model's are never merged automatically either, so the
    user's wording is not silently replaced (and a model's idea not silently relabelled as theirs)."""
    th = get_settings().thresholds
    hit = g.by_alias(etype, name)
    if hit is None:
        for a in aliases:
            hit = g.by_alias(etype, a)
            if hit:
                g.add_alias(hit, name)  # found through one of its other names: this one joins them
                break
    if hit is not None:
        for a in aliases:
            g.add_alias(hit, a)
        g.fill_attrs(hit, attrs)
        return Resolution(hit, False, 1.0)
    key = free_key(etype, name)
    existing = g.by_key(key)  # may follow a human merge redirect
    if existing is not None:
        g.add_alias(existing, name, source="redirect" if existing.key != key else "extraction")
        g.fill_attrs(existing, attrs)
        return Resolution(existing, False, 1.0)
    if g.pinned_by_decision(key):  # the other side of a human merge comes later in this rebuild
        return Resolution(g.create(etype, key, name, status=status, attrs=attrs, aliases=aliases), True, None)

    probe = Entity(type=etype, key=key, canonical_name=name, attrs=attrs or {})
    probe_text = entity_text(probe)
    qvec = embed_texts(g.s, [probe_text])[0]
    neighbours = knn(g.s, qvec, types=[etype], k=5)
    best: tuple[Entity, float] | None = None
    if neighbours:
        cands = [g.by_id(i) for i, _ in neighbours]
        cands = [c for c in cands if c is not None]
        scores = rerank(g.s, probe_text, [entity_text(c) for c in cands])
        j = max(range(len(cands)), key=lambda i: scores[i])
        best = (cands[j], scores[j])
    if (best is None or best[1] < th.merge_review) and etype in ACRONYM_TYPES:
        # the default (lexical) models never see that "GRN inference" and "gene regulatory network
        # inference" are one topic: an initials match is at least a question for the user
        hit = acronym_match(g, etype, name)
        if hit is not None and (best is None or hit.id != best[0].id):
            best = (hit, th.merge_review)
    cross_origin = best is not None and origin is not None and is_user(best[0]) != (origin == "user")
    if best and best[1] >= th.merge_auto and auto_merge and not cross_origin:
        g.add_alias(best[0], name, source="auto-merge")
        for a in aliases:
            g.add_alias(best[0], a)
        g.fill_attrs(best[0], attrs)
        return Resolution(best[0], False, best[1])

    e = g.create(etype, key, name, status=status, attrs=attrs, aliases=aliases)
    if best and best[1] >= th.merge_review and frozenset((e.key, best[0].key)) not in g.distinct_pairs():
        ask_same(g, e, best[0], best[1])
    return Resolution(e, True, best[1] if best else None)


def ask_same(g: Graph, e: Entity, other: Entity, score: float) -> None:
    """Queue the question whether two entities are one."""
    a, b = sorted([e.key, other.key])
    g.queue("merge", {"type": e.type, "a": e.key, "b": other.key, "a_name": e.canonical_name,
                      "b_name": other.canonical_name, "score": round(score, 4)},
            dedupe=f"merge:{a}|{b}", score=score)


ACRONYM_TYPES = ("topic", "method", "dataset")
_STOP = {"of", "and", "the", "for", "in", "on", "a", "an", "to", "by", "with", "via", "from"}
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def _content_words(text: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(text) if w.lower() not in _STOP]


def acronym_expands(short: str, long: str) -> bool:
    """'GRN inference' / 'GRN' is 'gene regulatory network inference' / 'gene regulatory network':
    the short form's first token is the initials of the long form's first words and any further
    tokens repeat the remaining words."""
    st = _content_words(short)
    lt = _content_words(long)
    if not st or len(lt) < 3 or len(st) >= len(lt):
        return False
    head, rest = st[0], st[1:]
    k = len(head)
    if k < 2 or k > len(lt) or k < len(lt) - len(rest):
        return False
    return "".join(w[0] for w in lt[:k]) == head and lt[k:] == rest


def acronym_match(g: Graph, etype: str, name: str) -> Entity | None:
    """An existing entity of the type whose alias is an acronym form of ``name``, or whose alias
    ``name`` abbreviates. Both lookups are bounded by the alias's first letter and length."""
    from sqlalchemy import func, select

    from ..db.models import EntityAlias

    n = norm(name)
    if not n or not n[0].isalpha():
        return None
    long_form = len(_content_words(name)) >= 3
    q = (select(EntityAlias.alias, Entity).join(Entity, Entity.id == EntityAlias.entity_id)
         .where(Entity.type == etype, EntityAlias.norm.like(f"{n[0]}%")))
    q = q.where(func.length(EntityAlias.norm) <= len(n) - 4) if long_form else q.where(func.length(EntityAlias.norm) >= len(n) + 4)
    for alias, e in g.s.execute(q.limit(2000)).all():
        if (acronym_expands(alias, name) if long_form else acronym_expands(name, alias)):
            return e
    return None


# ---- claims -------------------------------------------------------------------------

@dataclass
class ClaimResolution:
    entity: Entity
    created: bool
    also_supports: list[Entity]
    contradicts: list[tuple[Entity, float]]


_NEGATIONS = {"not", "no", "never", "none", "cannot", "without", "fails", "fail", "neither", "nor"}
# Chinese has no spaces: match negation words leftmost-longest, after removing words that only
# look negative (不同 "different", 无监督 "unsupervised", 非常 "very", ...).
_ZH_NEG = re.compile(r"并非|并不|并未|没有|不是|不能|不会|不再|未能|未曾|无法|从未|从不|毫无|不|没|未|无|非|勿")
_ZH_NOT_NEG = ("不同", "不仅", "不断", "不久", "不少", "不同于", "不论", "不管", "无论", "无监督", "无标记",
               "无偏", "非常", "非编码", "非线性", "非参数", "非模式", "非洲", "未来", "无线", "不对称")
# opposite directions that keep almost the same wording (and so the same embedding)
_ANTONYMS = [("increase", "decrease"), ("increases", "decreases"), ("increased", "decreased"),
             ("higher", "lower"), ("up-regulates", "down-regulates"), ("upregulates", "downregulates"),
             ("upregulated", "downregulated"), ("activates", "represses"), ("activates", "inhibits"),
             ("promotes", "inhibits"), ("promotes", "suppresses"), ("enhances", "reduces"),
             ("precede", "follow"), ("precedes", "follows"), ("before", "after"), ("positive", "negative"),
             ("gain", "loss"), ("more", "less"),
             ("增加", "减少"), ("升高", "降低"), ("上调", "下调"), ("促进", "抑制"), ("激活", "抑制"),
             ("先于", "晚于"), ("早于", "晚于"), ("高于", "低于"), ("正相关", "负相关"), ("增强", "减弱")]


def _negated(text: str) -> bool:
    from ..text import tokens

    t = tokens(text.replace("n't", " not"))
    en = sum(1 for x in t if x in _NEGATIONS)
    zh_text = text
    for w in _ZH_NOT_NEG:
        zh_text = zh_text.replace(w, " ")
    return (en + len(_ZH_NEG.findall(zh_text))) % 2 == 1


def _words(text: str) -> set[str]:
    from ..text import tokens

    return set(tokens(text.lower()))


def _has(text: str, words: set[str], w: str) -> bool:
    return w in words if w.isascii() else w in text


def opposite_polarity(a: str, b: str) -> bool:
    """Near-identical claims that likely say the opposite: negation parity differs, or one uses a
    direction word whose antonym the other uses."""
    if _negated(a) != _negated(b):
        return True
    wa, wb = _words(a), _words(b)
    for x, y in _ANTONYMS:
        ax, ay, bx, by = _has(a, wa, x), _has(a, wa, y), _has(b, wb, x), _has(b, wb, y)
        if (ax and not ay and by and not bx) or (ay and not ax and bx and not by):
            return True
    return False


def resolve_claim(g: Graph, text: str, attrs: dict[str, Any]) -> ClaimResolution:
    nli = get_nli()
    if nli is None:
        # Fallback without NLI: a near-identical claim with opposite polarity is a contradiction
        # candidate (review queue), never a merge candidate; other close claims are never merged
        # automatically either (similar wording can still mean something else), only queued.
        th = get_settings().thresholds
        if g.by_alias("claim", text) is None:
            qvec = embed_texts(g.s, [text])[0]
            cands = [g.by_id(i) for i, _ in knn(g.s, qvec, types=["claim"], k=5)]
            decided = g.distinct_pairs()
            cands = [c for c in cands if c is not None and opposite_polarity(c.canonical_name, text)
                     and frozenset((free_key("claim", text), c.key)) not in decided]
            if cands:
                scores = rerank(g.s, text, [c.canonical_name for c in cands])
                flagged = [(c, sc) for c, sc in zip(cands, scores) if sc >= th.merge_review]
                if flagged:
                    e = g.by_key(free_key("claim", text)) or g.create("claim", free_key("claim", text), text,
                                                                      attrs=attrs)
                    return ClaimResolution(e, True, [], flagged)
        r = resolve_free(g, "claim", text, attrs=attrs, auto_merge=False)
        return ClaimResolution(r.entity, r.created, [], [])
    key = free_key("claim", text)
    hit = g.by_alias("claim", text) or g.by_key(key)
    if hit:
        return ClaimResolution(hit, False, [], [])
    if g.pinned_by_decision(key):
        return ClaimResolution(g.create("claim", key, text, attrs=attrs), True, [], [])
    th = get_settings().thresholds
    qvec = embed_texts(g.s, [text])[0]
    cands = [c for c in (g.by_id(i) for i, _ in knn(g.s, qvec, types=["claim"], k=5)) if c is not None]
    names = [c.canonical_name for c in cands]
    fwd, bwd = nli_both_ways(g.s, nli, text, names)
    same = np.minimum(fwd[:, ENTAILS], bwd[:, ENTAILS])
    against = np.minimum(fwd[:, CONTRADICTS], bwd[:, CONTRADICTS])
    decided, opposed = g.distinct_pairs(), g.contradict_pairs()
    undecided = [i for i, c in enumerate(cands) if frozenset((key, c.key)) not in decided]
    if undecided:
        j = max(undecided, key=lambda i: same[i])
        if same[j] >= th.claim_same:
            g.add_alias(cands[j], text, source="nli-merge")
            return ClaimResolution(cands[j], False, [], [])
    e = g.create("claim", key, text, attrs=attrs)
    contradicts = [(cands[i], float(against[i])) for i in undecided if against[i] >= th.claim_contradicts
                   and _related(g, text, names[i], th.claim_related)]
    supports = [c for i, c in enumerate(cands) if fwd[i, ENTAILS] >= th.claim_supports
                and frozenset((key, c.key)) not in opposed]
    # close but not settled: similar wording, or a yes both ways that is not sure enough
    unclear = [i for i in undecided if against[i] < th.claim_contradicts]
    if unclear:
        close = rerank(g.s, text, [names[i] for i in unclear])
        score = {i: max(sc, float(same[i])) for i, sc in zip(unclear, close)
                 if sc >= th.merge_review or (fwd[i].argmax() == ENTAILS and bwd[i].argmax() == ENTAILS)}
        if score:
            j = max(score, key=lambda i: score[i])
            ask_same(g, e, cands[j], score[j])
    return ClaimResolution(e, True, supports, contradicts)


def _related(g: Graph, a: str, b: str, bar: float) -> bool:
    return bar <= 0 or rerank(g.s, a, [b])[0] >= bar or rerank(g.s, b, [a])[0] >= bar


def link_contradiction(g: Graph, a: Entity, b: Entity, work: Entity | None = None) -> int:
    """Two claims contradict each other: every paper that states one of them speaks against the
    other, with the evidence it gave (``work``: only that paper). Returns the links in place."""
    from sqlalchemy import select

    from ..db.models import Edge

    n = 0
    for claim, other in ((a, b), (b, a)):
        q = select(Edge).where(Edge.dst == claim.id, Edge.type == "supports", Edge.status != "rejected")
        for ed in g.s.execute(q.where(Edge.src == work.id) if work is not None else q).scalars().all():
            paper = g.by_id(ed.src)
            if paper is None or paper.type != "work" or (ed.attrs or {}).get("via"):
                continue  # inferred support is not the paper's own statement
            own = g.edge(paper, other, "supports")
            if own is not None and own.status != "rejected" and not (own.attrs or {}).get("via"):
                continue  # it states both (e.g. for two conditions)
            attrs = {k: v for k, v in (ed.attrs or {}).items() if k in g.EDGE_RECORD_KEYS}
            g.upsert_edge(paper, other, "contradicts", evidence=ed.evidence, extraction_id=ed.extraction_id,
                          confidence=ed.confidence, attrs={**attrs, "via": "contradiction"}, status="confirmed")
            n += 1
    return n


# ---- anchored -----------------------------------------------------------------------

@lru_cache(maxsize=1)
def _modalities() -> list[dict]:
    return yaml.safe_load(resources.files("rhizome").joinpath("data", "modalities.yaml").read_text("utf-8"))


def resolve_modality(g: Graph, name: str) -> Entity:
    hit = g.by_alias("modality", name)
    if hit:
        return hit
    n = norm(name)
    for m in _modalities():
        names = [m["name"], *(m.get("aliases") or [])]
        if n in {norm(x) for x in names}:
            key = f"modality:{norm(m['name'])}"
            e = g.by_key(key) or g.create("modality", key, m["name"], external_id=m.get("edam") or None,
                                          aliases=tuple(names[1:]), embed=False)
            g.add_alias(e, name)
            return e
    return g.by_key(f"modality:{n}") or g.create("modality", f"modality:{n}", name.strip(), embed=False)


def resolve_organism(g: Graph, name: str, taxa: dict[str, str] | None = None) -> Entity:
    """Never goes online: the taxid comes from the extraction (resolved at ingest), the built-in
    table, or what the library knew before a rebuild (older extractions without taxa)."""
    from ..external.organisms import lookup_builtin

    hit = g.by_alias("organism", name)
    if hit:
        return hit
    tid = (taxa or {}).get(name)
    if not (tid and tid.isdigit()):
        tid = lookup_builtin(name) or g.taxa_fallback.get(norm(name))
    if tid:
        key = f"organism:taxon:{tid}"
        e = g.by_key(key)
        if e is None:
            e = g.create("organism", key, SCIENTIFIC.get(tid, name.strip()), external_id=f"taxon:{tid}", embed=False)
        g.add_alias(e, name)
        return e
    n = norm(name)
    return g.by_key(f"organism:{n}") or g.create("organism", f"organism:{n}", name.strip(), embed=False)
