# SPDX-License-Identifier: Apache-2.0
"""What the topic page, the claim page, the local graph and the topic map are drawn from."""
from types import SimpleNamespace

import pytest

from rhizome.db.models import Work
from rhizome.pipeline import decisions
from rhizome.pipeline.graph import Graph
from rhizome.services.views import (claim_balance, entity_card, neighbors, topic_assets, topic_map, topic_overview,
                                    topic_papers)


@pytest.fixture()
def lib(session):
    """Topic grn with a sub-topic motifs. Papers 1 and 2 are about them, 3 only applies to grn, 4 is
    linked both ways and has no year, 5 is rejected."""
    g = Graph(session)

    def add(kind, name):
        return g.create(kind, f"{kind}:{name}", name, embed=False)

    def paper(n, year):
        w = add("work", f"paper {n}")
        session.flush()
        session.get(Work, w.id).year = year
        return w

    x = SimpleNamespace(g=g, add=add, paper=paper, grn=add("topic", "grn"), motifs=add("topic", "motifs"), other=add("topic", "other"),
                        scenic=add("method", "SCENIC"), pando=add("method", "Pando"), d1=add("dataset", "D1"), d2=add("dataset", "D2"),
                        p={n: paper(n, y) for n, y in ((1, 2020), (2, 2021), (3, 2021), (4, None), (5, 2020))})
    link = x.link = lambda a, b, t, **attrs: g.upsert_edge(a, b, t, attrs=attrs or None)
    link(x.motifs, x.grn, "is_a")
    link(x.p[1], x.grn, "about")
    link(x.p[2], x.motifs, "about")
    link(x.p[2], x.grn, "about")  # through both: still one paper
    link(x.p[3], x.grn, "applicable_to")
    link(x.p[4], x.grn, "about")
    link(x.p[4], x.motifs, "applicable_to")
    link(x.p[5], x.grn, "about")
    x.p[5].status = "rejected"
    for n in (1, 2, 5):
        link(x.p[n], x.scenic, "uses")
        link(x.p[n], x.d1, "uses")
    link(x.p[1], x.pando, "evaluates")
    link(x.p[3], x.pando, "proposes")
    link(x.p[3], x.d2, "produces")
    session.flush()
    return x


def test_papers_about_a_topic_are_told_from_papers_it_only_applies_to(session, lib):
    o = topic_overview(session, lib.grn.id, "auto")
    assert o["scope"] == "about" and o["papers"] == {"about": 3, "applicable": 1, "all": 4}
    assert o["timeline"] == [{"year": 2020, "about": 1, "applicable": 0}, {"year": 2021, "about": 1, "applicable": 1}]
    assert o["undated"] == {"about": 1, "applicable": 0}
    works = {scope: {w["name"] for w in topic_assets(session, lib.grn.id, scope=scope)["columns"]["work"]}
             for scope in ("about", "applicable", "all")}
    assert works == {"about": {"paper 1", "paper 2", "paper 4"}, "applicable": {"paper 3"},
                     "all": {"paper 1", "paper 2", "paper 3", "paper 4"}}
    # its assets follow: Pando is proposed by the applicable paper and evaluated by one about the topic
    assert {m["name"] for m in topic_assets(session, lib.grn.id, scope="applicable")["columns"]["method"]} == {"Pando"}


def test_a_topic_no_paper_is_about_shows_all_of_its_papers(session, lib):
    lib.link(lib.p[3], lib.other, "applicable_to")
    assert topic_overview(session, lib.other.id, "auto")["scope"] == "all"
    assert topic_assets(session, lib.other.id, scope="auto")["totals"]["work"] == 1
    # an old client that names no scope still gets every paper
    assert topic_assets(session, lib.grn.id)["totals"]["work"] == 4


def test_a_year_narrows_the_page_but_not_the_timeline(session, lib):
    whole, one = topic_overview(session, lib.grn.id, "all"), topic_overview(session, lib.grn.id, "all", 2021)
    assert one["timeline"] == whole["timeline"]
    assert one["papers"] == {"about": 1, "applicable": 1, "all": 2}
    assert topic_assets(session, lib.grn.id, scope="all", year=2021)["totals"]["work"] == 2
    assert {m["name"]: m["papers"] for m in one["matrix"]["methods"]} == {"Pando": 1, "SCENIC": 1}


def test_method_by_dataset_counts_are_the_papers_behind_them(session, lib):
    m = topic_overview(session, lib.grn.id, "all")["matrix"]
    cells = {(c["method"], c["dataset"]): c["papers"] for c in m["cells"]}
    assert cells == {(lib.scenic.id, lib.d1.id): 2, (lib.pando.id, lib.d1.id): 1, (lib.pando.id, lib.d2.id): 1}
    for (method, dataset), n in cells.items():
        found = topic_papers(session, lib.grn.id, [method, dataset], "all")
        assert found["total"] == len(found["papers"]) == n
    newest = topic_papers(session, lib.grn.id, [lib.scenic.id, lib.d1.id], "all")["papers"][0]
    assert newest["name"] == "paper 2" and newest["roles"][str(lib.scenic.id)] == ["uses"]


