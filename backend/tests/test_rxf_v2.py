# SPDX-License-Identifier: Apache-2.0
"""RXF version 2 (R04: V1-V3): the format beside version 1, observations as entities of one paper."""

import hashlib
import json

import pytest
import yaml
from sqlalchemy import func, select
from typer.testing import CliRunner

from conftest import EXAMPLES, ROOT, example
from rhizome import rawstore
from rhizome.db.models import Edge, Entity, Extraction, RawObject, ReviewCard, ReviewLog
from rhizome.db.session import session_scope
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.ingest import ingest_text
from rhizome.pipeline.rebuild import rebuild
from rhizome.rxf import json_schema, load_rxf
from rhizome.rxf.loader import report_for
from rhizome.rxf.schema import parse_stored
from rhizome.services.search import Filters, search, search_page
from rhizome.services.views import entity_card


def doc(**kw):
    """A version 2 export; ``observations`` given as (id, text, evidence)."""
    d = {"rxf_version": 2, "paper": {"title": "Synthetic tray study", "doi": "10.5555/rhz.v2.1", "year": 2026}, **kw}
    d["observations"] = [o if isinstance(o, dict) else dict(zip(("id", "text", "evidence"), o)) for o in d.get("observations", [])]
    return d


def text(**kw):
    return yaml.safe_dump(doc(**kw), sort_keys=False, allow_unicode=True)


def problems(**kw):
    return {(p.path, p.kind) for p in load_rxf(text(**kw)).problems}


def ents(s, etype):
    return list(s.execute(select(Entity).where(Entity.type == etype).order_by(Entity.id)).scalars())


def client(settings):
    from fastapi.testclient import TestClient

    from rhizome.api.app import create_app

    app = create_app(settings, start_worker=False)
    return TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})


ONE = [("o1", "Grains settle faster along the northern edge.", "Fig. 2, inset")]


# ---- V1: two versions side by side ----------------------------------------------------------------------

def test_published_schema_and_guides_follow_the_models():
    spec = json.loads((ROOT / "rxf-spec" / "schema" / "rxf-v2.schema.json").read_text("utf-8"))
    assert spec == json_schema(2), "run: rhz rxf schema --version 2 -o rxf-spec/schema/rxf-v2.schema.json"
    for lang in ("zh", "en"):
        name = f"export-instructions-v2.{lang}.md"
        body = (ROOT / "backend" / "rhizome" / "data" / name).read_text("utf-8")
        assert (ROOT / "rxf-spec" / "instructions" / name).read_text("utf-8") == body
        r = load_rxf(body)  # the skeleton is the first block and a valid document as it stands
        assert r.ok and r.doc.rxf_version == 2, r.problems
        assert r.doc.assets.methods[0].evidence and r.doc.assets.datasets[0].evidence  # both guides ask for the place


def test_guides_are_version_1_unless_asked(settings, monkeypatch):
    from rhizome import mcp_server
    from rhizome.cli import app as cli
    from rhizome.client import LocalClient

    run = CliRunner().invoke
    assert "rxf_version: 1 " in run(cli, ["rxf", "instructions"]).stdout
    assert "rxf_version: 2 " in run(cli, ["rxf", "instructions", "--version", "2", "--lang", "en"]).stdout
    assert json.loads(run(cli, ["rxf", "schema"]).stdout) == json_schema(1)
    assert json.loads(run(cli, ["rxf", "schema", "--version", "2"]).stdout) == json_schema(2)
    assert run(cli, ["rxf", "schema", "--version", "3"]).exit_code == 2
    c = client(settings)
    assert "rxf_version: 1 " in c.get("/rxf/instructions").text
    assert "rxf_version: 2 " in c.get("/rxf/instructions", params={"version": 2, "lang": "zh"}).text
    assert c.get("/rxf/instructions", params={"version": 3}).status_code == 422
    monkeypatch.setattr(mcp_server, "client", lambda force=False: LocalClient(settings))
    assert "rxf_version: 1 " in mcp_server.rhz_rxf_guide("en")
    assert "rxf_version: 2 " in mcp_server.rhz_rxf_guide("en", version=2)
    assert "unknown RXF version 9" in mcp_server.rhz_rxf_guide("en", version=9)


def test_version_2_fields_in_a_version_1_file_are_refused_with_the_way_out():
    r = load_rxf("rxf_version: 1\npaper: {title: t}\nobservations: []\nclaims:\n"
                 "  - {text: a, evidence_type: causal, evidence: b, reasoning: c}\n")
    assert {(p.path, p.field) for p in r.problems} == {("(root)", "observations"), ("claims.0", "reasoning")}
    assert report_for("x.yaml", r).count("rxf_version: 2") == 2


