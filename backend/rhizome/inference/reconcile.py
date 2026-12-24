# SPDX-License-Identifier: Apache-2.0
"""Notes of one or two readings, and what becomes of each: parsing them, checking a grouping, checking
places against the paper's own text, checking the export against the grouping.

Everything here is plain code without a model: a model proposes, this decides whether every note is
accounted for and every place exists. That a place exists does not make a statement true."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from .prompts import VERDICTS

EXPORTED = ("kept", "merged", "kept_separate")
QUEUED = ("conflict", "unverified")

# ---- notes ----------------------------------------------------------------------------------

_LABELS = {
    "locator": r"位置|出处|Where|Place|Location",
    "context": r"语境|背景|Context",
    "text": r"原文说明|原文内容|原文|内容|The paper says|What the paper says",
    "interpretation": r"判断|我的判断|Judge?ment",
    "retrieve_when": r"问题|Questions?",
}
_LABEL = re.compile(r"^\s*(?:[-*+]\s+)?\**(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _LABELS.items()) + r")\**\s*[:：]\s*\**\s*", re.I)
_COVERAGE = re.compile(r"^#{1,6}\s*.*(覆盖|coverage)", re.I)
_NONE = re.compile(r"没有(想留的)?书签|无书签|no bookmarks", re.I)
_NO_PLACE = re.compile(r"未报告|未知|未提供|找不到|not reported|not found|unknown|unclear|n/?a$", re.I)


def _no_place(locator: str | None) -> bool:
    return not locator or bool(_NO_PLACE.search(locator))


def open_notes(text: str) -> dict[str, Any]:
    """``{"items", "coverage"}`` of an open reading. What does not follow the layout is kept as written
    and marked to be checked; nothing is dropped."""
    lines = text.strip().splitlines()
    parts: list[tuple[str, list[str]]] = [("", [])]
    coverage: list[str] = []
    in_coverage = False
    for line in lines:
        if _COVERAGE.match(line):
            in_coverage = True
        elif re.match(r"^#{1,6}\s+\S", line):
            in_coverage = False
            parts.append((re.sub(r"^#{1,6}\s+", "", line).strip(), []))
        elif in_coverage:
            if line.strip():
                coverage.append(line.strip().lstrip("-*+ ").strip())
        else:
            parts[-1][1].append(line)
    items = []
    for title, body in parts:
        raw = "\n".join(body).strip()
        if title and not raw:
            continue  # a heading over the bookmarks
        found = _labelled(body)
        if "text" in found or "locator" in found:
            text_ = found.get("text") or title
            items.append({"title": title or None, "locator": found.get("locator"), "context": found.get("context"), "text": text_,
                          "interpretation": found.get("interpretation"),
                          "retrieve_when": [q for q in re.split(r"\n+", found.get("retrieve_when") or "") if q.strip()],
                          "needs_check": _no_place(found.get("locator")) or "text" not in found})
        elif raw:
            if _NONE.search(raw) and len(raw) < 200:
                continue
            for para in ([raw] if title else re.split(r"\n\s*\n", raw)):
                items.append({"title": title or None, "locator": None, "context": None, "text": para.strip(), "interpretation": None,
                              "retrieve_when": [], "needs_check": True})
    return {"items": [{"id": f"open:{i:03d}", **x} for i, x in enumerate(items, 1)], "coverage": coverage}


def _labelled(body: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    at = None
    for line in body:
        m = _LABEL.match(line)
        if m:
            at = m.lastgroup
            assert at is not None
            out[at] = (out[at] + "\n" if at in out else "") + line[m.end():].strip()
        elif at is not None and line.strip():
            out[at] += "\n" + line.strip()
    return {k: v.strip() for k, v in out.items() if v.strip()}


_SKIPPED = re.compile(r"覆盖|速览|概览|元数据|coverage|overview|metadata|tl;?dr", re.I)
_OPEN_ENDS = re.compile(r"未核实|无法核实|not verified|unverified", re.I)
_NOTHING = re.compile(r"^\W*(无|没有|未发现|不适用|none( found)?|n/a|not applicable)\W*$", re.I)
_BRACKETS = re.compile(r"[\[［]([^\[\]［］]{2,160})[\]］]")
_PLACE = re.compile(r"\b(fig|figs|figure|table|tab|eq|eqs|equation|sec|section|p|pp|page|si\d*|supp\w*|methods?|results?|discussion|"
                    r"abstract|introduction|appendix|algorithm|box|note)\b|图|表|公式|方法|结果|讨论|附录|摘要|引言|正文|第.{1,4}[页节]|§", re.I)
_INFERRED = re.compile(r"【模型(推断|判断)[^】]*】|\[model('s)? (inference|judge?ment)[^\]]*\]", re.I)


def report_notes(text: str) -> dict[str, Any]:
    """``{"items", "coverage", "open_ends"}`` of a structured review: every list item or paragraph that
    can be cited on its own gets an id, in the order of the report."""
    coverage: list[str] = []
    ends: list[str] = []
    blocks: list[dict[str, Any]] = []
    section, sub, kind = "", "", "items"
    fence = False
    for line in text.strip().splitlines():
        if re.match(r"^\s*(```|~~~)", line):
            fence = not fence
        m = None if fence else re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            title = m[2].strip()
            if len(m[1]) <= 2:
                section, sub = title, ""
                kind = "coverage" if _SKIPPED.search(title) else "ends" if _OPEN_ENDS.search(title) else "items"
            else:
                sub = title
            blocks.append({"kind": "break"})
            continue
        if kind != "items":
            if line.strip():
                (coverage if kind == "coverage" else ends).append(line.strip().lstrip("-*+ ").strip())
            continue
        bullet = None if fence else re.match(r"^(\s*)(?:[-*+•]|\d+[.)、])\s+(.*)", line)
        if bullet and len(bullet[1].expandtabs(4)) < 2:
            blocks.append({"kind": "item", "section": section, "sub": sub, "lines": [bullet[2]], "nested": []})
        elif bullet and blocks and blocks[-1]["kind"] == "item":
            blocks[-1]["nested"].append([bullet[2]])
        elif not line.strip():
            if blocks and blocks[-1]["kind"] == "para" and not fence:
                blocks.append({"kind": "break"})
        elif blocks and blocks[-1]["kind"] == "item" and line[:1].isspace():
            (blocks[-1]["nested"][-1] if blocks[-1]["nested"] else blocks[-1]["lines"]).append(line.strip())
        elif blocks and blocks[-1]["kind"] == "para":
            blocks[-1]["lines"].append(line.strip())
        else:
            blocks.append({"kind": "para", "section": section, "sub": sub, "lines": [line.strip()], "nested": []})
    items = []
    for b in blocks:
        if b["kind"] == "break":
            continue
        head = " ".join(b["lines"]).strip()
        nested = [" ".join(n).strip() for n in b["nested"]]
        if b["kind"] == "para" and (head.endswith((":", "：")) or re.fullmatch(r"[-*_ ]{3,}", head)):
            continue
        # "- Datasets:" over a list of datasets: each of them is a note of its own
        if len([n for n in nested if places(n)]) >= 2 and not places(head):
            items += [_report_item(b, n, head.rstrip(":：* ") or None) for n in nested if not _NOTHING.match(n)]
        else:
            whole = "\n".join([head, *(f"- {n}" for n in nested)]).strip()
            if whole and not _NOTHING.match(whole):
                items.append(_report_item(b, whole, None))
    return {"items": [{"id": f"deep:{i:03d}", **x} for i, x in enumerate(items, 1)], "coverage": coverage, "open_ends": ends}


def places(text: str) -> list[str]:
    """The places named in square brackets."""
    return list(dict.fromkeys(m.strip() for m in _BRACKETS.findall(text) if _PLACE.search(m) and not _INFERRED.search(f"[{m}]")))


def _report_item(b: dict[str, Any], text: str, context: str | None) -> dict[str, Any]:
    found = places(text)
    return {"section": b["section"] or None, "context": " · ".join(x for x in (b["sub"], context) if x) or None, "text": text,
            "locator": "; ".join(found) or None, "inferred": bool(_INFERRED.search(text)), "needs_check": not found}


def for_model(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in x.items() if v not in (None, [], False) and k != "needs_check"} for x in items]


# ---- groups ----------------------------------------------------------------------------------

BATCH_CHARS = 60_000


def batches(items: list[dict[str, Any]], limit: int = BATCH_CHARS) -> list[list[dict[str, Any]]]:
    """All notes in one request as long as they fit; else in parts that keep notes about the same place
    together. Notes in different parts are not compared with each other: the caller says so."""
    def size(x: dict[str, Any]) -> int:
        return sum(len(str(v)) for v in x.values() if v)

    if sum(map(size, items)) <= limit:
        return [items] if items else []
    out: list[list[dict[str, Any]]] = [[]]
    used = 0
    for x in sorted(items, key=lambda x: (_anchor(x.get("locator")), x["id"])):
        if out[-1] and used + size(x) > limit:
            out.append([])
            used = 0
        out[-1].append(x)
        used += size(x)
    return out


def _anchor(locator: str | None) -> tuple[int, str, int]:
    m = _NUMBERED.search(locator or "")
    return (0, _kind_of(m), int(re.sub(r"\D", "", m["n"]))) if m else (1, (locator or "~").lower()[:40], 0)


def alone(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The grouping of a single reading: every note stands for itself."""
    return [{"inputs": [x["id"]], "verdict": "unverified" if x["needs_check"] else "kept", "statement": x["text"],
             "source_refs": [{"doc": "main", "locator": x["locator"], "quote": None}] if x["locator"] else [], "basis": ""} for x in items]


