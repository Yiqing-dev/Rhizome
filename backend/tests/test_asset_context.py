# SPDX-License-Identifier: Apache-2.0
"""What a paper says about an asset beyond naming it (R05: A1-A3): kept per paper, with who says it."""

import json

import yaml
from sqlalchemy import select

from rhizome.db.models import Entity, Extraction
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.ingest import ingest_text
from rhizome.pipeline.rebuild import rebuild
from rhizome.rxf import load_rxf
from rhizome.services.export import export_library
from rhizome.services.search import Filters, search
from rhizome.services.views import entity_card


def paper(n, **kw):
    return yaml.safe_dump({"rxf_version": 2, "paper": {"title": f"Context paper {n}", "doi": f"10.5555/rhz.ctx.{n}", "year": 2020 + n}, **kw},
                          sort_keys=False, allow_unicode=True)


def dataset(n, use, **kw):
    return paper(n, assets={"datasets": [{"id": "d1", "accession": "GSE123456", "database": "GEO", "name": f"Set {n}", "evidence": f"Methods {n}",
                                          "validation_value": [use], "limitations": [f"limit {n}"], **kw}]})


def one(s, etype):
    return s.execute(select(Entity).where(Entity.type == etype)).scalar_one()


def says(s, e):
    return {v["title"]: {f["name"]: (f["values"], f["origin"]) for f in v["fields"]} for v in entity_card(s, e.id)["statements"]}


def shown(s, q, etype):
    """The evidence a search gives; the nearest entity by meaning may be listed without any."""
    return [v for h in search(s, q, Filters(types=(etype,))) for v in h["matched_evidence"]]


def test_two_papers_keep_their_own_uses_of_one_dataset(session):
    a = dataset(1, "Compare paired quollometer readings.", field_origins={"limitations": "paper"})
    b = dataset(2, "Test bias under bandicoot shading.", field_origins={"validation_value": "user"})
    seen = []
    for order in ((a, b), (b, a)):
        rs = [ingest_text(session, x, f"{i}.yaml") for i, x in enumerate(order)]
        assert all(r.ok for r in rs)
        d = one(session, "dataset")
        assert not {"validation_value", "limitations", "field_origins", "retrieve_when"} & set(d.attrs)
        got = says(session, d)
        assert got["Context paper 1"]["validation_value"] == (["Compare paired quollometer readings."], "model")  # nobody signed it
        assert got["Context paper 1"]["limitations"] == (["limit 1"], "paper")
        assert got["Context paper 2"]["validation_value"] == (["Test bias under bandicoot shading."], "user")
        assert got["Context paper 2"]["limitations"] == (["limit 2"], None)  # not recorded, and not made up
        seen.append(got)
        for q, title in (("quollometer", "Context paper 1"), ("bandicoot shading", "Context paper 2")):
            (h,) = search(session, q, Filters(types=("dataset",)))
            assert [v["title"] for v in h["matched_evidence"]] == [title]
        gone = next(r for r in rs if session.get(Entity, r.work_id).canonical_name == "Context paper 1")
        decision = decisions.record(Graph(session), "retract", {"work": gone.work_key})
        rebuild(session, backup=False)
        assert list(says(session, one(session, "dataset"))) == ["Context paper 2"]
        assert not shown(session, "quollometer", "dataset")
        decisions.revoke(Graph(session), decision.id)
        for r in rs:  # start over for the other order
            decisions.record(Graph(session), "retract", {"work": r.work_key})
        rebuild(session, backup=False)
        for ex in session.execute(select(Extraction)).scalars():
            session.delete(ex)
        from rhizome.db.models import HumanDecision, RawObject

        for row in [*session.execute(select(HumanDecision)).scalars(), *session.execute(select(RawObject)).scalars()]:
            session.delete(row)
        rebuild(session, backup=False)
        session.commit()
    assert seen[0] == seen[1]


FULL = paper(3, depth="deep", topics=[{"id": "t1", "name": "tray physics", "relation": "about"}],
             claims=[{"id": "c1", "text": "Trays tilt.", "evidence_type": "causal", "evidence": "Fig. 1", "reasoning": "倾角先于沉降出现。",
                      "alternative_explanations": ["Air currents."], "field_origins": {"reasoning": "model"}}],
             assets={
                 "datasets": [{"id": "d1", "name": "Tray set", "experimental_design": "Six paired trays.", "unique_properties": ["每个托盘独立校准"],
                               "validation_value": ["Check tilt sensors."], "limitations": ["One lab."], "evidence": "Methods, Trays",
                               "source_ref": {"doc": "si1", "page": 4, "table": "Table S2"}}],
                 "methods": [{"id": "m1", "name": "TiltNet", "assumptions": ["Level floor."], "failure_conditions": ["Drift above 2 degrees."],
                              "components": ["Tilt loss"], "complexity": "O(n log n) in trays n, run at n = 40", "evidence": "Methods, Model"}],
                 "ideas": [{"id": "i1", "text": "Judge edges apart from centres.", "origin": "model", "evidence": "Fig. 4",
                            "original_context": "Sand at tray edges.", "abstraction": "Boundary error is one-sided.",
                            "prerequisites": ["An independent reading."]}]},
             issues=[{"id": "x1", "severity": "major", "text": "Only one lab.", "affected_claims": ["c1"]}])


