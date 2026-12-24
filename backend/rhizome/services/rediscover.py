# SPDX-License-Identifier: Apache-2.0
"""A question put to the library: what is known already, which passages of the papers may say more, and
what the reports point at. Everything here is a search on this computer. Nothing is sent, nothing is
written and no model is asked, so it works on a read-only snapshot too.

What comes out is a plan: passages by paper, each named by hashes, with what the library already says
about it and how much it is to read. Reading them again with a model (inference/reread.py) takes such a
plan and the user's choice from it, and only after :func:`check` found every passage unchanged. A report
only says where to look; what it says is no evidence and it is never part of what can be read again."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import rawstore
from ..config import get_settings
from ..db.models import DocumentChunk, DocumentLink, Entity, Extraction, RawObject, utcnow
from ..ml import get_reranker
from ..pipeline.chunking import tokens
from ..pipeline.evidence_index import field_of, has_index
from ..pipeline.graph import Graph
from ..text import norm
from . import evidence_search as ev
from .search import DEFAULT_TYPES, Filters, _entities_linked_to, search, topic_subtree

KIND, VERSION = "rhizome-reread-plan", 1
READABLE = ("source", "supplement")  # the paper's own words; never a report or notes of a reading
KNOWN = ("claim_statement", "asset_context", "issue")
PASSAGES, REPORTS, KNOWN_SHOWN = 30, 8, 12
KNOWN_SENT = 60  # entries of a paper that go along, so that a model can tell what is new
OVERHEAD = 1500  # tokens of a request beyond the passages and the entries


class PlanRefused(ValueError):
    """``code`` for the interface, with what it is about."""

    def __init__(self, code: str, status: int = 422, **detail: Any):
        super().__init__(code)
        self.code, self.status, self.detail = code, status, detail


# ---- searching ------------------------------------------------------------------------------------

def plan(s: Session, query: str = "", *, topic: str | None = None, within: bool = False, works: Iterable[str] | None = None,
         limit: int = PASSAGES) -> dict[str, Any]:
    """``topic``: a topic's key or name. Without a question its definition is what is searched for. ``within``:
    only in the papers of the topic; ``works``: only in these papers."""
    from ..pipeline.retro import topic_definition

    g = Graph(s)
    query = " ".join(query.split())
    about = None
    if topic:
        about = g.by_key(topic) or g.by_alias("topic", topic)
        if about is None or about.type != "topic":
            raise PlanRefused("no_topic", 404, topic=topic)
    asked = query or (topic_definition(about) if about is not None else "")
    if not asked:
        raise PlanRefused("no_question")
    only = None
    if works is not None:
        found = [g.by_key(k) for k in works]
        if not found or any(w is None or w.type != "work" for w in found):
            raise PlanRefused("no_paper", 404)
        only = frozenset(w.key for w in found if w is not None)
    on_topic = _papers_on(s, about) if about is not None else set()
    f = Filters(types=(*DEFAULT_TYPES, "work"), works=only, topic=about.id if about is not None and within else None)

    def look(scope: str, n: int) -> list[dict[str, Any]]:
        return search(s, asked, Filters(types=f.types, works=f.works, topic=f.topic, scope=scope), limit=n)

    least = get_settings().thresholds.recall_min  # in a small library the nearest entries can be about anything
    known = [h for h in look("assets", KNOWN_SHOWN) if h.get("matched_evidence") or (h.get("type") != "work" and (h.get("relevance") or 0) >= least)]
    clues = [_clue(h) for h in look("reports", REPORTS) if h.get("kind") == "passage"]
    hits = [h for h in look("source", limit) if h.get("kind") == "passage"]
    why = {h["chunk_key"]: {"by": "words" if h["terms"] else "meaning", "terms": h["terms"], "relevance": h.get("relevance")} for h in hits}
    for key, place in _pointed_at(s, clues).items():
        why.setdefault(key, {"by": "report", "terms": [], "relevance": None})["place"] = place
    rows = {r.chunk_key: r for r in s.execute(select(DocumentChunk).where(DocumentChunk.chunk_key.in_(why))).scalars()} if why else {}
    by_work: dict[str, list[DocumentChunk]] = defaultdict(list)
    for key in why:  # best first
        by_work[rows[key].work_key].append(rows[key])
    for key in [*(c["work_key"] for c in clues), *(e["work_key"] for h in known for e in h.get("matched_evidence", []))]:
        by_work.setdefault(key, [])  # nothing to read here: said, not left out
    for key in only or ():
        by_work.setdefault(key, [])
    terms = ev.terms_of(asked)
    papers = [_paper(s, g, key, chunks, why, terms, asked, key in on_topic) for key, chunks in by_work.items()]
    papers = [p for p in papers if p is not None]
    out = {"kind": KIND, "version": VERSION, "query": query, "asked": asked,
           "topic": {"id": about.id, "key": about.key, "name": about.canonical_name} if about is not None else None, "within": bool(within),
           "created_at": utcnow().isoformat(timespec="seconds"), "known": [_known(h) for h in known], "reports": clues, "papers": papers}
    return sealed(out)


def _papers_on(s: Session, topic: Entity) -> set[str]:
    linked = _entities_linked_to(s, set(topic_subtree(s, topic.id)), ("about", "applicable_to"))
    return set(s.execute(select(Entity.key).where(Entity.id.in_(linked), Entity.type == "work")).scalars())


def _known(h: dict[str, Any]) -> dict[str, Any]:
    keep = ("source_kind", "chunk_key", "work_key", "work_id", "title", "year", "snippet", "statement", "boundary", "evidence", "stance", "locator", "verification")
    return {"entity_id": h["id"], "key": h["key"], "type": h["type"], "name": h["name"], "relevance": h.get("relevance"),
            "sources": h.get("sources", [])[:3], "evidence": [{k: e[k] for k in keep if e.get(k) is not None} for e in h.get("matched_evidence", [])[:3]]}


def _clue(h: dict[str, Any]) -> dict[str, Any]:
    keep = ("chunk_key", "work_key", "work_id", "title", "year", "role", "file", "locator", "snippet", "terms")
    return {**{k: h.get(k) for k in keep}, "places": _places(h["snippet"])}


_PLACE = re.compile(r"(?:extended data\s+|suppl\w*\.?\s+)?(?:fig(?:ure)?s?\b\.?|图|tables?\b|tab\.|表)\s*\(?(?:S\s?)?\d+", re.I)


def _places(text: str) -> list[str]:
    return list(dict.fromkeys(" ".join(m.group().split()) for m in _PLACE.finditer(text)))[:4]


def _pointed_at(s: Session, clues: list[dict[str, Any]], most: int = 6) -> dict[str, str]:
    """Passages with the figure or table a report names next to what it says on the question."""
    out: dict[str, str] = {}
    for c in clues:
        if not c["places"] or len(out) >= most:
            continue
        rows = s.execute(select(DocumentChunk.chunk_key, DocumentChunk.text, DocumentChunk.locator_json).where(
            DocumentChunk.work_key == c["work_key"], DocumentChunk.source_kind.in_(READABLE)).order_by(DocumentChunk.id)).all()
        for place in c["places"][:2]:
            m = re.search(r"(S\s?)?\d+$", place, re.I)
            if m is None:
                continue
            word = r"(?:fig(?:ure)?s?\.?|图)" if re.search(r"fig|图", place, re.I) else r"(?:tables?|tab\.|表)"
            named = re.compile(rf"(?:^|\n)\s*(?:extended data\s+|suppl\w*\.?\s+)?{word}\s*{re.escape(''.join(m.group().split()))}(?!\d)", re.I)
            at = next((key for key, body, loc in rows if named.search((loc or {}).get("caption") or "") or named.search(body)), None)
            if at is not None:
                out.setdefault(at, place)
    return out


# ---- one paper ------------------------------------------------------------------------------------

def _paper(s: Session, g: Graph, key: str, chunks: list[DocumentChunk], why: dict[str, dict[str, Any]], terms: list[str], asked: str,
           on_topic: bool) -> dict[str, Any] | None:
    work = g.by_key(key)
    if work is None or work.status == "rejected":
        return None
    title = ev.works_of(s, [work.id])[work.id]
    entries = entries_of(s, work.key)
    links = {d.link_key: d for d in s.execute(select(DocumentLink).where(DocumentLink.work_key == work.key, DocumentLink.active)).scalars()}
    covered = _coverage(chunks, entries, terms)
    passages = []
    for r in chunks:
        a, b = ev.snippet(r.text, terms)
        context = [_ref(x) for x in _needed(s, r)]
        link = links.get(r.link_key or "")
        passages.append({**_ref(r), "source_kind": r.source_kind, "locator": ev.locator_of(r), "file": link.name if link is not None else None,
                         "snippet": r.text[a:b], "clipped": [a > 0, b < len(r.text)], "reason": why[r.chunk_key], "current_coverage": covered[r.chunk_key],
                         "context": context, "estimated_tokens": round(tokens(r.text) + sum(c.pop("tokens") for c in context))})
        passages[-1].pop("tokens")
    sent = round(sum(tokens(e["text"]) for e in entries[:KNOWN_SENT]))
    return {"work_key": work.key, "work_id": work.id, "title": title["title"], "year": title["year"], "on_topic": on_topic, "known_entries": len(entries[:KNOWN_SENT]),
            "passages": passages, "missing_materials": _missing(s, work, links),
            "estimated_tokens": sum(p["estimated_tokens"] for p in passages) + sent + OVERHEAD if passages else 0, "known_tokens": sent}


def _ref(r: DocumentChunk) -> dict[str, Any]:
    return {"chunk_key": r.chunk_key, "source_sha": r.source_sha, "text_hash": r.text_hash, "tokens": tokens(r.text)}


_ENDS = re.compile(r"[.!?。！？;；:：|)）\]\d]\s*$")
_GOES_ON = re.compile(r"^\s*(?:[a-z]|[,;)\]，；）])")


def _needed(s: Session, r: DocumentChunk) -> list[DocumentChunk]:
    """The passage before or after, where the cut went through a sentence."""
    if (r.locator_json or {}).get("table"):
        return []  # every part of a table has its header
    want = ([r.seq - 1] if _GOES_ON.search(r.text) else []) + ([r.seq + 1] if not _ENDS.search(r.text) else [])
    if not want:
        return []
    return list(s.execute(select(DocumentChunk).where(DocumentChunk.link_key == r.link_key, DocumentChunk.parser_version == r.parser_version,
                                                      DocumentChunk.seq.in_(want)).order_by(DocumentChunk.seq)).scalars())


def entries_of(s: Session, work_key: str) -> list[dict[str, Any]]:
    """What the paper's exports say, statement by statement, without the user's own words."""
    if not has_index(s):
        return []
    rows = s.execute(select(DocumentChunk).where(DocumentChunk.work_key == work_key, DocumentChunk.source_kind.in_(KNOWN))
                     .order_by(DocumentChunk.extraction_id, DocumentChunk.seq, DocumentChunk.id)).scalars().all()
    good = ev.valid(s, [r.id for r in rows], Filters(types=(*DEFAULT_TYPES, "observation", "work")))
    out = []
    for r in rows:
        meta = r.meta_json or {}
        if r.id not in good or meta.get("origin") == "user" or meta.get("listing") == "user_insights" or r.item_path.startswith("user_insights"):
            continue
        out.append({"path": r.item_path, "rxf": r.source_sha, "entity": r.entity_key if r.entity_key != work_key else None, "kind": r.source_kind,
                    "statement": field_of(r, "text") or field_of(r, "name") or r.text[:300], "text": r.text, "chunk_key": r.chunk_key,
                    "locator": ev.locator_of(r), **{k: v for k in ("stance", "evidence_type", "logic_jump") if (v := meta.get(k)) is not None},
                    **({"boundary": b} if (b := field_of(r, "boundary")) else {}), **({"evidence": e} if (e := field_of(r, "evidence")) else {})})
    return out


def _coverage(chunks: list[DocumentChunk], entries: list[dict[str, Any]], terms: list[str]) -> dict[str, dict[str, Any]]:
    """Whether the library has something like this passage from this paper already: the nearest entries, and
    those that name the same page or table. Likeness, not a judgement that nothing is missing."""
    least = get_settings().thresholds.recall_min
    out = {}
    for r in chunks:
        a, b = ev.snippet(r.text, terms, 400)
        words = set(norm(r.text[a:b]).split())
        near = sorted(entries, key=lambda e: (-len(words & set(norm(e["text"]).split())), e["path"]))[:3]
        same = [e for e in entries if _same_place(e["locator"], r)][:3]
        picks = [(e in same, e) for e in [*same, *(e for e in near if e not in same)]]
        scores = get_reranker().score(r.text[a:b], [e["text"] for _x, e in picks]) if picks else []
        found = [(mine, e, x) for (mine, e), x in zip(picks, scores)]
        shown = sorted(((x, same, e) for same, e, x in found if same or x >= least), key=lambda t: -t[0])[:3]
        out[r.chunk_key] = {"state": "similar" if any(x >= least for x, _s, _e in shown) else "same_place" if shown else "none",
                            "entries": [{"path": e["path"], "entity": e["entity"], "text": e["statement"][:300], "same_place": same, "score": round(x, 3)}
                                        for x, same, e in shown]}
    return out


def _same_place(loc: dict[str, Any], r: DocumentChunk) -> bool:
    at = r.locator_json or {}
    if (loc.get("doc") or "main") != at.get("doc"):
        return False
    table = loc.get("table")
    if table and at.get("caption"):
        return norm(str(table)) in norm(at["caption"])
    pages, mine = loc.get("pages"), at.get("pages")
    return bool(pages and mine and pages[0] <= mine[1] and mine[0] <= pages[1])


def _missing(s: Session, work: Entity, links: dict[str, DocumentLink]) -> list[dict[str, Any]]:
    """What stands between the question and the paper's own text: no PDF, a file that cannot be read, a
    supplement the entries name and nobody attached."""
    out: list[dict[str, Any]] = []
    have = {d.doc: d for d in links.values() if d.role in ("main", "supplement")}
    if not any(d.role == "main" for d in have.values()):
        out.append({"code": "no_pdf"})
    out += [{"code": d.status, "doc": doc, "file": d.name} for doc, d in have.items() if d.status != "ready"]
    cited = set()
    for output in s.execute(select(Extraction.output).where(Extraction.work_key == work.key, Extraction.kind == "rxf", Extraction.is_current)).scalars():
        _cited(output, cited)
    out += [{"code": "not_attached", "doc": doc} for doc in sorted(cited - set(have) - {"main"})]
    return out


def _cited(node: Any, into: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("source_ref")
        if isinstance(ref, dict) and ref.get("doc"):
            into.add(str(ref["doc"]))
        for v in node.values():
            _cited(v, into)
    elif isinstance(node, list):
        for v in node:
            _cited(v, into)


# ---- a plan and what is chosen from it ----------------------------------------------------------------

def digest(p: dict[str, Any]) -> str:
    """Of the question and of exactly the passages, with what is sent beside them."""
    parts = [VERSION, p["asked"], (p.get("topic") or {}).get("key"),
             [[w["work_key"], [[x["chunk_key"], x["source_sha"], x["text_hash"], [[c["chunk_key"], c["text_hash"]] for c in x.get("context") or []]]
                               for x in w["passages"]]] for w in p["papers"] if w["passages"]]]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def sealed(p: dict[str, Any]) -> dict[str, Any]:
    papers = [w for w in p["papers"] if w["passages"]]
    p["estimate"] = {"papers": len(papers), "passages": sum(len(w["passages"]) for w in papers), "tokens": sum(w["estimated_tokens"] for w in papers),
                     "requests": len(papers)}
    p["plan_hash"] = digest(p)
    return p


def opened(p: Any) -> dict[str, Any]:
    """A plan from a file or a request: of this version and as it was made."""
    try:
        if p["kind"] != KIND or p["version"] != VERSION:
            raise PlanRefused("not_a_plan")
        same = p["plan_hash"] == digest(p)
        for w in p["papers"]:
            for x in w["passages"]:
                if not isinstance(x["estimated_tokens"], (int, float)):
                    raise PlanRefused("not_a_plan")
    except (KeyError, TypeError, AttributeError):
        raise PlanRefused("not_a_plan") from None
    if not same:
        raise PlanRefused("plan_altered")
    return p


def choose(p: dict[str, Any], *, chunks: Iterable[str] | None = None, works: Iterable[str] | None = None, max_papers: int, max_chunks: int
           ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(the plan with only what is to be read, what stays out). ``chunks``: exactly these, and it is an error
    when they are more than the limits allow. Without them the plan's order decides, up to the limits."""
    p = opened(p)
    if max_papers < 1 or max_chunks < 1:
        raise PlanRefused("bad_limit")
    listed = {x["chunk_key"] for w in p["papers"] for x in w["passages"]}
    wanted = set(chunks) if chunks is not None else None
    if wanted is not None and (not wanted or wanted - listed):
        raise PlanRefused("not_in_plan" if wanted else "nothing_chosen", passages=sorted(wanted - listed))
    named = set(works) if works is not None else None
    if named is not None and named - {w["work_key"] for w in p["papers"]}:
        raise PlanRefused("not_in_plan", papers=sorted(named - {w["work_key"] for w in p["papers"]}))
    kept: list[dict[str, Any]] = []
    left: list[dict[str, Any]] = []
    room = max_chunks
    for w in p["papers"]:
        mine = [x for x in w["passages"] if (wanted is None or x["chunk_key"] in wanted) and (named is None or w["work_key"] in named)]
        if wanted is None:
            take = mine[:room] if len(kept) < max_papers else []
        else:
            take = mine
        room -= len(take)
        rest = [x for x in w["passages"] if x not in take]
        if take:
            tokens_ = sum(x["estimated_tokens"] for x in take) + w["known_tokens"] + OVERHEAD
            kept.append({**w, "passages": take, "estimated_tokens": tokens_})
        if rest:
            left.append({"work_key": w["work_key"], "title": w["title"], "passages": [x["chunk_key"] for x in rest]})
    if not kept:
        raise PlanRefused("nothing_chosen")
    if len(kept) > max_papers or room < 0:
        raise PlanRefused("over_limit", papers=len(kept), passages=max_chunks - room, max_papers=max_papers, max_chunks=max_chunks)
    return sealed({**p, "known": [], "reports": [], "papers": kept}), left


