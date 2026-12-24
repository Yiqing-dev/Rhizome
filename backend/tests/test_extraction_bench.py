# SPDX-License-Identifier: Apache-2.0
"""The knowledge benchmark (R12): the arithmetic by hand, the step at which something was lost, and no
score at all for a folder that cannot be compared. Every paper and output here is made up; the numbers
say nothing about any prompt."""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rhizome.services import extraction_bench as kb

DEMO = Path(__file__).parent / "fixtures" / "knowledge-bench"


def lines(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")


def rows(path):
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]


def folder(tmp_path, gold, found, judged, queries=(), manifest="papers: [{id: p01}]\n", group="C"):
    """A folder with one group whose outputs are given line by line."""
    d = tmp_path / "kb"
    d.mkdir()
    (d / "manifest.yaml").write_text(manifest, "utf-8")
    lines(d / "gold.jsonl", [{"record": "gold", "paper_id": "p01", **g} for g in gold])
    lines(d / f"runs/{group}/candidates.jsonl", [{"record": "candidate", "paper_id": "p01", "stage": "report", **c} for c in found])
    (d / f"runs/{group}/run.json").write_text(json.dumps({"model": "scripted", "inputs": {"p01": ["0"]}}), "utf-8")
    lines(d / "judgements.jsonl", [{"record": "judgement", "paper_id": "p01", "group": group, **j} for j in judged])
    lines(d / "queries.jsonl", [{"record": "query", "paper_id": "p01", **q} for q in queries])
    return d


def out(i, text=None, **kw):
    return {"local_id": f"deep:{i:03d}", "text": text or f"Finding number {i}.", "locator": f"Fig. {i}", **kw}


def said(i, item=None, useful=True, supported=True, **kw):
    return {"local_id": f"deep:{i:03d}", "item_id": item, "useful": useful, "supported": supported, **kw}


@pytest.fixture()
def demo(tmp_path):
    return Path(shutil.copytree(DEMO, tmp_path / "demo"))


def change(path, find, new):
    text = path.read_text("utf-8")
    assert find in text
    path.write_text(text.replace(find, new, 1), "utf-8")


def rhz(settings, *args):
    from rhizome.cli import app

    return CliRunner().invoke(app, ["--data-dir", str(settings.data_dir), *map(str, args)])


# ---- B1: the arithmetic -------------------------------------------------------------------------------

GOLD = [{"item_id": f"g{i}"} for i in range(1, 5)]
FIVE = [out(i) for i in range(1, 6)]
JUDGED = [said(1, "g1", locator_ok=True), said(2, "g2", locator_ok=True), said(3, "g3", useful=False, locator_ok=False),
          said(4, supported=False), said(5, useful=False)]


def test_the_set_worked_out_by_hand(settings, tmp_path):
    m = kb.run(folder(tmp_path, GOLD, FIVE, JUDGED))["groups"]["C"]["metrics"]
    assert (m["extraction_recall"]["value"], m["extraction_recall"]["num"], m["extraction_recall"]["den"]) == (0.75, 3, 4)
    assert (m["useful_precision"]["value"], m["useful_precision"]["num"], m["useful_precision"]["den"]) == (0.4, 2, 5)
    assert m["useful_precision"]["unjudged"] == 0 and m["evidence_accuracy"]["value"] == 0.5  # 2 of 4: the unsupported one cannot be right


def test_the_same_finding_twice_counts_once(settings, tmp_path):
    more = [out(6, "The first finding in other words."), out(7), out(8, "Finding number 5.", locator="Fig. 5"), out(9, "Something else."), out(10, "The same something.")]
    d = folder(tmp_path, GOLD, [*FIVE, *more], [*JUDGED, said(6, "g1"), said(9, cluster="other"), said(10, cluster="other")])
    m = kb.run(d)["groups"]["C"]["metrics"]
    assert m["extraction_recall"]["value"] == 0.75
    assert (m["useful_precision"]["num"], m["useful_precision"]["den"]) == (3, 6)  # g1 twice, "other" twice, 8 repeats 5 word for word
    assert m["useful_precision"]["unjudged"] == 1  # only 7