def group_problems(groups: list[dict[str, Any]], items: list[dict[str, Any]]) -> list[str]:
    """What is wrong with a proposed grouping, for the model to correct."""
    known = [x["id"] for x in items]
    seen: dict[str, int] = {}
    out = []
    for i, gr in enumerate(groups, 1):
        ids = gr.get("inputs") or []
        if not ids:
            out.append(f"group {i} has no inputs")
        for x in ids:
            if x not in known:
                out.append(f"group {i}: {x} is not one of the notes")
            seen[x] = seen.get(x, 0) + 1
        if gr.get("verdict") not in VERDICTS:
            out.append(f"group {i}: verdict must be one of {', '.join(VERDICTS)}")
    out += [f"{x} is in {n} places; it belongs to exactly one group" for x, n in seen.items() if n > 1 and x in known]
    out += [f"{x} is in no group" for x in known if x not in seen]
    return out


def settle(groups: list[dict[str, Any]], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The final grouping: numbered, every note in exactly one group. What the model left out or used
    twice is put right here and marked, never passed over."""
    by_id = {x["id"]: x for x in items}
    taken: set[str] = set()
    out: list[dict[str, Any]] = []
    for gr in groups:
        ids = list(dict.fromkeys(x for x in gr.get("inputs") or [] if x in by_id and x not in taken))
        if not ids:
            continue
        repeated = len(ids) < len([x for x in gr["inputs"] if x in by_id])
        taken.update(ids)
        verdict = gr.get("verdict") if gr.get("verdict") in VERDICTS else "unverified"
        if len(ids) == 1 and verdict in ("merged", "kept_separate"):
            verdict = "kept"
        out.append({"inputs": ids, "verdict": verdict, "statement": (gr.get("statement") or "").strip() or by_id[ids[0]]["text"],
                    "source_refs": [dict(r) for r in gr.get("source_refs") or []], "basis": (gr.get("basis") or "").strip(),
                    "reasons": ["used_twice"] if repeated else []})
    for x in items:
        if x["id"] not in taken:
            out.append({"inputs": [x["id"]], "verdict": "unverified", "statement": x["text"], "source_refs": [], "basis": "",
                        "reasons": ["not_grouped"]})
    for i, gr in enumerate(out, 1):
        sides = {x.split(":")[0] for x in gr["inputs"]}
        gr["group_id"] = f"g{i:03d}"
        gr["coverage"] = "both" if len(sides) > 1 else f"{next(iter(sides))}_only"
        gr["outputs"] = []
        if gr["verdict"] in QUEUED and gr["verdict"] not in gr["reasons"]:
            gr["reasons"].append(gr["verdict"])
        if not gr["source_refs"]:
            gr["source_refs"] = [{"doc": "main", "locator": loc, "quote": None}
                                 for loc in dict.fromkeys(by_id[x].get("locator") for x in gr["inputs"]) if loc and not _no_place(loc)]
    return out


# ---- places ----------------------------------------------------------------------------------

_NUMBERED = re.compile(r"(?P<ext>extended data\s+|supplement\w*\.?\s+|suppl?\.?\s+)?(?:(?P<fig>fig(?:ure)?s?\b\.?|图)|(?P<tab>tables?\b|tab\.|表)|"
                       r"(?P<eq>eq(?:uation)?s?\b\.?|公式|式))\s*\(?(?P<n>S?\d+)", re.I)
_PAGE = re.compile(r"(?:\bp(?:age|p)?\.?\s*|第\s*)(\d{1,4})(?:\s*页)?", re.I)
_WORDS = {"fig": r"(?:fig(?:ure)?s?\.?|图)", "tab": r"(?:tables?|tab\.|表)", "eq": r"(?:eq(?:uation)?s?\.?|公式|式)?"}


def _kind_of(m: re.Match[str]) -> str:
    return "fig" if m["fig"] else "tab" if m["tab"] else "eq"


def _flat(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())


class Texts:
    """The words of the paper's files by page, to look places up in: ``{"main": ["page 1", ...]}``. A file
    without words (a scan) is listed with none: its places stay unchecked."""

    def __init__(self, pages: dict[str, list[str]]):
        self.pages = pages
        self._flat: dict[str, list[str]] = {}

    def readable(self, doc: str) -> bool:
        return any(len(p) > 20 for p in self.pages.get(doc, []))

    def flat(self, doc: str) -> list[str]:
        if doc not in self._flat:
            self._flat[doc] = [_flat(p) for p in self.pages.get(doc, [])]
        return self._flat[doc]

    def quote(self, doc: str, quote: str) -> int | None:
        """The page a quotation is on. Line breaks, hyphens and signs do not count; half of its runs of
        words must be there (formulas and ligatures come out differently)."""
        words = [w for w in (_flat(w) for w in quote.split()) if w]
        flat = _flat(quote)
        if len(flat) < 8:
            return None
        runs = ["".join(words[i:i + 4]) for i in range(0, max(1, len(words) - 3))] if len(words) >= 4 else [flat]
        best, page = 0.0, None
        for i, text in enumerate(self.flat(doc), 1):
            if flat in text:
                return i
            hit = sum(r in text for r in runs) / len(runs)
            if hit > best:
                best, page = hit, i
        return page if best >= 0.5 else None

    def numbered(self, doc: str, kind: str, n: str) -> int | None:
        """The page with figure or table ``n``: its caption if one is found, else the first mention."""
        word = _WORDS[kind]
        caption = re.compile(rf"^\s*(?:extended data\s+|supplement\w*\s+)?{word}\s*\(?{re.escape(n)}(?!\d)", re.I | re.M)
        mention = re.compile(rf"(?<!\w){word}\s*\(?(?:S?\d+[a-z]?\s*(?:[,–-]|and|to)\s*)*{re.escape(n)}(?!\d)", re.I)
        for pattern in (caption, mention) if kind != "eq" else (re.compile(rf"\(\s*{re.escape(n)}\s*\)|{word}\s*\(?{re.escape(n)}(?!\d)", re.I),):
            for i, text in enumerate(self.pages.get(doc, []), 1):
                if pattern.search(text):
                    return i
        return None


def locate(ref: dict[str, Any], texts: Texts) -> dict[str, Any]:
    """``check``: located, not_found or unchecked, with the PDF page when known."""
    doc = ref.get("doc") or "main"
    out = {**ref, "doc": doc, "check": "unchecked", "page": None}
    if doc not in texts.pages:
        out["check"] = "not_found"  # a file nobody was given
        return out
    if not texts.readable(doc):
        return out
    if ref.get("quote"):
        page = texts.quote(doc, ref["quote"])
        out["quote_found"] = page is not None
        if page is not None:
            return {**out, "check": "located", "page": page}
    loc = ref.get("locator") or ""
    numbered = list(_NUMBERED.finditer(loc))
    if numbered:
        found = [texts.numbered(doc, _kind_of(m), m["n"]) for m in numbered]
        return {**out, "check": "not_found" if None in found else "located", "page": next((p for p in found if p), None)}
    m = _PAGE.search(loc)
    if m:
        inside = 1 <= int(m[1]) <= len(texts.pages[doc])
        return {**out, "check": "located" if inside else "unchecked", "page": int(m[1]) if inside else None}
    for part in re.split(r"[,;，；·>/]", loc):
        flat = _flat(part)
        if len(flat) >= 4:
            page = next((i for i, text in enumerate(texts.flat(doc), 1) if flat in text), None)
            if page:
                return {**out, "check": "located", "page": page}
    return out


def check_places(groups: list[dict[str, Any]], texts: Texts) -> None:
    """Look every place up. A statement none of whose places exists is not exported as a finding: it goes
    to the user, whatever the verdict was."""
    for gr in groups:
        gr["source_refs"] = [locate(r, texts) for r in gr["source_refs"]]
        checks = {r["check"] for r in gr["source_refs"]}
        if gr["verdict"] not in EXPORTED:
            continue
        if not gr["source_refs"]:
            gr["verdict"], reason = "unverified", "no_place"
        elif checks == {"not_found"}:
            gr["verdict"], reason = "unverified", "place_not_found"
        elif "not_found" in checks:
            reason = "place_not_found"
        elif all(r.get("quote_found") is False for r in gr["source_refs"]):
            reason = "quote_not_found"
        else:
            continue
        gr["reasons"].append(reason)


# ---- the export --------------------------------------------------------------------------------

PATHS = ("claims", "observations", "assets.datasets", "assets.methods", "assets.ideas", "issues")


def items_in(doc: Any) -> dict[tuple[str, str], Any]:
    """(path, id) -> item of an RXF v2 document; an item without an id is listed by its place."""
    out = {}
    for path in PATHS:
        at = doc
        for part in path.split("."):
            at = getattr(at, part)
        for i, x in enumerate(at):
            out[(path, x.id or f"#{i + 1}")] = x
    return out


def paths_by_id(output: dict[str, Any] | None) -> dict[tuple[str, str], str]:
    """(path, id) -> where the item stands in a stored export, the name its library entry is filed under."""
    out = {}
    for path in PATHS:
        at: Any = output
        for part in path.split("."):
            at = (at or {}).get(part) or []
        for i, x in enumerate(at):
            out[(path, x.get("id") or f"#{i + 1}")] = f"{path}[{i}]"
    return out


def entries_for(groups: list[dict[str, Any]], notes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """What the export is asked to write down: every group, and the notes behind it."""
    out = []
    for gr in groups:
        e = {"id": gr["group_id"], "verdict": gr["verdict"], "statement": gr["statement"],
             "places": [{k: r[k] for k in ("doc", "locator", "page") if r.get(k)} for r in gr["source_refs"]]}
        if gr["basis"]:
            e["basis"] = gr["basis"]
        if gr["verdict"] in EXPORTED:
            e["notes"] = for_model([notes[x] for x in gr["inputs"]])
        out.append(e)
    return out


def output_problems(groups: list[dict[str, Any]], mapping: Any, doc: Any) -> tuple[list[str], list[dict[str, str]]]:
    """Fill ``outputs`` of the groups from what the export says about itself, and check it against the
    file. Returns (what is wrong, items that come from no group)."""
    problems: list[str] = []
    have = items_in(doc)
    if not isinstance(mapping, dict):
        mapping, problems = {}, ["the second code block (JSON, where each entry went) is missing or cannot be read"]
    ids = {gr["group_id"]: gr for gr in groups}
    problems += [f"{x} is not one of the entries" for x in mapping if x not in ids]
    used: set[tuple[str, str]] = set()
    for gid, gr in ids.items():
        gr["outputs"], gone = [], []
        for o in mapping.get(gid) or []:
            path, item = (o.get("path"), o.get("id")) if isinstance(o, dict) else (None, None)
            if path == "tldr":
                gr["outputs"].append({"path": "tldr", "id": None})
            elif (path, item) in have:
                gr["outputs"].append({"path": path, "id": item})
                used.add((path, item))
            else:
                gone.append(f"{path} {item}")
        problems += [f"{gid} points at {x}, which is not in the file" for x in gone]
        if gr["verdict"] in EXPORTED:
            if not gr["outputs"]:
                problems.append(f"{gid} ({gr['verdict']}) is not in the file")
            elif gr["verdict"] == "kept_separate" and len({(o['path'], o['id']) for o in gr["outputs"]}) < 2:
                problems.append(f"{gid} is kept_separate: its notes must be separate items")
        elif gr["outputs"]:
            problems.append(f"{gid} is {gr['verdict']} and must not be exported")
    unmapped = [{"path": p, "id": i} for p, i in have if (p, i) not in used]
    problems += [f"{x['path']} {x['id']} comes from no entry" for x in unmapped]
    return problems, unmapped


def finish(groups: list[dict[str, Any]]) -> None:
    """What is left for the user after the export."""
    for gr in groups:
        if gr["verdict"] in EXPORTED and not gr["outputs"]:
            gr["reasons"].append("not_exported")
        elif gr["verdict"] == "kept_separate" and len(gr["outputs"]) < 2:
            gr["reasons"].append("not_separated")
        elif gr["verdict"] not in EXPORTED and gr["outputs"]:
            gr["reasons"].append("exported_anyway")
        gr["review_required"] = bool(gr["reasons"]) and gr["verdict"] != "unsupported"
