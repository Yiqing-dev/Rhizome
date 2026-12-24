# SPDX-License-Identifier: Apache-2.0
"""Read chosen passages of papers again, with a question.

The user sees a plan first (services/rediscover.py) and picks passages, a model and limits; only then is
anything sent: per paper one request with the question, these passages and what the library has from the
paper. Each paper is a run of its own (reading_runs.py), so its answer is kept before it is used, its cost
is counted and the same request is never paid for twice.

What comes back is checked here before anybody is asked: every finding must quote its passage word for
word, and every passage must be accounted for. What stands is a question for the user, one by one. An
accepted finding is added to its paper as an entry of its own (pipeline/supplement.py); nothing the paper
had before is changed, and withdrawing that entry takes exactly it away again."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import DocumentChunk, DocumentLink, Entity, Extraction, Job, ReadingRun, ReviewItem
from ..pipeline.graph import Graph
from ..services import rediscover
from ..services.rediscover import Checked, PlanRefused
from . import reader, reconcile
from . import reading_runs as runs
from .contexts import language_of
from .prompts import LANGUAGE_NAME
from .reader import OF_THIS_PAPER, ReaderError, ReaderUnavailable, Requests
from .reading_runs import ReadingStopped

MODE = STAGE = "reread"
PROMPT_VERSION = "reread-v1"
MAX_OUTPUT = 16000
MAX_PAPERS, MAX_CHUNKS, MAX_CALLS = 20, 60, 40  # of one request, whatever is asked for
VERDICTS = ("duplicate", "condition", "contrary", "new", "unverified")
TO_REVIEW = ("condition", "contrary", "new")
KINDS = ("claim", "observation", "issue", "idea", "dataset", "method")
REPAIR = "The answer does not account for the passages correctly. Fix exactly what is listed and give the complete answer again.\n\n{problems}"

_T = {"type": "string"}
SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["findings", "nothing_in", "open"],
    "properties": {
        "findings": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["passage", "quote", "verdict", "known_id", "kind", "text", "conditions", "evidence_type", "place", "name", "accession", "why"],
            "properties": {"passage": _T, "quote": _T, "verdict": {"type": "string", "enum": list(VERDICTS)}, "known_id": _T,
                           "kind": {"type": "string", "enum": list(KINDS)}, "text": _T, "conditions": _T,
                           "evidence_type": {"type": "string", "enum": ["causal", "correlational", "speculative"]}, "place": _T, "name": _T,
                           "accession": _T, "why": _T}}},
        "nothing_in": {"type": "array", "items": _T}, "open": _T}}


# ---- starting ---------------------------------------------------------------------------------------

def start(s: Session, plan: dict[str, Any], *, chunks: list[str] | None = None, works: list[str] | None = None, max_papers: int, max_chunks: int,
          max_calls: int, model: str | None = None, again: str | None = None, resend: bool = False, lang: str | None = None) -> dict[str, Any]:
    """Check the choice against the library as it is now and queue it. ``again``: an id of the caller's for one
    more round of what was read before; without it the same passages with the same question, prompt and model
    are not read twice. ``resend``: a request whose end nobody saw may be sent once more."""
    from .. import jobs
    from ..config import get_settings, ui_language

    if not 1 <= max_papers <= MAX_PAPERS or not 1 <= max_chunks <= MAX_CHUNKS or not 1 <= max_calls <= MAX_CALLS:
        raise PlanRefused("bad_limit", max_papers=MAX_PAPERS, max_chunks=MAX_CHUNKS, max_calls=MAX_CALLS)
    chosen, left = rediscover.choose(plan, chunks=chunks, works=works, max_papers=max_papers, max_chunks=max_chunks)
    papers = rediscover.check(s, chosen)
    ready = reader.availability()
    if not ready["enabled"]:
        raise PlanRefused("reader_unavailable", 409, reason=ready["reason"])
    if model and model != ready["model"]:
        raise PlanRefused("model_changed", 409, model=ready["model"])
    st, lang = get_settings(), language_of(lang or ui_language())
    if again is not None and not re.fullmatch(r"[A-Za-z0-9._-]{4,64}", again):
        raise PlanRefused("bad_run_id")
    todo, already, unsure = [], [], []
    waiting = {r["run"] for j in jobs.active_jobs(s) if j.kind == "reread" for r in j.payload["runs"]}
    for c in papers:
        manifest = _manifest(chosen, c)
        key = _key(manifest, ready["model"], lang) + (f":{again}" if again else "")
        run = s.execute(select(ReadingRun).where(ReadingRun.request_id == key)).scalar_one_or_none()
        if run is None:
            run = ReadingRun(run_id=uuid.uuid4().hex, request_id=key, mode=MODE, work_key=c.work.key, input_manifest=manifest,
                             prompt_versions={STAGE: PROMPT_VERSION}, params={"model": ready["model"], "lang": lang, "again": again}, status="queued",
                             usage={}, budget={"max_calls": max_calls, "max_tokens": st.reading_max_tokens})
            s.add(run)
            s.flush()
        elif run.status in runs.FINISHED or run.run_id in waiting:
            already.append({"run_id": run.run_id, "work_key": c.work.key, "title": c.work.canonical_name, "status": run.status})
            continue
        elif run.status == "unknown_outcome" and not resend:
            unsure.append({"run_id": run.run_id, "work_key": c.work.key, "title": c.work.canonical_name})
            continue
        else:
            if run.status in ("queued", "running"):  # its job ended without it
                run.status = "failed"
            runs.go_on(s, run)
        todo.append({"run": run.run_id, "before": runs.spent(s, run)["calls"]})
    if unsure:
        raise PlanRefused("unknown_outcome", 409, papers=unsure)
    job = jobs.enqueue(s, "reread", {"runs": todo, "max_calls": max_calls, "plan": chosen["plan_hash"], "query": chosen["asked"][:300],
                                     "model": ready["model"]}) if todo else None
    s.flush()
    return {"jobs": [jobs.job_view(job)] if job is not None else [], "already": already, "left_out": left, "plan_hash": chosen["plan_hash"],
            "estimate": chosen["estimate"]}


def _manifest(plan: dict[str, Any], c: Checked) -> dict[str, Any]:
    """What the run may send, by hash. The words are taken from the library when it runs."""
    return {"files": [], "query": plan["asked"], "plan_hash": plan["plan_hash"], "topic": (plan.get("topic") or {}).get("key"), "work_key": c.work.key,
            "title": c.work.canonical_name, "passages": [{k: x[k] for k in ("chunk_key", "source_sha", "text_hash", "context", "locator", "file") if k in x}
                                                         for x in c.paper["passages"]]}


def _key(m: dict[str, Any], model: str, lang: str) -> str:
    """One piece of work: the question, the paper, its passages with what stands beside them, prompt and model."""
    parts = [m["query"], m["work_key"], [[x["chunk_key"], x["text_hash"], [c["text_hash"] for c in x["context"]]] for x in m["passages"]], PROMPT_VERSION, model, lang]
    return "reread:" + hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


# ---- a round of papers ------------------------------------------------------------------------------

def go(s: Session, job: dict[str, Any], *, client: Any = None, progress: Callable[[dict[str, Any]], None] = lambda _p: None,
       cancelled: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """The runs of one job, one paper after the other, within the number of requests the user allowed. What
    stops leaves everything before it finished and names the rest."""
    done: list[dict[str, Any]] = []
    left: list[dict[str, Any]] = []
    stop: str | None = None
    todo = [(r, run) for r in job["runs"] if (run := s.get(ReadingRun, r["run"])) is not None and run.mode == MODE]

    def used() -> int:
        return sum(max(0, runs.spent(s, run)["calls"] - r["before"]) for r, run in todo)

    if client is None and todo:
        ready = reader.availability()
        if not ready["enabled"]:
            raise ReaderUnavailable(ready["reason"])
        if ready["model"] != job["model"]:
            raise ReaderError("the model was changed since this was confirmed", "model_changed")
        client = reader.own_client()
    for i, (r, run) in enumerate(todo):
        mine = max(0, runs.spent(s, run)["calls"] - r["before"])
        if stop is None and cancelled():
            stop = "cancelled"
        if stop is None and run.status not in runs.FINISHED and used() - mine >= job["max_calls"]:
            stop = "budget_calls"
        if stop is not None and run.status not in runs.FINISHED:
            if stop == "cancelled":
                runs.close(s, run, "cancelled", code="cancelled")
            left.append(_left(run, stop))
            continue
        run.budget = {**run.budget, "max_calls": r["before"] + job["max_calls"] - (used() - mine)}
        s.commit()
        progress({"step": STAGE, "paper": i + 1, "papers": len(todo), "title": run.input_manifest["title"]})
        out = read(s, run, client=client, cancelled=cancelled)
        if out["status"] in runs.FINISHED:
            done.append(out)
        else:
            left.append(_left(run, out["error_code"]))
            if out["error_code"] not in (*OF_THIS_PAPER, "plan_expired", "bad_answer"):
                stop = out["error_code"]  # it would happen to the next paper too
    status = ("done" if not any(d["counts"].get("to_review") for d in done) else "needs_review") if not left else \
        stop if stop in ("cancelled", "unknown_outcome") else "partial" if done else "failed"
    usage = {k: sum(runs.spent(s, run)[k] for _r, run in todo) for k in runs.USAGE}
    return {"status": status, "papers": [{k: d[k] for k in ("run_id", "work_key", "work_id", "title", "status", "counts")} for d in done],
            "unprocessed": left, "error_code": stop or (left[0]["code"] if left else None), "calls": used(), "max_calls": job["max_calls"], "usage": usage}


def _left(run: ReadingRun, code: str | None) -> dict[str, Any]:
    m = run.input_manifest
    return {"run_id": run.run_id, "work_key": m["work_key"], "title": m["title"], "passages": [x["chunk_key"] for x in m["passages"]], "code": code}


# ---- one paper --------------------------------------------------------------------------------------

@dataclass
class _Reread(Requests):
    s: Session
    run: ReadingRun
    client: Any
    cancelled: Callable[[], bool]
    model: str = ""
    shas: list[Any] = field(default_factory=list)


def read(s: Session, run: ReadingRun, *, client: Any, cancelled: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """One paper's passages. A run that was finished gives its result again, one that was answered but not
    finished takes the answer from raw/."""
    if run.status in runs.FINISHED and run.result:
        return dict(run.result)
    m = run.input_manifest
    try:
        # once more, now that it is about to be sent: the library may have changed while it waited
        (c,) = rediscover.check(s, {"papers": [{"work_key": m["work_key"], "title": m["title"], "passages": m["passages"]}]})
        known = rediscover.known_for(rediscover.entries_of(s, c.work.key), c.rows, m["query"])
        answer = _ask(_Reread(s, run, client, cancelled, run.params["model"], [x["text_hash"] for x in m["passages"]]), c, known, m["query"], run.params["lang"])
    except (PlanRefused, ReadingStopped) as e:
        s.rollback()
        code = e.code[:32]
        out = {"status": code if code in ("cancelled", "unknown_outcome") else "failed", "error_code": code, "run_id": run.run_id,
               **({"changed": e.detail["changed"]} if isinstance(e, PlanRefused) and "changed" in e.detail else {})}
        runs.close(s, run, out["status"], code=code, result=out)
        return out
    except Exception:
        s.rollback()
        runs.close(s, run, "failed", code="error")
        raise
    found = weigh(answer, c.rows, known)
    counts: dict[str, int] = {}
    for x in found:
        counts[x["verdict"]] = counts.get(x["verdict"], 0) + 1
    asked = _queue(s, run, c, found, m)
    seen = {x["passage"]["chunk_key"] for x in found if x["passage"]}
    nothing = {c.rows[int(p[1:]) - 1].chunk_key for p in answer.get("nothing_in") or [] if re.fullmatch(r"p[1-9]\d*", p) and int(p[1:]) <= len(c.rows)}
    out = {"status": "needs_review" if asked else "done", "run_id": run.run_id, "work_key": c.work.key, "work_id": c.work.id, "title": c.work.canonical_name,
           "query": m["query"], "findings": found, "open": answer.get("open") or "", "counts": {**counts, "to_review": asked},
           "nothing_in": sorted(nothing - seen), "unaccounted": [r.chunk_key for r in c.rows if r.chunk_key not in seen | nothing],
           "sent": {"passages": len(c.rows), "known": len(known)}}
    runs.close(s, run, out["status"], result=out)
    return out


def request(c: Checked, known: list[dict[str, Any]], query: str) -> str:
    """All that is sent of the library: the question, the chosen passages with the sentence ends they need, and
    the paper's entries. No file names, no other paper, nothing the user wrote."""
    from ..services.evidence_search import locator_of

    beside: dict[tuple[str | None, int], str] = {(r.link_key, r.seq): r.text for r in c.context}
    shown = {(r.link_key, r.seq) for r in c.rows}
    passages = []
    for i, r in enumerate(c.rows, 1):
        p: dict[str, Any] = {"id": f"p{i}", "place": place_words(locator_of(r)), "text": r.text}
        for name, at in (("before", (r.link_key, r.seq - 1)), ("after", (r.link_key, r.seq + 1))):
            if at in beside and at not in shown:
                p[name] = beside[at]
        passages.append(p)
    entries = [{"id": f"k{i}", "kind": e["path"].split("[")[0].split(".")[-1], "text": e["text"], **({"place": e["evidence"]} if e.get("evidence") else {}),
                **({"stance": e["stance"]} if e.get("stance") == "contradicts" else {})} for i, e in enumerate(known, 1)]
    return json.dumps({"question": query, "passages": passages, "known": entries}, ensure_ascii=False, indent=1)


