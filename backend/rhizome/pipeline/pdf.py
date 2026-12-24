# SPDX-License-Identifier: Apache-2.0
"""The text of a PDF with where it stands: pages, headings, captions, tables. Local only: nothing here
renders, runs or fetches anything a file asks for, and a page without text is reported, never sent
away to be recognised.

PDFium gives characters with their place, size and weight. From these come lines, paragraphs (reflowed,
so that words broken over lines are found), headings (known names, numbers, or a line set larger or
bolder than the text it stands above), captions (a line that starts with a number of a figure or a
table) and table rows (words with wide gaps between them). What cannot be told apart stays plain text:
a label is only written where the paper prints it."""

from __future__ import annotations

import bisect
import ctypes
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable

from .chunking import SIZES, SMALL, TARGET, Parsed, Passage, cut, table_passages, tokens

PDF_PARSER = f"pdfium-1/{SIZES}"
MAX_PAGES = 5000
_LOCK = threading.Lock()  # PDFium is not thread-safe
_BROKEN_WORD = re.compile(r"(?<=\w)[\ufffe\u00ad\x02]\s*\n?\s*(?=\w)")  # a hyphen at a line end, as PDFium marks it
_LIGATURES = {0xFB00: "ff", 0xFB01: "fi", 0xFB02: "fl", 0xFB03: "ffi", 0xFB04: "ffl", 0xFB05: "st", 0xFB06: "st", 0xA0: " ",
              0xE103: "fi", 0xE104: "fl", 0xE09D: "ft"}  # the last three: private codes in the fonts of one typesetter (AdvOT…)


_BOLD = re.compile(r"bold|black|heavy|semibold|demi", re.I)


@dataclass
class Pages:
    """``status``: ready, encrypted, damaged or error with a ``reason``. ``pages[i]`` is the text of page i + 1."""

    status: str
    pages: list[str] = field(default_factory=list)
    reason: str | None = None

    @property
    def without_text(self) -> list[int]:
        return [i for i, p in enumerate(self.pages, 1) if len("".join(p.split())) < 20]


@dataclass
class Line:
    text: str
    page: int
    x0: float
    x1: float
    y: float  # of the baseline, growing upwards
    size: float
    bold: bool  # from its first to its last word
    font: str = ""  # likewise, "" when it changes inside the line
    cells: list[tuple[float, str]] = field(default_factory=list)  # (x, text) between wide gaps


def _open(data: bytes) -> Any:
    """A document, or the Pages that say why not. Call with the lock held."""
    try:
        import pypdfium2 as pdfium
    except ImportError:  # pragma: no cover - a dependency of the package
        return Pages("error", reason="reader_missing")
    try:
        doc = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        return Pages("encrypted" if "password" in str(e).lower() else "damaged")
    if len(doc) > MAX_PAGES:
        doc.close()
        return Pages("unsupported", reason="too_large")
    return doc


def read_pages(data: bytes) -> Pages:
    """Plain text by page, as it comes: to look places and quotations up in."""
    with _LOCK:
        doc = _open(data)
        if isinstance(doc, Pages):
            return doc
        try:
            return Pages("ready", [_page_text(doc, i) for i in range(len(doc))])
        finally:
            doc.close()


def _with_text_page(doc: Any, i: int, use: Any, otherwise: Any) -> Any:
    import pypdfium2 as pdfium

    try:
        page = doc[i]
    except pdfium.PdfiumError:
        return otherwise  # one broken page: the others still count
    try:
        text_page = page.get_textpage()
        try:
            return use(text_page)
        finally:
            text_page.close()
    except pdfium.PdfiumError:
        return otherwise
    finally:
        page.close()