def test_nothing_to_divide_by_is_not_a_zero(settings, tmp_path):
    d = folder(tmp_path, GOLD, FIVE, [])
    res = kb.run(d)
    m = res["groups"]["C"]["metrics"]
    for name, why in (("useful_precision", "nothing_judged"), ("evidence_accuracy", "nothing_checked"), ("context_preservation", "no_item_with_conditions"),
                      ("cross_domain_transfer", "nothing_judged"), ("export_retention", "no_export"), ("recall_at_5", "no_export")):
        assert m[name]["value"] is None and m[name]["reason"] == why, name
    assert m["useful_precision"]["unjudged"] == 5 and m["extraction_recall"]["value"] == 0.0
    assert m["cost"]["reason"] == "no_price" and m["cost"]["money"] is None and m["cost"]["calls"] is None and m["cost"]["not_recorded"] == ["C/p01"]
    kb.write(res, tmp_path / "o")
    assert "–" in (tmp_path / "o" / "summary.md").read_text("utf-8")


def test_what_a_useful_finding_costs(settings, tmp_path):
    prices = "papers: [{id: p01}]\nprices: {input: 4, output: 20, cache_read: 0.2, cache_write: 5, currency: USD}\n"
    d = folder(tmp_path, GOLD, FIVE, JUDGED, manifest=prices)
    used = {"calls": 3, "input": 100_000, "output": 10_000, "cache_read": 500_000, "cache_write": 20_000, "review_minutes": 12}
    (d / "runs/C/usage.json").write_text(json.dumps({"p01": used}), "utf-8")
    c = kb.run(d)["groups"]["C"]["metrics"]["cost"]
    assert c["money"] == pytest.approx(0.4 + 0.2 + 0.1 + 0.1) and c["per_useful_item"] == pytest.approx(0.4)
    assert c["useful_per_1k_output"] == 0.2 and c["review_minutes"] == 12
    (d / "manifest.yaml").write_text("papers: [{id: p01}]\nprices: {input: 4, output: 20}\n", "utf-8")
    c = kb.run(d)["groups"]["C"]["metrics"]["cost"]
    assert c["money"] is None and c["reason"] == "price_incomplete" and c["cache_read"] == 500_000
    (d / "runs/C/usage.json").write_text(json.dumps({"p01": {**used, "output": None}}), "utf-8")
    c = kb.run(d)["groups"]["C"]["metrics"]["cost"]
    assert c["output"] is None and c["reason"] == "usage_not_recorded"


def test_model_ideas_are_not_facts_of_the_paper(settings, tmp_path):
    d = folder(tmp_path, GOLD, [out(1), out(2, kind="model")], [said(1, "g1", locator_ok=True), said(2, locator_ok=True)])
    m = kb.run(d)["groups"]["C"]["metrics"]["evidence_accuracy"]
    assert (m["num"], m["den"], m["model_inferences"]) == (1, 1, 1)


def test_new_to_the_reader(settings, tmp_path):
    new = dict(new_to_user=True, category_expected=False)
    d = folder(tmp_path, GOLD, FIVE, [said(1, "g1", **new), said(2, new_to_user=True, category_expected=True), said(3, new_to_user=True),
                                     said(4, supported=False, **new), said(5, **new)])
    assert kb.run(d)["groups"]["C"]["metrics"]["novel_discovery"] == {"value": 2, "median_per_paper": 2}


# ---- the made-up example, A to E ------------------------------------------------------------------------

def test_two_targets_are_not_one(settings):
    """A question with two targets, one of them found: half of what it asks for, but a hit."""
    res = kb.run(DEMO)
    q = next(q for q in res["questions"] if (q["group"], q["query_id"]) == ("C", "q03"))
    assert q["found"]["g1"] and q["found"]["g2"] is None and q["recall"] == 0.5 and q["hit"]
    m = res["groups"]["C"]["metrics"]
    assert (m["recall_at_5"]["value"], m["hit_at_5"]["value"]) == (0.7, 0.8)
    held, built = (m["by_question_kind"][k]["recall_at_5"] for k in ("held_out", "constructed"))
    assert (held["num"], held["den"], built["num"], built["den"]) == (2.5, 3, 1, 2)


