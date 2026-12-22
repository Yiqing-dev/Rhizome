# SPDX-License-Identifier: Apache-2.0
"""A pasted plan, paragraph or script as the separate things it asks for.

Searched as one text, a plan with five steps finds what resembles the whole of it, which is nothing
in particular; each step searched on its own finds its own papers. Rules only, no model: the same
text always gives the same questions, and recall works offline."""

from __future__ import annotations

import re

from ..text import norm
from .search import _STOP

MAX_CHARS = 8000  # how much of a pasted text is read
MAX_QUESTIONS = 12  # neighbouring steps of a longer plan are asked together

_HAN = "㐀-鿿豈-﫿"
_MARK = re.compile(
    rf"""^\s*(?:
        \#{{1,6}}\s+ | >\s+ | [-*+•·▪–—]\s+ | \[[ xX]?\]\s*                      # markdown
      | \(?\d{{1,2}}(?:\.\d{{1,2}})*[.):](?:\s+|(?=[{_HAN}])) | \(?[a-zA-Z]\)\s+     # 1.  2)  a)
      | [(（]?\d{{1,2}}[)）、：]\s* | [①-⑳]\s* | [(（]?[一二三四五六七八九十]{{1,3}}[)）、.．]\s*
      | 第[一二三四五六七八九十\d]{{1,3}}[步点]?[、,，:：]?\s*
      | (?:step|aim|stage|phase|part|task)\s*\d{{1,2}}\s*[:.)\-–]\s*
    )+""", re.I | re.X)
_END = re.compile(rf"(?<=[。！？；])\s*|(?<=[!?;])(?:\s+|(?=[{_HAN}]))|(?<=\.)\s+(?=[\"'(\[]?[A-Z0-9{_HAN}])")
_ABBREVIATED = re.compile(r"(?:\b(?:e\.g|i\.e|et al|figs?|vs|cf|approx|dr|prof|no|nos|refs?|sp|spp|suppl|ca|[A-Z])\.)$", re.I)
_LINK = r"(?:then|finally|afterwards|subsequently|next)\b"
_CLAUSE = re.compile(rf"(?<!\band),?\s+(?=(?:and\s+)?{_LINK}\s)|[，,；]?\s*(?=(?:然后|接着|随后|最后|再用|再把|再对|再做|再从))", re.I)
_LEAD = re.compile(rf"^(?:(?:and\s+)?{_LINK}|first(?:ly)?|second(?:ly)?|third(?:ly)?)[\s,:]+|^(?:首先|其次|然后|接着|随后|最后)[，,：:]?\s*"
                   r"|^再(?=[用把对做从])|^(?:goals?|aims?|background|methods?|question|目标|目的|背景|方法|问题|验证)\s*[:：]\s*", re.I)
_CONDITION = re.compile(r"^\s*(?:if|when|whenever|once)\b|^\s*(?:如果|若|当)", re.I)
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9+./_-]*")
_HAN_RUN = re.compile(rf"[{_HAN}]+")

# Words of any plan: they say what the author does next, not what the work is about.
_PLAN_WORDS = frozenset("""plan plans goal goals aim aims step steps first second third next finally last
one two three four five write writing results result draft send figure figures paper papers manuscript
section method methods data dataset datasets analysis analyses analyze analyse analyzing repeat discuss
discussion meeting meetings day days week weeks month months year years monday tuesday wednesday thursday
friday budget background introduction conclusion conclusions summary overview abstract todo note notes
need needs want wants like would try trying look see check set setup install package packages environment
run running make get new project projects task tasks work group groups lab collaborator collaborators
report question questions idea ideas let lets following based also test start finish code script scripts
please thanks tbd compare fig figs load import read save plot plots file files input output therefore whether
ask suggest suggests recent recently show shows here""".split())
_PLAN_HAN = re.compile("|".join(sorted((
    "我们", "计划", "目标", "目的", "步骤", "首先", "其次", "然后", "接着", "随后", "最后", "方法", "结果", "数据集", "数据",
    "分析", "论文", "文章", "图表", "作图", "撰写", "写作", "讨论", "组会", "会议", "背景", "引言", "摘要", "结论", "预算",
    "准备", "安装", "环境", "运行", "代码", "脚本", "想要", "需要", "打算", "希望", "可以", "一下", "这个", "那个", "这些",
    "进行", "使用", "采用", "利用", "通过", "以及", "第一", "第二", "第三", "下周", "本周", "下个月", "重复", "比较", "如何",
    "什么", "哪些", "是否", "怎么", "一个", "一些", "问题", "研究", "工作", "项目", "任务", "我", "想", "要", "用", "做", "写", "的",
    "了", "和", "与", "在", "把", "对", "并", "是", "有", "再", "先", "或", "及", "从", "到", "中", "上", "下"), key=len, reverse=True)))


