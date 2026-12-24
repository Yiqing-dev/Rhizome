# SPDX-License-Identifier: Apache-2.0
"""What assets of different topics have in common (R09: C1-C3)."""

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from rhizome import jobs
from rhizome.api.app import create_app
from rhizome.db.models import KV, DiscoveryState, Edge, Entity, Extraction, HumanDecision, Job, ReviewItem, utcnow
from rhizome.db.session import session_scope
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.ingest import ingest_text
from rhizome.pipeline.rebuild import rebuild
from rhizome.services import concepts, discovery_state
from rhizome.services.review import list_items, resolve
from rhizome.services.search import Filters, search

DROP = "Remove one component at a time and compare the output with the complete system"  # one line of thought
IDEAS = {  # paper -> (its topic, its idea, the abstraction behind it)
    1: ("chromatin", "Erase a histone mark at single loci", f"{DROP} of regulation."),
    2: ("robotics", "Switch off one gripper sensor per trial", f"{DROP} of control."),
    3: ("ecology", "Fence out one pollinator species per plot", f"{DROP} of the food web."),
    4: ("optics", "Coat a lens with graphene", "Zirconium vapour cools quickly beside marble."),
}


def paper(n, idea=None, **kw):
    topic, text, abstraction = idea or IDEAS[n]
    return yaml.safe_dump({
        "rxf_version": 2, "paper": {"title": f"Concept paper {n}", "doi": f"10.5555/rhz.con.{n}", "year": 2024},
        "topics": [{"name": topic, "relation": "about"}],
        "assets": {"ideas": [{"id": "i1", "text": text, "evidence": "Discussion", "abstraction": abstraction}]}, **kw}, sort_keys=False)


def add(s, *numbers, **kw):
    out = [ingest_text(s, paper(n, **kw), f"p{n}.yaml") for n in numbers]
    assert all(r.ok for r in out), out[0].report
    s.commit()
    return out


def waiting(s, mode=None):
    return [it for it in s.execute(select(ReviewItem).where(ReviewItem.kind == "concept", ReviewItem.status == "pending")
                                   .order_by(ReviewItem.id)).scalars() if mode is None or it.payload["mode"] == mode]


def idea(s, n):
    return s.execute(select(Entity).where(Entity.type == "idea", Entity.canonical_name == IDEAS[n][1])).scalar_one()


def members(s, concept_key):
    c = Graph(s).by_key(concept_key)
    return {(k, st) for k, st in s.execute(select(Entity.canonical_name, Edge.status).join(Edge, Edge.src == Entity.id).where(
        Edge.dst == c.id, Edge.type == "has_concept"))}


@pytest.fixture()
def grouped(session):
    add(session, 1, 2, 3, 4)
    out = concepts.discover(session)
    session.commit()
    return out


# ---- C1: when a scan starts, and that none is lost ---------------------------------------------------

def light(n):
    return yaml.safe_dump({"rxf_version": 1, "paper": {"title": f"Counted paper {n}", "doi": f"10.5555/rhz.cnt.{n}"}}, sort_keys=False)


def nightly(s):
    jobs._nightly(s, {})
    s.commit()
    return s.execute(select(func.count()).select_from(Job).where(Job.kind == "discover_concepts")).scalar_one()


def test_the_hundredth_paper_starts_exactly_one_scan(session):
    for n in range(99):
        assert ingest_text(session, light(n), f"{n}.yaml").ok
    assert ingest_text(session, light(5) + "\n", "again.yaml", replace=True).ok  # the same paper again
    session.commit()
    assert len(discovery_state.new_works(session)) == 99 and nightly(session) == 0
    assert ingest_text(session, light(99), "99.yaml").ok
    session.commit()
    assert nightly(session) == 1 and nightly(session) == 1  # one job, also when the timer comes round again
    job = session.execute(select(Job).where(Job.kind == "discover_concepts")).scalar_one().id
    assert jobs.run_job(job).status == "done"
    session.expire_all()
    assert discovery_state.new_works(session) == [] and nightly(session) == 1
    assert ingest_text(session, light(7) + "\n\n", "once more.yaml", replace=True).ok
    session.commit()
    assert discovery_state.new_works(session) == []


