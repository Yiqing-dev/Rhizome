# SPDX-License-Identifier: Apache-2.0
"""Deep review v3: any number of arguments, innovations or notes is fine, nothing is made up, and the
older prompt still works."""

import copy

import pytest
import yaml
from sqlalchemy import select

from reading_fakes import IDENT, Client, pdf
from rhizome.inference import reconcile

BIOLOGY = """## Input coverage
- Body text and three figures; supplement not provided, so sample sizes per group cannot be checked.

## Overview
A knock-out study.

## Evidence and reasoning
- Loss of Pax6 stops lens formation (causal, supports), n not reported [Fig. 1].

## Limits and criticism
None found

## Reusable content

## Remaining observations
- Two of the twelve samples come from the same litter [Methods].

## Not verified
- Sample sizes: Table S1 was not provided.
"""

METHOD = "## Evidence and reasoning\n" + "\n".join(f"- Step {i} of the argument holds when sampling is dense [Fig. {i % 3 + 1}]." for i in range(1, 9)) + """

## Reusable content
### Methods
- Independent innovation A: velocity from one snapshot [Fig. 1].
- Independent innovation B: an uncertainty estimate for sparse sampling [Fig. 3].
- The objective resembles optimal transport; the masses are not conserved here [model inference] [Fig. 3].
"""

RESOURCE = """## Reusable content
- Data sets:
  - GSE900001, retina, 12 samples, paired [Table 2]
  - The same animals imaged a week later [Fig. 1]
1. Metadata lists the operator for each plate [Methods]

A closing paragraph about access, without a place.
"""


@pytest.mark.parametrize("text, n, checks", [
    (BIOLOGY, 2, 0), (METHOD, 11, 0), (RESOURCE, 4, 1), (BIOLOGY + METHOD, 13, 0), ("## Overview\nNothing to add.\n", 0, 0)])
def test_any_number_of_notes(settings, text, n, checks):
    out = reconcile.report_notes(text)
    assert len(out["items"]) == n and sum(x["needs_check"] for x in out["items"]) == checks
    assert [x["id"] for x in out["items"]] == [f"deep:{i:03d}" for i in range(1, n + 1)]
    assert reconcile.report_notes(text) == out  # the same report always gets the same ids


def test_what_the_report_says_about_itself_is_kept_apart(settings):
    out = reconcile.report_notes(BIOLOGY)
    assert "not provided" in out["coverage"][0] and out["open_ends"] == ["Sample sizes: Table S1 was not provided."]
    first = out["items"][0]
    assert first["locator"] == "Fig. 1" and first["section"] == "Evidence and reasoning" and not first["inferred"]
    transport = reconcile.report_notes(METHOD)["items"][-1]
    assert transport["inferred"] and transport["locator"] == "Fig. 3" and transport["context"] == "Methods"
    data = reconcile.report_notes(RESOURCE)["items"][0]
    assert data["text"].startswith("GSE900001") and data["context"] == "Data sets"


def rxf(**more):
    return {"rxf_version": 2, "language": "en", "depth": "deep", "prompt_version": "deep-review-v3",
            "paper": {"doi": IDENT["doi"], "title": IDENT["title"], "year": 2026}, "tldr": ["A study."],
            "claims": [{"id": "c1", "text": "Pax6 is needed for the lens", "evidence_type": "causal", "evidence": "Fig. 1"}], **more}


def read(session, client, mode="deep", **kw):
    pytest.importorskip("anthropic")
    from rhizome.inference.reader import read_paper

    return read_paper(session, pdf(), "lin.pdf", client=client, model="claude-opus-5-5", lang="en", mode=mode, **kw)


def block(doc):
    return "```yaml\n" + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True) + "```"


def test_deep_loads_the_new_prompt_and_exports_version_2(settings, session):
    from rhizome.db.models import Extraction, ReviewCard

    c = Client({"identify": [IDENT], "review": [BIOLOGY], "export": [block(rxf())]})
    out = read(session, c)
    assert out["status"] == "done" and c.stages == ["identify", "review", "export"], out
    review = c.calls[1]["messages"][0]["content"][-1]["text"]
    assert "deep-review-v3" in review and "deep-review-v2" not in review and "角色" not in review
    export = c.calls[2]["messages"][-1]["content"]
    assert "RXF" in export and "deep-review-v3" in export and "rxf_version: 2" in export
    assert "RXF" not in str(c.calls[1]["system"]) + review  # the library's rules come after the reading
    ex = session.execute(select(Extraction).where(Extraction.id == out["ingest"]["extraction_id"])).scalar_one()
    assert ex.schema_version == "rxf-v2" and ex.prompt_version == "deep-review-v3" and ex.meta["reader"]["mode"] == "deep"
    assert session.execute(select(ReviewCard)).first() is None  # it wrote none, so there are none


def test_the_older_prompt_is_still_what_legacy_uses(settings, session):
    from conftest import example

    c = Client([IDENT, "# Review", example("deep-with-ids.yaml")])
    out = read(session, c, mode="legacy")
    assert out["status"] == "done" and "deep-review-v2" in c.calls[1]["messages"][-1]["content"]


@pytest.mark.parametrize("fake, where", [
    ({"user_insights": [{"id": "u1", "text": "I think this explains my data"}]}, "user_insights"),
    ({"assets": {"ideas": [{"id": "i1", "text": "Use it for the cornea", "origin": "user"}]}}, "origin"),
    ({"observations": [{"id": "o1", "text": "Two samples share a litter", "evidence": "Methods", "significance": "may bias",
                        "interpretation_origin": "user"}]}, "interpretation_origin")])
def test_a_made_up_user_is_not_let_in(settings, session, fake, where):
    from rhizome.db.models import Entity

    bad, good = rxf(**fake), rxf()
    c = Client({"identify": [IDENT], "review": [BIOLOGY], "export": [block(bad), block(good)]})
    out = read(session, c)
    assert out["status"] == "done" and c.stages[-2:] == ["export", "export"]
    assert where in c.calls[-1]["messages"][-1]["content"] and "nobody discussed" in c.calls[-1]["messages"][-1]["content"]
    # and when it insists, nothing is stored
    other = copy.deepcopy(bad)
    other["paper"] = {"title": "Another paper", "doi": "10.5555/rhz.reading.2"}
    c = Client({"identify": [{**IDENT, "doi": "10.5555/rhz.reading.2", "title": "Another paper"}], "review": [BIOLOGY],
                "export": [block(other), block(other)]})
    out = read(session, c)
    assert out["status"] == "invalid" and where in out["errors"] and len(c.calls) == 4
    assert not [e for e in session.execute(select(Entity).where(Entity.type == "work")).scalars() if e.canonical_name == "Another paper"]


def test_instructions_exist_in_both_languages(settings):
    from rhizome.inference import prompts
    from rhizome.rxf.guide import instructions

    assert "请" in prompts.template("deep-review-v3", "zh_CN") and "careful reviewer" in prompts.template("deep-review-v3", "en")
    assert instructions("zh_CN", 2) != instructions("en", 2) and "user_insights" in instructions("en", 2)
