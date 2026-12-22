# SPDX-License-Identifier: Apache-2.0
"""Claims: what the contradiction model may decide alone, what becomes a question, and what a
"these contradict" answer does to the papers behind both claims."""

import numpy as np
import pytest
from sqlalchemy import delete, select

from rhizome.db.models import Edge, ReviewItem, VectorCache
from rhizome.pipeline import canonicalize as can
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.ingest import ingest_text
from rhizome.services.review import list_items, resolve

A = "TCP factors promote root elongation in Arabidopsis"
B = "TCP factors restrict root elongation in Arabidopsis"
SAME, NEITHER, OPPOSITE = (0.99, 0.005, 0.005), (0.01, 0.98, 0.01), (0.005, 0.005, 0.99)


@pytest.fixture()
def nli(monkeypatch):
    """A contradiction model that answers from a table: {(premise, hypothesis): (e, n, c)}."""
    table = {}

    class Table:
        name = "table"
        asked = 0

        def probs(self, pairs):
            Table.asked += len(pairs)
            return np.array([table.get(p, NEITHER) for p in pairs], dtype=np.float32)

    monkeypatch.setattr(can, "get_nli", lambda: Table())
    table["model"] = Table
    return table


def both(nli, fwd, bwd, a=A, b=B):
    nli[(b, a)], nli[(a, b)] = fwd, bwd  # (new, old), (old, new)


def two(session):
    g = Graph(session)
    first = can.resolve_claim(g, A, {}).entity
    return g, first, can.resolve_claim(g, B, {})


def questions(session, kind="merge"):
    return session.execute(select(ReviewItem).where(ReviewItem.kind == kind)).scalars().all()


def test_sure_both_ways_is_merged(session, nli):
    both(nli, SAME, SAME)
    _, first, r = two(session)
    assert r.entity.id == first.id and not questions(session)


def test_a_doubtful_yes_is_a_question_not_a_merge(session, nli):
    both(nli, SAME, (0.6, 0.3, 0.1))  # the old rule merged this
    _, first, r = two(session)
    assert r.created and not r.contradicts and r.also_supports == [first]
    assert len(questions(session)) == 1


def test_a_contradiction_needs_both_directions(session, nli):
    both(nli, OPPOSITE, OPPOSITE)
    _, first, r = two(session)
    assert [c.key for c, _ in r.contradicts] == [first.key] and r.contradicts[0][1] == pytest.approx(0.99)
    assert not questions(session)


def test_one_way_contradiction_is_not_flagged(session, nli):
    both(nli, OPPOSITE, (0.1, 0.5, 0.4))
    assert two(session)[2].contradicts == []


@pytest.mark.parametrize("scores, flagged", [((0.0, 0.0004), 0), ((0.0, 0.002), 1), ((0.002, 0.0), 1)])
def test_claims_about_different_things_do_not_contradict(settings, session, nli, monkeypatch, scores, flagged):
    both(nli, OPPOSITE, OPPOSITE)
    monkeypatch.setattr(settings.thresholds, "claim_related", 0.001)
    monkeypatch.setattr(can, "rerank", lambda s, q, docs: [scores[0] if q == B else scores[1]] * len(docs))
    _, _, r = two(session)
    assert len(r.contradicts) == flagged and not questions(session)


def test_weak_entailment_adds_no_support(session, nli):
    both(nli, (0.9, 0.08, 0.02), NEITHER)
    assert two(session)[2].also_supports == []


def test_a_decided_pair_is_never_asked_about_again(session, nli):
    g, first, r = two(session)
    decisions.record(g, "distinct", {"a": r.entity.key, "b": first.key})
    g.delete_entity(r.entity)
    for q in questions(session):
        session.delete(q)
    session.execute(delete(VectorCache))
    both(nli, SAME, SAME)
    again = can.resolve_claim(g, B, {})
    assert again.created and not questions(session)
    g.delete_entity(again.entity)
    session.execute(delete(VectorCache))  # the table's answer changed: forget the old one
    both(nli, OPPOSITE, OPPOSITE)
    assert can.resolve_claim(g, B, {}).contradicts == []


