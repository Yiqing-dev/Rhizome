# SPDX-License-Identifier: Apache-2.0
"""Recompute: rebuild L2/L3 from current L1 rows, then apply human decisions last.

Triggered when local models, mapping rules or the schema version change. Chat exports are never
regenerated (the conversation cannot be re-run); they are re-parsed with the current rules.
"""

from __future__ import annotations

import logging
import time
from typing import Callable

import numpy as np
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from ..db.models import KV, DocumentChunk, Edge, Embedding, Entity, EntityAlias, Extraction, RawObject, ReviewItem, Work
from ..db.session import backup_database, has_fts, recent_backup
from ..config import get_settings
from .decisions import apply_all
from .evidence_index import rebuild_records, remove_inactive
from .graph import (
    CACHE_USED,
    VECTORS,
    Graph,
    embed_texts,
    entity_text,
    index_model,
    nli_both_ways,
    prune_vector_cache,
    rerank,
    set_index_model,
)
from .materialize import link_citations, materialize, promote_topics

log = logging.getLogger(__name__)

Progress = Callable[[str, int, int], None]

REGENERATED_REVIEW_KINDS = ("merge", "topic_relation", "contradiction")


PREWARM_BATCH = 256


def _known_taxa(s: Session) -> dict[str, str]:
    """Organism alias -> taxid as resolved so far (rebuild must not look them up online again)."""
    from ..text import norm

    out: dict[str, str] = {}
    rows = s.execute(select(EntityAlias.alias, Entity.external_id).join(Entity, Entity.id == EntityAlias.entity_id)
                     .where(Entity.type == "organism", Entity.external_id.like("taxon:%"))).all()
    for alias, ext in rows:
        out[norm(alias)] = ext.split(":", 1)[1]
    return out


def _restamp(s: Session, ex: Extraction, work: Entity) -> None:
    """L0/L1 rows follow the paper they materialise into *now*: a merge moved them to the merge
    target, and after that merge is revoked they must come back to their own paper."""
    if work is None or ex.work_key == work.key:
        return
    ex.work_key = work.key
    for h in ex.input_hashes or []:
        obj = s.get(RawObject, h)
        if obj is not None:
            obj.work_key = work.key


def _prewarm_embeddings(s: Session, progress: Progress | None = None) -> int:
    """Embed the current entities' texts in committed batches *before* the destructive part.
    After a model switch this is the slow step (hours on CPU for a large library): done here, it
    holds the write lock only per batch, other processes keep working in between, and a rebuild
    that is interrupted resumes from the cache instead of from zero. Rebuilt entities mostly have
    the same texts, so the locked phase below finds them in the cache."""
    rows = s.execute(select(Entity).where(Entity.type.notin_(("organism", "modality"))).order_by(Entity.id)).scalars().all()
    texts = list(dict.fromkeys(entity_text(e) for e in rows))
    for i in range(0, len(texts), PREWARM_BATCH):
        embed_texts(s, texts[i:i + PREWARM_BATCH])
        s.commit()
        if progress:
            progress("vectors", min(i + PREWARM_BATCH, len(texts)), len(texts))
    return len(texts)


def _prewarm_records(s: Session) -> int:
    """The same for the statements of the papers (evidence_index). Passages of attached files are left to
    the background job: until it is done, words find them."""
    from ..ml import get_embedder
    from .evidence_index import STRUCTURED, embed_rows

    if index_model(s) in (None, get_embedder().name):
        return 0  # nothing changed model: what is new is embedded below
    rows = list(s.execute(select(DocumentChunk).where(DocumentChunk.source_kind.in_(STRUCTURED))).scalars())
    return embed_rows(s, rows, commit=lambda _n: s.commit(), force=True)