def test_a_withdrawn_or_merged_paper_is_counted_once(session):
    rs = [ingest_text(session, light(n), f"{n}.yaml") for n in range(3)]
    decisions.record(Graph(session), "retract", {"work": rs[0].work_key})
    rebuild(session, backup=False)
    assert len(discovery_state.new_works(session)) == 2
    concepts.discover(session)
    decisions.record(Graph(session), "merge", {"from": rs[1].work_key, "into": rs[2].work_key})
    rebuild(session, backup=False)
    assert discovery_state.new_works(session) == []


def test_a_scan_that_breaks_goes_on_without_gaps_or_doubles(session, monkeypatch):
    add(session, 1, 2, 3, 4)
    real = concepts._on_axis
    monkeypatch.setattr(concepts, "_on_axis", lambda s, axis, *a: 1 / 0 if axis == "principle" else real(s, axis, *a))
    with pytest.raises(ZeroDivisionError):
        concepts.discover(session)
    session.rollback()
    assert not waiting(session) and discovery_state.counts(session, "concepts") == {"pending": 4, "done": 0, "held": 0, "failed": 0, "old": 0}
    assert concepts.due(session)  # it is taken up again by itself
    monkeypatch.setattr(concepts, "_on_axis", real)
    first = concepts.discover(session)
    asked = [it.dedupe_key for it in waiting(session)]
    assert first["scanned"] == 4 and first["groups"] == len(asked) == len(set(asked)) == 2  # as an idea and as a principle
    assert concepts.discover(session)["scanned"] == 0 and [it.dedupe_key for it in waiting(session)] == asked
    assert not concepts.due(session)


def test_a_slice_that_is_over_hands_on(session, monkeypatch):
    add(session, 1, 2, 3, 4)
    monkeypatch.setattr(concepts, "BATCH", 2)
    turns = iter([None, "partial"])
    out = concepts.discover(session, stop=lambda: next(turns, "partial"))
    assert out["status"] == "partial" and discovery_state.waiting(session, "concepts") == 4 and not waiting(session)
    jid = jobs.enqueue(session, "discover_concepts", {}).id
    session.commit()
    j = jobs.run_job(jid)
    assert j.result["status"] == "done" and j.result["scanned"] == 4


def test_a_library_from_before_is_only_read_when_asked(session):
    add(session, 1, 2, 3)
    session.add(KV(k=discovery_state.BASELINE, v={"at": utcnow().isoformat(), "synthesis": None}))
    session.commit()
    assert discovery_state.new_works(session) == []
    assert concepts.discover(session)["scanned"] == 0 and discovery_state.counts(session, "concepts")["old"] == 3
    add(session, 4)
    assert concepts.discover(session)["scanned"] == 1
    assert concepts.discover(session, full=True)["scanned"] == 4 and waiting(session)


# ---- C2: groups across topics, several axes, and what fits nowhere -----------------------------------

def test_assets_of_different_topics_share_a_concept(grouped, session):
    (it,) = [x for x in waiting(session, "group") if x.payload["axis"] == "pattern"]
    assert {m["name"] for m in it.payload["members"]} == {IDEAS[n][1] for n in (1, 2, 3)}
    assert it.payload["works"] == 3 and it.payload["proposal"] is None and "component" in it.payload["words"]
    out = resolve(session, it.id, "accept", data={"name": "Knock out one part", "definition": "Take one part away and see what changes.",
                                                  "exclude": ["replacing the whole system"]})
    key = session.get(HumanDecision, out["decision_id"]).payload["key"]
    assert members(session, key) == {(IDEAS[n][1], "confirmed") for n in (1, 2, 3)}
    hits = search(session, "", Filters(types=("idea",), concept=key))
    assert {h["name"] for h in hits} == {IDEAS[n][1] for n in (1, 2, 3)}
    assert {h["name"] for h in search(session, "component", Filters(types=("idea",), concept="Knock out one part"))} == {h["name"] for h in hits}
    # what fits nowhere is neither forced into it nor lost
    rest = search(session, "", Filters(types=("idea",), no_concept="pattern"))
    assert [h["name"] for h in rest] == [IDEAS[4][1]]
    view = concepts.overview(session)
    assert view["axes"]["pattern"]["unclassified"] == 1 and view["axes"]["principle"]["unclassified"] == 4
    assert [(c["name"], c["members"]) for c in view["axes"]["pattern"]["concepts"]] == [("Knock out one part", 3)]