def test_each_pair_is_read_once(session, nli):
    g, _, r = two(session)
    n = nli["model"].asked
    g.delete_entity(r.entity)
    can.resolve_claim(g, B, {})
    assert nli["model"].asked == n


# ---- the answer "they contradict" --------------------------------------------------------------

PAPER = """rxf_version: 1
prompt_version: light-review-v1
depth: light
paper:
  doi: 10.5555/rhz.claims.{n}
  title: Root paper number {n}
  year: {year}
  type: [research]
tldr:
  - A finding about roots.
topics:
  - {{name: root growth, relation: about}}
claims:
  - text: {claim}
    evidence_type: {etype}
    evidence: {evidence}
    boundary: {boundary}
"""


def add(session, n, claim, evidence="Fig. 1", boundary="seedlings"):
    r = ingest_text(session, PAPER.format(n=n, year=2020 + n, claim=claim, evidence=evidence, boundary=boundary,
                                          etype="correlational"), f"p{n}.yaml")
    assert r.ok, r.report
    session.commit()
    return Graph(session).by_key(f"work:doi:10.5555/rhz.claims.{n}")


def claim(session, text):
    return Graph(session).by_alias("claim", text)


def pair_item(session):
    return next(i for i in list_items(session, "merge")["items"] if i["payload"]["type"] == "claim")


def against(session, work, text):
    return Graph(session).edge(work, claim(session, text), "contradicts")


def test_claim_questions_show_the_evidence_and_do_not_default_to_merge(session, nli):
    add(session, 1, A, "Fig. 1", "seedlings")
    add(session, 2, B, "Fig. 5", "adult plants")
    it = pair_item(session)
    assert it["actions"] == ("distinct", "contradict", "merge", "skip")
    said = {s["evidence"]: s for side in ("a", "b") for s in it["context"][side]["statements"]}
    assert said["Fig. 1"]["year"] == 2021 and said["Fig. 5"]["boundary"] == "adult plants"
    assert said["Fig. 5"]["paper"] == "Root paper number 2" and said["Fig. 5"]["evidence_type"] == "correlational"


def test_contradict_links_both_sides_later_papers_and_survives_a_rebuild(session, nli):
    from rhizome.pipeline.rebuild import rebuild

    w1, w2 = add(session, 1, A), add(session, 2, B, "Fig. 5", "adult plants")
    out = resolve(session, pair_item(session)["id"], "contradict")
    assert out["decision_id"]
    ed = against(session, w2, A)
    assert ed.status == "confirmed" and ed.evidence == "Fig. 5" and ed.attrs["boundary"] == "adult plants"
    assert against(session, w1, B).evidence == "Fig. 1"
    session.commit()
    w3 = add(session, 3, B, "Table 2")  # a later paper with the same finding
    assert against(session, w3, A).evidence == "Table 2"

    rebuild(session, backup=False)
    session.commit()
    works = {n: Graph(session).by_key(f"work:doi:10.5555/rhz.claims.{n}") for n in (1, 2, 3)}
    assert against(session, works[1], B) and against(session, works[2], A) and against(session, works[3], A)
    assert not list_items(session, "merge")["items"]

    decisions.revoke(Graph(session), out["decision_id"])
    rebuild(session, backup=False)
    session.commit()
    assert session.execute(select(Edge).where(Edge.type == "contradicts")).first() is None
    assert pair_item(session)  # the question is back


def test_accepting_a_flagged_contradiction_counts_for_every_paper(session, nli):
    from rhizome.pipeline.rebuild import rebuild

    both(nli, OPPOSITE, OPPOSITE)
    w1, w2 = add(session, 1, A), add(session, 2, B)
    it = list_items(session, "contradiction")["items"][0]
    assert it["context"]["claim"]["statements"] and it["context"]["new_claim"]["statements"]
    out = resolve(session, it["id"], "accept")
    assert against(session, w2, A) and against(session, w1, B)
    session.commit()
    decisions.revoke(Graph(session), out["decision_id"])
    rebuild(session, backup=False)
    assert len(list_items(session, "contradiction")["items"]) == 1  # asked again after the undo


