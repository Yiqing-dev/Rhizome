# SPDX-License-Identifier: Apache-2.0
"""Recall for a pasted plan: the questions in it, why a result is there, what speaks against it."""
import pytest

from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.services.questions import MAX_CHARS, MAX_QUESTIONS, shared_terms, split_questions
from rhizome.services.recall import MAX_UNREVIEWED, PER_QUESTION, recall_plan


@pytest.mark.parametrize("text, expected", [
    # numbering, checkboxes and headings go; steps that name nothing to look up are dropped
    ("# Plan\n1. Integrate root batches with Harmony.\n2) Call peaks per cell type\n- [ ] Write up the results\n"
     "- Send the draft to collaborators by Friday\nBudget: two months, one GPU.",
     ["Integrate root batches with Harmony.", "Call peaks per cell type"]),
    ("I plan to integrate three batches with a transformer and then predict knockout effects in the root.",
     ["I plan to integrate three batches with a transformer", "predict knockout effects in the root."]),
    ("目标：构建拟南芥根的调控网络\n一、整合三个批次的单细胞转录组，再用 SCENIC+ 推断网络；\n二、写论文，准备组会讨论。",
     ["构建拟南芥根的调控网络", "整合三个批次的单细胞转录组", "用 SCENIC+ 推断网络"]),
    ("Does coverage matter for peak calling? Which tool handles replicates best?",
     ["Does coverage matter for peak calling?", "Which tool handles replicates best?"]),
    # not the end of a sentence: abbreviations, decimals, initials; "if ..., then ..." is one thought
    ("Infer networks (e.g. SCENIC) as in Smith et al. 2021 at 0.5 mm in A. thaliana roots.",
     ["Infer networks (e.g. SCENIC) as in Smith et al. 2021 at 0.5 mm in A. thaliana roots."]),
    ("If accessibility drops, then expression falls in root hairs.", ["If accessibility drops, then expression falls in root hairs."]),
    # a hard-wrapped paragraph is one sentence again
    ("Chromatin accessibility priors improve the inference of regulatory\nnetworks from sparse data.",
     ["Chromatin accessibility priors improve the inference of regulatory networks from sparse data."]),
    ("SCENIC", ["SCENIC"]),
    ("Goals", ["Goals"]),  # nothing but plan words: still searched
    ("  \n ", []),
])
def test_split_questions(text, expected):
    assert split_questions(text) == expected


def test_a_long_plan_is_joined_not_cut():
    text = "\n".join(f"- marker{i} tissue{i} enzyme{i}" for i in range(40))
    out = split_questions(text)
    assert len(out) == MAX_QUESTIONS and all(f"marker{i} " in " ".join(out) for i in range(40))
    assert split_questions("- peak calling\n- Peak  calling\n") == ["peak calling"]
    assert sum(map(len, split_questions("spatial domains " * 2000))) <= MAX_CHARS


def test_shared_terms_are_what_the_question_says():
    assert shared_terms("Infer regulatory networks (SCENIC+) in roots", "SCENIC+ infers a regulatory network in the root") \
        == ["Infer", "regulatory", "networks", "SCENIC+", "roots"]
    assert shared_terms("推断拟南芥根的基因调控网络", "基因调控网络推断") == ["推断", "基因调控网络"]
    assert shared_terms("What do we do with the data?", "we do what the data says") == []


@pytest.fixture()
def lib(session):
    g = Graph(session)
    x = {k: g.create(t, f"{t}:{k}", name) for k, t, name in (
        ("harmony", "method", "Harmony batch integration"), ("macs", "method", "MACS2 peak calling"),
        ("plateau", "claim", "Network accuracy plateaus beyond 5000 cells"),
        ("grows", "claim", "Network accuracy keeps growing with every added cell"),
        ("guess", "claim", "Accuracy depends on sequencing depth alone"),
        ("p1", "work", "A root study"), ("p2", "work", "A leaf study"), ("p3", "work", "A depth study"))}
    session.flush()
    g.upsert_edge(x["p1"], x["plateau"], "supports", evidence="Fig. 2")
    g.upsert_edge(x["p2"], x["grows"], "supports")
    g.upsert_edge(x["p3"], x["guess"], "supports")
    g.upsert_edge(x["p1"], x["harmony"], "uses")
    g.add_alias(x["macs"], "narrowPeak finder")
    session.flush()
    x["g"] = g
    return x


