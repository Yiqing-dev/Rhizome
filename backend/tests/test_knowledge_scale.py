# SPDX-License-Identifier: Apache-2.0
"""A library of a thousand made-up papers: everything is accounted for, an index that was cut off goes
on, nothing is embedded twice, and how long it takes. A small library in CI;

    RHIZOME_BENCH=1 python -m pytest -q -s backend/tests/test_knowledge_scale.py

for the whole one, with the numbers printed (and written to RHIZOME_BENCH_OUT). It measures throughput,
coverage and recovery with made-up words. It says nothing about how good any reading is."""

from __future__ import annotations

import json
import os
import platform
import random
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field

import pytest
from sqlalchemy import func, select, text

from rhizome.db.models import ChunkEmbedding, DocumentChunk, DocumentLink, Entity, ReviewItem

FULL = bool(os.environ.get("RHIZOME_BENCH"))
OUT = os.environ.get("RHIZOME_BENCH_OUT")  # read here: the fixtures take RHIZOME_* out of the environment
PAPERS = 1000 if FULL else 24
QUERIES = 100 if FULL else 15
SECTIONS = 20  # of every report, each a passage of its own
TOPICS = ("空间转录组", "gene regulatory networks", "trajectory inference", "sample storage", "图神经网络")
# one statement in several wordings, which different papers make under different conditions
SAID = [(f"{a} {b} the {c} estimate", f"The {c} estimate is {d} by {a.lower()}", f"{a} 使 {c} 估计{e}")
        for a in ("Cold storage", "Pooling replicates", "A denser grid", "Spike-in controls", "Batch correction", "Random restarts")
        for b, d, e in (("improves", "improved", "更准"), ("biases", "biased", "产生偏差"))
        for c in ("velocity", "boundary", "abundance", "distance", "doublet")]
SYLLABLES = "ba co di fu ga ho ki lu ma ne po qua ri su ta vo wi xe yo zu bra cle dro fli gru pla ste tri".split()
HAN = "岭湖松石云竹溪岩雾柏荷柳枫槐梅桐杉榆桦藤"


@dataclass
class Made:
    """What the generator put in, to compare with what comes out."""
    exports: dict[str, str] = field(default_factory=dict)  # file name -> text
    reports: dict[str, bytes] = field(default_factory=dict)
    sheets: set[str] = field(default_factory=set)  # papers with a spreadsheet, which is kept and not read
    gone: set[str] = field(default_factory=set)  # papers whose report disappears from the disk before it is read
    asked: list[tuple[str, str, str]] = field(default_factory=list)  # (kind, question, paper) with one right answer