def test_an_asset_has_concepts_on_several_axes(grouped, session):
    for it in waiting(session, "group"):
        resolve(session, it.id, "accept", note=f"Shared {it.payload['axis']}")
    e = idea(session, 1)
    axes = {a["axis"] for a in session.execute(select(Entity.attrs).join(Edge, Edge.dst == Entity.id).where(
        Edge.src == e.id, Edge.type == "has_concept")).scalars()}
    assert axes == {"pattern", "principle"}


def test_without_a_model_a_concept_is_made_by_hand(grouped, session):
    g = Graph(session)
    it = waiting(session, "group")[0]
    with pytest.raises(ValueError, match="name"):
        resolve(session, it.id, "accept")
    assert it.status == "pending"
    lone = idea(session, 4)
    d = decisions.record(g, "create_concept", {"axis": "problem", "name": "Why things cool", "members": [lone.key]})
    assert members(session, d.payload["key"]) == {(IDEAS[4][1], "confirmed")}
    with pytest.raises(decisions.DecisionError, match="with this name"):
        decisions.record(g, "create_concept", {"axis": "problem", "name": "why things COOL"})
    decisions.record(g, "create_concept", {"axis": "principle", "name": "Why things cool"})  # another axis: another concept
    for bad in ({"axis": "topic", "name": "x"}, {"axis": "pattern", "name": "y", "members": [Graph(session).resolve_ref("chromatin").key]},
                {"axis": "pattern", "name": "z", "include": "one string"}):
        with pytest.raises(decisions.DecisionError):
            decisions.record(g, "create_concept", bad)


def test_two_alike_assets_of_one_paper_are_not_a_concept(session):
    text = yaml.safe_load(paper(1))  # three ideas, all from one paper
    text["assets"]["ideas"] = [{"id": f"i{n}", "text": IDEAS[n][1], "evidence": "x", "abstraction": IDEAS[n][2]} for n in (1, 2, 3)]
    assert ingest_text(session, yaml.safe_dump(text, sort_keys=False), "one.yaml").ok
    assert concepts.discover(session)["groups"] == 0 and not waiting(session)


# ---- C3: answers, and what follows from them -----------------------------------------------------------

def accept(s, name="Knock out one part"):
    it = next(x for x in waiting(s, "group") if x.payload["axis"] == "pattern")
    out = resolve(s, it.id, "accept", data={"name": name, "definition": "Take one part away."})
    s.commit()
    return it, s.get(HumanDecision, out["decision_id"])


def test_an_answer_survives_a_rebuild_and_can_be_taken_back(grouped, session):
    it, d = accept(session)
    before = members(session, d.payload["key"])
    rebuild(session, backup=False)
    assert members(session, d.payload["key"]) == before and session.get(ReviewItem, it.id).status == "resolved"
    assert decisions.revoke(Graph(session), d.id)
    rebuild(session, backup=False)
    assert Graph(session).by_key(d.payload["key"]) is None and session.get(ReviewItem, it.id).status == "pending"
    again = resolve(session, it.id, "accept", note="Another name")
    assert members(session, session.get(HumanDecision, again["decision_id"]).payload["key"]) == before