def _ask(q: _Reread, c: Checked, known: list[dict[str, Any]], query: str, lang: str) -> dict[str, Any]:
    from importlib import resources

    prompt = resources.files("rhizome").joinpath("data", f"{PROMPT_VERSION}.md").read_text("utf-8")
    system = [{"type": "text", "text": prompt.format(language=LANGUAGE_NAME[lang])}]
    said: list[dict[str, Any]] = [{"role": "user", "content": request(c, known, query)}]
    best: dict[str, Any] | None = None
    for attempt in range(2):
        try:
            got = q.ask(STAGE, lambda: said, inputs={"prompt": PROMPT_VERSION, "said": runs.input_hash(words=[m["content"] for m in said[::2]])}, effort="high",
                        max_tokens=MAX_OUTPUT, system=system, schema=SCHEMA)
        except ReadingStopped:
            if best is None:
                raise
            return best  # the correction was not possible; what is missing in the first answer is marked
        try:
            answer = json.loads(got.text)
        except json.JSONDecodeError:
            answer = None
        problems = _problems(answer, len(c.rows), len(known)) if isinstance(answer, dict) else ["the answer is not the JSON object that was asked for"]
        if isinstance(answer, dict):
            best = answer
        if not problems:
            break
        if attempt == 0:
            said = [*said, {"role": "assistant", "content": got.content}, {"role": "user", "content": REPAIR.format(problems="\n".join(f"- {p}" for p in problems[:20]))}]
    if best is None:
        runs.refuse(q.s, q.run, STAGE, "bad_answer")
        raise ReadingStopped("bad_answer")
    return best