def test_every_loss_names_its_step(settings):
    res = kb.run(DEMO)
    lost = {(x["group"], x["paper_id"], x["item_id"]): x for x in res["losses"]}
    assert {k: (v["lost_at"], v["reason"], v["last_ok"]) for k, v in lost.items() if k[0] == "C"} == {
        ("C", "p02", "g2"): ("reading", "not_read", None),
        ("C", "p01", "g1"): ("export", "context_lost", "reading"),
        ("C", "p03", "g2"): ("index", "unsupported", "export")}  # the spreadsheet is kept, but nothing in it can be found
    x = lost["C", "p01", "g1"]
    assert x["missing_context"] == ["pseudotime", "no time-resolved sampling"] and x["expected_locator"] == "Fig. 3B"
    assert x["actual"][0]["local_id"] == "claims:c1" and x["actual"][0]["locator"] == "Fig. 3B"
    assert not any(k[0] == "E" for k in lost)


def test_a_bare_conclusion_on_top_is_not_its_limit(settings):
    res = kb.run(DEMO)
    asked = {(q["group"], q["query_id"]): q for q in res["questions"]}
    bare, whole = asked["C", "q01"], asked["E", "q01"]
    assert bare["found"]["g1"] == whole["found"]["g1"] == 1  # both have the claim first ...
    assert bare["limits_shown"] is False and whole["limits_shown"] is True  # ... only one shows what it rests on
    assert res["groups"]["A"]["metrics"]["boundary_recall_at_5"]["value"] == 0.0


def test_the_right_limit_with_the_wrong_place_does_not_count(settings, demo):
    change(demo / "runs/E/p01.yaml", 'evidence: "Fig. 3B"', 'evidence: "Fig. 5"')
    asked = {(q["group"], q["query_id"]): q for q in kb.run(demo)["questions"]}
    assert asked["E", "q01"]["found"]["g1"] == 1 and asked["E", "q01"]["limits_shown"] is False


def test_five_groups_without_a_key_or_a_network(settings, tmp_path, monkeypatch):
    import socket

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(socket.socket, "connect", lambda *a: (_ for _ in ()).throw(AssertionError("a request went out")))
    r = rhz(settings, "bench-extraction", DEMO, "--out", tmp_path / "o", "--offline")
    assert r.exit_code == 0, r.output
    assert {p.name for p in (tmp_path / "o").iterdir()} == {"metrics.json", "per-paper.tsv", "losses.jsonl", "summary.md"}
    res = json.loads((tmp_path / "o" / "metrics.json").read_text("utf-8"))
    assert list(res["groups"]) == list("ABCDE") and res["synthetic"] and res["passed"]
    # A never read the third paper: it is left out of the comparison, and not counted as a success of A's
    assert res["paired"] == {"papers": ["p01", "p02"], "missing": {"p03": ["A"]}}
    assert res["groups"]["A"]["metrics"]["extraction_recall"]["den"] == 4 and res["groups"]["E"]["paired"]["extraction_recall"]["den"] == 4
    d, b, c = (res["groups"][g]["metrics"] for g in "DBC")
    assert d["useful_units"] == 7 and d["cost"]["output"] == b["cost"]["output"] + c["cost"]["output"]
    text = (tmp_path / "o" / "summary.md").read_text("utf-8")
    assert "Made-up papers" in text and "p03" in text and "not the true recall" not in text
    table = [x.split("\t") for x in (tmp_path / "o" / "per-paper.tsv").read_text("utf-8").splitlines()]
    assert len(table) == 1 + 2 + 3 * 4 and all(len(x) == len(table[0]) for x in table)


def test_the_union_keeps_each_wording_once(settings, demo):
    (demo / "runs/C/p01.report.md").open("a", encoding="utf-8").write("- Plates were kept in the dark for one night before reading. [Methods, Storage]\n")
    shutil.rmtree(demo / "runs/D")
    shutil.rmtree(demo / "runs/E")
    (demo / "judgements.jsonl").write_text("", "utf-8")
    change(demo / "manifest.yaml", "gate:", "ignored:")
    b = kb.Bench(demo)
    ids = {c.id: c.made_of for c in b.runs["D"].found["p01"]}
    assert ids == {"B/open:001": ["B/open:001"], "B/open:002": ["B/open:002", "C/deep:003"], "C/deep:001": ["C/deep:001"], "C/deep:002": ["C/deep:002"]}


