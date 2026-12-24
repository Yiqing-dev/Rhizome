# SPDX-License-Identifier: Apache-2.0
"""Which file belongs to which paper, and what happens when reading one goes wrong or is interrupted (R08)."""

import json

import pytest
from sqlalchemy import func, select

import pdf_files as f
from rhizome import jobs, rawstore
from rhizome.db.models import ChunkEmbedding, DocumentChunk, DocumentLink, Entity, KV
from rhizome.pipeline import chunking, evidence_index as ix
from rhizome.services import documents
from rhizome.services.search import Filters, search

DEEP, LIGHT = "deep-grn-atlas.yaml", "light-spatial-domains.yaml"
SI = "gene\tcluster\tnote\n" + "\n".join(f"AT{i}\t{i % 5}\tplain" for i in range(400)) + "\nPOTOROO1\t3\tthe only one\n"
REPORT = "# Report\n\nThe wombatish control is missing.\n"


def attach(s, r, data, name, role="supplement", **kw):
    link = documents.attach(s, s.get(Entity, r.work_id), data if isinstance(data, bytes) else data.encode(), role=role, name=name, **kw)
    s.commit()
    return link


def passages(s, q, scope="source"):
    return [h for h in search(s, q, Filters(scope=scope), limit=20) if h["kind"] == "passage"]


def test_each_layer_answers_with_its_own_place(library, session):
    """F1: text, caption, table over two pages, a TSV supplement and a report, each with a word of its own."""
    deep = library[DEEP]
    attach(session, deep, f.paper(), "paper.pdf", "main")
    attach(session, deep, SI, "S1.tsv", doc="si1")
    attach(session, deep, REPORT, "report.md", "report")
    out = documents.index_all(session)
    assert out["files"] == {"ready": 3} and out["status"] == "done"
    want = {"numbatine": ("source", "main", {"pages": [1, 1]}), "echidnal": ("source", "main", {"pages": [2, 2], "label": "Figure 2"}),
            "quokkaside": ("source", "main", {"label": "Table 1", "table": True}), "potoroo1": ("source", "supplement", {"doc": "si1", "table": True}),
            "wombatish": ("reports", "report", {"heading": ["Report"], "lines": [1, 3]})}
    for word, (scope, role, place) in want.items():
        for sc in (scope, "all"):
            h = passages(session, word, sc)[0]
            assert (h["work_id"], h["role"]) == (deep.work_id, role) and word in h["snippet"].lower(), word
            assert {k: h["locator"].get(k) for k in place} == place, word
    a, b = passages(session, "potoroo1")[0]["locator"]["rows"]
    assert a <= 402 <= b
    everything = [h["chunk_key"] for h in passages(session, "nuclei", "all")]
    assert everything and len(set(everything)) == len(everything)


def test_same_name_and_same_bytes(library, session):
    deep, light = library[DEEP], library[LIGHT]
    one = attach(session, deep, "The first is about potoroos.", "S1.txt")
    two = attach(session, light, "The second is about potoroos too.", "S1.txt")  # same name, other content
    both = [attach(session, r, "A methods note on dunnarts.", "note.txt") for r in (deep, light)]  # same bytes, two papers
    assert one.raw_sha != two.raw_sha and both[0].raw_sha == both[1].raw_sha and both[0].link_key != both[1].link_key
    documents.index_all(session)
    assert {h["work_id"]: h["file"] for h in passages(session, "potoroos")} == {deep.work_id: "S1.txt", light.work_id: "S1.txt"}
    assert sorted(h["work_id"] for h in passages(session, "dunnarts")) == sorted([deep.work_id, light.work_id])
    documents.detach(session, both[0])
    session.commit()
    assert [h["work_id"] for h in passages(session, "dunnarts")] == [light.work_id]


def test_a_supplement_changes_nothing_of_what_was_there(library, session):
    deep = library[DEEP]
    main = attach(session, deep, f.paper(), "paper.pdf", "main")
    documents.index_all(session)
    before = {c.chunk_key: (c.id, c.generation) for c in session.execute(select(DocumentChunk)).scalars()}
    sha, generation = main.raw_sha, main.generation
    attach(session, deep, SI, "S1.tsv")
    documents.index_all(session)
    session.refresh(main)
    after = {c.chunk_key: (c.id, c.generation) for c in session.execute(select(DocumentChunk)).scalars()}
    assert (main.raw_sha, main.generation) == (sha, generation) and rawstore.read(sha, "pdf") == f.paper()
    assert {k: after[k] for k in before} == before and len(after) > len(before)
    with pytest.raises(documents.DocumentError, match="is_the_paper"):
        attach(session, deep, f.paper(), "again.pdf")


