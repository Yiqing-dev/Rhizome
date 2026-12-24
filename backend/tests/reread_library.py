# SPDX-License-Identifier: Apache-2.0
"""A small invented library to ask again: two papers with their text, one with a supplement and a report,
and one paper that is only an export."""

from __future__ import annotations

import yaml
from sqlalchemy import func, select

from rhizome.db.models import AccessLog, Edge, Entity, HumanDecision, Job, KV, ReviewCard, ReviewItem, ReviewLog, VectorCache
from rhizome.pipeline.graph import Graph
from rhizome.pipeline.ingest import ingest_text
from rhizome.services import documents

from reading_fakes import pdf

QUESTION = "Does wallabine lower tumour burden in quolls of both sexes?"
CLAIM = "Wallabine lowers tumour burden in quolls."
MAIN = [["Wallabine in quolls", "Abstract. Wallabine lowers tumour burden in quolls by 41 percent."],
        ["Results. Tumour burden fell in 48 quolls given wallabine, and the fall was larger above 30 mg.",
         "Figure 2. Tumour burden after wallabine.", "Animals were kept in pairs and fed twice a day."]]
SEXES = "In male quolls wallabine did not lower tumour burden at any dose, n = 14."
SUPPLEMENT = [["Supplementary Note 3. Sexes.", SEXES], ["Supplementary Note 4. Housing.", "Straw was changed on Mondays."]]
SECOND = [["Wallabine and lemurs", "Abstract. In lemurs wallabine raises tumour burden of both sexes at 5 mg."]]
SECOND_ONLY = "lemurs"
REPORT = "# Report\n\n## 1. Doubts\n\nThe effect of wallabine on tumour burden is shown in Figure 2; sexes are not told apart.\n"


def paper(n: int, title: str, **kw) -> str:
    return yaml.safe_dump({"rxf_version": 2, "paper": {"title": title, "doi": f"10.5555/rhz.reread.{n}", "year": 2023}, "tldr": [f"Summary {n}."], **kw}, sort_keys=False)


def fill(s) -> dict[str, Entity]:
    first = ingest_text(s, paper(1, "Wallabine in quolls", topics=[{"id": "t1", "name": "wallabine", "relation": "about"}],
                                 claims=[{"id": "c1", "text": CLAIM, "stance": "supports", "evidence": "Fig. 2", "evidence_type": "causal"}],
                                 user_insights=[{"id": "u1", "text": "My own hunch about bandicoots."}],
                                 review_cards=[{"q": "What does wallabine do?", "a": "It lowers tumour burden."}]), "one.yaml", pdf(MAIN))
    second = ingest_text(s, paper(2, "Wallabine and lemurs"), "two.yaml", pdf(SECOND))
    third = ingest_text(s, paper(3, "Wallabine without a file", claims=[{"id": "c1", "text": "Wallabine lowers tumour burden in both sexes of bats.",
                                                                        "stance": "supports", "evidence": "Table 1", "evidence_type": "causal"}]), "three.yaml")
    assert first.ok and second.ok and third.ok, (first.report, second.report, third.report)
    g = Graph(s)
    works = {n: g.by_id(r.work_id) for n, r in (("one", first), ("two", second), ("three", third))}
    documents.attach(s, works["one"], pdf(SUPPLEMENT, "si"), role="supplement", name="notes.pdf")
    documents.attach(s, works["one"], REPORT.encode(), role="report", name="report.md")
    s.commit()
    documents.index_all(s)
    s.commit()
    return works


def counted(s) -> dict[str, int]:
    """Rows of everything a preview must not touch."""
    return {m.__tablename__: s.execute(select(func.count()).select_from(m)).scalar_one()
            for m in (AccessLog, Edge, Entity, HumanDecision, Job, KV, ReviewCard, ReviewItem, ReviewLog, VectorCache)}


def passage(plan: dict, words: str) -> dict:
    return next(x for w in plan["papers"] for x in w["passages"] if words in x["snippet"])