def test_unknown_versions_are_refused_not_lowered():
    for v in ("3", "0", "'2x'", "2.5"):
        r = load_rxf(f"rxf_version: {v}\npaper: {{title: t}}\n")
        assert not r.ok and r.problems[0].path == "rxf_version" and "1, 2" in r.problems[0].message
    fenced = "﻿Here it is:\n```yaml\n" + example("observation-v2.yaml") + "```\nDone."
    assert load_rxf(fenced).ok and load_rxf(fenced.replace("rxf_version: 2", 'rxf_version: "2"')).doc.rxf_version == 2


def test_stored_version_1_rows_gain_a_shape_but_no_content():
    import copy

    for name in ("deep-grn-atlas.yaml", "deep-with-ids.yaml", "light-scenic-benchmark.yaml"):
        old = load_rxf(example(name)).doc.model_dump(mode="json")
        kept = copy.deepcopy(old)
        new = parse_stored(old, "rxf-v1").model_dump(mode="json")
        assert old == kept and new["rxf_version"] == 2 and new["observations"] == []

        def same(a, b):  # everything the old row says, plus fields that are empty
            for k, v in b.items():
                if isinstance(v, dict) and k in a:
                    same(a[k], v)
                elif isinstance(v, list) and k in a and v and isinstance(v[0], dict):
                    assert len(a[k]) == len(v)
                    for x, y in zip(a[k], v):
                        same(x, y)
                elif k in a:
                    assert a[k] == v or k == "rxf_version", k
                else:
                    assert v in (None, [], {}), (k, v)
        same(old, new)
    with pytest.raises(ValueError, match="unknown stored RXF version"):
        parse_stored({}, "rxf-v7")


# ---- V2: what is needed, and what is wrong ----------------------------------------------------------------

def test_a_title_and_one_observation_are_enough(session):
    r = ingest_text(session, example("observation-v2.yaml"), "o.yaml")
    assert r.ok, r.report
    (o,) = ents(session, "observation")
    assert o.canonical_name.startswith("Grains settle") and o.attrs == {"origin": "paper"}
    assert session.execute(select(func.count()).select_from(ReviewCard)).scalar_one() == 0
    ex = session.get(Extraction, r.extraction_id)
    assert (ex.schema_version, ex.output["rxf_version"], ex.output["topics"], ex.output["review_cards"]) == ("rxf-v2", 2, [], [])


@pytest.mark.parametrize("change, expected", [
    ({"observations": [("o1", "", "Fig. 1")]}, ("observations.0.text", "empty")),
    ({"observations": [{"id": "o1", "text": "a"}]}, ("observations.0", "missing_field")),
    ({"observations": [{"text": "a", "evidence": "b"}]}, ("observations.0", "missing_field")),
    ({"observations": [{"id": "o1", "text": "a", "evidence": "b", "significance": "c"}]}, ("observations.0", "missing_field")),
    ({"observations": [{"id": "o1", "text": "a", "evidence": "b", "origin": "ai"}]}, ("observations.0.origin", "bad_value")),
    ({"observations": [{"id": "o1", "text": "a", "evidence": "b", "source_ref": {"page": 0}}]}, ("observations.0.source_ref.page", "other")),
    ({"observations": [("o1", "a", "b"), ("o1", "c", "d")]}, ("observations.1.id", "duplicate_id")),
    ({"observations": [("x1", "a", "b")], "issues": [{"id": "x1", "severity": "minor", "text": "c"}]}, ("issues.0.id", "duplicate_id")),
    ({"observations": [{"id": "o1", "text": "a", "evidence": "b", "links_to": ["o1"]}]}, ("observations.0.links_to.0", "self_reference")),
    ({"observations": [{"id": "o1", "text": "a", "evidence": "b", "links_to": ["a name"]}]}, ("observations.0.links_to.0", "bad_reference")),
    ({"observations": ONE, "issues": [{"severity": "minor", "text": "c", "affected_claims": ["o1"]}]}, ("issues.0.affected_claims.0", "wrong_reference")),
    ({"observations": ONE, "assets": {"ideas": [{"text": "i", "transfer": {"type": "cross-problem", "to": "o1"}}]}},
     ("assets.ideas.0.transfer.to", "wrong_reference")),
    ({"observations": ONE, "review_cards": [{"q": "q", "a": "a", "about": "o9"}]}, ("review_cards.0.about", "bad_reference")),
    ({"assets": {"observations": [{"id": "o1", "text": "a", "evidence": "b"}]}}, ("assets", "unexpected_field")),
    ({"assets": {"datasets": [{"name": "d", "field_origins": {"limitation": "model"}}]}}, ("assets.datasets.0.field_origins", "unexpected_field")),
    ({"claims": [{"text": "a", "evidence_type": "causal", "evidence": "b", "field_origins": {"reasoning": "gpt"}}]},
     ("claims.0.field_origins.reasoning", "bad_value")),
])
def test_what_is_wrong_is_named_with_its_place(change, expected):
    assert expected in problems(**change)
    r = load_rxf(text(**change))
    assert not r.ok and expected[0] in report_for("x.yaml", r)