def test_one_bad_file_does_not_stop_the_others(library, session):
    """F2: a scan, a locked and a damaged file, one that is gone and one of another kind say why."""
    deep = library[DEEP]
    made = {n: attach(session, deep, d, n) for n, d in {
        "scan.pdf": f.build([[], []]), "locked.pdf": f.build([[(9, 9, 9, "R", "x")]], locked=True), "broken.pdf": b"%PDF-1.4\n\x00\x01",
        "gone.txt": b"will be gone", "sheet.xlsx": b"PK\x03\x04 a workbook", "empty.csv": b"\n\n", "good.txt": b"The bettong count is right."}.items()}
    rawstore.path_for(made["gone.txt"].raw_sha, "text").unlink()
    documents.index_all(session)
    got = {d["name"]: (d["status"], d["detail"].get("reason")) for d in documents.documents_of(session, deep.work_key)}
    assert got == {"scan.pdf": ("needs_ocr", None), "locked.pdf": ("encrypted", None), "broken.pdf": ("damaged", None),
                   "gone.txt": ("missing", "file_missing"), "sheet.xlsx": ("unsupported", "format"), "empty.csv": ("error", "empty"),
                   "good.txt": ("ready", None)}
    assert passages(session, "bettong")


def test_a_reader_that_fails_or_crashes_leaves_the_rest_alone(library, session, monkeypatch):
    deep = library[DEEP]
    bad, good = attach(session, deep, f.paper(), "paper.pdf", "main"), attach(session, deep, "bettong", "b.txt")
    monkeypatch.setattr(documents.pdf, "parse", lambda data: 1 / 0)
    documents.index_all(session)
    session.refresh(bad), session.refresh(good)
    assert (bad.status, bad.detail["error"], good.status) == ("error", "ZeroDivisionError", "ready")

    class Killed(BaseException):
        pass

    def kill(data):
        raise Killed

    monkeypatch.setattr(documents.pdf, "parse", kill)  # the program dies while it reads the file
    bad.status, bad.detail = "pending", {}
    session.commit()
    for tried in (1, 2):
        with pytest.raises(Killed):
            documents.index_all(session)
        session.rollback()
        session.refresh(bad)
        assert bad.status == "pending" and bad.detail == {"tried": tried}
    documents.index_all(session)  # the third start does not touch it
    session.refresh(bad)
    assert (bad.status, bad.detail["reason"]) == ("error", "crashed") and not documents.pending(session)


def test_an_interrupted_file_is_not_half_visible_and_goes_on(library, session, monkeypatch):
    """F3: the old text stays until the new one is complete; what was embedded is not embedded again."""
    deep = library[DEEP]
    link = attach(session, deep, "\n".join(f"{i}\tpotoroo number {i} of many" for i in range(1500)), "big.tsv")
    monkeypatch.setattr(ix, "EMBED_BATCH", 8)
    total = len(documents.parse(rawstore.read(link.raw_sha, "tsv"), "tsv").passages)
    assert total > 2 * ix.EMBED_BATCH
    calls = {"n": 0}

    def after_some():
        calls["n"] += 1
        return "partial" if calls["n"] > 1 else None

    out = documents.index_all(session, stop=after_some)
    session.refresh(link)
    assert out["status"] == "partial" and link.status == "pending" and not passages(session, "potoroo number")
    kept = session.execute(select(func.count()).select_from(ChunkEmbedding).where(
        ChunkEmbedding.chunk_key.notin_(select(DocumentChunk.chunk_key)))).scalar_one()
    assert kept >= ix.EMBED_BATCH
    from rhizome.ml import get_embedder

    emb, asked = get_embedder(), []
    real = emb.embed
    monkeypatch.setattr(emb, "embed", lambda texts: asked.append(len(texts)) or real(texts))
    assert documents.index_all(session)["files"] == {"ready": 1}
    assert sum(asked) == total - kept
    assert passages(session, "potoroo number 1200")
    # the same again: nothing written, nothing embedded, nothing twice
    n = session.execute(select(func.count()).select_from(DocumentChunk)).scalar_one()
    asked.clear()
    documents.index_all(session, scope="all")
    assert not asked and session.execute(select(func.count()).select_from(DocumentChunk)).scalar_one() == n


def test_a_newer_parser_reads_again_and_a_new_model_only_embeds(library, session, monkeypatch):
    deep = library[DEEP]
    link = attach(session, deep, f.paper(), "paper.pdf", "main")
    documents.index_all(session)
    assert not documents.pending(session)
    session.execute(ChunkEmbedding.__table__.delete())  # as after a change of model
    session.commit()
    with monkeypatch.context() as m:
        m.setattr(documents.pdf, "parse", lambda data: pytest.fail("read again for a new model"))
        assert documents.due(session) and documents.index_all(session)["vectors"] > 0
    monkeypatch.setattr(documents.pdf, "PDF_PARSER", "pdfium-99")
    assert documents.pending(session) == [link.id]