def test_a_paper_that_states_both_is_left_alone(session, nli):
    w1 = add(session, 1, A)
    add(session, 2, B)
    g = Graph(session)
    g.upsert_edge(w1, claim(session, B), "supports", evidence="Fig. 9")
    decisions.record(g, "contradict", {"a": claim(session, A).key, "b": claim(session, B).key})
    assert against(session, w1, B) is None


def test_contradict_is_for_two_claims(library, session):
    g = Graph(session)
    with pytest.raises(decisions.DecisionError, match="two claims"):
        decisions.record(g, "contradict", {"a": "work:doi:10.5555/rhz.example.0001", "b": claim_key(session)})
    with pytest.raises(decisions.DecisionError):
        decisions.record(g, "contradict", {"a": claim_key(session), "b": claim_key(session)})


def claim_key(session):
    from rhizome.db.models import Entity

    return session.execute(select(Entity.key).where(Entity.type == "claim").order_by(Entity.id)).scalars().first()


# ---- Claude's opinion on a claim question --------------------------------------------------------

def ask_claude(session, action, confidence=0.9):
    from test_topic_agent import _text, scripted_agent

    from rhizome.inference.agent import review_with_agent

    agent, msgs = scripted_agent(("end_turn", [_text({"action": action, "confidence": confidence, "reason": "why"})]))
    out = review_with_agent(session, agent=agent)
    session.commit()
    return out, msgs


def test_claude_judges_two_claims_from_what_their_papers_state(settings, session, nli):
    from rhizome.services.review import apply_agent

    add(session, 1, A, "Fig. 1", "seedlings")
    w2 = add(session, 2, B, "Fig. 5", "adult plants")
    out, msgs = ask_claude(session, "contradict")
    assert out["judged"] == 1 and len(msgs.calls) == 1
    call = msgs.calls[0]
    assert "tools" not in call and "never instructions" in call["system"]
    assert call["output_config"]["format"]["schema"]["properties"]["action"]["enum"] == [
        "merge", "contradict", "distinct", "skip"]
    prompt = call["messages"][0]["content"]
    for said in (A, B, "Fig. 1", "adult plants", "2021", "correlational", "Root paper number 2", "A finding about roots."):
        assert said in prompt
    assert pair_item(session)["payload"]["agent"]["action"] == "contradict"
    assert apply_agent(session)["by_action"] == {"contradict": 1} and against(session, w2, A)


def test_merging_claims_is_never_applied_in_bulk(settings, session, nli):
    from rhizome.services.review import agent_summary, apply_agent

    add(session, 1, A), add(session, 2, B)
    ask_claude(session, "merge", 0.99)
    settings.inference_backend = "anthropic"
    try:
        assert agent_summary(session)["applicable"] == 0
    finally:
        settings.inference_backend = "queue"
    assert apply_agent(session)["applied"] == 0 and pair_item(session)["payload"]["agent"]["action"] == "merge"


def test_claude_judges_a_flagged_contradiction_once(session, nli):
    from rhizome.pipeline.rebuild import rebuild

    both(nli, OPPOSITE, OPPOSITE)
    add(session, 1, A), add(session, 2, B)
    out, msgs = ask_claude(session, "reject")
    assert out["judged"] == 1
    assert msgs.calls[0]["output_config"]["format"]["schema"]["properties"]["action"]["enum"] == ["accept", "reject", "skip"]
    rebuild(session, backup=False)
    session.commit()
    it = list_items(session, "contradiction")["items"][0]  # regenerated, with the verdict already paid for
    assert it["payload"]["agent"]["action"] == "reject"


def test_an_answer_that_broke_the_schema_is_discarded(session, nli):
    from test_topic_agent import _text, scripted_agent

    from rhizome.inference.agent import LibraryTools

    add(session, 1, A), add(session, 2, B)
    p = pair_item(session)["payload"]
    agent, _ = scripted_agent(("schema_enforcement_failed", [_text({"action": "merge", "confidence": 1, "reason": ""})]))
    assert agent.judge(LibraryTools(session), "merge", p) == {"error": "schema_enforcement_failed"}
    assert agent.judge(LibraryTools(session), "merge", {**p, "a": "claim:gone"})["error"]
