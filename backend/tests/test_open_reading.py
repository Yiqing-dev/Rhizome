# SPDX-License-Identifier: Apache-2.0
"""What each reading is told, and what is made of its notes. Without the API package: these are the
rules that must hold wherever the code runs."""

import json

import pytest

from reading_fakes import PAGES, pdf, said
from rhizome.inference import contexts, prompts, reconcile
from rhizome.pipeline.pdf import read_pages

PAPER = [("main", {"type": "base64", "media_type": "application/pdf", "data": "UEFQRVI="}),
         ("si1", {"type": "text", "media_type": "text/plain", "data": "gene\tvalue"})]

NOTES = """### 稀疏采样会让估计失效
位置：Fig. 3
语境：小鼠视网膜，单次快照
原文说明：每组少于 50 个细胞时估计失效。
判断：这个门槛可以直接用来筛数据。
问题：哪些方法在稀疏时间点上会失败？

### 说不清用途，但不想丢
位置：Methods
语境：1e6 个细胞以内
原文说明：运行时间随 n log n 增长。

这一段没有按版式写，只是随手记下拟时序只给出顺序。

## 覆盖
- 没有提供补充材料
- Fig. 2 无法辨认
"""


def test_the_open_reading_sees_the_paper_and_its_own_prompt_only(settings, library, session, monkeypatch):
    from rhizome.rxf import guide
    from rhizome.services import vocab

    monkeypatch.setattr(guide, "instructions", lambda *a, **k: "SENTINEL-RXF")
    monkeypatch.setattr(vocab, "export_vocab", lambda *a, **k: "SENTINEL-VOCABULARY")
    for lang in ("zh_CN", "en"):
        system = contexts.system(lang)
        opened = {"system": system, "messages": contexts.open_reading(PAPER, lang)}
        deep = {"system": system, "messages": contexts.deep_review(PAPER, lang)}
        assert opened["messages"][0]["content"][:2] == deep["messages"][0]["content"][:2]  # the same paper, once each
        assert [b["title"] for b in opened["messages"][0]["content"][:2]] == ["main", "si1"]
        for text in (said(opened), said(deep)):
            low = text.lower()
            assert "sentinel" not in low and "rxf" not in low and "yaml" not in low and "vocabulary" not in low.replace("no vocabulary has", "")
        text = said(opened).lower()
        for told in ("computational", "计算生物", "rhizome", "claim", "dataset", "数据集", "论断", "deep-review"):
            assert told not in text, told
        assert contexts.identify(PAPER)[0]["content"][0]["title"] == "main" and len(contexts.identify(PAPER)[0]["content"]) == 2
    # both readings share one prefix, so the paper is paid for in full only once
    a, b = contexts.open_reading(PAPER, "en")[0]["content"], contexts.deep_review(PAPER, "en")[0]["content"]
    assert a[1]["cache_control"] and json.dumps(a[:2]) == json.dumps(b[:2]) and a[2] != b[2]


def test_a_context_is_built_anew_each_time(settings):
    first = contexts.open_reading(PAPER, "en")
    first[0]["content"][0]["source"]["data"] = "changed"
    first[0]["content"].append({"type": "text", "text": "LEFT-OVER"})
    assert "LEFT-OVER" not in said({"system": contexts.system("en"), "messages": contexts.deep_review(PAPER, "en")})
    assert contexts.open_reading(PAPER, "en")[0]["content"][0]["source"]["data"] == "UEFQRVI="


def test_notes_get_ids_and_nothing_is_dropped(settings):
    out = reconcile.open_notes(NOTES)
    assert [x["id"] for x in out["items"]] == ["open:001", "open:002"]
    first, second = out["items"]
    assert first["locator"] == "Fig. 3" and first["text"] == "每组少于 50 个细胞时估计失效。" and not first["needs_check"]
    assert first["interpretation"].startswith("这个门槛") and first["retrieve_when"] == ["哪些方法在稀疏时间点上会失败？"]
    assert second["interpretation"] is None and "随手记下拟时序" in second["text"]  # a stray line stays with its note
    assert out["coverage"] == ["没有提供补充材料", "Fig. 2 无法辨认"]


@pytest.mark.parametrize("text", ["没有书签\n\n## 覆盖\n没有提供补充材料", "No bookmarks.\n\n## Coverage\nNo supplement was provided."])
def test_no_bookmarks_is_a_result(settings, text):
    out = reconcile.open_notes(text)
    assert out["items"] == [] and len(out["coverage"]) == 1


def test_free_text_and_doubtful_notes_are_kept_and_marked(settings):
    out = reconcile.open_notes("I liked the retina data.\n\nThe runtime claim looks odd to me.")
    assert [x["text"] for x in out["items"]] == ["I liked the retina data.", "The runtime claim looks odd to me."]
    assert all(x["needs_check"] and x["locator"] is None for x in out["items"])
    en = reconcile.open_notes("### A limit\n**Where:** not reported\n**Context:** retina\n**The paper says:** It fails below 50 cells.\n"
                              "**Judgement:** useful\n**Question:** When does velocity fail?\nWhich cell number is enough?")["items"][0]
    assert en["needs_check"] and en["text"] == "It fails below 50 cells." and len(en["retrieve_when"]) == 2
    only_place = reconcile.open_notes("### Runtime\nWhere: Table 2")["items"][0]
    assert only_place["text"] == "Runtime" and only_place["needs_check"]


def test_places_are_looked_up_in_the_paper(settings):
    texts = reconcile.Texts({"main": read_pages(pdf()).pages, "si1": ["gene\tvalue\nPax6\t3.1 of the retina samples"], "si2": []})

    def check(locator, quote=None, doc="main"):
        r = reconcile.locate({"doc": doc, "locator": locator, "quote": quote}, texts)
        return r["check"], r["page"]

    assert check("Fig. 3B") == ("located", 2) and check("Figure 9") == ("not_found", None)
    assert check("Table 2, second row") == ("located", 3) and check("Fig. 1 and Fig. 8")[0] == "not_found"
    assert check("p. 3") == ("located", 3) and check("p. 1187")[0] == "unchecked"  # a printed page number proves nothing
    assert check("Methods") == ("located", 3)
    assert check("Results", "estimate fails when sam-\npling is sparse") == ("located", 2)
    assert check("somewhere", "a sentence the paper does not contain at all")[0] == "unchecked"
    assert check("whole file", doc="si2")[0] == "unchecked"  # no words to look in
    assert check("Table S1", doc="si7")[0] == "not_found"  # nobody gave us that file
    assert "".join(PAGES[0])


def test_prompts_for_a_chat_are_whole(settings):
    zh, en = prompts.template("deep-review-v3", "zh_CN"), prompts.template("deep-review-v3", "en")
    assert "deep-review-v3" in zh and "deep-review-v3" in en and "<!--" not in zh + en
    assert "导出 RXF" not in zh and "导出 RXF" in prompts.template("deep-review-v3", "zh", chat=True)
    assert "export RXF" not in en and "export RXF" in prompts.template("deep-review-v3", "en", chat=True)
    assert prompts.review_prompt() == prompts.template("deep-review-v2")
    opened = prompts.template("open-reading-v1", "zh")
    for sentence in ("你愿意为哪些地方留下书签？由你决定为什么值得留，允许没有，也允许暂时说不清用途。", "不用固定分类或数量。请区分观察与推断。",
                     "未提供、无法辨认或没有读完的材料要说明，禁止补造数字和位置。"):
        assert sentence in opened
    with pytest.raises(ValueError):
        prompts.template("nope")
