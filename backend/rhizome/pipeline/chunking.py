# SPDX-License-Identifier: Apache-2.0
"""Cut a document into passages that can be found and shown on their own.

A passage is a piece of the text as it stands in the file, with where it is: the headings above it, its
lines or its pages. The size is a number of model tokens estimated from the characters (no
tokenizer is installed with the built-in models, and the passages must not change with the model):
3.8 characters per token, 1.35 in Chinese, measured with the tokenizers of the offered embedders on
1,500 abstracts and this project's Chinese documentation. The shortest of them reads 512 tokens."""

from __future__ import annotations

import bisect
import csv
import re
import statistics
from dataclasses import dataclass, field
from typing import Any

TARGET = 400  # tokens
OVERLAP = 40
SMALL = 150  # a section this short goes on into the next sub-section
SIZES = f"{TARGET}-{OVERLAP}"
TEXT_PARSER = f"text-1/{SIZES}"
TABLE_PARSER = f"table-1/{SIZES}"
MAX_PASSAGES = 4000  # of one file: about 1.6 million tokens of text, or the first rows of a big matrix

_CJK = re.compile(r"[\u3000-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(```|~~~)")
_SENTENCE = re.compile(r"(?<=[.!?])[ \t\n]+(?=[\"'(\[A-Z0-9])|(?<=[。！？；])\s*|\n(?=\s*(?:[-*+•]|\d+[.)])\s)")


def tokens(text: str) -> float:
    cjk = len(_CJK.findall(text))
    return cjk / 1.35 + (len(text) - cjk) / 3.8


@dataclass
class Passage:
    text: str
    locator: dict[str, Any] = field(default_factory=dict)


@dataclass
class Parsed:
    """``status``: ready, or unsupported / error with ``detail.reason``."""

    status: str
    passages: list[Passage] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)


def _spans(src: str, a: int, b: int) -> list[tuple[int, int]]:
    """Paragraphs of src[a:b], long ones by sentences, as offsets without the white space around them."""
    out: list[tuple[int, int]] = []

    def add(x: int, y: int) -> None:
        while x < y and src[x].isspace():
            x += 1
        while y > x and src[y - 1].isspace():
            y -= 1
        if x < y:
            out.append((x, y))

    at = a
    for m in [*re.finditer(r"\n[ \t]*\n", src[a:b]), None]:
        end = b if m is None else a + m.start()
        if tokens(src[at:end]) <= TARGET / 2:
            add(at, end)
        else:
            x = at
            for cut in [*(at + c.end() for c in _SENTENCE.finditer(src[at:end])), end]:
                while tokens(src[x:cut]) > TARGET:  # no sentence end for a whole page: cut at a space
                    y = x + max(1, int((cut - x) * TARGET / tokens(src[x:cut])))
                    space = src.rfind(" ", x + 1, y)
                    y = space if space > x else y
                    add(x, y)
                    x = y
                add(x, cut)
                x = cut
        at = b if m is None else a + m.end()
    return out


def cut(src: str, a: int = 0, b: int | None = None) -> list[tuple[int, int]]:
    """Passages of src[a:b] as offsets: whole paragraphs or sentences up to TARGET tokens, each starting
    with about OVERLAP tokens of the one before."""
    spans = _spans(src, a, len(src) if b is None else b)
    out: list[tuple[int, int]] = []
    start, i = None, 0
    while i < len(spans):
        x, y = spans[i]
        if start is None:
            start = x
        if tokens(src[start:y]) <= TARGET or (out and start >= out[-1][1] and x == start) or x <= start:
            end = y
            i += 1
            if i < len(spans):
                continue
            out.append((start, end))
            break
        out.append((start, end))
        # go back to the first sentence that starts within the overlap
        back = [c for c in ([s for s, _ in spans[:i]] + [start + m.end() for m in _SENTENCE.finditer(src[start:end])])
                if start < c < end and not src[c].isspace() and tokens(src[c:end]) <= OVERLAP]
        start = min(back) if back and tokens(src[min(back):y]) <= TARGET else x
    return out


def _line_starts(src: str) -> list[int]:
    return [0, *(m.end() for m in re.finditer(r"\n", src))]