def test_a_very_large_table_is_cut_and_says_so(library, session, monkeypatch):
    monkeypatch.setattr(chunking, "MAX_PASSAGES", 3)
    link = attach(session, library[DEEP], SI * 3, "huge.tsv")
    documents.index_link(session, link)
    assert link.detail["left_out"] is True and link.detail["passages"] == 3 and link.detail["rows"] > 1000


def test_links_and_text_come_back_from_raw_alone(library, session, settings, monkeypatch):
    """F3: a new library made of raw/ has the files, their places and their passages, without a request."""
    from rhizome.db.session import dispose_all, init_db, session_scope
    from rhizome.pipeline.ingest import recover_from_raw

    deep = library[DEEP]
    attach(session, deep, f.paper(), "paper.pdf", "main")
    attach(session, deep, SI, "S1.tsv", doc="si1")
    documents.index_all(session)
    want = {(d["role"], d["doc"], d["name"], d["status"]) for d in documents.documents_of(session, deep.work_key)}
    session.commit()
    session.close()
    dispose_all()
    (settings.data_dir / "rhizome.db").unlink()
    init_db(settings)
    monkeypatch.setattr("httpx.Client.send", lambda *a, **k: pytest.fail("went online"))
    with session_scope() as s:
        out = recover_from_raw(s)
        assert out["documents"]["problems"] == [] and out["documents"]["linked"] == 2
        documents.index_all(s)
        assert {(d["role"], d["doc"], d["name"], d["status"]) for d in documents.documents_of(s, deep.work_key)} == want
        assert passages(s, "potoroo1")[0]["locator"]["doc"] == "si1" and passages(s, "numbatine")


@pytest.mark.parametrize("name, at", [
    ("Lin.pdf", ("main", None)), ("lin.md", ("report", None)), ("lin.si1.pdf", ("supplement", "si1")), ("lin.tableS2.csv", ("supplement", "tableS2")),
    ("lin.open.md", ("open_notes", None)), ("lin.report.md", ("report", None)), ("lin.csv", ("supplement", None)),
    ("lin_S1.pdf", None), ("lin2.pdf", None), ("lin.txt", None), ("other.si1.pdf", None), ("lin.si 1.pdf", None), ("lin.exe", None)])
def test_only_names_that_say_so_go_with_an_export(name, at):
    assert documents.companions("lin.yaml", [name, "lin.yaml"]).get(name) == at


def test_the_job_reads_files_in_slices(library, session, monkeypatch):
    """The indexing job ends after its slice and a job behind the others goes on."""
    link = attach(session, library[DEEP], "\n".join(f"{i}\tpotoroo number {i} of many" for i in range(1500)), "big.tsv")
    monkeypatch.setattr(ix, "EMBED_BATCH", 8)
    monkeypatch.setattr(jobs, "INDEX_SLICE", 0.0)
    jobs.enqueue(session, "index_documents", {})
    session.commit()
    ran = jobs.run_all()
    session.refresh(link)
    assert ran > 1 and link.status == "ready"
    assert json.dumps((session.get(KV, documents.LINKS_KEY)).v) == '{"complete": true}'
    assert session.execute(select(func.count()).select_from(DocumentLink)).scalar_one() == 1


def test_a_word_of_a_header_is_one_hit_and_the_excerpt_shows_it(library, session):
    """The header stands in every part of a table: its words must not fill the results."""
    wide = "gene," + ",".join(f"cell_{i}" for i in range(300)) + "\n" + "\n".join(
        f"G{r}," + ",".join(str(r * i % 9) for i in range(300)) for r in range(60))
    attach(session, library[DEEP], wide, "S4.csv")
    documents.index_all(session)
    first, *others = passages(session, "cell_250")
    assert "cell_250" in first["snippet"] and first["locator"]["columns"][0] <= 252 <= first["locator"]["columns"][1]
    assert first["folded"] and all("cell_250" not in h["snippet"] for h in others)
    assert len(others) < 6  # the other groups of columns, once each


def test_the_excerpt_keeps_the_words_that_stand_together():
    from rhizome.services.evidence_search import SNIPPET, snippet

    body = "alpha " + "x" * 200 + " filler words here. " * 20 + "the alpha beta pair stands here " + "and more text goes on " * 30
    a, b = snippet(body, ["alpha", "beta"])
    assert "alpha beta pair" in body[a:b] and b - a <= SNIPPET
    far = "alpha" + " y" * 130 + " beta" + " z" * 300
    a, b = snippet(far, ["alpha", "beta"])
    assert far[a:b].startswith("alpha") and "beta" in far[a:b]
    assert snippet("nothing " * 80, ["alpha"])[0] == 0