@dataclass
class Checked:
    work: Entity
    paper: dict[str, Any]
    rows: list[DocumentChunk] = field(default_factory=list)  # the chosen passages, in the paper's order
    context: list[DocumentChunk] = field(default_factory=list)


def check(s: Session, p: dict[str, Any]) -> list[Checked]:
    """Every passage of the plan as it is now. Anything that changed since makes the plan out of date: a
    passage that is gone, other words, a file that is missing or belongs to another paper."""
    g = Graph(s)
    changed: list[dict[str, Any]] = []
    out = []
    files: dict[str, str | None] = {}

    def file(sha: str) -> str | None:
        if sha not in files:
            obj = s.get(RawObject, sha)
            data = rawstore.read(sha, obj.kind) if obj is not None else None
            files[sha] = "file_gone" if data is None else "file_changed" if rawstore.sha256(data) != sha else None
        return files[sha]

    for w in p["papers"]:
        if not w["passages"]:
            continue
        work = g.by_key(w["work_key"])
        if work is None or work.type != "work" or work.status == "rejected":
            changed.append({"work_key": w["work_key"], "code": "no_paper"})
            continue
        got = Checked(work, w)
        want = {x["chunk_key"]: (x, True) for x in w["passages"]}
        for x in w["passages"]:
            for c in x.get("context") or []:
                want.setdefault(c["chunk_key"], (c, False))
        rows = {r.chunk_key: r for r in s.execute(select(DocumentChunk).where(DocumentChunk.chunk_key.in_(want))).scalars()}
        good = ev.valid(s, [r.id for r in rows.values()], Filters(types=(*DEFAULT_TYPES, "work")))
        for key, (x, chosen) in want.items():
            r = rows.get(key)
            code = ("passage_gone" if r is None else "not_the_paper" if r.source_kind not in READABLE else "other_paper" if r.work_key != work.key
                    else "passage_changed" if r.text_hash != x["text_hash"] or r.source_sha != x.get("source_sha", r.source_sha)
                    else "withdrawn" if r.id not in good else file(r.source_sha or ""))
            if code:
                changed.append({"work_key": work.key, "title": w.get("title"), "chunk_key": key, "code": code})
            elif r is not None:
                (got.rows if chosen else got.context).append(r)
        for rs in (got.rows, got.context):
            rs.sort(key=lambda r: ((doc := ev.locator_of(r).get("doc") or "main") != "main", doc, r.link_key or "", r.seq))
        out.append(got)
    if changed:
        raise PlanRefused("plan_expired", 409, changed=changed)
    return out


def known_for(entries: list[dict[str, Any]], rows: list[DocumentChunk], query: str, most: int = KNOWN_SENT) -> list[dict[str, Any]]:
    """The entries that go along, in the paper's order; of very many, those closest in words to the passages."""
    if len(entries) <= most:
        return entries
    words = set(norm(" ".join([query, *(r.text for r in rows)])).split())
    best = sorted(range(len(entries)), key=lambda i: (-len(words & set(norm(entries[i]["text"]).split())), i))[:most]
    return [entries[i] for i in sorted(best)]