def _table_blocks(src: str, a: int, b: int) -> list[tuple[int, int]]:
    """Markdown tables (a run of lines that start with a bar) inside src[a:b]."""
    out, at, first = [], a, None
    for line in src[a:b].splitlines(keepends=True):
        if line.lstrip().startswith("|"):
            first = at if first is None else first
        elif first is not None:
            out.append((first, at))
            first = None
        at += len(line)
    if first is not None:
        out.append((first, at))
    return [t for t in out if src[t[0]:t[1]].count("\n") >= 2]


def table_passages(header: str, rows: list[str], first_row: int, base: dict[str, Any]) -> list[Passage]:
    """Rows in groups of up to TARGET tokens, each under the same header line. ``first_row``: number of
    the first data row, counted as in the file."""
    out: list[Passage] = []
    group: list[str] = []
    start = first_row

    def flush(end: int) -> None:
        if group:
            out.append(Passage("\n".join([header, *group]) if header else "\n".join(group), {**base, "rows": [start, end]}))

    size = tokens(header)
    used = size
    for n, row in enumerate(rows, first_row):
        cost = tokens(row) + 0.3
        if group and used + cost > TARGET:
            flush(n - 1)
            group, start, used = [], n, size
        group.append(row)
        used += cost
    flush(first_row + len(rows) - 1)
    return out


def markdown(src: str, headings: bool = True) -> Parsed:
    """Markdown or plain text, by headings, paragraphs and tables; ``lines`` are 1-based."""
    src = src.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    starts = _line_starts(src)

    def lines(x: int, y: int) -> list[int]:
        return [bisect.bisect_right(starts, x), bisect.bisect_right(starts, max(x, y - 1))]

    sections: list[tuple[int, list[str], int]] = [(0, [], 0)]  # (offset, headings, level)
    if headings:
        path: list[tuple[int, str]] = []
        fenced = False
        at = 0
        for line in src.splitlines(keepends=True):
            if _FENCE.match(line):
                fenced = not fenced
            elif not fenced and (m := _HEADING.match(line.rstrip("\n"))):
                level = len(m.group(1))
                path = [p for p in path if p[0] < level] + [(level, m.group(2).strip())]
                sections.append((at, [t for _, t in path], level))
            at += len(line)
    # a very short section and the sub-sections after it are read together
    parts: list[tuple[int, int, list[str]]] = []
    for i, (a, heads, level) in enumerate(sections):
        b = sections[i + 1][0] if i + 1 < len(sections) else len(src)
        if parts and "\n" not in src[parts[-1][0]:parts[-1][1]].strip() and _HEADING.match(src[parts[-1][0]:parts[-1][1]].strip()):
            parts[-1] = (parts[-1][0], b, heads)  # nothing but a title: it opens the section below it
        elif parts and level > 2 and tokens(src[parts[-1][0]:b]) <= SMALL and heads[:1] == parts[-1][2][:1]:
            parts[-1] = (parts[-1][0], b, parts[-1][2])
        elif src[a:b].strip():
            parts.append((a, b, heads))
    out: list[Passage] = []
    for a, b, heads in parts:
        base = {"heading": heads} if heads else {}
        at = a
        for ta, tb in [*_table_blocks(src, a, b), (b, b)]:
            for x, y in cut(src, at, ta):
                body = src[x:y]
                if _HEADING.match(body) and "\n" not in body and (ta < b or b - a > len(body) + 2):
                    continue  # a heading alone, right before a table: the passages carry it
                out.append(Passage(body, {**base, "lines": lines(x, y)}))
            if tb > ta:
                rows = src[ta:tb].rstrip("\n").split("\n")
                split = 2 if len(rows) > 2 and re.fullmatch(r"[\s|:\-]+", rows[1]) else 1
                first = lines(ta, ta + 1)[0]
                for p in table_passages("\n".join(rows[:split]), rows[split:], first + split, base):
                    p.locator["lines"] = p.locator.pop("rows")
                    p.locator["table"] = True
                    out.append(p)
            at = tb
    if not out:
        return Parsed("error", detail={"reason": "empty"})
    return Parsed("ready", out, {"lines": len(starts) - (1 if src.endswith("\n") else 0)})


# ---- tables: CSV, TSV --------------------------------------------------------------------------------