def _han_topic(text: str) -> list[str]:
    return _HAN_RUN.findall(_PLAN_HAN.sub(" ", text))


def topic_words(text: str) -> list[str]:
    """The words of a text that say what it is about, as written, without repeats."""
    out: dict[str, str] = {}
    for w in _WORD.findall(text):
        w = w.rstrip("./-_")
        n = norm(w)
        if (len(n) > 2 or len(n) == 2 and w != w.lower()) and not n.isdigit() and n not in _STOP and n not in _PLAN_WORDS:
            out.setdefault(n, w)
    return list(out.values())


def _says_something(text: str) -> bool:
    n = len(topic_words(text)) + sum(len(run) // 2 for run in _han_topic(text))
    # "SCENIC" on a line of its own is a question; "Repeat the analysis for the second cohort" is not
    return n >= 2 or (n == 1 and len(_WORD.findall(text)) + sum(map(len, _HAN_RUN.findall(text))) // 2 <= 3)


def _lines(text: str) -> list[str]:
    """Lines, with the lines of a hard-wrapped paragraph put back together."""
    out: list[str] = []
    wrapped = False
    for raw in text.splitlines():
        line = raw.strip()
        item = _MARK.match(raw)
        if line and wrapped and not (item and item.group().strip()):
            out[-1] += " " + line
        elif line:
            out.append(_MARK.sub("", raw).strip())
        # a full-width line that does not end a sentence goes on in the next one
        wrapped = len(line) >= 60 and line[-1] not in ".!?;:。！？；："
    return [x for x in out if x]


def _sentences(line: str) -> list[str]:
    out: list[str] = []
    for part in _END.split(line):
        if out and _ABBREVIATED.search(out[-1]):
            out[-1] += " " + part
        elif part and part.strip():
            out.append(part.strip())
    return out


def _clauses(sentence: str) -> list[str]:
    if _CONDITION.match(sentence):
        return [sentence]
    parts = [p.strip(" ,，") for p in _CLAUSE.split(sentence) if p and p.strip(" ,，")]
    return parts if len(parts) > 1 and all(_says_something(p) for p in parts) else [sentence]


def split_questions(text: str, most: int = MAX_QUESTIONS) -> list[str]:
    """At most ``most`` questions in the order of the text. A text of nothing but plan words is one
    question: the splitter never makes a text unsearchable."""
    text = text[:MAX_CHARS]
    found: dict[str, str] = {}
    for line in _lines(text):
        for sentence in _sentences(line):
            for part in _clauses(sentence):
                part = _LEAD.sub("", part).strip(" ,;，；")
                if _says_something(part):
                    found.setdefault(norm(part), part)
    out = list(found.values())
    while len(out) > most:  # the shortest neighbours first
        i = min(range(len(out) - 1), key=lambda k: len(out[k]) + len(out[k + 1]))
        out[i:i + 2] = [out[i] + " " + out[i + 1]]
    return out or ([" ".join(text.split())] if text.strip() else [])


def shared_terms(question: str, text: str, most: int = 5) -> list[str]:
    """What the question and an asset's text have in common, as the question writes it."""
    hay = f" {norm(text)} "
    out = [w for w in topic_words(question) if f" {norm(w)} " in hay or f" {norm(w).rstrip('s')} " in hay or f" {norm(w)}s " in hay]
    for run in _han_topic(question):
        i = 0
        while i < len(run) - 1:
            n = next((n for n in range(len(run) - i, 1, -1) if run[i:i + n] in hay), 0)
            if n and run[i:i + n] not in out:
                out.append(run[i:i + n])
            i += n or 1
    return out[:most]
