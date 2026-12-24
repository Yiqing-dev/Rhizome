# SPDX-License-Identifier: Apache-2.0
"""What a relation between two papers' findings may connect, and what has to be known for it to count.

A relation is one edge with a list of *bases* in ``attrs["bases"]``: each base is what the user agreed to
at one time, with the words on both sides, the conditions, the counter-evidence, how strong it is
(``shown``, ``potential``, ``tentative``) and who proposed it. More evidence for the same relation is
another base; nothing replaces an earlier one. That the user agreed says the link is worth having. It
does not make a hypothesis stronger than it was."""

from __future__ import annotations

from typing import Any

from ..db.models import ASSET_TYPES, RELATION_TYPES, SYMMETRIC_RELATIONS, Edge, Entity
from ..text import norm, sha256

STRENGTH = ("shown", "potential", "tentative")  # a result there is, one that could be had, a hypothesis
DEPENDENCY = ("hard", "usual")  # cannot do without it; usually used together

# type -> (what may be the start, what may be the end); "same": both of one type
ENDPOINTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "solves": (("method", "idea"), ("concept", "work")),
    "validates": (("dataset", "work"), ("method", "claim")),
    "complements": (ASSET_TYPES, ASSET_TYPES),
    "shares_assumption": (("method", "claim"), ("method", "claim")),
    "violates_assumption": (("dataset", "observation"), ("method", "claim")),
    "alternative_to": (("method", "idea"), ("same",)),
    "generalizes": (("method", "claim"), ("same",)),
    "inspired_by": (("idea", "method"), (*ASSET_TYPES, "work")),
    "requires": (("method", "idea"), ("dataset", "method", "concept")),
    "explains": (("claim", "idea"), ("observation", "claim")),
}
BASIS_FIELDS = ("rationale", "conditions", "counterevidence", "status_of_evidence", "dependency", "generated_by", "model",
                "prompt_version", "reviewed_by", "score")
REF_FIELDS = ("key", "work", "rxf", "path", "field", "text", "chunk_key", "locator")


class RelationError(ValueError):
    pass


def legal(etype: str, src: Entity, dst: Entity) -> bool:
    start, end = ENDPOINTS[etype]
    if src.id == dst.id or src.type not in start or not (dst.type in end or end == ("same",) and dst.type == src.type):
        return False
    return dst.type != "concept" or etype != "solves" or (dst.attrs or {}).get("axis") == "problem"


def options(a: Entity, b: Entity) -> list[dict[str, str]]:
    """Every relation the two could have, with its direction."""
    out = []
    for t in RELATION_TYPES:
        for src, dst in ((a, b), (b, a)) if t not in SYMMETRIC_RELATIONS else (orient(t, a, b),):
            if legal(t, src, dst):
                out.append({"type": t, "src": src.key, "dst": dst.key})
    return out


def orient(etype: str, src: Entity, dst: Entity) -> tuple[Entity, Entity]:
    """A relation without a direction is stored one way only, whoever names it first."""
    return (dst, src) if etype in SYMMETRIC_RELATIONS and dst.key < src.key else (src, dst)


def ref_id(ref: dict[str, Any]) -> str:
    """The same words of the same paper are the same evidence, wherever they are kept now."""
    return sha256("\n".join([str(ref.get("rxf") or ref.get("work") or ""), str(ref.get("field") or ""), norm(str(ref.get("text") or ref.get("path") or ""))]))[:24]


def evidence_ids(basis: dict[str, Any]) -> set[str]:
    return {ref_id(r) for side in ("source_refs", "target_refs") for r in basis.get(side) or []}


def clean(etype: str, src: Entity, dst: Entity, basis: dict[str, Any]) -> dict[str, Any]:
    """The basis as it is kept, or RelationError with what is wrong or missing."""
    if src.id == dst.id:
        raise RelationError("cannot link an entity to itself")
    if not legal(etype, src, dst):
        start, end = ENDPOINTS[etype]
        raise RelationError(f"{etype} goes from {' / '.join(start)} to {'the same type' if end == ('same',) else ' / '.join(end)}"
                            f"{' (a concept of the axis problem)' if etype == 'solves' else ''}, not from {src.type} to {dst.type}")
    out: dict[str, Any] = {}
    for side in ("source_refs", "target_refs"):
        refs = basis.get(side) or []
        if not isinstance(refs, list) or not all(isinstance(r, dict) for r in refs):
            raise RelationError(f"{side} must be a list of places")
        out[side] = [{k: r[k] for k in REF_FIELDS if r.get(k) not in (None, "", {})} for r in refs]
    for k in BASIS_FIELDS:
        v = basis.get(k)
        if v not in (None, "", []):
            out[k] = " ".join(v.split()) if isinstance(v, str) and k in ("rationale", "conditions", "counterevidence") else v
    if not out.get("rationale"):
        raise RelationError(f"{etype}: say what it rests on (rationale)")
    strength = out.setdefault("status_of_evidence", "potential" if etype == "validates" else "tentative")
    if strength not in STRENGTH:
        raise RelationError(f"status_of_evidence must be {' | '.join(STRENGTH)}")
    if etype == "solves" and dst.type == "work" and not any(r.get("rxf") and str(r.get("path", "")).startswith("issues[") for r in out["target_refs"]):
        raise RelationError("solves: name the open point of the paper (target_refs with rxf and path issues[n])")
    if etype == "inspired_by" and not any(r.get("text") for r in out["source_refs"]):
        raise RelationError("inspired_by: quote where it says so (source_refs with text); being alike is no proof of influence")
    if etype == "requires" and out.setdefault("dependency", "usual") not in DEPENDENCY:
        raise RelationError(f"dependency must be {' | '.join(DEPENDENCY)}")
    if etype != "requires":
        out.pop("dependency", None)
    out["id"] = sha256("\n".join(sorted(evidence_ids(out)) or [norm(out["rationale"])]))[:24]
    return out


def add_basis(ed: Edge, basis: dict[str, Any]) -> bool:
    """Keep one more base; the same evidence again changes nothing."""
    have = list((ed.attrs or {}).get("bases") or [])
    if any(b.get("id") == basis.get("id") for b in have):
        return False
    ed.attrs = {**(ed.attrs or {}), "bases": [*have, basis]}
    return True


def flip(basis: dict[str, Any]) -> dict[str, Any]:
    return {**basis, "source_refs": basis.get("target_refs") or [], "target_refs": basis.get("source_refs") or []}