def _delimiter(lines: list[str], usual: str) -> str:
    """The sign that divides the first lines into the most even rows; ``usual`` for the file's type if equal."""
    def score(d: str) -> tuple[bool, float, bool]:
        widths = [len(r) for r in csv.reader(lines, delimiter=d) if r]
        wide = [w for w in widths if w > 1]
        return bool(wide), (max(wide.count(w) for w in set(wide)) / len(widths)) if wide else 0.0, d == usual

    return max((usual, *(d for d in ",;\t|" if d != usual)), key=score)


def delimited(src: str, tab: bool = False) -> Parsed:
    """Rows in groups under the line with the column names. Rows are counted as a spreadsheet does: from
    1, with the header and empty rows, a cell with line breaks in it being one row. Lines above the
    header (a title) go with every group as its heading. A table wider than a passage is read in
    groups of columns, each with the first column again."""
    src = src.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = src.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return Parsed("error", detail={"reason": "empty"})
    sep = _delimiter(lines[:50], "\t" if tab else ",")
    csv.field_size_limit(10_000_000)
    rows: list[tuple[int, list[str], str]] = []  # (number, cells, as written)
    reader = csv.reader((ln + "\n" for ln in lines), delimiter=sep)
    try:
        at = 0
        for n, cells in enumerate(reader, 1):
            if any(c.strip() for c in cells):
                rows.append((n, cells, "\n".join(lines[at:reader.line_num])))
            at = reader.line_num
    except csv.Error:
        return Parsed("error", detail={"reason": "not_a_table"})
    # the header: the first row that is as full as those after it
    filled = [sum(1 for c in cells if c.strip()) for _, cells, _ in rows[:30]]
    usual = statistics.median(filled[1:]) if len(filled) > 1 else filled[0]
    h = next((i for i, f in enumerate(filled[:10]) if f >= max(2, 0.6 * usual)), 0) if usual >= 2 else 0
    title = " ".join(c.strip() for _, cells, _ in rows[:h] for c in cells if c.strip())
    base: dict[str, Any] = {"table": True, **({"heading": [title[:200]]} if title else {})}
    header, body = rows[h], rows[h + 1:]
    detail = {"rows": rows[-1][0], "columns": max(len(c) for _, c, _ in rows)}
    if not body:
        n, _, text = header
        return Parsed("ready", [Passage(text[x:y], {**base, "rows": [n, n]}) for x, y in cut(text)], detail)
    sample = [c for _, c, _ in body[:50]]
    wide = [tokens(name) + 0.3 for name in header[1]]
    typical = [statistics.median([tokens(r[k]) if k < len(r) else 0.0 for r in sample]) + 0.3 for k in range(len(wide))]
    out: list[Passage] = []
    if sum(wide) + sum(typical) <= 0.75 * TARGET:
        out = _groups(header[2], [(n, text) for n, _, text in body], base)
    else:
        for cols in _column_groups(wide, typical):
            pick = [0, *cols] if cols[0] else cols

            def line(cells: list[str], pick: list[int] = pick) -> str:
                return sep.join(cells[k].replace("\n", " ") if k < len(cells) else "" for k in pick)

            out += _groups(line(header[1]), [(n, line(c)) for n, c, _ in body], {**base, "columns": [cols[0] + 1, cols[-1] + 1]})
            if len(out) > MAX_PASSAGES:
                break
    return Parsed("ready", out, detail)


def _column_groups(names: list[float], cells: list[float]) -> list[list[int]]:
    out: list[list[int]] = [[]]
    used = 0.0
    for k, (a, b) in enumerate(zip(names, cells)):
        if out[-1] and used + a + b > TARGET / 2:
            out.append([])
            used = names[0] + cells[0]
        out[-1].append(k)
        used += a + b
    return out


def _groups(header: str, rows: list[tuple[int, str]], base: dict[str, Any]) -> list[Passage]:
    out: list[Passage] = []
    group: list[tuple[int, str]] = []
    size = used = tokens(header) + 0.3

    def flush() -> None:
        if group:
            out.append(Passage("\n".join([header, *(t for _, t in group)]), {**base, "rows": [group[0][0], group[-1][0]]}))
            group.clear()

    for n, text in rows:
        cost = tokens(text) + 0.3
        if group and used + cost > TARGET:
            flush()
            used = size
        if size + cost > TARGET:  # one long row: a text in a cell
            out += [Passage(text[x:y], {**base, "rows": [n, n]}) for x, y in cut(text)]
            continue
        group.append((n, text))
        used += cost
        if len(out) > MAX_PASSAGES:
            break
    flush()
    return out
