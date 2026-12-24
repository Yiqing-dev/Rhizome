# SPDX-License-Identifier: Apache-2.0
"""One claim, several statements of it: every paper, and every place in a paper, keeps its own
conditions (R07: I2)."""

import yaml
from sqlalchemy import select

from rhizome.db.models import Edge, Entity, Extraction
from rhizome.pipeline.ingest import ingest_text
from rhizome.pipeline.rebuild import rebuild
from rhizome.services.evidence_search import statements
from rhizome.services.search import Filters, search
from rhizome.services.views import entity_card

TEXT = "Exercise lowers resting blood pressure."


def paper(n, claims):
    return yaml.safe_dump({
        "rxf_version": 1, "prompt_version": "test", "depth": "light",
        "paper": {"doi": f"10.5555/rhz.statement.{n}", "title": f"Statement paper number {n}", "year": 2020 + n, "type": ["research"]},
        "topics": [{"name": "hypertension", "relation": "about"}], "claims": claims, "assets": {}},
        sort_keys=False)


def claim(evidence, boundary, etype, stance="supports", jump=False):
    return {"text": TEXT, "evidence": evidence, "boundary": boundary, "evidence_type": etype, "stance": stance, "logic_jump": jump}


def shared(session):
    out = []
    for n, claims in ((1, [claim("Table 2", "Adults over 60 in a randomised trial.", "causal"),
                           claim("Fig. S4", "Shift workers, home readings.", "correlational", jump=True)]),
                      (2, [claim("Fig. 1", "Pregnant women in a cohort.", "correlational")]),
                      (3, [claim("Fig. 9", "Elite cyclists at altitude.", "causal", "contradicts")])):
        r = ingest_text(session, paper(n, claims), f"{n}.yaml")
        assert r.ok, r.report
        out.append(r)
    session.commit()
    return out


def test_three_places_two_papers_one_claim(session):
    a, b, c = shared(session)
    (e,) = session.execute(select(Entity).where(Entity.type == "claim")).scalars().all()
    # the edge folds a paper's two places into one; the statements do not
    assert session.execute(select(Edge.id).where(Edge.dst == e.id, Edge.src == a.work_id)).all().__len__() == 1
    for _ in range(2):
        got = [(v["work_id"], v["stance"], v["evidence"], v["boundary"], v["evidence_type"], v["logic_jump"]) for v in statements(session, e)]
        assert got == [
            (b.work_id, "supports", "Fig. 1", "Pregnant women in a cohort.", "correlational", False),
            (a.work_id, "supports", "Table 2", "Adults over 60 in a randomised trial.", "causal", False),
            (a.work_id, "supports", "Fig. S4", "Shift workers, home readings.", "correlational", True),
            (c.work_id, "contradicts", "Fig. 9", "Elite cyclists at altitude.", "causal", False)]
        rebuild(session, backup=False)
        e = session.execute(select(Entity).where(Entity.type == "claim")).scalar_one()
    assert [v["evidence"] for v in entity_card(session, e.id)["statements"]] == ["Fig. 1", "Table 2", "Fig. S4", "Fig. 9"]


def test_a_condition_brings_up_only_the_record_that_has_it(session):
    a, b, c = shared(session)
    for q, work, evidence, stance in (("pregnant women", b, "Fig. 1", "supports"), ("adults over 60", a, "Table 2", "supports"),
                                      ("shift workers blood pressure", a, "Fig. S4", "supports"),
                                      ("elite cyclists altitude blood pressure", c, "Fig. 9", "contradicts")):
        h = search(session, q, Filters(types=("claim",)))[0]
        assert [(v["work_id"], v["evidence"], v["stance"]) for v in h["matched_evidence"]] == [(work.work_id, evidence, stance)], q
    every = search(session, TEXT, Filters(types=("claim",)))[0]["matched_evidence"]
    assert len(every) == 4 and [v["stance"] for v in every].count("contradicts") == 1


def test_each_place_filters_by_its_own_logic_jump(session):
    a, _b, _c = shared(session)
    h = search(session, "blood pressure", Filters(logic_jump=True))
    assert [[v["evidence"] for v in x["matched_evidence"]] for x in h] == [["Fig. S4"]]


def test_withdrawing_one_export_keeps_the_others(session):
    a, b, _c = shared(session)
    (e,) = session.execute(select(Entity).where(Entity.type == "claim")).scalars().all()
    session.get(Extraction, b.extraction_id).is_current = False
    session.flush()
    assert [v["evidence"] for v in statements(session, e)] == ["Table 2", "Fig. S4", "Fig. 9"]


def test_support_a_model_inferred_is_marked(session):
    a, *_ = shared(session)
    (e,) = session.execute(select(Entity).where(Entity.type == "claim")).scalars().all()
    r = ingest_text(session, paper(4, [{"text": "Swimming lowers systolic pressure in rats by a tenth.", "evidence": "Fig. 2",
                                        "boundary": "Rats.", "evidence_type": "causal"}]), "4.yaml")
    from rhizome.pipeline.graph import Graph

    Graph(session).upsert_edge(session.get(Entity, r.work_id), e, "supports", evidence="Fig. 2",
                               attrs={"via": "nli", "boundary": "Rats.", "evidence_type": "causal"}, confidence=0.7)
    v = next(v for v in statements(session, e) if v["work_id"] == r.work_id)
    assert (v["via"], v["statement"], v["boundary"], v["chunk_key"]) == ("nli", None, "Rats.", None)
    assert all(x["via"] is None for x in statements(session, e) if x["work_id"] != r.work_id)
