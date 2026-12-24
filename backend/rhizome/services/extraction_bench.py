# SPDX-License-Identifier: Apache-2.0
"""What is kept of a paper on the way into the library, and what gets lost where (R12).

Scores the finished outputs of several ways of reading the same papers against what somebody marked
beforehand and judged afterwards. Nothing is read or generated here and no model that costs money is
asked; retrieval is measured in a throw-away library of its own, never in the user's. The folder:

    manifest.yaml       papers, seed, optional prices and gate
    gold.jsonl          what somebody who knows the paper wants kept, written down before any reading
    judgements.jsonl    what people made of each output (true / false / null for "cannot tell")
    queries.jsonl       questions that should find it again; kind: held_out | constructed
    runs/A ... runs/E   run.json, usage.json and per paper: <id>.open.md, <id>.report.md,
                        <id>.comparison.json, <id>.yaml, supplements, or lines in candidates.jsonl

A: the older review and its export. B: the independent reading. C: the newer review. D: B and C put
together without another request, so it is made here. E: B and C after the comparison. The method and
the templates are in docs/knowledge-benchmark.zh.md."""

from __future__ import annotations

import csv
import io
import json
import random
import statistics
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import yaml

from ..text import norm, sha256

GROUPS = ("A", "B", "C", "D", "E")
MADE_FROM = ("B", "C")  # what D and E are made of
STAGES = ("open", "report", "merged", "export")
LABELS = ("useful", "supported", "context_ok", "locator_ok", "new_to_user", "category_expected", "transfer_useful")
KINDS = ("held_out", "constructed")
USAGE = ("calls", "input", "output", "cache_read", "cache_write", "review_minutes")
PRICED = ("input", "output", "cache_read", "cache_write")
TOP = 5
RATIOS = ("extraction_recall", "useful_precision", "evidence_accuracy", "context_preservation", "export_retention",
          "cross_domain_transfer", "recall_at_5", "hit_at_5", "boundary_recall_at_5")


class BenchError(ValueError):
    """The folder cannot be scored as it is (exit code 2): never a score of zero, never a pass."""


@dataclass
class Candidate:
    paper: str
    group: str
    stage: str
    id: str
    text: str
    locator: str | None = None
    conditions: str | None = None
    kind: str = "fact"  # fact: the paper says so | model: an inference of the model's, marked as one
    made_of: list[str] = field(default_factory=list)  # the notes behind it (comparison), the entries behind it (export)
    path: str | None = None  # its place in the export, "claims[0]"
    file: str | None = None  # it stands in an attached file, not in the export
    dropped: str | None = None  # the comparison took it out, and why

    @property
    def name(self) -> tuple[str, str, str]:
        return self.paper, self.group, self.id

    @property
    def same(self) -> tuple[str, str]:
        return norm(self.text), norm(self.locator or "")

    def says(self, words: Iterable[str]) -> bool:
        body = norm(f"{self.text}\n{self.conditions or ''}\n{self.locator or ''}")
        return all(norm(w) in body for w in words)


@dataclass
class Run:
    group: str
    info: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, dict[str, Any]] = field(default_factory=dict)
    found: dict[str, list[Candidate]] = field(default_factory=dict)  # paper -> its outputs, all stages
    files: dict[str, dict[str, Path]] = field(default_factory=dict)  # paper -> open | report | comparison | export | attached name

    def at(self, paper: str, *stages: str) -> list[Candidate]:
        return [c for c in self.found.get(paper, []) if c.stage in stages and not c.dropped]

    def reading(self, paper: str) -> list[Candidate]:
        """What the reading itself came to: the comparison if there was one, else both kinds of notes; an
        export without its notes speaks for itself."""
        return self.at(paper, "merged") or self.at(paper, "open", "report") or self.at(paper, "export")

    @property
    def exports(self) -> bool:
        return any(c.stage == "export" for cs in self.found.values() for c in cs)


# ---- reading the folder ----------------------------------------------------------------------