def test_a_wrong_reference_says_what_it_is_and_what_was_expected():
    r = load_rxf((EXAMPLES / "invalid" / "bad-ref-v2.yaml").read_text("utf-8"))
    rep = report_for("bad-ref-v2.yaml", r)
    for line in ("claims.1.id", "o1", "m1 (method) → topic", "d1 (dataset) → claim", "d9"):
        assert line in rep
    assert len(r.problems) == 5


def test_misplaced_observations_are_moved_only_on_request(session):
    bad = "rxf_version: 2\npaper: {title: t}\nassets:\n  observations:\n    - {id: o1, text: a, evidence: b}\n"
    r = load_rxf(bad)
    assert not r.ok and r.repairable == ["observations_moved"]
    done = ingest_text(session, bad, "x.yaml", repair=True)
    assert done.ok and done.repairs == ["observations_moved"] and len(ents(session, "observation")) == 1


# ---- V3: observations in the library ------------------------------------------------------------------------

LINKED = dict(
    topics=[{"id": "t1", "name": "granular flow", "relation": "about"}],
    assets={"datasets": [{"id": "d1", "name": "Tray recordings"}]},
    observations=[{"id": "o1", "text": "Grains settle faster along the northern edge.", "evidence": "Fig. 2, inset", "context": "Dry sand.",
                   "links_to": ["d1", "o2", "t1"]}, ("o2", "The inset scale differs from the main plot.", "Fig. 2")])


def test_observations_belong_to_one_paper_and_one_place(session):
    a = ingest_text(session, text(**LINKED), "a.yaml")
    again = ingest_text(session, text(**LINKED), "a.yaml")
    assert a.ok and again.duplicate and len(ents(session, "observation")) == 2
    other = dict(LINKED, paper={"title": "Another tray study", "doi": "10.5555/rhz.v2.2"})
    b = ingest_text(session, text(**other), "b.yaml")
    moved = ingest_text(session, text(observations=[(*ONE[0][:2], "Table 9")]), "c.yaml")
    assert b.ok and moved.ok
    same = [e for e in ents(session, "observation") if e.canonical_name.startswith("Grains")]
    assert len(same) == 3 and len({e.key for e in same}) == 3  # two papers, and another place in the first
    owners = {ed.dst: ed.src for ed in session.execute(select(Edge).where(Edge.type == "records")).scalars()}
    assert [owners[e.id] for e in same] == [a.work_id, b.work_id, a.work_id]
    out = {(ed.type, session.get(Entity, ed.dst).type) for ed in session.execute(select(Edge).where(Edge.src == same[0].id)).scalars()}
    assert out == {("relates_to", "dataset"), ("relates_to", "observation"), ("applicable_to", "topic")}


def state(s):
    names = {e.id: e.key for e in s.execute(select(Entity)).scalars()}
    return (sorted((e.key, e.type, e.status, e.canonical_name) for e in s.execute(select(Entity)).scalars()),
            sorted((names[x.src], x.type, names[x.dst], x.evidence or "", x.status) for x in s.execute(select(Edge)).scalars()),
            sorted((c.id, str(c.due), c.suspended) for c in s.execute(select(ReviewCard)).scalars()),
            [(r.card_id, r.rating) for r in s.execute(select(ReviewLog).order_by(ReviewLog.id)).scalars()],
            sorted((x.id, x.schema_version, x.is_current, json.dumps(x.output, sort_keys=True)) for x in s.execute(select(Extraction)).scalars()))