def test_a_refused_group_is_not_suggested_again_until_that_is_taken_back(grouped, session):
    for it in waiting(session):
        out = resolve(session, it.id, "reject")
    assert not waiting(session)
    assert concepts.discover(session, full=True)["groups"] == 0 and not waiting(session)
    rebuild(session, backup=False)
    assert not waiting(session)
    decisions.revoke(Graph(session), out["decision_id"])
    assert [x.id for x in waiting(session)] == [it.id]


def test_new_assets_are_offered_to_the_concept_there_is(grouped, session):
    _it, d = accept(session)
    key = d.payload["key"]
    more = {5: ("cooking", "Leave out one spice per batch", f"{DROP} of flavour."), 6: ("music", "Mute one instrument per take", f"{DROP} of the band.")}
    for n, x in more.items():
        add(session, n, idea=x)
    concepts.discover(session)
    (q,) = waiting(session, "members")
    assert q.payload["concept"] == key and {m["name"] for m in q.payload["members"]} == {x[1] for x in more.values()}
    assert not [x for x in waiting(session, "group") if x.payload["axis"] == "pattern"]  # no second concept of the same
    yes = next(m["key"] for m in q.payload["members"] if m["name"] == more[5][1])
    with pytest.raises(ValueError):
        resolve(session, q.id, "accept", data={"members": [idea(session, 4).key]})
    out = resolve(session, q.id, "accept", data={"members": [yes]})
    assert (more[5][1], "confirmed") in members(session, key) and (more[6][1], "rejected") in members(session, key)
    concepts.discover(session, full=True)
    assert not waiting(session, "members")  # the no is remembered
    rebuild(session, backup=False)
    assert (more[6][1], "rejected") in members(session, key)
    decisions.revoke(Graph(session), out["decision_id"])
    rebuild(session, backup=False)
    assert len(members(session, key)) == 3 and [x.id for x in waiting(session, "members")] == [q.id]


def test_another_definition_asks_again_and_keeps_what_was_confirmed(grouped, session):
    _it, d = accept(session)
    key, g = d.payload["key"], Graph(session)
    add(session, 5, idea=("cooking", "Leave out one spice per batch", f"{DROP} of flavour."))
    concepts.discover(session)
    (old,) = waiting(session, "members")
    topics = session.execute(select(func.count()).select_from(Edge).where(Edge.type.in_(("about", "applicable_to", "is_a")))).scalar_one()
    edit = decisions.record(g, "edit_concept", {"key": key, "definition": f"{DROP}, in living systems only."})
    assert old.status == "obsolete" and len(members(session, key)) == 3
    view = concepts.overview(session)["axes"]["pattern"]["concepts"][0]
    assert (view["definition"], view["older_definition"]) == (f"{DROP}, in living systems only.", 3)
    assert concepts.match(session, key)["members"] == 1  # asked again, under the new definition
    assert waiting(session, "members")[0].payload["version"] == 2
    checked = decisions.record(g, "tag_concept", {"concept": key, "add": [idea(session, 1).key]})
    assert concepts.overview(session)["axes"]["pattern"]["concepts"][0]["older_definition"] == 2
    rebuild(session, backup=False)
    assert concepts.overview(session)["axes"]["pattern"]["concepts"][0]["older_definition"] == 2 and checked.payload["version"] == 2
    assert session.execute(select(func.count()).select_from(Edge).where(Edge.type.in_(("about", "applicable_to", "is_a")))).scalar_one() == topics
    with pytest.raises(decisions.DecisionError, match="nothing to change"):
        decisions.record(Graph(session), "edit_concept", {"key": key, "definition": f"{DROP}, in living systems only."})
    decisions.revoke(Graph(session), edit.id)
    rebuild(session, backup=False)
    assert Graph(session).by_key(key).attrs["definition"] == "Take one part away."