def _prewarm_pairs(s: Session, progress: Progress | None = None) -> int:
    """The same for the reranker and the contradiction model: every free concept against its five
    nearest *earlier* neighbours, which is what the replay below will ask. Merges can shift a
    neighbour, so the replay may still compute a few pairs itself."""
    from ..ml import get_nli
    from ..ml.registry import configured

    kinds = configured()
    if "reranker" not in kinds and "nli" not in kinds:
        return 0
    nli = get_nli()
    work: list[tuple[str, str, list[str]]] = []  # (type, text, neighbours' texts)
    for etype in ("claim", "topic", "method", "dataset", "idea"):
        ents = s.execute(select(Entity).where(Entity.type == etype).order_by(Entity.id)).scalars().all()
        texts = [entity_text(e) for e in ents]
        if len(texts) < 2:
            continue
        mat = np.concatenate([embed_texts(s, texts[i:i + PREWARM_BATCH]) for i in range(0, len(texts), PREWARM_BATCH)])
        for i in range(1, len(texts)):
            sims = mat[:i] @ mat[i]
            near = np.argsort(-sims, kind="stable")[:5]
            work.append((etype, texts[i], [texts[j] for j in near]))
    for n, (etype, one, others) in enumerate(work):
        if etype == "claim" and nli is not None:
            nli_both_ways(s, nli, one, others)
        rerank(s, one, others)
        if n % 16 == 15 or n == len(work) - 1:
            s.commit()  # the write lock is held for a second at a time
            if progress:
                progress("pairs", n + 1, len(work))
    return len(work)


class RebuildAborted(RuntimeError):
    """Stored exports that would not replay: nothing was deleted. ``failures`` lists them."""

    def __init__(self, failures: list[dict]):
        self.failures = failures
        super().__init__(f"{len(failures)} stored export(s) would not replay: "
                         + ", ".join(f"#{f['extraction_id']} ({f['work_key']}): {f['error'][:80]}" for f in failures[:5]))


def preflight(s: Session) -> list[dict]:
    """Validate every current RXF row with the models of its stored version *before* anything is
    deleted: a row the current code cannot read must stop the rebuild (or be listed, with
    ``force``), never vanish silently from the graph."""
    from ..rxf.schema import parse_stored

    out = []
    for ex in s.execute(select(Extraction).where(Extraction.is_current, Extraction.kind == "rxf")
                        .order_by(Extraction.id)).scalars():
        try:
            parse_stored(ex.output, ex.schema_version)
        except Exception as e:  # noqa: BLE001 - any validation error
            out.append({"extraction_id": ex.id, "work_key": ex.work_key, "error": " ".join(str(e).split())[:300]})
    return out