def library(n: int, seed: int = 20260101) -> Made:
    rng = random.Random(seed)
    used: set[str] = set()

    def word() -> str:
        while (w := "".join(rng.choice(SYLLABLES) for _ in range(4))) in used:
            pass
        used.add(w)
        return w

    common = [word() for _ in range(3000)]
    used_han: set[str] = set()

    def han() -> str:
        while (w := "".join(rng.sample(HAN, 4))) in used_han:
            pass
        used_han.add(w)
        return w

    def sentence(k: int = 9) -> str:
        return " ".join(rng.choices(common, k=k)).capitalize() + "."

    out = Made()
    for i in range(n):
        p = f"p{i:04d}"
        rare = {k: word() for k in ("limit", "seen", "report", "set")}
        zh = han()
        fam = [rng.choice(SAID) for _ in range(3)]
        y = [f"rxf_version: 2\npaper:\n  title: \"Paper {i} on {word()} {word()}\"\n  doi: \"10.5555/scale.{i}\"\n  year: {2015 + i % 11}\nclaims:"]
        for j, wordings in enumerate(fam):
            limit = f"Only shown for {rare['limit']} plates." if j == 0 else f"仅在{zh}样本中成立。" if j == 1 else f"Seen with {sentence(3)}"
            y.append(f"  - id: c{j}\n    text: \"{wordings[i % 3]}.\"\n    evidence_type: {('causal', 'correlational', 'speculative')[j]}\n"
                     f"    evidence: \"Fig. {j + 1}\"\n    boundary: \"{limit}\"")
        y.append("observations:")
        for j, body in enumerate((f"The {rare['seen']} rim settles before the {word()} centre.", sentence(10), f"{han()}处的读数偏高。")):
            y.append(f"  - id: o{j}\n    text: \"{body}\"\n    evidence: \"Table {j + 1}\"")
        y.append("assets:\n  datasets:")
        for j, name in enumerate((f"The {rare['set']} collection", f"{word().capitalize()} plates")):
            y.append(f"    - id: d{j}\n      name: \"{name}\"\n      role: {('produces', 'uses')[j]}\n      evidence: \"Methods\"\n      unique_properties: [\"{sentence(8)}\"]")
        y.append(f"  methods:\n    - id: m0\n      name: \"{word().capitalize()}Fit\"\n      role: proposes\n      assumptions: [\"{sentence(12)}\"]")
        y.append(f"  ideas:\n    - id: i0\n      text: \"{sentence(12)}\"\n    - id: i1\n      text: \"{sentence(12)}\"")
        if i % 4:  # every fourth paper is filed under nothing
            y.append(f"topics:\n  - {{name: \"{TOPICS[i % 5]}\", relation: about}}")
        out.exports[p] = "\n".join(y) + "\n"
        parts = [f"## Part {k}\n\n" + " ".join(sentence(12) for _ in range(5)) + (f" The {rare['report']} check was never run." if k == 7 else "") for k in range(SECTIONS)]
        out.reports[p] = f"# Review of paper {i}\n\n{chr(10).join(x + chr(10) for x in parts)}".encode()
        if i % 50 == 9:
            out.gone.add(p)
        if i % 25 == 3:
            out.sheets.add(p)
        out.asked += [("limit", f"what holds for {rare['limit']} plates only", p), ("limit_zh", f"{zh}样本中成立的结论", p),
                      ("observation", f"where the {rare['seen']} rim settles", p), ("name", f"{rare['set']} collection", p),
                      *([("report", f"was the {rare['report']} check run", p)] if p not in out.gone else [])]
    ends = [q for q in out.asked if q[2] in ("p0000", f"p{n - 1:04d}")]
    middle = [q for q in out.asked if q not in ends]
    out.asked = ends + rng.sample(middle, QUERIES - len(ends))
    return out


class Embedded:
    """Counts the texts given to the embedder, and can break off in the middle of the work."""

    def __init__(self, monkeypatch):
        from rhizome.ml.fallback import HashingEmbedder

        self.n, self.stop_at = 0, None
        real = HashingEmbedder.embed

        def embed(me, texts):
            if self.stop_at is not None and self.n + len(texts) > self.stop_at:
                self.stop_at = None
                raise Killed
            self.n += len(texts)
            return real(me, texts)

        monkeypatch.setattr(HashingEmbedder, "embed", embed)

    def during(self, fn):
        before = self.n
        got = fn()
        return got, self.n - before


class Killed(BaseException):
    """As if the program had been ended: nothing catches it."""