def test_every_field_goes_from_the_file_to_search_and_export(session, tmp_path):
    r = ingest_text(session, FULL, "full.yaml")
    assert r.ok, r.report
    rows = None
    for n in range(2):
        for etype, q, field, value in (
                ("claim", "倾角先于沉降", "reasoning", "倾角先于沉降出现。"), ("claim", "air currents", "alternative_explanations", "Air currents."),
                ("dataset", "paired trays", "experimental_design", "Six paired trays."), ("dataset", "独立校准", "unique_properties", "每个托盘独立校准"),
                ("dataset", "tilt sensors", "validation_value", "Check tilt sensors."), ("dataset", "one lab", "limitations", "One lab."),
                ("method", "level floor", "assumptions", "Level floor."), ("method", "drift above degrees", "failure_conditions", "Drift above 2 degrees."),
                ("method", "tilt loss", "components", "Tilt loss"), ("method", "O(n log n)", "complexity", "O(n log n) in trays n, run at n = 40"),
                ("idea", "sand at tray edges", "original_context", "Sand at tray edges."), ("idea", "one-sided", "abstraction", "Boundary error is one-sided."),
                ("idea", "independent reading", "prerequisites", "An independent reading.")):
            e = one(session, etype)
            v = entity_card(session, e.id)["statements"][0]
            assert value in next(f["values"] for f in v["fields"] if f["name"] == field), field
            top = search(session, q, Filters(types=(etype,)))[0]
            assert top["key"] == e.key and top["matched_evidence"][0]["field"] == field, q
        d = entity_card(session, one(session, "dataset").id)["statements"][0]
        assert (d["evidence"], d["locator"]) == ("Methods, Trays", {"id": "d1", "evidence": "Methods, Trays", "doc": "si1", "pages": [4, 4], "label": "Table S2"})
        assert d["verification"] == "unverified"  # a well-formed page number is not a checked one
        counts = export_library(session, tmp_path / str(n))
        now = [json.loads(x) for x in (tmp_path / str(n) / "statements.jsonl").read_text("utf-8").splitlines()]
        assert counts["statements"] == len(now) == 5
        assert rows is None or now == rows
        rows = now
        rebuild(session, backup=False)
    by = {x["path"]: x for x in rows}
    claim = one(session, "claim")
    assert by["issues[0]"]["affects"] == [claim.key] and by["claims[0]"]["entity_key"] == claim.key
    assert {f["name"]: f["origin"] for f in by["claims[0]"]["fields"]}["reasoning"] == "model"
    ex = session.get(Extraction, r.extraction_id)
    assert by["claims[0]"]["source_sha256"] == ex.input_hashes[0] and len({x["key"] for x in rows}) == 5
    assert ex.output["assets"]["methods"][0]["complexity"] == "O(n log n) in trays n, run at n = 40"


def test_what_is_missing_stays_missing_and_wrong_types_are_refused(session):
    r = ingest_text(session, paper(4, assets={"methods": [{"name": "PlainNet", "io": "a → b", "limitations": ["x"]}]}), "bad.yaml")
    assert not r.ok  # limitations is a field of datasets
    for field, value in (("assumptions", "one string"), ("components", [3]), ("complexity", ["a"]), ("assumptions", [""])):
        res = load_rxf(paper(4, assets={"methods": [{"name": "PlainNet", field: value}]}))
        assert not res.ok and res.problems[0].path.startswith(f"assets.methods.0.{field}"), field
    assert ingest_text(session, paper(4, assets={"methods": [{"name": "PlainNet", "io": "a → b", "complexity": "未报告", "assumptions": ["n/a"]}]}), "ok.yaml").ok
    (v,) = entity_card(session, one(session, "method").id)["statements"]
    assert [f["name"] for f in v["fields"]] == ["name", "io"]  # a placeholder is not a finding
    assert not shown(session, "未报告", "method")


def test_a_model_idea_needs_no_target_and_the_user_is_not_quoted(session):
    r = ingest_text(session, paper(5, assets={"ideas": [{"id": "i1", "text": "Weigh edges twice.", "evidence": "Fig. 7"}]}), "i.yaml")
    assert r.ok
    idea = one(session, "idea")
    assert idea.attrs["origin"] == "model" and idea.attrs["transfer"] is None
    card = entity_card(session, r.work_id)
    assert card["exports"][0]["user_insights"] == []
    assert card["edges"]["proposes"][0]["evidence"] == "Fig. 7"