def _page_text(doc: Any, i: int) -> str:
    text = _with_text_page(doc, i, lambda tp: tp.get_text_bounded(), "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return _BROKEN_WORD.sub("", text).strip()


# ---- lines -----------------------------------------------------------------------------------------

def _lines(tp: Any, page: int) -> list[Line]:
    import pypdfium2.raw as raw

    left, right, bottom, top = (ctypes.c_double() for _ in range(4))
    matrix = raw.FS_MATRIX()
    name = ctypes.create_string_buffer(160)
    h = tp.raw
    n = raw.FPDFText_CountChars(h)

    def turn(x: float, y: float, a: int) -> tuple[float, float]:
        """Along the writing, and up from it, for text turned by a quarters."""
        return ((x, y), (y, -x), (-x, -y), (-y, x))[a]

    def edges(k: int, a: int) -> tuple[float, float]:
        raw.FPDFText_GetCharBox(h, k, left, right, bottom, top)
        us = (turn(left.value, bottom.value, a)[0], turn(right.value, top.value, a)[0])
        return min(us), max(us)

    def scale(k: int) -> float:
        """The size as printed: many files give a size of 1 and enlarge the text with its matrix."""
        size = raw.FPDFText_GetFontSize(h, k)
        if raw.FPDFText_GetMatrix(h, k, matrix):
            size *= math.hypot(matrix.c, matrix.d) or 1.0
        return max(1.0, size)

    def font_of(k: int) -> str:
        size = raw.FPDFText_GetFontInfo(h, k, name, len(name), None)
        return name.raw[:max(0, min(size, len(name)) - 1)].decode("utf-8", "replace").split("+")[-1]

    out: list[Line] = []
    turned: Counter[int] = Counter()
    of: list[int] = []
    k = 0
    while k < n:
        words: list[tuple[int, int, str]] = []  # (first char, last char, text)
        cur: list[str] = []
        first = last = k
        while k < n:
            u = raw.FPDFText_GetUnicode(h, k)
            if u in (10, 13):
                break
            c = _LIGATURES.get(u) or (chr(u) if (u >= 32 or u == 2) and not 0xD800 <= u <= 0xDFFF else "")
            if c.strip():
                if not cur:
                    first = k
                cur.append(c)
                last = k
            elif cur and c:
                words.append((first, last, "".join(cur)))
                cur = []
            k += 1
        if cur:
            words.append((first, last, "".join(cur)))
        while k < n and raw.FPDFText_GetUnicode(h, k) in (10, 13):
            k += 1
        if not words:
            continue
        a = round(max(raw.FPDFText_GetCharAngle(h, words[0][0]), 0.0) / (math.pi / 2)) % 4
        size = scale(words[0][0])
        raw.FPDFText_GetCharOrigin(h, words[0][0], left, bottom)
        y = turn(left.value, bottom.value, a)[1]
        cells: list[tuple[float, list[str]]] = []
        x0 = end = None
        for f, z, w in words:
            u0, _ = edges(f, a)
            if x0 is None:
                x0 = u0
            if end is None or u0 - end > max(1.3 * size, 9.0):
                cells.append((u0, []))
            cells[-1][1].append(w)
            end = edges(z, a)[1]
        fonts = [font_of(z) for z in (words[0][0], words[-1][1])]
        bold = all(raw.FPDFText_GetFontWeight(h, z) >= 600 or _BOLD.search(f) for z, f in zip((words[0][0], words[-1][1]), fonts))
        texts = [(x, _clean(" ".join(ws))) for x, ws in cells]
        out.append(Line(" ".join(t for _, t in texts), page, x0 or 0.0, end or 0.0, y, size, bold,
                        fonts[0] if fonts[0] == fonts[1] else "", texts))
        of.append(a)
        turned[a] += len(words)
    if len(turned) > 1:  # a stamp up the margin, a turned axis label
        main = turned.most_common(1)[0][0]
        out = [ln for ln, a in zip(out, of) if a == main]
    return _join_rows(out)


def _clean(text: str) -> str:
    return _BROKEN_WORD.sub("", text).replace("\x02", "-").replace("\ufffe", "-").replace("\u00ad", "")


def _join_rows(lines: list[Line]) -> list[Line]:
    """Pieces on one baseline that follow each other are one line (superscripts, cells of a table)."""
    out: list[Line] = []
    for ln in lines:
        p = out[-1] if out else None
        if p is not None and abs(p.y - ln.y) <= 0.35 * min(p.size, ln.size) and ln.x0 >= p.x1 - 1:
            gap = ln.x0 - p.x1
            if gap <= max(1.3 * p.size, 9.0):
                x, t = p.cells[-1]
                p.cells[-1] = (x, t + ("" if gap < 0.12 * p.size else " ") + ln.cells[0][1])
                p.cells += ln.cells[1:]
            elif max(len(p.cells[-1][1]), len(ln.cells[0][1])) > 45:  # the other column of the page
                out.append(ln)
                continue
            else:
                p.cells += ln.cells
            p.text, p.x1, p.bold = " ".join(t for _, t in p.cells), ln.x1, p.bold and ln.bold
            p.font = p.font if p.font == ln.font else ""
        else:
            out.append(ln)
    return out


# ---- what is not text of the paper --------------------------------------------------------------------

def _without_heads(pages: list[list[Line]]) -> list[list[Line]]:
    """Without running heads and feet, page numbers and the line numbers of a manuscript."""
    def shape(ln: Line) -> str:
        return re.sub(r"\d+", "#", ln.text.lower()).strip()

    def outer(lines: list[Line]) -> list[Line]:
        by_y = sorted(lines, key=lambda x: x.y)
        return by_y[:3] + by_y[3:][-3:]

    seen = Counter(k for p in pages for k in {shape(ln) for ln in outer(p)})
    limit = max(3, len(pages) // 4)
    out = []
    for lines in pages:
        edge = {id(ln) for ln in outer(lines) if not _CAPTION.match(ln.text) and (seen[shape(ln)] >= limit or re.fullmatch(r"(?:page\s*)?\d{1,4}(?:\s*(?:/|of)\s*\d+)?", ln.text, re.I))}
        keep = [ln for ln in lines if id(ln) not in edge]
        firsts = [(ln, int(m[1]), ln.cells[0][1] != m[1]) for ln in keep if (m := re.match(r"(\d{1,5})(?=\s|$)", ln.text))]
        numbers = [n for _, n, _ in firsts]
        if len(numbers) >= 15 and len(numbers) > 0.4 * len(keep) and sum(b - a == 1 for a, b in zip(numbers, numbers[1:])) > 0.7 * len(numbers):
            for ln, n, inline in firsts:
                ln.text = ln.text[len(str(n)):].strip()
                ln.cells = [(ln.cells[0][0], ln.cells[0][1][len(str(n)):].strip()), *ln.cells[1:]] if inline else ln.cells[1:]
            keep = [ln for ln in keep if ln.text]
        out.append(keep)
    return out


# ---- structure ---------------------------------------------------------------------------------------

_NAMES = re.compile(r"""^(?:(?:\d+|[IVX]+)[.:]?\s+)?(?:abstract|summary|introduction|background|results(?:\s+and\s+discussion)?|discussion|conclusions?
|(?:materials?\s+and\s+|online\s+|supplementa\w*\s+)?methods|experimental\s+(?:procedures|section|setup)|related\s+work|evaluation|limitations?
|references|bibliography|acknowledge?ments|(?:data|code)(?:\s+and\s+code)?\s+availability(?:\s+statement)?|author\s+contributions
|supplementa\w*\s+(?:information|materials?|text|notes?|data|figures|tables)|appendix(?:\s+\w)?|star\W?\s*methods|key\s+resources\s+table
|摘\s*要|引\s*言|前\s*言|绪\s*论|背\s*景|结\s*果(?:与分析|与讨论)?|讨\s*论|结\s*论|(?:材料与|研究)?方\s*法|参考文献|致\s*谢|附\s*录)\s*[:：]?$""", re.I | re.X)
_NUMBERED = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,3})\.?\s+(?=[A-Z\u4e00-\u9fff])")
_CAPTION = re.compile(r"""^(?P<label>(?i:(?:(?:extended\s+data|supplementa\w*|appendix)\s+)?(?:figure|fig\.?|table|scheme|box|附?图|附?表)\s*
[A-Z]?\d{1,3}(?:[.\-]\d{1,2})?))(?=$|\s*[|｜.:：—–]|\s+[A-Z("\u4e00-\u9fff]|\s*[\u4e00-\u9fff])""", re.X)
_IS_TABLE = re.compile(r"\btable|表", re.I)
_END = re.compile(r"[.!?。！？:：][\"'”’)\]]*\d{0,3}$")
_CJK_END = re.compile(r"[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]$")
_CJK_START = re.compile(r"^[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]")