def argue(lib):
    """'more is better' (papers 1 and 2) against 'more is not better' (paper 3); paper 4 argues
    against the first without stating the second."""
    yes, no = lib.add("claim", "more is better"), lib.add("claim", "more is not better")
    lib.link(lib.p[1], yes, "supports", strength="weak", boundary="human only")
    lib.link(lib.p[2], yes, "supports", strength="strong")
    lib.link(lib.p[3], no, "supports", strength="medium")
    lib.link(lib.p[4], yes, "contradicts", strength="medium")
    decisions.record(lib.g, "contradict", {"a": yes.key, "b": no.key})
    return yes, no


def test_both_sides_of_a_claim(session, lib):
    yes, no = argue(lib)
    b = claim_balance(session, yes)
    assert [(p["paper"], p["strength"]) for p in b["supports"]] == [("paper 2", "strong"), ("paper 1", "weak")]
    assert b["supports"][1]["boundary"] == "human only"
    assert {p["paper"]: p["states"] for p in b["contradicts"]} == {"paper 3": no.id, "paper 4": None}
    assert [c["id"] for c in b["opposing"]] == [no.id]
    assert entity_card(session, yes.id, touch_access=False)["balance"] == b
    assert "balance" not in entity_card(session, lib.scenic.id, touch_access=False)


def test_a_disagreement_is_listed_once_with_each_paper_on_one_side(session, lib):
    yes, no = argue(lib)
    (d,) = topic_overview(session, lib.grn.id, "all")["disagreements"]
    sides = {d["claim"]["id"]: {p["paper"] for p in d["for"]}, d["opposing"]["id"]: {p["paper"] for p in d["against"]}}
    assert sides == {yes.id: {"paper 1", "paper 2"}, no.id: {"paper 3", "paper 4"}}
    lone = lib.add("claim", "roots are long")
    lib.link(lib.p[1], lone, "supports")
    lib.link(lib.p[2], lone, "contradicts")
    found = topic_overview(session, lib.grn.id, "all")["disagreements"]
    assert len(found) == 2 and found[1]["opposing"] is None and len(found[1]["against"]) == 1


def test_the_map_counts_a_paper_once_and_links_topics_that_share_papers(session, lib):
    for n in (1, 2, 3):
        lib.link(lib.p[n], lib.other, "about")
    m = topic_map(session)
    by = {n["name"]: n for n in m["nodes"]}
    assert by["grn"]["counts"]["work"] == 3 and by["grn"]["counts"]["applicable"] == 1 and by["grn"]["size"] == 4
    assert by["grn"]["counts"]["method"] == 2 and by["grn"]["counts"]["dataset"] == 1  # of the papers about it
    assert by["grn"]["family"] == by["motifs"]["family"] != by["other"]["family"]
    pairs = {frozenset((e["a"], e["b"])): e["papers"] for e in m["shared"]}
    assert pairs == {frozenset((lib.grn.id, lib.other.id)): 3}  # a parent and its child always share: not a link
    lib.motifs.status = "rejected"
    session.flush()
    assert "motifs" not in {n["name"] for n in topic_map(session)["nodes"]}


def test_a_method_in_many_papers_still_shows_what_it_is_used_with(session, lib):
    common, rare = lib.add("dataset", "common"), lib.add("dataset", "rare")
    for n in range(40):
        w = lib.paper(100 + n, 2000 + n % 20)
        lib.link(w, lib.scenic, "uses")
        lib.link(w, common, "uses")
        if n < 2:
            lib.link(w, rare, "uses")
    page = neighbors(session, lib.scenic.id, hops=2, limit=20)  # ten nodes
    second = [n for n in page["nodes"] if n["hop"] == 2]
    assert page["has_more"] and second[0]["name"] == "common" and second[0]["links"] == 40
    assert sum(n["hop"] == 1 for n in page["nodes"]) == 6
    # page after page, every node comes exactly once
    seen, at = [], 0
    while at < page["total_nodes"] - 1:
        seen += [n["id"] for n in neighbors(session, lib.scenic.id, hops=2, limit=20, offset=at)["nodes"] if n["hop"]]
        at += 9
    assert len(seen) == len(set(seen)) == page["total_nodes"] - 1


def test_topic_endpoints(settings, session, lib):
    from fastapi.testclient import TestClient

    from rhizome.api.app import create_app

    session.commit()
    app = create_app(settings, start_worker=False)
    c = TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})
    t = f"/topic/{lib.grn.id}"
    assert c.get(f"{t}/overview", params={"scope": "auto", "year": 2020}).json()["papers"]["about"] == 1
    assert c.get(f"{t}/assets", params={"scope": "applicable"}).json()["scope"] == "applicable"
    r = c.get(f"{t}/papers", params={"having": [lib.scenic.id, lib.d1.id], "scope": "about"}).json()
    assert r["total"] == 2 and r["papers"][0]["roles"][str(lib.d1.id)] == ["uses"]
    assert c.get(f"{t}/overview", params={"scope": "nearby"}).status_code == 422
    assert c.get(f"{t}/papers").status_code == 422
    assert c.get(f"/topic/{lib.scenic.id}/overview").status_code == 404