def peak_mb() -> float | None:
    try:
        import resource
    except ImportError:  # Windows
        return None
    v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(v / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


def rows_of(s) -> dict[int, tuple]:
    return {r.id: (r.chunk_key, r.work_key, r.link_key, r.text_hash) for r in s.execute(select(DocumentChunk.id, DocumentChunk.chunk_key, DocumentChunk.work_key,
                                                                                               DocumentChunk.link_key, DocumentChunk.text_hash))}


def percentiles(ms: list[float]) -> dict[str, float]:
    return {"p50_ms": round(statistics.median(ms), 1), "p95_ms": round(statistics.quantiles(ms, n=20)[-1], 1)}


def test_a_thousand_papers(settings, session, monkeypatch, capsys):
    from rhizome.ml import get_embedder, reset_models
    from rhizome.pipeline.evidence_index import CHUNK_VECTORS
    from rhizome.pipeline.graph import VECTORS
    from rhizome.pipeline.ingest import ingest_text
    from rhizome.pipeline.rebuild import rebuild
    from rhizome.services import discovery_state, documents, evidence_search, relations
    from rhizome.services.search import Filters, search

    s, made, embedded, took = session, library(PAPERS), Embedded(monkeypatch), {}

    def timed(name, fn):
        t0 = time.perf_counter()
        got = fn()
        took[name] = round(time.perf_counter() - t0, 1)
        if FULL:
            with capsys.disabled():
                print(f"  {name}: {took[name]} s", flush=True)
        return got

    # ---- taking them in: every file is accounted for
    keys: dict[str, str] = {}
    bad = {"bad1": "rxf_version: 2\npaper: {}\n", "bad2": "not: [an export"}

    def take_in():
        tally = Counter()
        for name, body in [*made.exports.items(), *bad.items(), *list(made.exports.items())[:3]]:
            r = ingest_text(s, body, f"{name}.yaml", infer=False, openalex_record=None)
            tally["failed" if not r.ok else "duplicate" if r.duplicate else "new"] += 1
            if r.ok and not r.duplicate:
                keys[name] = r.work_key
                w = s.get(Entity, r.work_id)
                documents.attach(s, w, made.reports[name], role="report", name=f"{name}.report.md")
                if name in made.sheets:
                    documents.attach(s, w, b"PK\x03\x04 " + name.encode(), role="supplement", name=f"{name}.si1.xlsx")
            s.commit()
        return tally

    assert timed("import", take_in) == {"new": PAPERS, "failed": len(bad), "duplicate": 3}
    assert s.scalar(select(func.count()).select_from(Entity).where(Entity.type == "work")) == PAPERS
    from rhizome import rawstore

    for p in made.gone:
        rawstore.path_for(rawstore.sha256(made.reports[p]), "report").unlink()

    # ---- the index: cut off in the middle, then finished without doing anything twice
    already = embedded.n
    files = PAPERS + len(made.sheets)
    embedded.stop_at = already + PAPERS * SECTIONS // 2

    def index_with_a_break():
        with pytest.raises(Killed):
            documents.index_all(s)
        s.rollback()
        left = len(documents.pending(s))
        assert 0 < left < files  # some are done, and known to be
        return documents.index_all(s)

    out = timed("index", index_with_a_break)
    passages = s.scalar(select(func.count()).select_from(DocumentChunk).where(DocumentChunk.source_kind == "report"))
    assert out["status"] == "done" and passages == (PAPERS - len(made.gone)) * SECTIONS
    assert embedded.n - already <= passages + 64  # at most the batch it was in the middle of
    states = dict(s.execute(select(DocumentLink.status, func.count()).group_by(DocumentLink.status)).all())
    assert states == {"ready": PAPERS - len(made.gone), "missing": len(made.gone), "unsupported": len(made.sheets)}
    before = rows_of(s)
    assert len({v[0] for v in before.values()}) == len(before) == s.scalar(select(func.count()).select_from(ChunkEmbedding))
    for name, scope in (("index_again", "missing"), ("read_again", "all")):
        _r, n = embedded.during(lambda: timed(name, lambda scope=scope: documents.index_all(s, scope=scope)))
        assert n == 0 and rows_of(s) == before, name

    # ---- one report changes: its passages go, no other row is touched
    p = "p0001"
    link = s.execute(select(DocumentLink).where(DocumentLink.work_key == keys[p], DocumentLink.role == "report")).scalar_one()
    documents.detach(s, link)
    documents.attach(s, s.execute(select(Entity).where(Entity.key == keys[p])).scalar_one(),
                     made.reports[p].replace(b"## Part 3\n\n", b"## Part 3\n\nChanged. "), role="report", name=f"{p}.report.md")
    s.commit()
    _r, n = embedded.during(lambda: timed("index_one_changed_file", lambda: documents.index_all(s)))
    after = rows_of(s)
    assert {v[1] for k, v in before.items() if after.get(k) != v} == {keys[p]} and n <= SECTIONS
    assert Counter(v[1] for v in after.values()) == Counter(v[1] for v in before.values())

    # ---- relations between papers: every source is looked at, whatever it is filed under
    unfiled = s.scalar(select(func.count()).select_from(Entity).where(Entity.type == "observation", Entity.status != "rejected"))
    assert unfiled == PAPERS * 3
    sources = len(discovery_state.sources(s, "relations"))
    assert sources >= (2001 if FULL else PAPERS * 7)
    out = timed("relations", lambda: relations.discover(s))
    c = discovery_state.counts(s, "relations")
    assert out["scanned"] == sources == c["done"] + c["held"] and (out["failed"], out["left"], c["pending"], c["failed"], c["old"]) == (0, 0, 0, 0, 0)
    waiting = s.scalar(select(func.count()).select_from(ReviewItem).where(ReviewItem.kind == "relation", ReviewItem.status == "pending"))
    assert waiting == out["queued"] <= relations.PER_RUN
    assert relations.discover(s)["scanned"] == 0  # nothing new: nothing to do

    # ---- searching: the questions of the first and of the last paper are among them
    by_id = dict(s.execute(select(Entity.id, Entity.key).where(Entity.type == "work")).all())

    def ask(q, limit=5):
        hits = search(s, q[1], Filters(scope="all" if q[0] == "report" else "assets"), limit=limit)
        return [{v["work_key"] for v in ([h] if h.get("kind") == "passage" else h["matched_evidence"])} | {by_id[x["work_id"]] for x in h.get("sources", [])} for h in hits]

    def round_of(cold=False):
        ms, found = [], Counter()
        for q in made.asked:
            if cold:
                VECTORS.clear()
                CHUNK_VECTORS.clear()
                s.expunge_all()
            t0 = time.perf_counter()
            hits = ask(q)
            ms.append((time.perf_counter() - t0) * 1000)
            found[q[0]] += any(keys[q[2]] in h for h in hits)
        return percentiles(ms), found

    asked = Counter(q[0] for q in made.asked)
    speed, found = {}, {}
    (speed["new_cold"], found["new"]), (speed["new_warm"], again) = timed("questions_cold", lambda: round_of(cold=True)), round_of()
    assert again == found["new"]
    ends = [q for q in made.asked if q[2] in ("p0000", f"p{PAPERS - 1:04d}")]
    assert len(ends) >= 9 and all(any(keys[q[2]] in h for h in ask(q)) for q in ends)
    assert found["new"] == asked, (found["new"], asked)
    with monkeypatch.context() as m:  # the way it was: names and descriptions of assets, nothing of what papers say about them
        m.setattr(evidence_search, "find", lambda *a, **kw: [])
        (speed["old_cold"], found["old"]), (speed["old_warm"], _) = round_of(cold=True), round_of()
    assert found["old"]["name"] == asked["name"] and found["old"].total() < found["new"].total()
    assert CHUNK_VECTORS._used() <= CHUNK_VECTORS.BUDGET

    # ---- built again, twice: the same library
    def content():
        return (Counter((v[1], v[3]) for v in rows_of(s).values()), dict(s.execute(select(Entity.type, func.count()).group_by(Entity.type)).all()))

    was = content()
    for name in ("rebuild", "rebuild_again"):
        timed(name, lambda: rebuild(s, backup=False))
        s.commit()
        assert content() == was, name
    db = settings.data_dir / "rhizome.db"
    size = {"database_mb": round(db.stat().st_size / 1e6, 1), "vectors_mb": round(s.scalar(select(func.sum(func.length(ChunkEmbedding.vec)))) / 1e6, 1),
            "raw_mb": round(sum(x.stat().st_size for x in settings.raw_dir.rglob("*") if x.is_file()) / 1e6, 1)}

    # ---- another embedder: its vectors never meet the old ones
    import rhizome.ml.registry as registry
    from rhizome.ml.fallback import HashingEmbedder
    from rhizome.ml.registry import IndexStale

    class Other(HashingEmbedder):
        name = "hashing-other"

        def __init__(self):
            super().__init__(256)

    monkeypatch.setattr(registry, "HashingEmbedder", Other)
    reset_models()
    assert get_embedder().name == "hashing-other"
    with pytest.raises(IndexStale):  # said, instead of comparing what cannot be compared
        ask(made.asked[0])
    assert not list(CHUNK_VECTORS.blocks(s, "hashing-other", "records"))
    timed("rebuild_other_embedder", lambda: rebuild(s, backup=False))
    timed("index_other_embedder", lambda: documents.index_all(s))
    chunks = s.scalar(select(func.count()).select_from(DocumentChunk))
    lengths = s.execute(select(ChunkEmbedding.model, func.min(func.length(ChunkEmbedding.vec)), func.max(func.length(ChunkEmbedding.vec)), func.count(
        DocumentChunk.id)).join(DocumentChunk, DocumentChunk.chunk_key == ChunkEmbedding.chunk_key).where(ChunkEmbedding.model == "hashing-other")
        .group_by(ChunkEmbedding.model)).all()
    assert [tuple(x) for x in lengths] == [("hashing-other", 512, 512, chunks)] and round_of()[1] == asked

    report = {"machine": {"cpus": os.cpu_count(), "system": platform.platform(), "python": platform.python_version(),
                          "sqlite": s.execute(text("select sqlite_version()")).scalar_one()},
              "models": "hashing-v1, lexical-v1 (words, not meanings)", "papers": PAPERS, "sources": sources, "chunks": len(after), "passages": passages,
              "files": states, "seconds": took, "size": size, "peak_memory_mb": peak_mb(), "speed": speed,
              "found_in_first_five": {k: {x: f"{v[x]}/{asked[x]}" for x in asked} for k, v in found.items()}}
    if FULL:
        with capsys.disabled():
            print(json.dumps(report, ensure_ascii=False, indent=1))
    if OUT:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