def rebuild(s: Session, backup: bool = True, force: bool = False, progress: Progress | None = None) -> dict:
    """``progress(step, done, total)`` is told about the slow part, the models' work ("vectors",
    then "pairs"), which comes before anything is deleted, and then that the "graph" is built."""
    t0 = time.time()
    warnings: list[str] = []
    bad = preflight(s)
    if bad and not force:
        raise RebuildAborted(bad)
    failed: list[dict] = list(bad)
    if backup:
        s.commit()
        st = get_settings()
        # one safety copy per burst of rebuilds (revoking several decisions queues several); a
        # failed copy (disk full, backup folder offline) must not block the rebuild itself
        if not recent_backup(st, "pre-rebuild", within=600):
            try:
                backup_database(st, tag="pre-rebuild")
            except Exception as e:  # noqa: BLE001
                log.warning("pre-rebuild backup failed: %s", e)
                warnings.append(f"pre-rebuild backup failed: {e}")
    # adopt the embedder in settings.json now (another process may have switched it): a rebuild is
    # what re-indexes the library for it
    from ..config import adopt_file_embedder
    from ..ml import get_embedder, reset_models
    from ..ml.registry import ensure_downloaded

    adopt_file_embedder()
    reset_models()
    ensure_downloaded()
    s.info[CACHE_USED] = set()
    prewarmed = _prewarm_embeddings(s, progress)
    _prewarm_records(s)
    _prewarm_pairs(s, progress)
    if progress:
        progress("graph", 0, 0)
    # ids are handles (UI URLs, CLI, MCP, review items): remember them so the same key gets the same
    # id back, and a new entity never inherits the id of one that is gone
    id_plan = dict(s.execute(select(Entity.key, Entity.id)).all())
    taxa_fallback = _known_taxa(s)
    item_plan = dict(s.execute(select(ReviewItem.dedupe_key, ReviewItem.id).where(
        ReviewItem.status == "pending", ReviewItem.kind.in_(REGENERATED_REVIEW_KINDS))).all())
    high = s.get(KV, "id_high_water")
    hv = dict(high.v) if high and high.v else {}
    next_id = max(s.execute(select(func.coalesce(func.max(Entity.id), 0))).scalar_one(), hv.get("entity", 0)) + 1
    next_item = max(s.execute(select(func.coalesce(func.max(ReviewItem.id), 0))).scalar_one(),
                    hv.get("review_item", 0)) + 1
    for model in (Edge, Embedding, EntityAlias, Work, Entity):
        s.execute(delete(model))
    if has_fts(s):
        s.execute(text("delete from entity_fts"))
    s.execute(delete(ReviewItem).where(ReviewItem.status == "pending",
                                       ReviewItem.kind.in_(REGENERATED_REVIEW_KINDS)))
    s.flush()
    VECTORS.clear()
    set_index_model(s, get_embedder().name)  # same transaction as the vectors it describes
    s.info["index_model_checked"] = True
    g = Graph(s)
    g.id_plan, g.next_id, g.item_plan, g.next_item_id = id_plan, next_id, item_plan, next_item
    g.taxa_fallback = taxa_fallback
    n = 0
    current = s.execute(select(Extraction).where(Extraction.is_current).order_by(Extraction.id)).scalars().all()
    # pass 1: paper-level extractions; pass 2 (after decisions, which may create topics): retro tags
    for phase in (("rxf", "openalex"), ("retro_tag",)):
        # entries added to a paper follow its exports: an export taken in later still defines the paper
        for ex in sorted((x for x in current if x.kind in phase), key=lambda x: ((x.meta or {}).get("scope") == "supplement", x.id)):
            try:
                out = materialize(g, ex)
                n += 1
                if ex.kind in ("rxf", "openalex"):
                    _restamp(s, ex, out.work if ex.kind == "rxf" else out)
            except Exception as e:  # keep going; report at the end
                log.exception("extraction %s failed to materialise: %s", ex.id, e)
                if not any(f["extraction_id"] == ex.id for f in failed):
                    failed.append({"extraction_id": ex.id, "work_key": ex.work_key, "error": str(e)[:300]})
        if phase[0] == "rxf":
            cites = link_citations(g)
            skipped: list[dict] = []
            applied = apply_all(g, skipped)
    if any(x.kind == "retro_tag" for x in current):
        skipped = []
        applied = apply_all(g, skipped)  # decisions about retro-tag edges (e.g. rejections) win again
    if failed:
        warnings.append(f"{len(failed)} stored export(s) did not replay and are missing from the graph: "
                        + ", ".join(f"#{f['extraction_id']}" for f in failed))
    if skipped:
        warnings.append(f"{len(skipped)} decision(s) could not be replayed: "
                        + ", ".join(f"#{x['id']} {x['op']}" for x in skipped))
    promoted = promote_topics(g)
    s.flush()
    from .. import jobs
    from ..services import concepts, documents, relations, review
    from .materialize import reconcile_cards

    cards = reconcile_cards(g)
    evidence = rebuild_records(g)
    remove_inactive(g)
    review.follow_exports(s)
    concepts.follow_library(s)
    relations.follow_library(s)
    if documents.due(s):  # passages without a vector of the (new) model: words find them meanwhile
        jobs.enqueue(s, "index_documents", {})
    pruned = prune_vector_cache(s)
    s.info.pop(CACHE_USED, None)
    hv = {"entity": max(g.next_id - 1, s.execute(select(func.coalesce(func.max(Entity.id), 0))).scalar_one()),
          "review_item": max(g.next_item_id - 1,
                             s.execute(select(func.coalesce(func.max(ReviewItem.id), 0))).scalar_one())}
    if high is None:
        s.add(KV(k="id_high_water", v=hv))
    else:
        high.v = hv
    g.id_plan = g.item_plan = None
    return {"extractions": n, "cites": cites, "decisions_applied": applied, "topics_promoted": promoted,
            "entities": s.query(Entity).count(), "edges": s.query(Edge).count(),
            "seconds": round(time.time() - t0, 2), "prewarmed": prewarmed, "cards": cards,
            "evidence": evidence, "decisions_skipped": skipped, "vector_cache_pruned": pruned, "failed": failed,
            "warnings": warnings}