@dataclass
class Block:
    kind: str  # text | caption | table | scraps
    heading: list[str]
    parts: list[tuple[str, int]] = field(default_factory=list)  # (paragraph or row, page)
    ends: list[int] = field(default_factory=list)  # last page of each part
    label: str | None = None
    caption: str | None = None
    header: str = ""


def _is_row(ln: Line) -> bool:
    return len(ln.cells) >= 2 and sum(len(t) for _, t in ln.cells) / len(ln.cells) <= 45


def _headings(lines: list[Line], body: float, body_bold: bool) -> dict[int, tuple[int, str]]:
    """Which lines are headings: {index: (level, text)}. A line set apart only counts when text follows."""
    out: dict[int, tuple[int, str]] = {}
    fonts: Counter[str] = Counter()
    for ln in lines:
        fonts[ln.font] += len(ln.text)
    usual = {f for f, n in fonts.items() if n > 0.12 * sum(fonts.values())} | {""}
    sizes: set[float] = set()
    for i, ln in enumerate(lines):
        t = ln.text
        if len(t) > 110 or len(ln.cells) > 1 or not re.search(r"[A-Za-z\u4e00-\u9fff]{2}", t) or _CAPTION.match(t):
            continue
        starts = i == 0 or i - 1 in out or bool(_END.search(lines[i - 1].text)) or lines[i - 1].page != ln.page or abs(lines[i - 1].y - ln.y) > 1.6 * body
        apart = ln.size >= body * 1.09 or (ln.bold and not body_bold) or (ln.font not in usual and ln.size >= body * 0.9 and starts)
        known = bool(_NAMES.match(t))
        number = _NUMBERED.match(t)
        if known and (apart or ln.size >= body * 0.95):
            out[i] = (1, t.rstrip(" :："))
        elif number and not t.endswith((".", ",", ";", "。")) and (apart or (starts and "." in number[1] and ln.size >= body * 0.9)):
            out[i] = (number[1].count(".") + 1, t)
        elif apart and not t.endswith((".", ",", ";", "。", "，")) and not t[0].islower() and (len(t) >= 5 or _CJK_START.match(t)):
            nxt = next((x for x in lines[i + 1:i + 4] if not (x.bold or x.size >= body * 1.09)), None)
            if nxt is not None and abs(nxt.size - body) <= max(1.6, 0.2 * body) and (len(nxt.text) >= 40 or tokens(nxt.text) >= 12):
                out[i] = (0, t)
                sizes.add(round(ln.size, 1))
    ranks = {s: 2 + n for n, s in enumerate(sorted(sizes, reverse=True)[:3])}
    return {i: (level or ranks.get(round(lines[i].size, 1), 4), t) for i, (level, t) in out.items()}


