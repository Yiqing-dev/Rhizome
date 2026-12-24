# SPDX-License-Identifier: Apache-2.0
"""Entries added to a paper after its export: a point of a reading the user settled, or what reading a
passage again brought up.

They come in like every export, as an RXF file (version 2, light) kept in raw/, marked
``scope: supplement`` in its record. It adds its own items and nothing else: the paper's summary,
depth, topics and review cards stay those of its exports. Withdrawing one takes exactly its items away."""

from __future__ import annotations

import uuid
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import Entity, Extraction, Work, utcnow
from .ingest import IngestResult, ingest_text

SCOPE = "supplement"
LISTS = ("claims", "observations", "issues")
ASSETS = ("datasets", "methods", "ideas")


def is_supplement(ex: Extraction) -> bool:
    return (ex.meta or {}).get("scope") == SCOPE


def paper_block(s: Session, work: Entity) -> dict[str, Any]:
    """The paper as its export names it, so that both mean the same work."""
    for ex in s.execute(select(Extraction).where(Extraction.work_key == work.key, Extraction.kind == "rxf")
                        .order_by(Extraction.is_current.desc(), Extraction.id.desc())).scalars():
        if not is_supplement(ex):
            p = (ex.output or {}).get("paper") or {}
            return {k: p[k] for k in ("doi", "title", "year") if p.get(k)}
    w = s.get(Work, work.id)
    return {"title": work.canonical_name, **({"doi": w.dois[0]} if w and w.dois else {}), **({"year": w.year} if w and w.year else {})}


def add(s: Session, work: Entity, items: dict[str, list[dict[str, Any]]], *, language: str, prompt_version: str | None,
        source: dict[str, Any]) -> IngestResult:
    """``items``: lists of version 2 items under claims, observations, issues, datasets, methods and ideas.
    ``source`` says where they come from (the run, the question they settle, the plan) and is kept."""
    unknown = [k for k in items if k not in (*LISTS, *ASSETS)]
    if unknown or not any(items.values()):
        raise ValueError(f"nothing to add, or no list of entries: {', '.join(unknown)}")
    doc: dict[str, Any] = {
        "rxf_version": 2, "id": f"supplement-{uuid.uuid4().hex[:12]}", "exported_at": utcnow().isoformat(timespec="seconds"),
        "language": language, **({"prompt_version": prompt_version} if prompt_version else {}), "depth": "light",
        "paper": paper_block(s, work), **{k: items[k] for k in LISTS if items.get(k)},
    }
    assets = {k: items[k] for k in ASSETS if items.get(k)}
    if assets:
        doc["assets"] = assets
    text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    return ingest_text(s, text, f"{doc['id']}.yaml", recall=False, infer=False, openalex_record=None,
                       extra={"scope": SCOPE, "to": work.key, "source": source})
