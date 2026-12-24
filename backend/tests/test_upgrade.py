# SPDX-License-Identifier: Apache-2.0
"""A library from before the evidence index is opened by this version: nothing the user made is lost,
everything becomes searchable, and the copy taken before the upgrade still is what it was."""

import sqlite3

from sqlalchemy import select, text

from rhizome import jobs, rawstore
from rhizome.db.models import Edge, Entity, Extraction, Job, ReadingRun, ReviewCard, ReviewLog
from rhizome.db.session import dispose_all, get_engine, init_db, list_backups, session_scope
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.rebuild import rebuild
from rhizome.services.documents import documents_of
from rhizome.services.search import Filters, search

REPORT = "# Review\n\nThe atlas was sampled by a wombatronic device.\n"
QUERIES = ("root atlas snRNA", "RootNet", "Exercise lowers resting blood pressure", "pseudotime")


def downgrade(settings):
    """The file as 0.1.22 left it."""
    from alembic import command

    from rhizome.db import session as dbs

    with session_scope() as s:
        for ex in s.execute(select(Extraction).where(Extraction.kind == "rxf")).scalars():
            ex.meta = {k: v for k, v in ex.meta.items() if k != "item_keys"}
        s.execute(text("delete from kv where k in ('evidence_index', 'document_links', 'cards_orphaned')"))
    engine = get_engine(settings)
    with engine.begin() as conn:
        cfg = dbs._alembic_config(engine)
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0005")
    dispose_all()


def state(s):
    e = {x.id: x.key for x in s.execute(select(Entity)).scalars()}
    return {
        "entities": sorted((x.key, x.type, x.status) for x in s.execute(select(Entity)).scalars()),
        "edges": sorted((e[x.src], x.type, e[x.dst], x.status) for x in s.execute(select(Edge)).scalars()),
        "cards": sorted((c.id, c.suspended, str(c.due), str(c.state)) for c in s.execute(select(ReviewCard)).scalars()),
        "reviews": sorted((r.card_id, r.rating) for r in s.execute(select(ReviewLog)).scalars()),
        "top": {q: [h["key"] for h in search(s, q, Filters(), limit=5)] for q in QUERIES},
    }


def test_an_old_library_keeps_everything_and_becomes_searchable(settings, library, monkeypatch):
    from test_claim_statements import shared

    from rhizome.services.cards import grade

    with session_scope() as s:
        a, b, _c = shared(s)
        atlas = s.get(Extraction, library["deep-grn-atlas.yaml"].extraction_id)
        atlas.meta = {**atlas.meta, "report_sha": rawstore.put(s, REPORT.encode(), "report", "atlas.report.md")}  # as the reader stored it
        other = s.get(Extraction, library["light-spatial-domains.yaml"].extraction_id)
        gone = rawstore.put(s, b"# Review\n\nNot on this disk any more.\n", "report", "domains.report.md")
        other.meta = {**other.meta, "report_sha": gone}
        rawstore.path_for(gone, "report").unlink()
        decisions.record(Graph(s), "merge", {"from": b.work_key, "into": a.work_key})
        decisions.record(Graph(s), "reject_entity", {"key": "method:archr"})
        grade(s, s.execute(select(ReviewCard.id).where(~ReviewCard.suspended).order_by(ReviewCard.id)).scalars().first(), 3)
        rebuild(s, backup=False)
        before = state(s)
    downgrade(settings)
    db = settings.data_dir / "rhizome.db"
    with sqlite3.connect(db) as c:
        assert not {"document_chunk", "document_link", "chunk_fts"} & {r[0] for r in c.execute("select name from sqlite_master")}

    init_db(settings)
    with session_scope() as s:
        got = state(s)
        assert {k: got[k] for k in ("entities", "edges", "cards", "reviews")} == {k: before[k] for k in ("entities", "edges", "cards", "reviews")}
    def nothing_is_sent(*_a, **_kw):
        raise AssertionError("an upgrade reads nothing and asks nobody")

    monkeypatch.setattr("socket.socket.connect", nothing_is_sent)
    jobs.Worker().startup()
    jobs.run_all()
    with session_scope() as s:
        assert not s.execute(select(ReadingRun)).first() and {j.kind for j in s.execute(select(Job)).scalars()} <= {"index_documents", "rebuild", "infer_new"}
        assert [(d["name"], d["status"]) for d in documents_of(s, other.work_key)] == [("domains.report.md", "missing")]  # said, not left out
    with session_scope() as s:
        for _ in range(2):
            assert state(s) == before
            v = search(s, "pseudotime", Filters(types=("claim",)))[0]["matched_evidence"][0]
            assert (v["evidence"], v["logic_jump"]) == ("Fig. 3B", True)
            assert search(s, "wombatronic", Filters(scope="reports"))[0]["work_key"] == atlas.work_key
            assert not any("ArchR" in x["snippet"] for q in ("ArchR peak matrix", "ArchR") for h in search(s, q)
                           for x in h["matched_evidence"] if x["source_kind"] == "asset_context")
            rebuild(s, backup=False)

    # going back: the copy made before the upgrade is the old schema with the old rows
    old = next(p for p in list_backups(settings) if "pre-" in p.name)
    with sqlite3.connect(old) as c:
        assert c.execute("select version_num from alembic_version").fetchone()[0] == "0005"
        assert c.execute("pragma integrity_check").fetchone()[0] == "ok"
        assert c.execute("select count(*) from entity").fetchone()[0] == len(before["entities"])
        assert c.execute("select count(*) from review_log").fetchone()[0] == 1