def test_the_user_library_is_left_alone(settings, session):
    from sqlalchemy import func, select

    from rhizome.config import get_settings
    from rhizome.db.models import DocumentChunk, Entity
    from rhizome.pipeline.ingest import ingest_text

    text = (DEMO / "runs/E/p01.yaml").read_text("utf-8").replace("toy trajectory", "different thing")
    assert ingest_text(session, text, "own.yaml", infer=False, openalex_record=None).ok
    session.commit()
    before = [session.scalar(select(func.count()).select_from(t)) for t in (Entity, DocumentChunk)]
    files = {p for p in settings.data_dir.rglob("*") if p.is_file() and "raw" in p.parts}
    kb.run(DEMO)
    assert get_settings() is settings
    assert [session.scalar(select(func.count()).select_from(t)) for t in (Entity, DocumentChunk)] == before
    assert {p for p in settings.data_dir.rglob("*") if p.is_file() and "raw" in p.parts} == files


# ---- what cannot be scored, and bars -------------------------------------------------------------------

@pytest.mark.parametrize("path, find, new, why", [
    ("gold.jsonl", '"item_id": "g2", "text": "Every', '"item_id": "g1", "text": "Every', "listed twice"),
    ("judgements.jsonl", '"local_id": "deep:001"', '"local_id": "deep:099"', "no output"),
    ("judgements.jsonl", '"useful": true', '"useful": "yes"', "true, false or null"),
    ("judgements.jsonl", '"item_id": "g1"', '"item_id": "g9"', "not in gold.jsonl"),
    ("queries.jsonl", '"target_item": "g1"', '"target_item": "g7"', "not in gold.jsonl"),
    ("runs/B/run.json", '"model": "scripted"', '"model": "another"', "different model"),
    ("runs/C/run.json", '"effort": "high"', '"effort": "low"', "different params"),
    ("runs/B/p01.open.md", "one night", "two nights", "not made from the B"),
    ("materials/p02.md", "northern", "southern", "not the file that was read"),
    ("runs/C/p02.report.md", "## Findings", "## Where in the tray do the edge and the border behave differently?", "held-out question q03"),
    ("manifest.yaml", "extraction_recall", "how_good", "gate needs"),
    ("runs/E/p03.yaml", "evidence_type: causal", "evidence_type: certain", "not a valid export"),
])
def test_a_folder_that_cannot_be_compared_gets_no_score(settings, demo, path, find, new, why):
    change(demo / path, find, new)
    with pytest.raises(kb.BenchError, match=why):
        kb.run(demo)


def test_a_reading_that_was_given_the_answers(settings, demo):
    run = json.loads((demo / "runs/B/run.json").read_text("utf-8"))
    for g in "ABC":
        run = json.loads((demo / f"runs/{g}/run.json").read_text("utf-8"))
        run["inputs"]["p01"].append(kb.file_hash(demo / "gold.jsonl"))
        (demo / f"runs/{g}/run.json").write_text(json.dumps(run), "utf-8")
    with pytest.raises(kb.BenchError, match="given the marked answers"):
        kb.run(demo)