def test_merging_groups_and_concepts(grouped, session):
    _it, d = accept(session)
    key, g = d.payload["key"], Graph(session)
    other = decisions.record(g, "create_concept", {"axis": "pattern", "name": "Leave one out", "members": [idea(session, 4).key]}).payload["key"]
    wrong = decisions.record(g, "create_concept", {"axis": "problem", "name": "Something else"}).payload["key"]
    with pytest.raises(decisions.DecisionError, match="different kinds"):
        decisions.record(g, "merge", {"from": wrong, "into": key})
    m = decisions.record(g, "merge", {"from": other, "into": key})
    assert len(members(session, key)) == 4 and Graph(session).by_key(other).key == key
    rebuild(session, backup=False)
    assert len(members(session, key)) == 4
    decisions.revoke(Graph(session), m.id)
    rebuild(session, backup=False)
    assert len(members(session, key)) == 3 and len(members(session, other)) == 1
    q = next(x for x in waiting(session, "group") if x.payload["axis"] == "principle")
    with pytest.raises(ValueError, match="same kind"):
        resolve(session, q.id, "merge", note=key)
    home = decisions.record(Graph(session), "create_concept", {"axis": "principle", "name": "Parts and wholes"}).payload["key"]
    resolve(session, q.id, "merge", note=home)
    assert len(members(session, home)) == 3


def test_a_rename_keeps_the_key_and_a_rejected_concept_leaves(grouped, session):
    _it, d = accept(session)
    key = d.payload["key"]
    decisions.record(Graph(session), "rename", {"key": key, "name": "Take one away"})
    rebuild(session, backup=False)
    assert Graph(session).by_key(key).canonical_name == "Take one away" and len(members(session, key)) == 3
    decisions.record(Graph(session), "reject_entity", {"key": key})
    assert not concepts.overview(session)["axes"]["pattern"]["concepts"]
    assert idea(session, 1).status != "rejected"


def test_questions_about_what_is_gone_leave_the_queue(grouped, session):
    before = waiting(session)
    assert before
    for n in (1, 2):
        decisions.record(Graph(session), "reject_entity", {"key": idea(session, n).key})
    rebuild(session, backup=False)
    assert not waiting(session)


# ---- models and interfaces -------------------------------------------------------------------------------

class Namer:
    def __init__(self, name):
        self.name, self.calls = name, []

    def propose_concept(self, axis, texts):
        self.calls.append(texts)
        return "Leave one out", "Take one part away and compare.", ["one part at a time"], ["all parts"], [], []


def test_only_a_free_model_is_asked_by_itself(session, monkeypatch):
    import rhizome.inference as inference

    add(session, 1, 2, 3, 4)
    paid = Namer("anthropic")
    monkeypatch.setattr(inference, "get_backend", lambda: paid)
    assert concepts.discover(session)["named"] == 0 and not paid.calls
    assert concepts.discover(session, ask=True)["named"] == 2 and len(paid.calls) == 2
    assert concepts.discover(session, ask=True)["named"] == 0 and len(paid.calls) == 2
    it = waiting(session)[0]
    assert it.status == "pending" and it.payload["proposal"]["name"] == "Leave one out"  # a suggestion, no concept yet
    assert not session.execute(select(Entity).where(Entity.type == "concept")).first()
    d = session.get(HumanDecision, resolve(session, it.id, "accept")["decision_id"])
    assert d.payload["generated_by"] == "model" and d.payload["prompt_version"] == concepts.PROMPT_VERSION