def _problems(answer: dict[str, Any], passages: int, known: int) -> list[str]:
    ps, ks = {f"p{i}" for i in range(1, passages + 1)}, {f"k{i}" for i in range(1, known + 1)}
    out, seen = [], set(answer.get("nothing_in") or [])
    for n, f in enumerate(answer.get("findings") or [], 1):
        if f["passage"] not in ps:
            out.append(f"finding {n}: {f['passage']!r} is not one of the passages")
        seen.add(f["passage"])
        if f["known_id"] and f["known_id"] not in ks:
            out.append(f"finding {n}: {f['known_id']!r} is not one of the known entries")
        elif f["verdict"] in ("duplicate", "condition", "contrary") and not f["known_id"]:
            out.append(f"finding {n}: {f['verdict']} needs the known_id it is about")
    return out + [f"{p} is in no finding and not in nothing_in" for p in sorted(ps - seen, key=lambda p: int(p[1:]))]


# ---- checking what came back ----------------------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_CUT = re.compile(r"\s*(?:\[?\.{3,}\]?|…)\s*")
_KEPT = "<>=≤≥±+-.,%/:"  # signs that change what a sentence says
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")


def _tight(text: str) -> str:
    """Letters, digits and signs without the spaces, line breaks, quotation marks and table lines between them."""
    text = unicodedata.normalize("NFKC", text.replace("\u00ad", "")).translate(_DASHES).casefold()
    return "".join(ch for ch in text if ch.isalnum() or ch in _KEPT)