def test_a_mixed_library_survives_two_rebuilds(session, library):
    from rhizome.services.cards import grade

    ingest_text(session, example("deep-v2.yaml"), "v2.yaml")
    ingest_text(session, text(**LINKED), "a.yaml")
    ingest_text(session, text(**dict(LINKED, paper={"title": "Another tray study"})), "b.yaml")
    x, y = [e for e in ents(session, "observation") if e.canonical_name.startswith("Grains")]
    keep, gone = x.key, y.key
    grade(session, session.execute(select(ReviewCard.id).where(~ReviewCard.suspended)).scalars().first(), 3)
    g = Graph(session)
    d = decisions.record(g, "merge", {"from": gone, "into": keep})
    decisions.record(g, "create_idea", {"text": "Edges of trays need their own error model.", "links": [keep]})
    files = {r.sha256: hashlib.sha256(rawstore.read(r.sha256, r.kind)).hexdigest() for r in session.execute(select(RawObject)).scalars()}
    rebuild(session, backup=False)
    first = state(session)
    rebuild(session, backup=False)
    assert state(session) == first and all(k == v for k, v in files.items())
    (one,) = [e for e in ents(session, "observation") if e.canonical_name.startswith("Grains")]
    papers = {v["title"] for v in entity_card(session, one.id)["statements"]}
    assert one.key == keep and papers == {"Synthetic tray study", "Another tray study"}
    idea = next(e for e in ents(session, "idea") if e.canonical_name.startswith("Edges of trays"))
    assert session.execute(select(Edge.type).where(Edge.src == idea.id, Edge.dst == one.id)).scalar_one() == "relates_to"

    decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    both = [e for e in ents(session, "observation") if e.canonical_name.startswith("Grains")]
    assert {e.key for e in both} == {keep, gone}
    assert [[v["title"] for v in entity_card(session, e.id)["statements"]] for e in sorted(both, key=lambda e: e.key != keep)] == [
        ["Synthetic tray study"], ["Another tray study"]]


def test_a_claim_drawn_from_an_observation_keeps_its_source(session):
    ingest_text(session, text(**LINKED), "a.yaml")
    o = ents(session, "observation")[0]
    d = decisions.record(Graph(session), "derive_claim", {"observation": o.key, "text": "Tray edges bias settling.", "evidence_type": "correlational"})
    for _ in range(2):
        (c,) = ents(session, "claim")
        assert c.attrs["origin"] == "user"
        card = entity_card(session, c.id)
        (p,) = card["balance"]["supports"]
        assert (p["paper"], p["evidence"], p["evidence_type"]) == ("Synthetic tray study", "Fig. 2, inset", "correlational")
        assert card["edges"]["relates_to"][0]["other"]["key"] == o.key
        assert ents(session, "observation")[0].canonical_name.startswith("Grains")
        rebuild(session, backup=False)
    with pytest.raises(decisions.DecisionError):
        decisions.record(Graph(session), "derive_claim", {"observation": o.key, "text": "x", "evidence_type": "sure"})
    with pytest.raises(decisions.DecisionError):
        decisions.record(Graph(session), "derive_claim", {"observation": c.key, "text": "x", "evidence_type": "causal"})
    decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    assert ents(session, "claim") == [] and len(ents(session, "observation")) == 2


def test_every_interface_finds_it(settings, monkeypatch):
    from rhizome import mcp_server
    from rhizome.cli import app as cli
    from rhizome.client import LocalClient

    with session_scope() as s:
        assert ingest_text(s, text(**LINKED), "a.yaml").ok
        assert ingest_text(s, text(paper={"title": "No topic here"}, observations=[("o1", "The lamp flickers at 12 Hz.", "p. 3")]), "b.yaml").ok
    c = client(settings)
    hit = c.get("/search", params={"q": "northern edge settling", "types": "observation"}).json()["results"][0]
    assert hit["type"] == "observation" and hit["sources"][0]["edge"] == "records"
    card = c.get(f"/entity/{hit['id']}").json()
    assert card["statements"][0]["evidence"] == "Fig. 2, inset" and card["edges"]["records"][0]["other"]["type"] == "work"
    work = c.get(f"/entity/{hit['sources'][0]['work_id']}").json()
    assert [(o["text"][:6], o["entity_id"] is not None) for o in work["exports"][0]["observations"]] == [("Grains", True), ("The in", True)]
    # the entry for observations of papers without a topic
    loose = c.get("/search", params={"types": "observation", "no_topic": True}).json()
    assert loose["total"] == 1 and loose["results"][0]["name"].startswith("The lamp")
    assert [h["name"][:8] for h in c.get("/search", params={"q": "flickers", "types": "observation", "no_topic": True}).json()["results"]] == ["The lamp"]
    topic = c.get("/search", params={"q": "granular flow", "types": "topic"}).json()["results"][0]["id"]
    assert len(c.get(f"/topic/{topic}/assets").json()["columns"]["observation"]) == 2
    home = c.get("/stats").json()
    assert home["entities"]["observation"] == 3
    monkeypatch.setattr(mcp_server, "client", lambda force=False: LocalClient(settings))
    assert json.loads(mcp_server.rhz_search("lamp flickers", types="observation"))[0]["type"] == "observation"
    assert "Fig. 2, inset" in mcp_server.rhz_get(hit["key"])
    out = json.loads(CliRunner().invoke(cli, ["--data-dir", str(settings.data_dir), "--json", "search", "lamp flickers", "--type", "observation"]).stdout)
    assert out[0]["name"].startswith("The lamp")