def test_over_the_api(session, settings):
    add(session, 1, 2, 3, 4)
    app = create_app(settings, start_worker=False)
    api = TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})
    assert api.post("/jobs", json={"kind": "discover_concepts"}).status_code == 422
    j = api.post("/discovery", json={}).json()
    assert j["kind"] == "discover_concepts" and api.post("/discovery", json={}).json()["id"] == j["id"]
    assert api.post("/discovery", json={"kind": "everything"}).status_code == 422
    jobs.run_job(j["id"])
    q = api.get("/review", params={"kind": "concept"}).json()["items"]
    last = q[-1]["id"]  # what a link points to comes first, also when it lies beyond the page
    assert [x["id"] for x in api.get("/review", params={"kind": "concept", "limit": 1, "first": last}).json()["items"]] == [last]
    assert api.get("/review", params={"kind": "concept", "first": 10**6}).json()["items"] == q
    it = next(x for x in q if x["payload"]["axis"] == "pattern")
    assert it["actions"] == ["accept", "merge", "reject", "skip"] and len(it["context"]["members"]) == 3
    assert api.post(f"/review/{it['id']}", json={"action": "accept"}).status_code == 422
    assert api.post(f"/review/{it['id']}", json={"action": "accept", "data": {"title": "x"}}).status_code == 422
    r = api.post(f"/review/{it['id']}", json={"action": "accept", "data": {"name": "Knock out one part"}}).json()
    c = api.get("/concepts").json()["axes"]["pattern"]["concepts"][0]
    assert c["members"] == 3 and r["decision_id"]
    assert len(api.get("/search", params={"concept": c["key"], "types": "idea"}).json()["results"]) == 3
    card = api.get(f"/entity/{c['id']}").json()
    assert card["type"] == "concept" and card["name"] == "Knock out one part"
    assert api.get("/concepts", headers={"Authorization": "x"}).status_code == 401


def test_a_snapshot_has_the_concepts_and_not_the_backlog(grouped, session, settings, tmp_path):
    import sqlite3

    from rhizome.services.snapshot import make_snapshot

    accept(session)
    session.commit()
    with sqlite3.connect(make_snapshot(settings, tmp_path / "s.db")) as c:
        assert c.execute("select count(*) from entity where type = 'concept'").fetchone()[0] == 1
        assert c.execute("select count(*) from discovery_state").fetchone()[0] == 0


def test_list_items_shows_the_assets_with_their_papers(grouped, session):
    it = list_items(session, "concept")["items"][0]
    m = it["payload"]["members"][0]
    now = it["context"]["members"][m["key"]]
    assert now["papers"][0]["title"].startswith("Concept paper") and now["name"] == m["name"]
    assert session.execute(select(func.count()).select_from(Extraction)).scalar_one() == 4
    assert session.execute(select(func.count()).select_from(DiscoveryState)).scalar_one() == 8  # 4 assets and 4 papers


def test_the_job_is_not_started_by_an_import(settings):
    with session_scope() as s:
        add(s, 1, 2, 3)
        assert not s.execute(select(Job).where(Job.kind == "discover_concepts")).first()


def test_a_concept_made_by_hand_looks_for_its_members(grouped, session, settings):
    app = create_app(settings, start_worker=False)
    api = TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})
    one = idea(session, 1)
    r = api.post("/decision", json={"op": "create_concept", "payload": {"axis": "pattern", "name": "Remove one part at a time", "members": [one.key],
                                                                         "definition": f"{DROP}."}})  # the test's embedder knows words, not meanings
    assert r.status_code == 200 and r.json()["rebuild_job"] is None
    j = session.execute(select(Job).where(Job.kind == "discover_concepts", Job.status == "queued")).scalar_one()
    key = j.payload["concept"]
    session.commit()
    jobs.run_job(j.id)
    session.expire_all()
    # only asked: the one named by hand is the one that belongs
    assert members(session, key) == {(one.canonical_name, "confirmed")} and [it.payload["concept"] for it in waiting(session, "members")] == [key]
    log = api.get("/decisions").json()
    d = log["decisions"][0]
    assert d["op"] == "create_concept" and log["names"][key]["name"] == "Remove one part at a time" and log["names"][one.key]["type"] == "idea"
    assert api.post("/decision", json={"op": "edit_concept", "payload": {"key": key, "definition": "Another one"}}).status_code == 200
    session.expire_all()
    assert not waiting(session, "members")  # asked under the old definition
    assert session.execute(select(func.count()).select_from(Job).where(Job.kind == "discover_concepts", Job.status == "queued")).scalar_one() == 1