def _lines(path: Path, record: str) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out = []
    for n, line in enumerate(path.read_text("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as e:
            raise BenchError(f"{path.name}:{n}: {e}") from e
        if not isinstance(row, dict) or row.get("record", record) != record:
            raise BenchError(f"{path.name}:{n}: expected a {record} record")
        out.append(row)
    return out


def _json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        got = json.loads(path.read_text("utf-8-sig"))
    except ValueError as e:
        raise BenchError(f"{path.parent.name}/{path.name}: {e}") from e
    if not isinstance(got, dict):
        raise BenchError(f"{path.parent.name}/{path.name}: expected an object")
    return got


def _need(row: dict[str, Any], where: str, *names: str) -> None:
    for n in names:
        if row.get(n) in (None, ""):
            raise BenchError(f"{where}: {n} is missing")


def file_hash(path: Path) -> str:
    """Of the text, so a checkout with other line ends is the same output."""
    data = path.read_bytes()
    try:
        return sha256(data.decode("utf-8-sig").replace("\r\n", "\n"))
    except UnicodeDecodeError:
        return sha256(data)


class Bench:
    """One folder, checked: whatever would make a score meaningless is an error, not a zero."""

    def __init__(self, root: Path):
        self.root = Path(root)
        if not (self.root / "manifest.yaml").is_file():
            raise BenchError(f"{self.root}: no manifest.yaml")
        try:
            self.manifest = yaml.safe_load((self.root / "manifest.yaml").read_text("utf-8")) or {}
        except yaml.YAMLError as e:
            raise BenchError(f"manifest.yaml: {e}") from e
        papers = self.manifest.get("papers") if isinstance(self.manifest, dict) else None
        if not papers or not all(isinstance(p, dict) and p.get("id") for p in papers):
            raise BenchError("manifest.yaml: papers needs a list of entries with an id")
        self.papers: dict[str, dict[str, Any]] = {str(p["id"]): p for p in papers}
        if len(self.papers) != len(papers):
            raise BenchError("manifest.yaml: a paper id is used twice")
        self.seed = int(self.manifest.get("seed") or 0)
        self.gold: dict[str, dict[str, dict[str, Any]]] = {p: {} for p in self.papers}
        for i, row in enumerate(_lines(self.root / "gold.jsonl", "gold"), 1):
            _need(row, f"gold {i}", "paper_id", "item_id")
            if row["item_id"] in self._paper(row, "gold"):
                raise BenchError(f"gold: {row['paper_id']} {row['item_id']} is listed twice")
            self.gold[row["paper_id"]][row["item_id"]] = row
        if not any(self.gold.values()):
            raise BenchError("gold.jsonl: nothing was marked beforehand, so nothing can be measured")
        self.runs = {g: self._run(g) for g in GROUPS if g != "D" and (self.root / "runs" / g).is_dir()}
        self._join()
        self.runs = {g: self.runs[g] for g in GROUPS if g in self.runs}
        if not any(r.found for r in self.runs.values()):
            raise BenchError("runs: there is no output to score")
        self.queries = self._queries()
        self._leaks()
        self._sources()
        self.verdicts = self._judgements()

    def _paper(self, row: dict[str, Any], what: str) -> dict[str, dict[str, Any]]:
        if row["paper_id"] not in self.papers:
            raise BenchError(f"{what}: {row['paper_id']} is not in manifest.yaml")
        return self.gold[row["paper_id"]]

    # ---- outputs ------------------------------------------------------------------------------

    def _run(self, group: str) -> Run:
        at = self.root / "runs" / group
        run = Run(group, _json(at / "run.json"), _json(at / "usage.json"))
        for p in self.papers:
            files: dict[str, Path] = {}
            for f in sorted(at.iterdir()):
                if not f.is_file() or not f.name.startswith(f"{p}."):
                    continue
                rest = f.name[len(p) + 1:].lower()
                kind = {"open.md": "open", "report.md": "report", "md": "report", "comparison.json": "comparison",
                        "yaml": "export", "yml": "export"}.get(rest, f.name)
                if kind in files:
                    raise BenchError(f"runs/{group}: two files for the {kind} of {p}")
                files[kind] = f
            found = self._outputs(p, group, files)
            if found:
                run.found[p] = found
            if files:
                run.files[p] = files
        for i, row in enumerate(_lines(at / "candidates.jsonl", "candidate"), 1):
            where = f"runs/{group}/candidates.jsonl:{i}"
            _need(row, where, "paper_id", "stage", "local_id", "text")
            self._paper(row, where)
            if row["stage"] not in STAGES or row.get("group", group) != group:
                raise BenchError(f"{where}: unknown stage, or another group's line")
            if row.get("file") and row["file"] not in run.files.get(row["paper_id"], {}):
                raise BenchError(f"{where}: there is no file {row['file']}")
            run.found.setdefault(row["paper_id"], []).append(Candidate(
                row["paper_id"], group, row["stage"], str(row["local_id"]), str(row["text"]), row.get("locator"), row.get("conditions"),
                row.get("kind", "fact"), list(row.get("from") or []), row.get("path"), row.get("file")))
        names = [c.name for cs in run.found.values() for c in cs]
        if len(names) != len(set(names)):
            twice = next(n for n in names if names.count(n) > 1)
            raise BenchError(f"runs/{group}: {twice[0]} {twice[2]} is there twice")
        return run

    def _outputs(self, p: str, group: str, files: dict[str, Path]) -> list[Candidate]:
        from ..inference.reconcile import EXPORTED, open_notes, report_notes

        out = []
        if "open" in files:
            for x in open_notes(files["open"].read_text("utf-8-sig"))["items"]:
                out.append(Candidate(p, group, "open", x["id"], x["text"], x["locator"], x["context"]))
        if "report" in files:
            for x in report_notes(files["report"].read_text("utf-8-sig"))["items"]:
                said = x["text"]
                for place in (x["locator"] or "").split("; "):  # "... before reading. [Methods]": the place is a field of its own
                    said = said.replace(f"[{place}]", "").strip() if place else said
                out.append(Candidate(p, group, "report", x["id"], said, x["locator"], x["context"], "model" if x["inferred"] else "fact"))
        entries: dict[tuple[str, str], list[str]] = defaultdict(list)
        if "comparison" in files:
            for gr in _json(files["comparison"]).get("groups") or []:
                _need(gr, f"runs/{group}/{files['comparison'].name}", "group_id", "statement", "verdict")
                places = "; ".join(r["locator"] for r in gr.get("source_refs") or [] if r.get("locator"))
                out.append(Candidate(p, group, "merged", gr["group_id"], gr["statement"], places or None,
                                     made_of=list(gr.get("inputs") or []), dropped=None if gr["verdict"] in EXPORTED else gr["verdict"]))
                for o in gr.get("outputs") or []:
                    entries[o.get("path"), o.get("id")].append(gr["group_id"])
        if "export" in files:
            out += self._entries(p, group, files["export"], entries)
        return out

    def _entries(self, p: str, group: str, path: Path, entries: dict[tuple[str, str], list[str]]) -> list[Candidate]:
        from ..inference.reconcile import items_in
        from ..rxf.loader import load_rxf

        got = load_rxf(path.read_text("utf-8-sig"))
        if got.doc is None:
            problem = got.problems[0] if got.problems else None
            raise BenchError(f"runs/{group}/{path.name}: not a valid export ({problem})")
        out, seen = [], defaultdict(int)
        for (listing, name), x in items_in(got.doc).items():
            at = f"{listing}[{seen[listing]}]"
            seen[listing] += 1
            said = x.model_dump(exclude_none=True, exclude={"id", "retrieve_when", "field_origins", "source_ref", "location", "evidence"})
            head = said.pop("text", None) or said.pop("name", None) or said.pop("accession", None) or ""
            rest = [str(v) for k, v in said.items() if k not in ("evidence_type", "stance", "origin", "role", "severity", "logic_jump",
                                                                 "interpretation_origin", "links_to", "affected_claims", "database")
                    for v in (v if isinstance(v, list) else [v]) if v not in ("", None, {})]
            out.append(Candidate(p, group, "export", f"{listing}:{name}", str(head), getattr(x, "evidence", None) or getattr(x, "location", None),
                                 "\n".join(rest) or None, "model" if getattr(x, "origin", None) == "model" else "fact",
                                 entries.get((listing, name), []), at))
        return out

    def _join(self) -> None:
        """D: the notes of B and C, each kept unless the same words with the same place are there already."""
        if not all(g in self.runs for g in MADE_FROM):
            if (self.root / "runs" / "D").is_dir():
                raise BenchError("runs/D needs runs/B and runs/C: it is made of them")
            return
        run = Run("D", _json(self.root / "runs" / "D" / "run.json"))
        for p in self.papers:
            seen: dict[tuple[str, str], Candidate] = {}
            if not all(p in self.runs[g].found for g in MADE_FROM):
                continue
            for g in MADE_FROM:
                for c in self.runs[g].at(p, "open", "report"):
                    if c.same in seen:
                        seen[c.same].made_of.append(f"{g}/{c.id}")
                    else:
                        seen[c.same] = Candidate(p, "D", c.stage, f"{g}/{c.id}", c.text, c.locator, c.conditions, c.kind, [f"{g}/{c.id}"])
            run.found[p] = list(seen.values())
        self.runs["D"] = run

    # ---- checks that keep the comparison honest --------------------------------------------------

    def _sources(self) -> None:
        """The readings compared saw the same files with the same model; D and E were made from exactly
        these B and C, not from a second try."""
        said: dict[tuple[str, str], tuple[str, Any]] = {}
        for g in ("A", "B", "C"):
            run = self.runs.get(g)
            if run is None or not run.found:
                continue
            if run.info.get("model") is None or not isinstance(run.info.get("inputs"), dict):
                raise BenchError(f"runs/{g}/run.json: model and inputs (paper -> hashes of the files read) are needed")
            facts: dict[tuple[str, str], Any] = {("", k): run.info.get(k) for k in ("model", "params")}
            for p in run.found:
                if not run.info["inputs"].get(p):
                    raise BenchError(f"runs/{g}/run.json: which files were read for {p}?")
                facts[p, "inputs"] = sorted(run.info["inputs"][p])
            for k, v in facts.items():
                other, value = said.setdefault(k, (g, v))
                if value != v:
                    raise BenchError(f"{other} and {g} cannot be compared: different {k[1]}" + (f" for {k[0]}" if k[0] else ""))
        for p, meta in self.papers.items():
            for name in meta.get("materials") or []:
                f = self.root / name
                known = said.get((p, "inputs"))
                if f.is_file() and known and file_hash(f) not in known[1]:
                    raise BenchError(f"{name} is not the file that was read for {p}")
        for g in ("D", "E"):
            run = self.runs.get(g)
            if run is None or not run.found or (g == "D" and not run.info):
                continue
            for p in run.found:
                for src, made in (("B", "open"), ("C", "report")):
                    want = ((run.info.get("made_from") or {}).get(p) or {}).get(src)
                    have = self.output_hash(src, p, made)
                    if want is None or have is None or want != have:
                        raise BenchError(f"runs/{g}/run.json: {p} was not made from the {src} given here")

    def output_hash(self, group: str, paper: str, kind: str) -> str | None:
        run = self.runs.get(group)
        if run is None:
            return None
        if f := run.files.get(paper, {}).get(kind):
            return file_hash(f)
        rows = [[c.id, c.text, c.locator] for c in run.at(paper, kind)]
        return sha256(json.dumps(rows, ensure_ascii=False)) if rows else None

    def _leaks(self) -> None:
        """The answers must not have been among the questions: no reading saw the marked items, and no
        held-out question stands word for word in an output."""
        secret = {file_hash(f) for n in ("gold", "queries", "judgements") if (f := self.root / f"{n}.jsonl").is_file()}
        held = {norm(q["text"]): q["query_id"] for q in self.queries if q["kind"] == "held_out"}
        for g, run in self.runs.items():
            for p, hashes in (run.info.get("inputs") or {}).items():
                if secret & set(hashes):
                    raise BenchError(f"runs/{g}: the reading of {p} was given the marked answers")
            for files in run.files.values():
                for f in files.values():
                    if f.suffix.lower() not in (".md", ".json", ".yaml", ".yml", ".txt"):
                        continue
                    body = norm(f.read_text("utf-8-sig", errors="replace"))
                    for text, qid in held.items():
                        if text and text in body:
                            raise BenchError(f"runs/{g}/{f.name} contains the held-out question {qid}")

    def _queries(self) -> list[dict[str, Any]]:
        out, seen = [], set()
        for i, q in enumerate(_lines(self.root / "queries.jsonl", "query"), 1):
            _need(q, f"queries {i}", "paper_id", "query_id", "text", "kind")
            gold = self._paper(q, "queries")
            targets = q.get("target_items") or ([q["target_item"]] if q.get("target_item") else [])
            if not targets or any(t not in gold for t in targets):
                raise BenchError(f"queries: {q['query_id']} asks for something that is not in gold.jsonl")
            if q["kind"] not in KINDS:
                raise BenchError(f"queries: {q['query_id']}: kind is one of {', '.join(KINDS)}")
            if q["query_id"] in seen:
                raise BenchError(f"queries: {q['query_id']} is there twice")
            seen.add(q["query_id"])
            out.append({**q, "targets": targets})
        return out

    def _judgements(self) -> dict[tuple[str, str, str], dict[str, Any]]:
        key = _json(self.root / "blind-key.json")
        known = {c.name for r in self.runs.values() for cs in r.found.values() for c in cs}
        out: dict[tuple[str, str, str], dict[str, Any]] = {}
        for i, row in enumerate(_lines(self.root / "judgements.jsonl", "judgement"), 1):
            where = f"judgements {i}"
            for k in LABELS:
                if row.get(k) not in (None, True, False):
                    raise BenchError(f"{where}: {k} is true, false or null")
            if row.get("blind_id"):
                if row["blind_id"] not in key:
                    raise BenchError(f"{where}: {row['blind_id']} is not in blind-key.json")
                names = [tuple(x) for x in key[row["blind_id"]]]
            else:
                _need(row, where, "paper_id", "group", "local_id")
                names = [(row["paper_id"], row["group"], str(row["local_id"]))]
            for name in names:
                if name not in known:
                    raise BenchError(f"{where}: there is no output {' '.join(name)}")
                if name in out:
                    raise BenchError(f"{where}: {' '.join(name)} was judged already")
                if row.get("item_id") and row["item_id"] not in self.gold[name[0]]:
                    raise BenchError(f"{where}: {row['item_id']} is not in gold.jsonl")
                out[name] = row
        return out

    def verdict(self, c: Candidate) -> dict[str, Any]:
        """What was said about an output; what D holds was judged where it comes from."""
        names = [c.name] if c.group != "D" else [(c.paper, *x.split("/", 1)) for x in c.made_of]
        return next((self.verdicts[n] for n in names if n in self.verdicts), {})

    @cached_property
    def _aligned(self) -> dict[tuple[str, str], str]:
        """(paper, cluster) -> the marked item that cluster is about."""
        return {(n[0], v["cluster"]): v["item_id"] for n, v in self.verdicts.items() if v.get("cluster") and v.get("item_id")}

    def about(self, c: Candidate) -> str | None:
        v = self.verdict(c)
        return v.get("item_id") or self._aligned.get((c.paper, v.get("cluster")))

    def unit(self, c: Candidate) -> tuple[str, ...]:
        """What makes two outputs one finding: the same marked item, the same cluster, or the same words
        at the same place."""
        if item := self.about(c):
            return c.paper, "item", item
        if cluster := self.verdict(c).get("cluster"):
            return c.paper, "cluster", cluster
        return c.paper, "words", *c.same

    def context_kept(self, c: Candidate, needed: list[str]) -> bool | None:
        said = self.verdict(c).get("context_ok")
        return said if said is not None or not needed else (c.says(needed) or None)


def _both(*xs: bool | None) -> bool | None:
    return False if False in xs else None if None in xs else True


def _any(xs: Iterable[bool | None]) -> bool | None:
    """Of several copies of one finding: one that is good is enough, and one verdict settles it."""
    xs = list(xs)
    return True if True in xs else False if False in xs else None


def ratio(num: float, den: float, why: str) -> dict[str, Any]:
    return {"value": round(num / den, 4) if den else None, "num": num, "den": den, **({} if den else {"reason": why})}


# ---- metrics that need no library ----------------------------------------------------------------

def _units(b: Bench, cs: Iterable[Candidate]) -> dict[tuple[str, ...], list[Candidate]]:
    out: dict[tuple[str, ...], list[Candidate]] = defaultdict(list)
    for c in cs:
        out[b.unit(c)].append(c)
    return out


def _good(b: Bench, cs: list[Candidate]) -> bool | None:
    return _any(_both(v.get("useful"), v.get("supported")) for v in map(b.verdict, cs))


def reading_metrics(b: Bench, run: Run, papers: Iterable[str]) -> dict[str, Any]:
    papers = [p for p in papers if p in run.found]
    units = _units(b, (c for p in papers for c in run.reading(p)))
    good = {u: _good(b, cs) for u, cs in units.items()}
    judged = [u for u in units if good[u] is not None]
    gold = [(p, i, g) for p in papers for i, g in b.gold[p].items()]
    hit = {(u[0], u[2]) for u, cs in units.items() if u[1] == "item" and _any(b.verdict(c).get("supported") for c in cs)}
    facts = {u: cs for u, cs in units.items() if any(c.kind == "fact" for c in cs)}
    checked = {u: _any(_both(b.verdict(c).get("locator_ok"), b.verdict(c).get("supported")) for c in cs if c.kind == "fact") for u, cs in facts.items()}
    kept = {(p, i): _any(b.context_kept(c, g["required_context"]) for c in units.get((p, "item", i), []))
            for p, i, g in gold if g.get("required_context") and (p, i) in hit}
    new = [u for u, cs in units.items() if good[u] and _any(
        _both(b.verdict(c).get("new_to_user"), None if (e := b.verdict(c).get("category_expected")) is None else not e) for c in cs)]
    transfer = {u: [b.verdict(c) for c in cs] for u, cs in units.items()}
    told = {u: _any(v.get("transfer_useful") for v in vs) for u, vs in transfer.items()}
    with_limits = [u for u, ok in told.items() if ok and _any(  # says under which conditions it carries over
        True if c.conditions and b.verdict(c).get("context_ok") is None else b.verdict(c).get("context_ok") for c in units[u])]
    worth = [u for u in units if good[u]]
    out: dict[str, Any] = {
        "extraction_recall": ratio(len(hit), len(gold), "no_gold"),
        "useful_precision": {**ratio(sum(good[u] is True for u in judged), len(judged), "nothing_judged"), "unjudged": len(units) - len(judged)},
        "novel_discovery": {"value": len(new), "median_per_paper": statistics.median([sum(u[0] == p for u in new) for p in papers]) if papers else None},
        "evidence_accuracy": {**ratio(sum(v is True for v in checked.values()), sum(v is not None for v in checked.values()), "nothing_checked"),
                              "model_inferences": len(units) - len(facts)},
        "context_preservation": {**ratio(sum(v is True for v in kept.values()), sum(v is not None for v in kept.values()), "no_item_with_conditions"),
                                 "unjudged": sum(v is None for v in kept.values())},
        "cross_domain_transfer": ratio(len(with_limits), sum(v is not None for v in told.values()), "nothing_judged"),
    }
    with_export = [p for p in papers if run.at(p, "export") and run.at(p, "open", "report", "merged")]
    if with_export:
        exported = _units(b, (c for p in with_export for c in run.at(p, "export")))
        base = [u for u in worth if u[0] in with_export]
        names = {u: {c.id for c in cs} for u, cs in units.items()}

        def survived(u: tuple[str, ...]) -> bool:
            needed = b.gold[u[0]].get(u[2], {}).get("required_context") or [] if u[1] == "item" else []
            cs = [*exported.get(u, []), *(c for x in exported.values() for c in x if c.paper == u[0] and names[u] & set(c.made_of) and b.unit(c)[1] == "words")]
            return any(b.context_kept(c, needed) is not False and b.verdict(c).get("supported") is not False for c in cs)

        out["export_retention"] = ratio(sum(survived(u) for u in base), len(base), "nothing_worth_keeping")
    else:
        out["export_retention"] = ratio(0, 0, "no_notes" if run.exports else "no_export")
    out["useful_units"] = len(worth)
    return out


def good_units(b: Bench, run: Run, papers: Iterable[str]) -> set[tuple[str, ...]]:
    return {u for u, cs in _units(b, (c for p in papers for c in run.reading(p))).items() if _good(b, cs)}


def cost(b: Bench, group: str, papers: list[str], useful: int) -> dict[str, Any]:
    """Tokens and money of a group. D and E also cost what B and C cost."""
    parts = [*(MADE_FROM if group in ("D", "E") else ()), *((group,) if group != "D" else ())]
    total: dict[str, float | None] = dict.fromkeys(USAGE, 0)
    missing = []
    for g in parts:
        for p in papers:
            u = b.runs[g].usage.get(p) if g in b.runs else None
            if not u:
                missing.append(f"{g}/{p}")
                continue
            for k in USAGE:
                v = u.get(k)
                total[k] = None if v is None or total[k] is None else total[k] + v
    if missing:
        total = dict.fromkeys(USAGE)
    out: dict[str, Any] = {**total, "money": None, "per_useful_item": None, "useful_per_1k_output": None, **({"not_recorded": missing} if missing else {})}
    if total["output"]:
        out["useful_per_1k_output"] = round(useful / total["output"] * 1000, 4)
    prices = b.manifest.get("prices")
    if not prices:
        out["reason"] = "no_price"
    elif any(total[k] is None for k in PRICED):
        out["reason"] = "usage_not_recorded"
    elif any(prices.get(k) is None for k in PRICED if total[k]):
        out["reason"] = "price_incomplete"
    else:
        out["money"] = round(sum((total[k] or 0) * prices[k] for k in PRICED if total[k]) / 1e6, 6)
        out["currency"] = prices.get("currency", "USD")
        if useful:
            out["per_useful_item"] = round(out["money"] / useful, 6)
        else:
            out["reason"] = "nothing_useful"
    return out


# ---- a library of its own ------------------------------------------------------------------------

@contextmanager
def throwaway_library() -> Iterator[Any]:
    """An empty library in a temporary folder with the models the user has, but nothing of theirs."""
    from .. import config
    from ..db import session as db
    from ..ml import ModelUnavailable, get_embedder, get_reranker
    from ..pipeline.evidence_index import CHUNK_VECTORS
    from ..pipeline.graph import VECTORS

    mine = config.get_settings()
    use = {"embedder": mine.embedder, "reranker": mine.reranker}
    for kind, get, plain in (("embedder", get_embedder, "hashing"), ("reranker", get_reranker, "lexical")):
        try:
            get()  # loaded from the user's own folder; the throw-away one holds no models
        except ModelUnavailable:
            use[kind] = plain
    with tempfile.TemporaryDirectory(prefix="rhizome-bench-", ignore_cleanup_errors=True) as tmp:
        st = config.Settings(data_dir=Path(tmp) / "library", database_url=None, offline=True, language=mine.language, inbox_dir=None, backup_dir=None,
                             inference_backend="queue", infer_on_import=False, nli="none", **use)
        config.set_settings(st)
        VECTORS.clear()
        CHUNK_VECTORS.clear()
        try:
            st.ensure_dirs()
            db.init_db(st)
            with db.session_scope(st) as s:
                yield s
        finally:
            db.forget(st)
            config.set_settings(mine)
            VECTORS.clear()
            CHUNK_VECTORS.clear()


@dataclass
class Shelved:
    """Where an output of the export is in the library."""
    chunks: set[str] = field(default_factory=set)
    entity: str | None = None
    problem: str | None = None  # why it cannot be found by any search


def shelve(s: Any, b: Bench, run: Run) -> dict[tuple[str, str, str], Shelved]:
    """Take a group's exports and files in, as the user would, and say where each entry ended up."""
    from sqlalchemy import select

    from ..db.models import DocumentChunk, DocumentLink, Entity, Extraction
    from ..pipeline.ingest import ingest_text
    from . import documents

    where: dict[str, tuple[int, dict[str, str]] | str] = {}
    links: dict[tuple[str, str], str] = {}
    for p in b.papers:
        files = run.files.get(p, {})
        if "export" not in files:
            continue
        res = ingest_text(s, files["export"].read_text("utf-8-sig"), files["export"].name, infer=False, openalex_record=None)
        if not res.ok or res.work_id is None or res.extraction_id is None:
            where[p] = "not_imported"
            continue
        ex, work = s.get(Extraction, res.extraction_id), s.get(Entity, res.work_id)
        where[p] = (ex.id, (ex.meta or {}).get("item_keys") or {})
        with_it = documents.companions(files["export"].name, [f.name for k, f in files.items() if k not in ("export", "comparison")])
        for kind, f in files.items():
            if kind in ("export", "comparison"):
                continue
            role, doc = with_it.get(f.name, ("supplement", f.name[len(p) + 1:].rsplit(".", 1)[0]))
            try:
                links[p, f.name] = documents.attach(s, work, f.read_bytes(), role=role, name=f.name, doc=doc).link_key
            except documents.DocumentError as e:
                links[p, f.name] = f"!{e.code}"
        s.commit()
    documents.index_all(s)
    out: dict[tuple[str, str, str], Shelved] = {}
    for p, cs in run.found.items():
        for c in cs:
            if c.stage != "export":
                continue
            at = where.get(p)
            if c.file:
                key = links.get((p, c.file), "!not_attached")
                link = s.execute(select(DocumentLink).where(DocumentLink.link_key == key)).scalar_one_or_none()
                rows = s.execute(select(DocumentChunk).where(DocumentChunk.link_key == key)).scalars().all()
                hits = {r.chunk_key for r in rows if norm(c.text) in norm(r.text)} or {r.chunk_key for r in rows if c.locator and norm(c.locator) in norm(
                    f"{r.locator_json.get('caption') or ''} {r.locator_json.get('label') or ''} {r.text}")}
                out[c.name] = Shelved(hits, None, None if hits else key[1:] if link is None else link.status if link.status != "ready" else "not_in_the_index")
            elif not isinstance(at, tuple):
                out[c.name] = Shelved(problem=at or "not_imported")
            else:
                rows = s.execute(select(DocumentChunk).where(DocumentChunk.extraction_id == at[0], DocumentChunk.link_key.is_(None))).scalars().all()
                hits = {r.chunk_key for r in rows if c.path and (r.item_path == c.path or r.item_path.startswith(f"{c.path}."))}
                out[c.name] = Shelved(hits, at[1].get(c.path or ""), None if hits else "not_in_the_index")
    return out


def _same_place(want: str, shown: Iterable[str | None]) -> bool:
    from ..inference.reconcile import _NUMBERED, _kind_of

    text = " ".join(x for x in shown if x)
    numbers = {(_kind_of(m), m["n"].upper()) for m in _NUMBERED.finditer(want)}
    if numbers:
        return numbers <= {(_kind_of(m), m["n"].upper()) for m in _NUMBERED.finditer(text)}
    return norm(want) in norm(text)


def ask(s: Any, b: Bench, run: Run, shelf: dict[tuple[str, str, str], Shelved]) -> list[dict[str, Any]]:
    """Every question put to the library of one group: which of its targets the first five results show,
    and for a question about a limit whether the limit itself can be seen there."""
    from .search import Filters, search

    out = []
    for q in b.queries:
        p = q["paper_id"]
        if not run.at(p, "export"):
            continue
        hits = search(s, q["text"], Filters(scope=q.get("scope") or "all"), limit=TOP)
        shown = [(i, v) for i, h in enumerate(hits, 1) for v in ([h] if h.get("kind") == "passage" else h.get("matched_evidence", []))]
        rows: dict[str, Any] = {}
        for t in q["targets"]:
            cs = [c for c in run.at(p, "export") if b.about(c) == t and b.verdict(c).get("supported") is not False]
            chunks = {k for c in cs for k in shelf[c.name].chunks}
            keys = {shelf[c.name].entity for c in cs} - {None}
            rank = min([i for i, v in shown if v["chunk_key"] in chunks] + [i for i, h in enumerate(hits, 1) if h.get("key") in keys], default=None)
            rows[t] = rank
            if q.get("boundary"):
                gold = b.gold[p][t]
                needed, place = gold.get("required_context") or [], q.get("expect_locator") or gold.get("locator")
                full = any(b.verdict(c).get("context_ok") for c in cs)
                rows.setdefault("_limits", []).append(any(
                    v["chunk_key"] in chunks and (not place or _same_place(place, (v["locator"].get("evidence"), v["locator"].get("label"), v.get("evidence"),
                                                                                   v["locator"].get("caption"), v["snippet"])))
                    and (all(norm(w) in norm(" ".join(str(v.get(k) or "") for k in ("snippet", "statement", "boundary"))) for w in needed)
                         or (full and bool(v.get("boundary"))))
                    for _i, v in shown))
        limits = rows.pop("_limits", None)
        out.append({"query_id": q["query_id"], "paper_id": p, "kind": q["kind"], "group": run.group, "found": rows,
                    "recall": sum(r is not None for r in rows.values()) / len(rows), "hit": any(r is not None for r in rows.values()),
                    **({"limits_shown": all(limits)} if limits is not None else {}),
                    "top": [h.get("name") or h.get("title") or "" for h in hits[:3]]})
    return out


def retrieval_metrics(asked: list[dict[str, Any]], exports: bool) -> dict[str, Any]:
    why = "no_question" if exports else "no_export"
    limits = [q for q in asked if "limits_shown" in q]
    return {"recall_at_5": ratio(round(sum(q["recall"] for q in asked), 6), len(asked), why),
            "hit_at_5": ratio(sum(q["hit"] for q in asked), len(asked), why),
            "boundary_recall_at_5": ratio(sum(q["limits_shown"] for q in limits), len(limits), why)}


# ---- where it was lost ----------------------------------------------------------------------------

def losses(b: Bench, run: Run, shelf: dict[tuple[str, str, str], Shelved], asked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For every marked item that did not make it to a search result: the last step that still had it, the
    first that did not, and what was there instead."""
    out = []
    for p in run.found:
        for item, gold in b.gold[p].items():
            needed = gold.get("required_context") or []

            def about(cs: Iterable[Candidate]) -> list[Candidate]:
                return [c for c in cs if b.about(c) == item and b.verdict(c).get("supported") is not False]

            def lost(at: str, last: str | None, reason: str, cs: list[Candidate] = [], **more: Any) -> None:
                gone = [w for w in needed if cs and not any(c.says([w]) for c in cs)] if reason == "context_lost" else []
                out.append({"paper_id": p, "group": run.group, "item_id": item, "last_ok": last, "lost_at": at, "reason": reason,
                            "expected_locator": gold.get("locator"), "actual": [{"local_id": c.id, "locator": c.locator, "text": c.text[:200]} for c in cs[:3]],
                            **({"missing_context": gone} if gone else {}), **more})

            notes = [c for g in ((*MADE_FROM,) if run.group == "E" else (run.group,)) if g in b.runs for c in b.runs[g].at(p, "open", "report")]
            read = about(notes)
            steps = [("reading", read)] if notes else []
            if run.at(p, "merged"):
                steps.append(("comparison", about(run.at(p, "merged"))))
            if run.at(p, "export"):
                steps.append(("export", about(run.at(p, "export"))))
            last = None
            for step, cs in steps:
                if not cs:
                    wrong = [c for c in (notes if step == "reading" else run.found[p]) if b.about(c) == item and (step == "reading" or c.stage == (
                        "merged" if step == "comparison" else "export"))]
                    taken_out = next((c.dropped for c in run.found[p] if c.dropped and {x.id for x in read} & set(c.made_of)), None) if step == "comparison" else None
                    lost(step, last, "not_supported" if wrong else taken_out or {"reading": "not_read", "comparison": "not_compared", "export": "not_exported"}[step], wrong)
                    break
                if needed and all(b.context_kept(c, needed) is False for c in cs):
                    lost(step, last, "context_lost", cs)
                    break
                last = step
            else:
                if last != "export":
                    continue
                cs = steps[-1][1]
                if all(not shelf[c.name].chunks for c in cs):
                    lost("index", last, shelf[cs[0].name].problem or "not_in_the_index", cs)
                    continue
                mine = [q for q in asked if q["paper_id"] == p and item in q["found"]]
                missed = [q for q in mine if q["found"][item] is None]
                if mine and len(missed) == len(mine):
                    lost("search", "index", "not_in_the_first_five", cs, queries=[q["query_id"] for q in missed], instead=missed[0]["top"])
                elif mine and (bad := [q for q in mine if q.get("limits_shown") is False]):
                    lost("search", "index", "limits_not_shown", cs, queries=[q["query_id"] for q in bad])
    return out


# ---- all of it ------------------------------------------------------------------------------------

def run(root: Path) -> dict[str, Any]:
    """Score a folder. Raises ``BenchError`` when it cannot be."""
    b = Bench(root)
    read = {g: r for g, r in b.runs.items() if r.found}
    paired = [p for p in b.papers if all(p in r.found for r in read.values())]
    retrieval, lost, models = {}, [], None
    for g, r in read.items():
        shelf: dict[tuple[str, str, str], Shelved] = {}
        asked: list[dict[str, Any]] = []
        if r.exports:
            from ..ml import get_embedder, get_reranker

            with throwaway_library() as s:
                shelf = shelve(s, b, r)
                asked = ask(s, b, r, shelf)
                models = {"embedder": get_embedder().name, "reranker": get_reranker().name}
        retrieval[g] = asked
        lost += losses(b, r, shelf, asked)
    groups: dict[str, Any] = {}
    good = {g: good_units(b, r, paired) for g, r in read.items()}
    for g, r in read.items():
        def measure(papers: list[str]) -> dict[str, Any]:
            m = reading_metrics(b, r, papers)
            asked = [q for q in retrieval[g] if q["paper_id"] in papers]
            m.update(retrieval_metrics(asked, r.exports))
            m["by_question_kind"] = {k: retrieval_metrics([q for q in asked if q["kind"] == k], r.exports) for k in KINDS}
            m["cost"] = cost(b, g, papers, m["useful_units"])
            return m

        papers = list(r.found)
        per = {p: measure([p]) for p in papers}
        m = measure(papers)
        for name in RATIOS:
            values = [per[p][name]["value"] for p in papers if per[p][name]["value"] is not None]
            m[name]["macro"] = round(statistics.mean(values), 4) if values else None
        groups[g] = {"papers": papers, "metrics": m, "per_paper": per, "paired": measure(paired) if paired else None,
                     "only_here": len(good[g] - set().union(*(good[x] for x in good if x != g)))}
    base = groups.get("A", {}).get("paired")
    for g, x in groups.items():
        if base and x["paired"] and g != "A":
            x["against_a"] = {k: None if x["paired"]["cost"][k] is None or base["cost"][k] is None else round(x["paired"]["cost"][k] - base["cost"][k], 6)
                              for k in ("calls", "input", "output", "review_minutes", "money")}
    return {"synthetic": bool(b.manifest.get("synthetic")), "papers": len(b.papers), "gold": sum(map(len, b.gold.values())),
            "judged": len(b.verdicts), "models": models, "groups": groups,
            "paired": {"papers": paired, "missing": {p: [g for g, r in read.items() if p not in r.found] for p in b.papers if p not in paired}},
            "shared": {f"{x}&{y}": len(good[x] & good[y]) for i, x in enumerate(good) for y in list(good)[i + 1:]},
            "spot_checks": spot_checks_found(b), "questions": [q for qs in retrieval.values() for q in qs], "losses": lost,
            **_gate(b, groups)}


def _gate(b: Bench, groups: dict[str, Any]) -> dict[str, Any]:
    """Only a bar somebody set can be missed; a value that could not be measured does not clear it."""
    out = []
    for x in b.manifest.get("gate") or []:
        if not isinstance(x, dict) or x.get("metric") not in RATIOS or x.get("group") not in groups or not isinstance(x.get("min"), (int, float)):
            raise BenchError(f"manifest.yaml: gate needs group, metric ({', '.join(RATIOS)}) and min: {x}")
        value = groups[x["group"]]["metrics"][x["metric"]]["value"]
        out.append({**x, "value": value, "passed": value is not None and value >= x["min"]})
    return {"gate": out, "passed": all(x["passed"] for x in out)}


# ---- judging without knowing which reading it was ---------------------------------------------------

def blind_sheet(b: Bench) -> tuple[list[dict[str, Any]], dict[str, list[list[str]]]]:
    """Everything still to be judged, each wording once, shuffled inside its paper and without a word
    about where it is from; and the key that says it."""
    rng = random.Random(b.seed)
    rows, key = [], {}
    n = 0
    for p in b.papers:
        same: dict[tuple[str, str, str], list[Candidate]] = defaultdict(list)
        for g, r in b.runs.items():
            for c in r.found.get(p, []) if g != "D" else []:
                if c.name not in b.verdicts and not c.dropped:
                    same[(*c.same, norm(c.conditions or ""))].append(c)
        found = list(same.values())
        rng.shuffle(found)
        for cs in found:
            n += 1
            blind = f"x{n:04d}"
            key[blind] = [list(c.name) for c in cs]
            rows.append({"record": "judgement", "blind_id": blind, "paper_id": p, "text": cs[0].text, "conditions": cs[0].conditions,
                         "locator": cs[0].locator, "item_id": None, "cluster": None, **dict.fromkeys(LABELS), "why": ""})
    return rows, key


def spot_checks(b: Bench) -> list[dict[str, Any]]:
    """One passage per paper that no reading refers to, for a look at what all of them passed over."""
    from . import documents

    rng = random.Random(b.seed + 1)
    out = []
    for p, meta in b.papers.items():
        cited = [c for r in b.runs.values() for c in r.found.get(p, [])]
        places = " ; ".join(c.locator for c in cited if c.locator)
        said = [norm(c.text) for c in cited if len(norm(c.text)) > 30]
        left, seen = [], 0
        for name in meta.get("materials") or []:
            f = b.root / name
            if not f.is_file():
                continue
            data = f.read_bytes()
            for x in documents.parse(data, documents.raw_kind(data, f.name, "main" if f.suffix.lower() == ".pdf" else "report")).passages:
                seen += 1
                head = (x.locator.get("heading") or [None])[-1]
                label = x.locator.get("label") or x.locator.get("caption")
                body = norm(x.text)
                if (head and norm(head) in norm(places)) or (label and _same_place(label, [places])) or any(t in body for t in said):
                    continue
                left.append((name, x))
        if left:
            name, x = rng.choice(left)
            out.append({"record": "spot_check", "paper_id": p, "file": name, "locator": x.locator, "text": x.text, "missed_something": None, "why": ""})
        else:
            out.append({"record": "spot_check", "paper_id": p, "file": None, "text": None, "reason": "everything_is_referred_to" if seen else "no_material"})
    return out


def spot_checks_found(b: Bench) -> dict[str, int]:
    rows = [r for r in _lines(b.root / "spot-checks.jsonl", "spot_check") if r.get("text")]
    said = [r.get("missed_something") for r in rows]
    return {"drawn": len(rows), "judged": sum(x is not None for x in said), "missed_something": sum(x is True for x in said)}


# ---- filling the folder ---------------------------------------------------------------------------

def add_run(s: Any, run_id: str, root: Path, paper: str) -> list[str]:
    """What a finished reading (its number, as ``rhz read`` prints it, or its id) wrote, as the files of its group for ``paper``: legacy is A,
    open is B, deep is C; dual gives both its readings to B and C and the comparison with its export to E.
    Only files are written, next to the ones of other papers."""
    from ..db.models import Extraction, Job, ReadingRun
    from ..inference import reading_runs
    from ..rawstore import read

    if run_id.isdigit() and len(run_id) < 12 and (job := s.get(Job, int(run_id))) is not None:
        run_id = (job.payload or {}).get("run") or run_id
    run = s.get(ReadingRun, run_id)
    if run is None or run.mode not in ("legacy", "open", "deep", "dual") or run.status not in reading_runs.FINISHED:
        raise BenchError(f"{run_id}: no finished reading of a paper with this id")
    got = reading_runs.details(s, run)
    ex = s.get(Extraction, run.output_extraction_id) if run.output_extraction_id else None
    export = read(ex.input_hashes[0], "rxf") if ex is not None and ex.input_hashes else None
    texts, comparison = got["texts"], got["comparison"]
    export_text = export.decode("utf-8") if export is not None else None
    own = {"legacy": "A", "open": "B", "deep": "C", "dual": "E"}[run.mode]
    parts: dict[str, dict[str, str | None]] = {own: {"yaml": export_text}}
    parts.setdefault("B" if run.mode in ("open", "dual") else own, {})["open.md"] = texts.get("open")
    parts.setdefault("C" if run.mode in ("deep", "dual") else own, {})["report.md"] = texts.get("review")
    if comparison is not None and run.mode == "dual":
        slim = [{k: gr.get(k) for k in ("group_id", "inputs", "verdict", "statement", "source_refs", "basis")}
                | {"outputs": [{k: o.get(k) for k in ("path", "id")} for o in gr.get("outputs") or []]} for gr in comparison["groups"]]
        parts[own]["comparison.json"] = json.dumps({"version": 1, "groups": slim}, ensure_ascii=False, indent=1)
    spent: dict[str, dict[str, Any]] = {}
    for st in got["stages"]:
        g = {"open": "B", "review": "C", "identify": "C", "dedupe": "C"}.get(st["stage"], "E") if run.mode == "dual" else own
        u = spent.setdefault(g, {**dict.fromkeys(USAGE[:-1], 0), "review_minutes": None})
        for k in USAGE[:-1]:
            u[k] += (st["usage"] or {}).get(k) or 0
    written = []
    for g, files in sorted(parts.items()):  # E last: it names the hashes of B and C
        at = Path(root) / "runs" / g
        at.mkdir(parents=True, exist_ok=True)
        info, usage = _json(at / "run.json"), _json(at / "usage.json")
        setup = {"model": run.params.get("model"), "params": {"lang": run.params.get("lang")}}
        if any(k in info and info[k] != v for k, v in setup.items()):
            raise BenchError(f"runs/{g} was made with another model or language: {info.get('model')}")
        info.update(setup, prompt_versions=run.prompt_versions)
        info.setdefault("inputs", {})[paper] = [f["sha"] for f in run.input_manifest["files"]]
        for name, body in files.items():
            if body is not None:
                (at / f"{paper}.{name}").write_text(body, "utf-8", newline="\n")
                written.append(f"runs/{g}/{paper}.{name}")
        if g in spent:
            usage[paper] = spent[g]
        if g == "E":
            made = {x: Path(root) / "runs" / x / f"{paper}.{n}" for x, n in (("B", "open.md"), ("C", "report.md"))}
            info.setdefault("made_from", {})[paper] = {x: file_hash(f) for x, f in made.items() if f.is_file()}
        for name, obj in (("run.json", info), ("usage.json", usage)):
            (at / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1), "utf-8")
    return written


# ---- writing it down ------------------------------------------------------------------------------

def _dump(rows: Iterable[Any]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def write_sheet(root: Path, out: Path) -> dict[str, int]:
    b = Bench(root)
    out.mkdir(parents=True, exist_ok=True)
    rows, key = blind_sheet(b)
    checks = spot_checks(b)
    (out / "judgements.todo.jsonl").write_text(_dump(rows), "utf-8")
    (out / "blind-key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), "utf-8")
    (out / "spot-checks.jsonl").write_text(_dump(checks), "utf-8")
    return {"to_judge": len(rows), "spot_checks": sum(c["text"] is not None for c in checks)}


def write(res: dict[str, Any], out: Path) -> None:
    """metrics.json, per-paper.tsv, losses.jsonl and summary.md."""
    out.mkdir(parents=True, exist_ok=True)
    lost = res["losses"]
    (out / "metrics.json").write_text(json.dumps({k: v for k, v in res.items() if k != "losses"}, ensure_ascii=False, indent=1), "utf-8")
    (out / "losses.jsonl").write_text(_dump(lost), "utf-8")
    buf = io.StringIO()
    w = csv.writer(buf, delimiter="\t", lineterminator="\n")
    w.writerow(["paper", "group", *(f"{n}{x}" for n in RATIOS for x in ("", ".num", ".den")), "useful_units", "unjudged", "novel", "calls", "input", "output", "money"])
    for g, x in res["groups"].items():
        for p, m in x["per_paper"].items():
            c = m["cost"]
            w.writerow([p, g, *(m[n][k] if m[n][k] is not None else "" for n in RATIOS for k in ("value", "num", "den")), m["useful_units"],
                        m["useful_precision"]["unjudged"], m["novel_discovery"]["value"], *("" if c[k] is None else c[k] for k in ("calls", "input", "output", "money"))])
    (out / "per-paper.tsv").write_text(buf.getvalue(), "utf-8")
    (out / "summary.md").write_text(summary(res), "utf-8")


def summary(res: dict[str, Any], t: Callable[..., str] | None = None) -> str:
    """The same numbers for people, with numerator and denominator, in the user's language."""
    if t is None:
        from ..i18n import _ as t

    groups = res["groups"]

    def cell(m: dict[str, Any]) -> str:
        return "–" if m["value"] is None else f"{m['value']:.2f} ({m['num']:g}/{m['den']:g})"

    def table(which: str) -> list[str]:
        out = [f"| | {' | '.join(groups)} |", f"| --- |{' ---: |' * len(groups)}"]
        for n in RATIOS:
            out.append(f"| {t(f'kbench.metric.{n}')} | " + " | ".join(cell(x[which][n]) for x in groups.values()) + " |")
        out.append(f"| {t('kbench.metric.novel_discovery')} | " + " | ".join(str(x[which]["novel_discovery"]["value"]) for x in groups.values()) + " |")
        out.append(f"| {t('kbench.unjudged')} | " + " | ".join(str(x[which]["useful_precision"]["unjudged"]) for x in groups.values()) + " |")
        return out

    lines = [f"# {t('kbench.title')}", "", t("kbench.synthetic" if res["synthetic"] else "kbench.real"), "",
             t("kbench.size", papers=res["papers"], gold=res["gold"], judged=res["judged"])]
    if res["models"]:
        lines.append(t("kbench.models", **res["models"]))
    lines += ["", f"## {t('kbench.all_papers')}", "", *table("metrics"), "", t("kbench.null_note")]
    if res["paired"]["papers"] and len(groups) > 1:
        lines += ["", f"## {t('kbench.paired', n=len(res['paired']['papers']))}", "", *table("paired")]
        lines += ["", f"| | {' | '.join(groups)} |", f"| --- |{' ---: |' * len(groups)}",
                  f"| {t('kbench.only_here')} | " + " | ".join(str(x["only_here"]) for x in groups.values()) + " |"]
        for k in ("calls", "input", "output", "review_minutes", "money", "per_useful_item", "useful_per_1k_output"):
            lines.append(f"| {t(f'kbench.cost.{k}')} | " + " | ".join("–" if (v := x["paired"]["cost"][k]) is None else f"{v:g}" for x in groups.values()) + " |")
    for p, gone in res["paired"]["missing"].items():
        lines += ["", t("kbench.not_paired", paper=p, groups=", ".join(gone))]
    lines += ["", f"## {t('kbench.by_kind')}", ""]
    for k in KINDS:
        got = [f"{g} {cell(x['metrics']['by_question_kind'][k]['recall_at_5'])}" for g, x in groups.items() if x["metrics"]["by_question_kind"][k]["recall_at_5"]["den"]]
        lines.append(f"- {t(f'kbench.kind.{k}')}: {'; '.join(got) or '–'}")
    lines += ["", f"## {t('kbench.losses')}", ""]
    count: dict[tuple[str, str, str], int] = defaultdict(int)
    for x in res["losses"]:
        count[x["group"], x["lost_at"], x["reason"]] += 1
    lines += [f"- {g} · {t(f'kbench.step.{at}')} · {reason}: {n}" for (g, at, reason), n in sorted(count.items())] or [t("kbench.no_losses")]
    if res["spot_checks"]["drawn"]:
        lines += ["", t("kbench.spot", **res["spot_checks"])]
    if res["gate"]:
        lines += ["", f"## {t('kbench.gate')}", ""]
        lines += [f"- {x['group']} {t('kbench.metric.' + x['metric'])}: {'–' if x['value'] is None else x['value']} (≥ {x['min']}) "
                  f"{t('kbench.passed' if x['passed'] else 'kbench.missed')}" for x in res["gate"]]
    return "\n".join(lines) + "\n"