def test_every_question_finds_its_own(session, lib):
    r = recall_plan(session, "1. Batch integration with Harmony\n2. Peak calling with MACS2\n3. zebrafish qPCR primers\n4. Write up the results")
    assert [q["text"] for q in r["questions"]] == ["Batch integration with Harmony", "Peak calling with MACS2", "zebrafish qPCR primers"]
    best = {h["matches"][0]["n"]: h for h in reversed(r["results"])}
    assert best[0]["key"] == "method:harmony" and best[1]["key"] == "method:macs"
    m = best[0]["matches"][0]
    assert m["question"] == "Batch integration with Harmony" and set(m["shared"]) == {"Batch", "integration", "Harmony"} and best[0]["good"]
    assert best[0]["sources"][0]["title"] == "A root study" and best[0]["sources_total"] == 1
    assert r["questions"][2]["results"] == 0  # and says so
    assert all(sum(m["n"] == n for h in r["results"] for m in h["matches"][:1]) <= PER_QUESTION for n in range(3))
    assert [h["score"] for h in r["results"]] == sorted((h["score"] for h in r["results"]), reverse=True)


def test_limit_and_empty(session, lib):
    assert len(recall_plan(session, "Harmony integration\nMACS2 peak calling", limit=1)["results"]) == 1
    assert recall_plan(session, " \n") == {"questions": [], "results": [], "read": 3 - 1}
    assert recall_plan(session, "")["results"] == []


def test_a_match_on_another_name_says_which(session, lib):
    hit = next(h for h in recall_plan(session, "narrowPeak finder")["results"] if h["key"] == "method:macs")
    assert hit["matches"][0]["alias"] == "narrowPeak finder" and hit["matches"][0]["shared"] == ["narrowPeak", "finder"]


def _claim(session, key="claim:plateau"):
    return next(h for h in recall_plan(session, "network accuracy plateaus beyond 5000 cells")["results"] if h["key"] == key)


def test_conflicts_name_the_other_side(session, lib):
    g = lib["g"]
    assert _claim(session)["conflicts"] == []
    g.queue("contradiction", {"work": "work:p3", "claim": "claim:plateau", "new_claim": "claim:guess"}, "c1", 0.95)
    g.queue("contradiction", {"work": "work:p2", "claim": "claim:plateau", "new_claim": "claim:grows"}, "c2", 0.99)
    first, second = _claim(session)["conflicts"]  # the surest first
    assert (first["key"], first["status"], second["key"]) == ("claim:grows", "unreviewed", "claim:guess")
    assert first["papers"][0]["title"] == "A leaf study" and first["papers_total"] == 1

    decisions.record(g, "contradict", {"a": "claim:plateau", "b": "claim:grows"})
    session.flush()
    found = {c["key"]: c["status"] for c in _claim(session)["conflicts"]}
    assert found == {"claim:grows": "confirmed", "claim:guess": "unreviewed"}  # once, and as decided
    # both ways, also when only one side is among the results
    other = next(h for h in recall_plan(session, "accuracy keeps growing with every added cell", limit=1)["results"])
    assert other["key"] == "claim:grows" and other["conflicts"][0]["key"] == "claim:plateau" and not other["conflicts"][0]["in_results"]


def test_conflicts_from_a_paper_alone_and_not_from_rejected_claims(session, lib):
    g = lib["g"]
    g.upsert_edge(lib["p3"], lib["plateau"], "contradicts")
    session.flush()
    c, = _claim(session)["conflicts"]
    assert c["id"] is None and c["papers"][0]["title"] == "A depth study"
    g.queue("contradiction", {"claim": "claim:plateau", "new_claim": "claim:guess"}, "c1", 0.95)
    lib["guess"].status = "rejected"
    session.flush()
    assert len(_claim(session)["conflicts"]) == 1


def test_guesses_are_capped(session, lib):
    for i in range(5):
        lib["g"].create("claim", f"claim:x{i}", f"Unlike claim number {i}")
        lib["g"].queue("contradiction", {"claim": "claim:plateau", "new_claim": f"claim:x{i}"}, f"x{i}", 0.9)
    session.flush()
    assert len(_claim(session)["conflicts"]) == MAX_UNREVIEWED


def test_api_and_cli_say_the_same(settings, lib, session):
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from rhizome.api.app import create_app
    from rhizome.cli import app

    decisions.record(lib["g"], "contradict", {"a": "claim:plateau", "b": "claim:grows"})
    session.commit()
    text = "Batch integration with Harmony\nzebrafish qPCR primers\nNetwork accuracy plateaus beyond 5000 cells"
    api = create_app(settings, start_worker=False)
    c = TestClient(api, headers={"Authorization": f"Bearer {api.state.token}"})
    r = c.post("/recall", json={"text": text}).json()
    code = c.post("/recall/code", json={"text": "import harmony\n# peak calling with MACS2\n"}).json()
    assert [q["text"] for q in r["questions"]] == text.split("\n") and r["read"] == len(text)
    assert code["context"].startswith("harmony") and {h["key"] for h in code["results"]} >= {"method:harmony", "method:macs"}
    out = CliRunner().invoke(app, ["--data-dir", str(settings.data_dir), "recall", text], catch_exceptions=False).output
    assert "zebrafish qPCR primers\n  No results." in out and "contradicted by: Network accuracy keeps growing" in out