def test_exit_codes(settings, demo, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert rhz(settings, "bench-extraction", empty, "--out", tmp_path / "o").exit_code == 2
    shutil.copy(demo / "manifest.yaml", empty / "manifest.yaml")
    (empty / "gold.jsonl").write_text("", "utf-8")
    r = rhz(settings, "bench-extraction", empty, "--out", tmp_path / "o")  # an empty set does not clear a bar
    assert r.exit_code == 2 and "nothing was marked" in r.output and not (tmp_path / "o").exists()
    change(demo / "manifest.yaml", "group: E, metric: boundary_recall_at_5", "group: C, metric: boundary_recall_at_5")
    r = rhz(settings, "bench-extraction", demo, "--out", tmp_path / "o")
    assert r.exit_code == 1 and "missed" in r.output
    change(demo / "manifest.yaml", "group: C, metric: boundary_recall_at_5, min: 1.0", "group: B, metric: recall_at_5, min: 0.0")
    assert rhz(settings, "bench-extraction", demo, "--out", tmp_path / "o").exit_code == 1  # B has no export: not measured is not met


# ---- judging blind, and filling the folder ----------------------------------------------------------------

def test_judging_without_knowing_where_it_is_from(settings, demo):
    (demo / "judgements.jsonl").write_text("", "utf-8")
    sheet = demo / "sheet"
    n = kb.write_sheet(demo, sheet)
    todo, key = rows(sheet / "judgements.todo.jsonl"), json.loads((sheet / "blind-key.json").read_text("utf-8"))
    assert n["to_judge"] == len(todo) == len(key) and not any({"group", "local_id", "stage"} & set(r) for r in todo)
    assert "deep:0" not in (sheet / "judgements.todo.jsonl").read_text("utf-8")
    first = [key[r["blind_id"]][0][1] for r in todo if r["paper_id"] == "p02"]
    assert first != sorted(first)  # shuffled, not group by group
    kb.write_sheet(demo, demo / "again")
    assert rows(demo / "again/judgements.todo.jsonl") == todo  # the same seed gives the same sheet
    same = next(r for r in todo if len(key[r["blind_id"]]) > 1)  # one wording from two groups is judged once
    lines(demo / "judgements.jsonl", [{**r, "useful": True, "supported": True} if r is same else r for r in todo])
    shutil.copy(sheet / "blind-key.json", demo / "blind-key.json")
    b = kb.Bench(demo)
    assert [b.verdicts[tuple(k)]["useful"] for k in key[same["blind_id"]]] == [True] * len(key[same["blind_id"]])


def test_a_look_at_what_no_reading_mentions(settings, demo):
    kb.write_sheet(demo, demo / "sheet")
    checks = {r["paper_id"]: r for r in rows(demo / "sheet/spot-checks.jsonl")}
    assert "Level trays" in checks["p02"]["text"] and checks["p02"]["locator"]["heading"][-1] == "Discussion"
    assert checks["p01"]["reason"] == "everything_is_referred_to"
    shutil.rmtree(demo / "materials")
    kb.write_sheet(demo, demo / "sheet")
    assert {r["reason"] for r in rows(demo / "sheet/spot-checks.jsonl")} == {"no_material"}
    lines(demo / "spot-checks.jsonl", [{**r, "missed_something": True} for r in checks.values()])
    assert kb.run(demo)["spot_checks"] == {"drawn": 2, "judged": 2, "missed_something": 2}


def test_a_finished_reading_fills_its_groups(settings, session, tmp_path):
    from test_reconcile import read, script

    done = read(session, script())
    session.commit()
    d = tmp_path / "trial"
    d.mkdir()
    r = rhz(settings, "bench-extraction", d, "--add-run", done["run_id"], "--paper", "p01")
    assert r.exit_code == 0, r.output
    assert sorted(p.relative_to(d / "runs").as_posix() for p in (d / "runs").rglob("*.*")) == [
        "B/p01.open.md", "B/run.json", "B/usage.json", "C/p01.report.md", "C/run.json", "C/usage.json",
        "E/p01.comparison.json", "E/p01.yaml", "E/run.json", "E/usage.json"]
    (d / "manifest.yaml").write_text("papers: [{id: p01}]\n", "utf-8")
    lines(d / "gold.jsonl", [{"record": "gold", "paper_id": "p01", "item_id": "g1", "locator": "Fig. 3"}])
    b = kb.Bench(d)  # the hashes agree, so D and E are the ones made from this B and C
    assert {g: len(x.reading("p01")) for g, x in b.runs.items()} == {"B": 4, "C": 4, "D": 8, "E": 4}  # the conflict is a question, not an entry
    assert b.runs["B"].usage["p01"]["calls"] == 1 and b.runs["E"].usage["p01"]["calls"] >= 2
    assert next(c for c in b.runs["E"].found["p01"] if c.id == "claims:c1").made_of == ["g001"]
    change(d / "runs/C/p01.report.md", "50 cells", "60 cells")
    with pytest.raises(kb.BenchError, match="not made from the C"):
        kb.Bench(d)
    assert rhz(settings, "bench-extraction", d, "--add-run", "nothing", "--paper", "p01").exit_code == 2
    from rhizome.db.models import Job

    job = Job(kind="read_paper", payload={"run": done["run_id"]}, status="done")
    session.add(job)
    session.commit()
    r = rhz(settings, "bench-extraction", tmp_path / "trial", "--add-run", job.id, "--paper", "p02")  # the number the user sees
    assert r.exit_code == 0 and (d / "runs/E/p02.yaml").is_file(), r.output