def test_a_withdrawn_export_takes_its_observations_along(session):
    r = ingest_text(session, text(**LINKED), "a.yaml")
    d = decisions.record(Graph(session), "retract", {"work": r.work_key})
    rebuild(session, backup=False)
    assert ents(session, "observation") == [] and search(session, "northern edge settling", Filters(scope="all")) == []
    decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    assert len(ents(session, "observation")) == 2
    assert search_page(session, "northern edge settling", Filters(types=("observation",)))["results"][0]["matched_evidence"][0]["evidence"] == "Fig. 2, inset"


# ---- cards: none means none ------------------------------------------------------------------------------------

def cards(s):
    return {c.entity_key: (c.origin, c.suspended) for c in s.execute(select(ReviewCard)).scalars()}


def test_no_cards_in_a_version_2_export_means_no_cards(session, library):
    """Version 1 keeps filling them in. The choice is made from the version the file was written in, not
    from the shape its row has in memory."""
    from rhizome import jobs

    before = cards(session)
    assert before  # the version 1 examples got theirs
    deep = yaml.safe_dump({**yaml.safe_load(example("deep-v2.yaml")), "review_cards": []}, sort_keys=False, allow_unicode=True)
    r = ingest_text(session, deep, "v2.yaml")
    assert r.ok, r.report
    session.commit()
    jobs.run_all()
    for _ in range(2):
        rebuild(session, backup=False)
        assert cards(session) == before


def test_cards_are_added_when_the_user_asks_and_go_again(session, library):
    from rhizome.services.cards import grade

    old = cards(session)
    r = ingest_text(session, text(**dict(LINKED, assets={"methods": [{"id": "d1", "name": "Tray tilter", "io": "tray → angle"}]})), "a.yaml")
    ex = entity_card(session, r.work_id)["exports"][0]
    assert ex["without_cards"] and cards(session) == old
    d = decisions.record(Graph(session), "make_cards", {"work": r.work_key, "sha": ex["sha"]})
    new = cards(session)
    assert set(new) - set(old) == {"method:tray tilter"}
    assert not entity_card(session, r.work_id)["exports"][0]["without_cards"]
    rebuild(session, backup=False)
    assert cards(session) == new
    learned = session.execute(select(ReviewCard).where(ReviewCard.entity_key.in_(old)).order_by(ReviewCard.id)).scalars().first().id
    grade(session, learned, 3)
    due = session.get(ReviewCard, learned).due
    decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    assert cards(session) == old
    assert session.get(ReviewCard, learned).due == due
    assert session.execute(select(func.count()).select_from(ReviewLog)).scalar_one() == 1


def test_asking_for_cards_where_there_is_nothing_to_ask_about_says_so(session):
    r = ingest_text(session, example("observation-v2.yaml"), "o.yaml")
    sha = entity_card(session, r.work_id)["exports"][0]["sha"]
    with pytest.raises(decisions.DecisionError, match="no effect"):
        decisions.record(Graph(session), "make_cards", {"work": r.work_key, "sha": sha})


def test_a_card_about_an_observation(session):
    r = ingest_text(session, text(**LINKED, review_cards=[{"q": "Which edge is faster?", "a": "The northern one.", "about": "o1"}]), "a.yaml")
    assert r.ok
    (key,) = cards(session)
    assert key.startswith("observation:") and cards(session)[key] == ("rxf", False)


def test_the_report_points_to_the_guide_of_its_own_version():
    r = load_rxf("rxf_version: 2\npaper: {}\nclaims: [{text: a}]\nobservations: [{id: o1, text: a}]\nassets: {methods: [{}], tools: []}\n")
    assert "instructions --version 2" in report_for("x.yaml", r)