def _blocks(pages: list[list[Line]]) -> list[Block]:
    lines = [ln for p in pages for ln in p]
    weight: Counter[tuple[float, bool]] = Counter()
    if not lines:
        return []
    running = [ln for ln in lines if len(ln.text) >= 30 and not _is_row(ln)] or lines
    for ln in running:
        weight[(round(ln.size * 2) / 2, ln.bold)] += len(ln.text)
    (body, body_bold), _ = weight.most_common(1)[0]
    leads = Counter(round(a.y - b.y, 1) for a, b in zip(lines, lines[1:]) if a.page == b.page and 0 < a.y - b.y < 3 * body and abs(a.size - b.size) < 0.6)
    lead = leads.most_common(1)[0][0] if leads else 1.2 * body
    heads = _headings(lines, body, body_bold)
    if lines and heads and (big := max(range(min(12, len(lines))), key=lambda i: lines[i].size)) in heads and heads[big][0] > 1:
        size = lines[big].size
        for i in [i for i in heads if i < 12 and lines[i].page == 1 and abs(lines[i].size - size) < 0.6 and size >= body * 1.3]:
            heads.pop(i)  # the title of the paper, not of a section
    out: list[Block] = []
    path: list[tuple[int, str]] = []
    text: Block | None = None
    i = 0

    def elsewhere(a: Line, b: Line) -> bool:
        return a.page != b.page or b.y > a.y + 1 or b.x0 > a.x1 + 2

    def far(a: Line, b: Line, factor: float = 1.45) -> bool:
        """Does b stand apart from a: another page or column, or more space than between lines?"""
        return elsewhere(a, b) or a.y - b.y > factor * max(lead * a.size / body, a.size)

    def new_paragraph(a: Line, b: Line) -> bool:
        if elsewhere(a, b):  # goes on over the page or the column unless a sentence ended
            return bool(_END.search(a.text)) or abs(a.size - b.size) > 0.6
        if abs(a.size - b.size) > 0.9 or far(a, b):
            return True
        return bool(_END.search(a.text)) and b.x0 - a.x0 > 0.6 * b.size

    def flow() -> Block:
        nonlocal text
        want = [t for _, t in path]
        if text is None or text.heading != want:
            text = Block("text", want)
            out.append(text)
        return text

    def add(block: Block, part: str, ln: Line, joined: bool) -> None:
        if joined and block.parts:
            before, page = block.parts[-1]
            glue = "" if _CJK_END.search(before) and _CJK_START.match(part) else " "
            block.parts[-1] = (before + glue + part, page)
            block.ends[-1] = ln.page
        else:
            block.parts.append((part, ln.page))
            block.ends.append(ln.page)

    last_text: Line | None = None
    while i < len(lines):
        ln = lines[i]
        if i in heads:
            level, t = heads[i]
            j = i + 1  # a heading over two lines
            while j < len(lines) and j < i + 3 and abs(lines[j].size - ln.size) < 0.3 and lines[j].bold == ln.bold and lines[j].font == ln.font \
                    and (ln.bold or ln.size >= body * 1.09) and not far(lines[j - 1], lines[j], 1.8) and len(lines[j].cells) == 1 \
                    and not _NUMBERED.match(lines[j].text) and not _NAMES.match(lines[j].text) and not _CAPTION.match(lines[j].text):
                t += " " + lines[j].text
                j += 1
            path = [p for p in path if p[0] < level] + [(level, t)]
            head = Line(t, ln.page, ln.x0, ln.x1, ln.y, ln.size, ln.bold)
            add(flow(), t, head, False)
            i, last_text = j, None
            continue
        m = _CAPTION.match(ln.text)
        if m and (last_text is None or far(last_text, ln, 1.25) or abs(last_text.size - ln.size) > 0.6 or _END.search(last_text.text)):
            cap = Block("caption", [t for _, t in path], label=re.sub(r"\s+", " ", m["label"]).strip())
            add(cap, ln.text, ln, False)
            j = i + 1
            size = lines[j].size if j < len(lines) and len(ln.text) <= len(cap.label or "") + 2 else ln.size  # the number stands alone
            while j < len(lines) and (j not in heads or j == i + 1) and not _is_row(lines[j]) and not _CAPTION.match(lines[j].text) \
                    and not far(lines[j - 1], lines[j], 1.8 if j == i + 1 else 1.45) and lines[j].size <= size + 0.6 and tokens(cap.parts[0][0]) < 2 * TARGET:
                add(cap, lines[j].text, lines[j], True)
                j += 1
            out.append(cap)
            i = j
            if _IS_TABLE.search(cap.label or ""):
                i = _table(lines, i, cap, out, body)
            continue
        if _is_row(ln) and i + 1 < len(lines) and _is_row(lines[i + 1]) and len(ln.cells) + len(lines[i + 1].cells) >= 5:
            i = _table(lines, i, None, out, body)
            continue
        j = i
        while j < len(lines) and len(lines[j].text) < 25 and j not in heads and not _CAPTION.match(lines[j].text):
            j += 1
        if j - i >= 6:  # the words inside a figure
            scraps = Block("scraps", [t for _, t in path])
            for x in lines[i:j]:
                add(scraps, x.text, x, False)
            out.append(scraps)
            i = j
            continue
        add(flow(), ln.text, ln, last_text is not None and not new_paragraph(last_text, ln))
        last_text = ln
        i += 1
    return out


