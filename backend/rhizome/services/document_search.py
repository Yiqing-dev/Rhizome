# SPDX-License-Identifier: Apache-2.0
"""One passage or statement in full, with where it stands and what comes before and after it. Lists
only carry a snippet; this is what opens when a hit is clicked (and MCP's ``rhz_excerpt``)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import DocumentChunk, DocumentLink, Entity
from ..pipeline.evidence_index import PASSAGES, STRUCTURED, has_index
from . import evidence_search as ev
from .search import DEFAULT_TYPES, Filters

MAX_AROUND = 3


def excerpt(s: Session, chunk_key: str, around: int = 1) -> dict[str, Any] | None:
    """None when there is no such passage, or its source was withdrawn since."""
    if not has_index(s):
        return None
    row = s.execute(select(DocumentChunk).where(DocumentChunk.chunk_key == chunk_key)).scalar_one_or_none()
    x = ev.valid(s, [row.id], Filters(types=(*DEFAULT_TYPES, "organism", "modality"))).get(row.id) if row is not None else None
    if row is None or x is None:
        return None
    out = ev.view(row, x, ev.works_of(s, [x.work_id])[x.work_id], [])
    out.pop("snippet"), out.pop("clipped"), out.pop("terms")
    out.update(text=row.text, before=[], after=[], document=None, entity=None)
    if row.source_kind in STRUCTURED:
        out["fields"] = [{"name": n, "text": row.text[a:b]} for n, a, b in (row.meta_json or {}).get("fields", [])]
        e = s.get(Entity, x.entity_id)
        if e is not None and e.type != "work":
            out["entity"] = {"id": e.id, "key": e.key, "type": e.type, "name": e.canonical_name}
        return out
    around = max(0, min(around, MAX_AROUND))
    if around:
        for c in s.execute(select(DocumentChunk).where(
                DocumentChunk.link_key == row.link_key, DocumentChunk.parser_version == row.parser_version,
                DocumentChunk.seq >= row.seq - around, DocumentChunk.seq <= row.seq + around, DocumentChunk.id != row.id)
                .order_by(DocumentChunk.seq)).scalars():
            out["before" if c.seq < row.seq else "after"].append(
                {"chunk_key": c.chunk_key, "text": c.text, "locator": ev.locator_of(c)})
    link = s.execute(select(DocumentLink).where(DocumentLink.link_key == row.link_key)).scalar_one_or_none()
    if link is not None:
        out["document"] = {"link_key": link.link_key, "role": link.role, "doc": link.doc, "name": link.name, "mime": link.mime,
                           "passages": (link.detail or {}).get("passages")}
    return out


__all__ = ["PASSAGES", "excerpt"]