def printed(quote: str, text: str) -> bool:
    """Whether a quotation stands in the text word for word, sign for sign and number for number. The passage
    was sent as text, so there is no reason for it to differ. "..." may leave something out."""
    at, body = 0, _tight(text)
    parts = [t for p in _CUT.split(quote) if (t := _tight(p).strip(".,:-"))]
    if sum(len(p) for p in parts) < 8 or _numbers(quote) - _numbers(text):
        return False
    for p in parts:
        i = body.find(p, at)
        if i < 0:
            return False
        at = i + len(p)
    return True


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def weigh(answer: dict[str, Any], rows: list[DocumentChunk], known: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The findings with what a plain comparison says about them. One whose quotation is not in its passage,
    word for word and number for number, is unverified whatever the model thinks of it."""
    from ..services.evidence_search import locator_of

    out = []
    for f in answer.get("findings") or []:
        i = int(f["passage"][1:]) - 1 if re.fullmatch(r"p[1-9]\d*", f["passage"]) else -1
        row = rows[i] if 0 <= i < len(rows) else None
        k = int(f["known_id"][1:]) - 1 if re.fullmatch(r"k[1-9]\d*", f["known_id"]) else -1
        entry = known[k] if 0 <= k < len(known) else None
        x = {"verdict": f["verdict"], "said": f["verdict"], "kind": f["kind"], "text": f["text"].strip(), "conditions": f["conditions"].strip(),
             "quote": f["quote"].strip(), "why": f["why"].strip(), "reasons": [], "evidence_type": f["evidence_type"], "name": f["name"].strip(),
             "accession": f["accession"].strip(), "place": f["place"].strip(), "item_id": None, "passage": None,
             "known": {n: entry.get(n) for n in ("path", "rxf", "entity", "kind", "statement", "stance", "evidence_type", "logic_jump", "boundary", "evidence")}
             if entry is not None else None}
        if row is None:
            x["reasons"].append("no_passage")
        else:
            x["passage"] = {"chunk_key": row.chunk_key, "source_sha": row.source_sha, "locator": locator_of(row)}
            if not printed(x["quote"], row.text):
                x["reasons"].append("quote_not_found")
            elif _numbers(x["text"] + " " + x["conditions"]) - _numbers(row.text):
                x["reasons"].append("other_numbers")  # shown to the user; a sum or a unit can be the reason
            if x["place"] and reconcile._flat(x["place"]) not in reconcile._flat(f"{row.text} {(row.locator_json or {}).get('caption') or ''}"):
                x["place"] = ""  # a place that is not printed there is not passed on
            if x["kind"] == "dataset" and (not x["accession"] or reconcile._flat(x["accession"]) not in reconcile._flat(row.text)):
                x["kind"], x["accession"] = "observation", ""
        if x["kind"] in ("dataset", "method") and not (x["name"] or x["accession"]):
            x["kind"] = "observation"
        if x["verdict"] in ("duplicate", "condition", "contrary") and entry is None:
            x["reasons"].append("no_entry")
        if {"no_passage", "quote_not_found"} & set(x["reasons"]) or not x["text"]:
            x["verdict"] = "unverified"
        elif "no_entry" in x["reasons"]:
            x["verdict"] = "new"  # what it adds to is not named: weighed on its own
        out.append(x)
    return out


def place_words(at: dict[str, Any]) -> str:
    """A passage's place in words that also stand in an entry: "si1, p. 3, Table S2, rows 4-9"."""
    pages, rows = at.get("pages"), at.get("rows")
    heading = at.get("heading") or []
    label = re.match(r"\s*((?:extended data\s+|suppl\w*\.?\s+)?(?:fig(?:ure)?s?\.?|tables?|tab\.|图|表)\s*\(?S?\d+)", at.get("caption") or "", re.I)
    parts = [at["doc"] if at.get("doc") not in (None, "main") else None,
             (f"p. {pages[0]}" if pages[0] == pages[1] else f"pp. {pages[0]}-{pages[1]}") if pages else None,
             label[1] if label else heading[-1] if heading else None, f"rows {rows[0]}-{rows[1]}" if rows else None]
    return ", ".join(p for p in parts if p) or "main"


# ---- questions to the user ------------------------------------------------------------------------------

def _queue(s: Session, run: ReadingRun, c: Checked, found: list[dict[str, Any]], m: dict[str, Any]) -> int:
    """One question per finding that says something the library lacks. The same words found again (another
    round, another question) are the same question."""
    g = Graph(s)
    n = 0
    for x in found:
        if x["verdict"] not in TO_REVIEW:
            continue
        what = hashlib.sha256("\n".join((c.work.key, x["passage"]["source_sha"] or "", reconcile._flat(x["quote"]), reconcile._flat(x["accession"]))).encode()).hexdigest()
        it = g.queue("reread", {"work": c.work.key, "work_name": c.work.canonical_name, "run": run.run_id, "plan": m["plan_hash"], "query": m["query"],
                                "model": run.params["model"], "prompt_version": PROMPT_VERSION, "finding": {k: v for k, v in x.items() if k != "item_id"}},
                     dedupe=f"reread:{what}", score={"contrary": 0.9, "condition": 0.8, "new": 0.7}[x["verdict"]] - (0.1 if x["reasons"] else 0.0))
        if it is None:
            had = s.execute(select(ReviewItem).where(ReviewItem.kind == "reread", ReviewItem.dedupe_key == f"reread:{what}")).scalar_one_or_none()
            x["item_id"], x["asked_before"] = had.id if had is not None else None, True
            continue
        x["item_id"] = it.id
        n += 1
    return n


def stands(s: Session, g: Graph, p: dict[str, Any]) -> bool:
    """Whether the file the finding was read in still belongs to the paper."""
    work = g.by_key(p["work"])
    return work is not None and s.execute(select(DocumentLink.id).where(
        DocumentLink.work_key == work.key, DocumentLink.raw_sha == p["finding"]["passage"]["source_sha"], DocumentLink.active,
        DocumentLink.role.in_(("main", "supplement")))).first() is not None


def settle(s: Session, g: Graph, it: ReviewItem, p: dict[str, Any], action: str, note: str | None, data: dict[str, Any]) -> Any:
    """An accepted finding becomes an entry of its paper; anything else changes nothing. ``data``: the user's
    own wording (``text``) and what it is to be filed as (``as``)."""
    from ..pipeline import decisions, supplement

    if action != "accept":
        return None
    work = g.by_key(p["work"])
    if work is None:
        raise decisions.DecisionError(f"{p['work']} not found")
    f = p["finding"]
    listing, entry = entry_of(f, (data.get("text") or note or "").strip() or None, data.get("as"))
    ref = _source_ref(f["passage"]["locator"])
    if ref:
        entry["source_ref"] = ref
    # the language of the entry is the one it is written in: that of the paper's export
    ex = s.execute(select(Extraction).where(Extraction.work_key == work.key, Extraction.kind == "rxf", Extraction.is_current)
                   .order_by(Extraction.id.desc()).limit(1)).scalar_one_or_none()
    known = f.get("known") or {}
    out = supplement.add(s, work, {listing: [entry]}, language=(ex.output or {}).get("language") or "en" if ex is not None else "en",
                         prompt_version=p.get("prompt_version"),
                         source={"kind": "reread", "review_item": it.id, "run": p.get("run"), "plan": p.get("plan"), "query": p.get("query"), "model": p.get("model"),
                                 "verdict": f["verdict"], "passage": f["passage"], "quote": f["quote"],
                                 # another file's entry is named by its file and its key, never by a local id
                                 "about": {"entity": known.get("entity"), "rxf": known.get("rxf"), "path": known.get("path")} if known else None})
    if not out.ok:
        raise decisions.DecisionError(out.report or "the entry was not accepted")
    it.payload = {**it.payload, "added": out.extraction_id}
    return {"extraction_id": out.extraction_id, "work_id": work.id, "new_entities": out.new_entities}


def entry_of(f: dict[str, Any], text: str | None = None, kind: str | None = None) -> tuple[str, dict[str, Any]]:
    """(list, item) of an RXF file for a finding. A condition or a contrary finding on a statement of the paper
    is recorded as one more statement of that same claim, with its limits and its place, so both show side by
    side; everything else stands on its own."""
    known = f.get("known") or {}
    own = text is not None and text != f["text"]
    said, limits = text or f["text"], f.get("conditions") or None
    where = ", ".join(dict.fromkeys(x for x in (f.get("place"), place_words(f["passage"]["locator"])) if x))
    kind = kind or ("claim_of" if f["verdict"] in ("condition", "contrary") and known.get("kind") == "claim_statement" else f["kind"])
    if kind == "claim_of":
        if known.get("kind") != "claim_statement":
            raise ValueError("this finding is not about a statement of the paper")
        was = known.get("stance") or "supports"
        base = {"id": "c1", "text": known["statement"], "evidence": where}
        if f["verdict"] == "condition":
            return "claims", {**base, "evidence_type": known.get("evidence_type") or f["evidence_type"], "logic_jump": bool(known.get("logic_jump")), "stance": was,
                              "boundary": "; ".join(dict.fromkeys(x for x in (said, limits) if x)), **({"field_origins": {"boundary": "user"}} if own else {})}
        return "claims", {**base, "reasoning": said, "evidence_type": f["evidence_type"], "stance": "supports" if was == "contradicts" else "contradicts",
                          **({"boundary": limits} if limits else {}), **({"field_origins": {"reasoning": "user"}} if own else {})}
    who = "user" if own else "paper"
    if kind == "claim":
        return "claims", {"id": "c1", "text": said, "evidence": where, "evidence_type": f["evidence_type"], **({"boundary": limits} if limits else {}),
                          **({"field_origins": {"text": "user"}} if own else {})}
    if kind == "issue":
        return "issues", {"id": "x1", "severity": "minor", "text": said, "location": where}
    if kind == "idea":
        return "ideas", {"id": "i1", "text": said, "origin": "user" if own else "model", "evidence": where, **({"original_context": limits} if limits else {})}
    if kind == "dataset" and (f.get("accession") or f.get("name")):
        return "datasets", {"id": "d1", **{k: f[k] for k in ("accession", "name") if f.get(k)}, "evidence": where}
    if kind == "method" and f.get("name"):
        return "methods", {"id": "m1", "name": f["name"], "evidence": where, "io": said}
    if kind != "observation":
        raise ValueError(f"a finding cannot be filed as {kind}")
    return "observations", {"id": "o1", "text": said, "evidence": where, "origin": who, **({"context": limits} if limits else {})}


def _source_ref(at: dict[str, Any]) -> dict[str, Any] | None:
    label = place_words({"caption": at.get("caption")}) if at.get("caption") else ""
    named = {"figure": label} if re.search(r"fig|图", label, re.I) else {"table": label} if re.search(r"tab|表", label, re.I) else {}
    out = {"doc": at.get("doc") or "main", **({"page": at["pages"][0]} if at.get("pages") else {}), **named,
           **({"section": at["heading"][-1]} if at.get("heading") else {})}
    return out if len(out) > 1 else None


# ---- showing ---------------------------------------------------------------------------------------------

def recent(s: Session, limit: int = 10) -> list[dict[str, Any]]:
    from .. import jobs

    return [jobs.job_view(j) for j in s.execute(select(Job).where(Job.kind == "reread").order_by(Job.id.desc()).limit(limit)).scalars()]


def view(s: Session, run: ReadingRun) -> dict[str, Any]:
    """One paper's round with its findings, each with the state of its question."""
    out = {**runs.view(s, run), "query": run.input_manifest["query"], "title": run.input_manifest["title"],
           "passages": len(run.input_manifest["passages"])}
    result = run.result or {}
    items = {it.id: it for it in s.execute(select(ReviewItem).where(ReviewItem.id.in_([f["item_id"] for f in result.get("findings", []) if f.get("item_id")]))).scalars()}
    out["findings"] = [{**f, "question": {"id": it.id, "status": it.status, "answer": (it.payload or {}).get("answer")}
                        if (it := items.get(f.get("item_id") or 0)) is not None else None} for f in result.get("findings", [])]
    work = s.execute(select(Entity).where(Entity.key == (run.work_key or ""))).scalar_one_or_none()
    out["work"] = {"id": work.id, "key": work.key, "name": work.canonical_name} if work is not None else None
    return {**out, **{k: result.get(k) for k in ("open", "nothing_in", "unaccounted", "counts", "changed") if k in result}}