def _table(lines: list[Line], i: int, cap: Block | None, out: list[Block], body: float) -> int:
    """Rows from line i on, over the page if they go on there. Returns the first line after them."""
    rows: list[tuple[str, int]] = []
    header, misses, j, end = "", 0, i, i
    while j < len(lines):
        ln = lines[j]
        if _is_row(ln):
            row = " | ".join(t for _, t in ln.cells)
            if not rows and not header:
                header = row
            elif row != header:  # printed again on the next page
                rows.append((row, ln.page))
            misses, end = 0, j + 1
        elif _CAPTION.match(ln.text) or misses >= 2 or len(ln.text) > 60 or ln.size > body * 1.09:
            # "Table 2 (continued)"
            m = _CAPTION.match(ln.text)
            if cap is not None and m and re.sub(r"\W+", "", m["label"]).lower() == re.sub(r"\W+", "", cap.label or "").lower() and header:
                misses, j = 0, j + 1
                continue
            break
        else:
            misses += 1  # a cell that wrapped, a group title
            if header:
                rows.append((ln.text, ln.page))
        j += 1
    while rows and j > end:  # single words after the last row are not of the table
        rows.pop()
        j -= 1
    if not header or not rows:
        return i if cap is not None else max(end, i + 1) if not header else _plain(lines, i, end, out)
    block = Block("table", cap.heading if cap else (out[-1].heading if out else []), label=cap.label if cap else None,
                  caption=cap.parts[0][0][:160] if cap else None, header=header)
    for r, page in rows:
        block.parts.append((r, page))
        block.ends.append(page)
    out.append(block)
    return end


def _plain(lines: list[Line], i: int, end: int, out: list[Block]) -> int:
    block = Block("scraps", out[-1].heading if out else [])
    for ln in lines[i:max(end, i + 1)]:
        block.parts.append((ln.text, ln.page))
        block.ends.append(ln.page)
    out.append(block)
    return max(end, i + 1)


# ---- passages ------------------------------------------------------------------------------------------

def _span(first: int, last: int) -> list[int]:
    return [first, max(first, last)]


def _flowing(blocks: Iterable[Block]) -> list[Passage]:
    """Paragraphs of one or several short sections in a row as passages with their pages."""
    blocks = list(blocks)
    src, starts, pages, heads = "", [], [], []
    for b in blocks:
        for (t, page), last in zip(b.parts, b.ends):
            src += "\n\n" if src else ""
            starts.append(len(src))
            pages.append((page, last, len(t)))
            heads.append(b.heading)
            src += t
    out = []
    for x, y in cut(src):
        p = bisect.bisect_right(starts, x) - 1
        q = bisect.bisect_right(starts, max(x, y - 1)) - 1
        # inside a paragraph that runs over the page only the range is known, unless it was cut in two
        first = pages[p][0] if x < starts[p] + pages[p][2] / 2 or p != q else pages[p][1]
        last = pages[q][1] if y > starts[q] + pages[q][2] / 2 or p != q else pages[q][0]
        out.append(Passage(src[x:y], {**({"heading": heads[p]} if heads[p] else {}), "pages": _span(first, last)}))
    return out


def passages(pages: list[list[Line]]) -> list[Passage]:
    out: list[Passage] = []
    blocks = _blocks(pages)
    i = 0
    while i < len(blocks):
        b = blocks[i]
        base: dict[str, Any] = {"heading": b.heading} if b.heading else {}
        if b.label:
            base["label"] = b.label
        if b.kind == "text":
            j, size = i + 1, sum(tokens(t) for t, _ in b.parts)
            while j < len(blocks) and blocks[j].kind == "text" and blocks[j].heading[:1] == b.heading[:1] \
                    and (size := size + sum(tokens(t) for t, _ in blocks[j].parts)) <= SMALL:
                j += 1
            out += _flowing(blocks[i:j])
            i = j
            continue
        if b.kind == "caption":
            whole = b.parts[0][0]
            for x, y in [(0, len(whole))] if tokens(whole) <= 1.25 * TARGET else cut(whole):
                out.append(Passage(whole[x:y], {**base, "pages": _span(b.parts[0][1], b.ends[0])}))
        elif b.kind == "table":
            at = {n: page for n, (_, page) in enumerate(b.parts, 2)}
            for p in table_passages(b.header, [t for t, _ in b.parts], 2, {**base, **({"caption": b.caption} if b.caption else {}), "table": True}):
                p.locator["pages"] = _span(at[p.locator["rows"][0]], at[p.locator["rows"][1]])
                out.append(p)
        else:
            text = "\n".join(t for t, _ in b.parts)
            if tokens(text) >= 6:
                for p in table_passages("", [t for t, _ in b.parts], 0, base):
                    a, z = p.locator.pop("rows")
                    p.locator["pages"] = _span(b.parts[a][1], b.ends[z])
                    out.append(p)
        i += 1
    return out


def parse(data: bytes) -> Parsed:
    with _LOCK:
        doc = _open(data)
        if isinstance(doc, Pages):
            return Parsed(doc.status, detail={"reason": doc.reason} if doc.reason else {})
        try:
            raw = [_with_text_page(doc, i, lambda tp, i=i: _lines(tp, i + 1), []) for i in range(len(doc))]
        finally:
            doc.close()
    pages = _without_heads(raw)
    unread = [i for i, lines in enumerate(pages, 1) if sum(len("".join(ln.text.split())) for ln in lines) < 20]
    detail: dict[str, Any] = {"pages": len(pages)}
    if unread:
        detail["unread_pages"] = unread
    if len(unread) == len(pages):
        return Parsed("needs_ocr", detail=detail)
    return Parsed("ready", passages(pages), detail)
