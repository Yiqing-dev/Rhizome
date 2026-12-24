# SPDX-License-Identifier: Apache-2.0
"""`rhz` command-line client. Works against the local library, a running server, or (on remote
machines such as HPC login nodes) a read-only snapshot via --snapshot."""

from __future__ import annotations

import json
import os
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import typer

from .config import get_settings, load_settings, redact_url, set_overrides, set_settings, update_settings
from .i18n import _

app = typer.Typer(help="Rhizome - personal literature asset graph", no_args_is_help=True,
                  pretty_exceptions_enable=False)
rxf_app = typer.Typer(help="RXF exchange format tools")
settings_app = typer.Typer(help="Show or change settings")
models_app = typer.Typer(help="Optional local models")
app.add_typer(rxf_app, name="rxf")
app.add_typer(settings_app, name="settings")
app.add_typer(models_app, name="models")

_state: dict[str, Any] = {"json": False, "snapshot": None}


@app.callback()
def main(ctx: typer.Context, data_dir: Optional[Path] = typer.Option(None, envvar="RHIZOME_DATA_DIR", help="Data directory"),
         snapshot: Optional[Path] = typer.Option(None, envvar="RHIZOME_SNAPSHOT",
                                                 help="Read-only snapshot file (remote machines)"),
         as_json: bool = typer.Option(False, "--json", help="Machine-readable output"),
         lang: Optional[str] = typer.Option(None, help="Interface language: en | zh_CN")) -> None:
    if ctx.invoked_subcommand == "data-dir" and not data_dir:
        return  # must work when the library it points at is missing
    st = load_settings(data_dir) if data_dir else get_settings()
    set_settings(st)
    if lang:
        st = set_overrides(language=lang)
    _state["json"] = as_json
    _state["snapshot"] = snapshot
    import faulthandler

    if sys.stderr is not None:  # a native crash (a model library, SQLite) leaves a stack in the console log
        try:
            faulthandler.enable(all_threads=True)
        except (ValueError, OSError):
            pass
    from .logging_setup import setup_logging

    sub = ctx.invoked_subcommand
    if snapshot is None:
        setup_logging(st, role=sub if sub in ("serve", "mcp") else "cli")
    else:
        if sub in WRITE_COMMANDS:
            _require_writable()
        from .services.snapshot import snapshot_warnings

        for w in snapshot_warnings(snapshot, st):
            typer.secho(w, fg="yellow", err=True)


# Commands that change the library or need it to be the real one: refused in snapshot mode.
WRITE_COMMANDS = frozenset({"serve", "mcp", "watch", "ingest", "decide", "undo", "retract", "reject", "rename", "alias",
                            "merge", "topic", "rebuild", "nightly", "enrich", "snapshot", "sync", "data-dir",
                            "backups", "restore", "backup", "review", "gc", "edit", "recover", "attach", "reindex", "read", "discover"})


def _require_writable() -> None:
    if _state["snapshot"] is not None:
        typer.secho(_("cli.read_only"), fg="red", err=True)
        raise typer.Exit(2)


def _client(prefer_http: bool = True, create: bool = True):
    """``create=False`` for read commands: no library is an error with a hint, not a new empty one
    (on a cluster that usually means --snapshot / RHIZOME_SNAPSHOT was forgotten)."""
    from .client import NoLibrary, connect

    try:
        return connect(get_settings(), snapshot=_state["snapshot"], prefer_http=prefer_http, create=create)
    except NoLibrary as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(2) from None
    except PermissionError as e:  # a write through a read-only snapshot
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(2) from None


def _local_session():
    """In-process session for commands that read tables directly: the snapshot read-only, or the
    library (upgraded first)."""
    from .db.session import init_db, session_scope

    if _state["snapshot"] is not None:
        from .config import snapshot_settings

        return session_scope(snapshot_settings(_state["snapshot"]), read_only=True)
    init_db()
    return session_scope()


def _out(obj: Any) -> bool:
    if _state["json"]:
        typer.echo(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
        return True
    return False


def _clip(text: str, width: int) -> str:
    """Cut to a display width: East Asian wide characters count double, so Chinese titles are
    clipped where Latin ones are, not at half the screen."""
    import unicodedata

    out, w = [], 0
    for ch in text:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > width:
            out.append("…")
            break
        out.append(ch)
        w += cw
    return "".join(out)


def _where(v: dict[str, Any]) -> str:
    """Where a piece of evidence stands: 'p. 4, § Methods' · 'l. 12-18' · 'Fig. 3B'."""
    at = v.get("locator") or {}
    parts = [v.get("evidence")]
    if at.get("pages"):
        a, b = at["pages"][0], at["pages"][-1]
        parts.append(f"p. {a}" + (f"-{b}" if b != a else ""))
    for unit, name in (("lines", "l."), ("rows", "r.")):
        if at.get(unit):
            a, b = at[unit]
            parts.append(f"{name} {a}" + (f"-{b}" if b != a else ""))
    if at.get("heading"):
        parts.append("§ " + _clip(at["heading"][-1], 40))
    return ", ".join(p for p in parts if p) or v.get("item_path") or ""


def _evidence_line(v: dict[str, Any]) -> str:
    text = _clip(" ".join((v.get("statement") or v["snippet"]).split()), 100)
    limits = f"  [{_clip(v['boundary'], 80)}]" if v.get("boundary") else ""
    jump = "  ⚠ " + _("cli.logic_jump") if v.get("logic_jump") else ""
    against = "  ✗ " + _("cli.against") if v.get("stance") == "contradicts" else ""
    return f"        “{text}” — {_clip(v['title'], 50)}, {_where(v)}{limits}{against}{jump}"


def _hit_line(h: dict[str, Any]) -> str:
    if h.get("kind") == "passage":
        return (f"[{h['source_kind']:<10}] {_clip(h['title'], 60)} · {h.get('file') or ''} · {_where(h)}\n"
                f"        “{_clip(' '.join(h['snippet'].split()), 200)}”  ({h['chunk_key'][:12]}…)")
    src = h.get("sources") or []
    where = f"  ← {_clip(src[0]['title'], 60)}" + (f" ({src[0]['evidence']})" if src[0].get("evidence") else "") if src else ""
    return f"[{h['id']:>5}] {h['type']:<8} {_clip(h['name'], 90)}{where}"


# ---- serve / watch ---------------------------------------------------------------------

@app.command()
def serve(host: Optional[str] = None, port: Optional[int] = None,
          watch_inbox: bool = typer.Option(True, help="Also watch the inbox directory")) -> None:
    """Run the API (and the bundled UI) on this machine."""
    import uvicorn

    from .api.app import create_app

    st = set_overrides(host=host, port=port) if (host or port) else get_settings()
    import os

    from .system import clear_server_marker, watch_parent, write_server_marker

    parent = os.environ.get("RHIZOME_PARENT_PID")
    if parent and parent.isdigit():
        watch_parent(int(parent))

    import logging

    from . import __version__
    from .db.session import current_revision, get_engine

    log = logging.getLogger("rhizome.serve")
    application = create_app(watch_inbox=watch_inbox)
    url = f"http://{st.host}:{st.port}"
    db = st.data_dir / "rhizome.db"
    log.info("start: Rhizome %s, data %s, db %.1f MB rev %s, %s, frozen=%s, parent=%s", __version__, st.data_dir,
             db.stat().st_size / 1048576 if db.exists() else 0, current_revision(get_engine(st)), url,
             bool(getattr(sys, "frozen", False)), parent or "-")
    typer.echo(_("cli.serving", url=url))
    import os as _os

    application.state.enforce_host = True  # a browser on this machine: Host must be loopback
    # the desktop shell passes the token in and captures this output into a log: never echo it
    shown = url if _os.environ.get("RHIZOME_API_TOKEN") else f"{url}/#token={application.state.token}"
    typer.echo(_("cli.open_ui", url=shown))
    write_server_marker(url)  # lets the CLI / MCP server find this instance on a non-default port
    try:
        uvicorn.run(application, host=st.host, port=st.port, log_level="warning")
    finally:
        clear_server_marker()
        log.info("stop")


@app.command()
def mcp() -> None:
    """Run the MCP server on stdio (configured in Claude Desktop)."""
    from .mcp_server import main as mcp_main

    mcp_main()


@app.command()
def watch() -> None:
    """Watch the inbox and ingest RXF files as they arrive."""
    from .client import HttpClient
    from .db.session import init_db
    from .inbox import watch as do_watch

    if isinstance(_client(prefer_http=True), HttpClient):  # the app already watches this inbox
        typer.secho(_("cli.watch_app_running"), fg="yellow")
        raise typer.Exit(0)
    init_db()
    typer.echo(_("cli.watching", path=get_settings().inbox))

    def report(path, res):
        _print_ingest(path.name, res.to_dict())

    try:
        do_watch(report)
    except KeyboardInterrupt:
        pass


# ---- ingest ------------------------------------------------------------------------------

def _print_ingest(name: str, r: dict[str, Any]) -> None:
    if not r.get("ok"):
        typer.secho(_("cli.failed", file=name), fg="red")
        if r.get("report"):
            typer.echo(r["report"])
        return
    for x in r.get("attached") or ():
        typer.echo(_("cli.attached", file=x["name"], doc=x["doc"] or x["role"]) if x["ok"] else _("cli.not_attached", file=x["name"], why=x["code"]))
    if r.get("duplicate"):
        typer.echo(_("cli.duplicate", file=name))
        return
    typer.secho(_("cli.ingested", file=name, work=r.get("work_key")), fg="green")
    if r.get("repairs"):
        typer.secho(_("cli.repaired", fixes="; ".join(_(f"rxf.repair.{c}") for c in r["repairs"])), fg="yellow")
    if r.get("replaced"):
        typer.secho(_("cli.replaced", ids=", ".join(f"#{i}" for i in r["replaced"])), fg="yellow")
    elif r.get("existing_exports"):
        typer.secho(_("cli.existing_exports", ids=", ".join(f"#{i}" for i in r["existing_exports"])), fg="yellow")
    if r.get("suspect"):
        typer.secho(_("cli.suspect", ids=", ".join(r["suspect"])), fg="yellow")
    if r.get("related"):
        typer.echo(_("cli.related"))
        for w in r["related"]:
            dims = ", ".join(sorted({v["dimension"] for v in w["via"]}))
            typer.echo(f"  [{w['work_id']}] {w['title'][:80]}  ({dims})")


@app.command()
def ingest(files: list[Path], move: bool = typer.Option(False, help="Move files to done/ or error/"),
           repair: bool = typer.Option(False, help="Fix known export drift first (the original stays in L0, "
                                                    "the fix is recorded in L1)"),
           replace: bool = typer.Option(False, help="This export supersedes the paper's earlier ones"),
           infer: Optional[bool] = typer.Option(None, "--infer/--no-infer",
                                                help="Ask the model (API / local) during the import; default: the infer_on_import setting")) -> None:
    """Ingest RXF files. Files beside them go with them by name: x.yaml takes x.pdf (the paper), x.md (its
    report) and x.si1.pdf, x.tableS2.csv ... (supplements)."""
    if infer is not None:
        from .inference.cache import INFER_ENABLED

        INFER_ENABLED.set(infer)
    if move:
        from .db.session import init_db
        from .pipeline.ingest import ingest_file

        init_db()
        for f in files:
            _print_ingest(f.name, ingest_file(f, repair=repair, replace=replace, infer=infer).to_dict())
        return
    from .pipeline.ingest import beside, read_inbox_file
    from .rxf.loader import RxfEncodingError

    c = _client()
    results = []
    for f in files:
        try:
            text, pdf = read_inbox_file(f)
        except RxfEncodingError as e:
            r = {"ok": False, "report": f"{f.name}: {e}"}
            results.append(r)
            typer.secho(r["report"], fg="red", err=True)
            continue
        r = c.ingest(text, f.name, pdf, repair=repair, replace=replace)
        for p, (role, doc) in beside(f).items() if r.get("ok") and r.get("work_id") else ():
            a = c.attach(r["work_id"], [(p.name, p.read_bytes())], role, doc)
            r.setdefault("attached", []).append({"name": p.name, "role": role, "doc": doc, "ok": "error" not in a,
                                                 **({"code": (a["error"] or {}).get("code")} if "error" in a else {})})
        results.append(r)
        if not _state["json"]:
            _print_ingest(f.name, r)
    _out(results)
    if any(not r.get("ok") for r in results):
        raise typer.Exit(1)


# ---- query ---------------------------------------------------------------------------------

@app.command()
def search(q: str, type: Optional[str] = typer.Option(None, "--type", "-t", help="comma-separated entity types"),
           organism: Optional[str] = None, modality: Optional[str] = None,
           year_min: Optional[int] = None, year_max: Optional[int] = None,
           edge_type: Optional[str] = typer.Option(None, help="e.g. proposes, produces, evaluates"),
           scope: str = typer.Option("assets", help="assets (with what each paper says about them), reports, source or all"),
           logic_jump: Optional[bool] = typer.Option(None, "--logic-jump/--no-logic-jump",
                                                     help="only claims stated with (without) a logic jump"),
           concept: Optional[str] = typer.Option(None, help="only what belongs to this concept (name or key)"),
           limit: int = 20, offset: int = 0) -> None:
    """Hybrid search over assets, the evidence behind them, reports and full texts."""
    from .pipeline.evidence_index import PUBLIC_SCOPES

    if scope not in PUBLIC_SCOPES:
        raise typer.BadParameter(", ".join(PUBLIC_SCOPES), param_hint="--scope")
    c = _client(create=False)
    more = {} if scope == "assets" else {"scope": scope}
    if logic_jump is not None:
        more["logic_jump"] = logic_jump
    if concept:
        more["concept"] = concept
    hits = c.search(q, types=type, organism=organism, modality=modality, year_min=year_min,
                    year_max=year_max, edge_type=edge_type, limit=limit, offset=offset, **more)
    if _out(hits):
        return
    if not hits:
        typer.echo(_("cli.no_results"))
    for h in hits:
        typer.echo(_hit_line(h))
        for v in (h.get("matched_evidence") or [])[:2]:
            typer.echo(_evidence_line(v))
    _index_hint(c, scope)


@app.command()
def discover(kind: str = typer.Option("concepts", help="concepts: what assets of different topics have in common; "
                                                    "relations: what findings of different papers have to do with each other"),
             full: bool = typer.Option(False, help="Look at the whole library, not only at what is new"),
             ask: bool = typer.Option(False, help="Allow asking the chosen model: for names of concepts, or (relations) for "
                                                  "its opinion on the questions waiting. Claude costs money and gets the "
                                                  "statements in question"),
             wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait until it is done")) -> None:
    """Look for what belongs together, on this computer. Finds go to the review queue as questions."""
    _require_writable()
    if kind not in DISCOVERY:
        raise typer.BadParameter(", ".join(DISCOVERY), param_hint="--kind")
    j = _client().discover(kind, full, ask, wait)
    if j.get("status") == "failed":
        typer.secho(j.get("error") or "failed", fg="red", err=True)
        raise typer.Exit(1)
    if _out(j):
        return
    r = j.get("result") or {}
    if not r:
        typer.echo(_("cli.reindex_queued", id=j["id"]))
        return
    if kind == "relations":
        if r.get("skipped"):
            typer.secho(_("cli.agent_skipped", reason=r["skipped"]), fg="yellow")
            raise typer.Exit(1)
        if "judged" in r:
            typer.echo(_("cli.agent_done", judged=r["judged"], cached=0, failed=r.get("failed", 0), remaining=r.get("remaining", 0)))
        else:
            typer.echo(_("cli.discover_relations", scanned=r.get("scanned", 0), queued=r.get("queued", 0), held=r.get("held", 0), left=r.get("left", 0)))
        return
    typer.echo(_("cli.discover_concepts", scanned=r.get("scanned", 0), groups=r.get("groups", 0), members=r.get("members", 0)))


DISCOVERY = ("concepts", "relations")


# ---- looking again ----------------------------------------------------------------------------------

def _refused(r: dict[str, Any]) -> None:
    """End with the reason when a plan or a choice from one was not accepted."""
    if r.get("ok") is not False:
        return
    e = r.get("error")
    if isinstance(e, dict) and e.get("code"):
        rest = {k: v for k, v in e.items() if k != "code"}
        typer.secho(_("plan." + e["code"]) + (f"  {json.dumps(rest, ensure_ascii=False)}" if rest else ""), fg="red", err=True)
    else:
        typer.secho(str(e), fg="red", err=True)
    raise typer.Exit(2)


def _show_plan(p: dict[str, Any]) -> None:
    if p["known"]:
        typer.secho(_("cli.plan_known"), bold=True)
        for h in p["known"][:6]:
            typer.echo(f"  {h['type']:<11} {_clip(h['name'], 90)}")
    if p["reports"]:
        typer.secho(_("cli.plan_reports"), bold=True)
        for c in p["reports"][:4]:
            typer.echo(f"  {_clip(c['title'], 50)} · {_clip(' '.join(c['snippet'].split()), 90)}")
    typer.secho(_("cli.plan_passages"), bold=True)
    for w in p["papers"]:
        gaps = ", ".join(m["code"] + (f" ({m.get('file') or m['doc']})" if m.get("doc") else "") for m in w["missing_materials"])
        typer.echo(f"  {_clip(w['title'], 80)}  [{w['work_key']}]" + (f"  ⚠ {gaps}" if gaps else ""))
        for x in w["passages"]:
            have = "" if x["current_coverage"]["state"] == "none" else "  = " + _("cli.plan_has")
            typer.echo(f"    {x['chunk_key'][:12]}  {_where(x)}  ~{x['estimated_tokens']}{have}\n        “{_clip(' '.join(x['snippet'].split()), 160)}”")
    e = p["estimate"]
    typer.echo(_("cli.plan_total", papers=e["papers"], passages=e["passages"], tokens=e["tokens"], requests=e["requests"]))


@app.command()
def rediscover(question: str, topic: Optional[str] = typer.Option(None, help="A topic (name or key) the question belongs to"),
               within: bool = typer.Option(False, help="Only the papers of --topic"),
               paper: Optional[list[str]] = typer.Option(None, help="Only this paper (its key); can be given several times"),
               limit: int = typer.Option(30, help="Passages at most"),
               out: Optional[Path] = typer.Option(None, help="Write the plan to this file, for rhz reread")) -> None:
    """What the library knows about a question, and which passages of its papers may say more. Only a search
    on this computer: nothing is sent or changed."""
    p = _client(create=False).rediscover(question, topic, within, paper, limit)
    _refused(p)
    _write_plan(p, out)


def _write_plan(p: dict[str, Any], out: Path | None) -> None:
    if out is not None:
        out.write_text(json.dumps(p, ensure_ascii=False, indent=2), "utf-8")
    if _out(p):
        return
    _show_plan(p)
    if out is not None:
        typer.echo(_("cli.plan_written", path=str(out)))


@app.command()
def reread(plan: Optional[Path] = typer.Option(None, exists=True, dir_okay=False, help="A plan written by rhz rediscover --out"),
           topic: Optional[str] = typer.Option(None, help="Instead of a plan: look for what may be missing on this topic (a preview)"),
           execute: bool = typer.Option(False, "--execute", help="Send the passages of --plan to the chosen model. Costs money"),
           paper: Optional[list[str]] = typer.Option(None, help="Only this paper of the plan (its key); several times"),
           passage: Optional[list[str]] = typer.Option(None, help="Only this passage of the plan (its id, or how it begins); several times"),
           max_papers: int = typer.Option(2, help="Papers at most"), max_chunks: int = typer.Option(6, help="Passages at most"),
           max_calls: int = typer.Option(4, help="Requests at most, corrections and repeats included"),
           again: Optional[str] = typer.Option(None, help="Read once more what was read before: an id of your own for the new round"),
           resend: bool = typer.Option(False, help="Send a request again although nobody knows whether the first one arrived"),
           out: Optional[Path] = typer.Option(None, help="Write the preview's plan to this file")) -> None:
    """Read chosen passages again with a question. Without --execute this only shows what would be sent. What
    comes back goes to the review queue, one finding at a time."""
    from .services.rediscover import PlanRefused, choose

    if (plan is None) == (topic is None):
        raise typer.BadParameter(_("cli.plan_or_topic"), param_hint="--plan")
    if execute:
        _require_writable()
        if plan is None:
            raise typer.BadParameter(_("cli.plan_first"), param_hint="--execute")
    if plan is None:
        p = _client(create=False).rediscover("", topic)
        _refused(p)
        _write_plan(p, out)
        return
    try:
        p = json.loads(plan.read_text("utf-8-sig"))
        ids = [x["chunk_key"] for w in p["papers"] for x in w["passages"]] if isinstance(p, dict) and passage else []
        chosen, left = choose(p, chunks=[k for k in ids if any(k.startswith(a) for a in passage)] if passage else None, works=paper or None,
                              max_papers=max_papers, max_chunks=max_chunks)
    except PlanRefused as e:
        _refused({"ok": False, "error": {"code": e.code, **e.detail}})
        return
    except (ValueError, KeyError, TypeError):
        _refused({"ok": False, "error": {"code": "not_a_plan"}})
        return
    if not execute:
        if _out(chosen):
            return
        _show_plan(chosen)
        typer.echo(_("cli.plan_left", n=sum(len(x["passages"]) for x in left)) if left else "")
        return
    model = get_settings().anthropic_model
    if not _state["json"]:
        _show_plan(chosen)
        typer.echo(_("cli.plan_sending", model=model, calls=max_calls))
    r = _client().reread(p, [x["chunk_key"] for w in chosen["papers"] for x in w["passages"]], model, max_papers, max_chunks, max_calls, again, resend)
    _refused(r)
    if _out(r):
        return
    for a in r["already"]:
        typer.echo(_("cli.plan_already", title=a["title"]))
    for j in r["jobs"]:
        if j["status"] == "failed":
            typer.secho((j.get("error") or "failed").splitlines()[0], fg="red", err=True)
            raise typer.Exit(1)
        res = j["result"]
        for w in j.get("rounds", []):
            for f in w["findings"]:
                typer.echo(f"  [{f['verdict']}] {_clip(f['text'], 140)}\n        “{_clip(f['quote'], 140)}” — {_clip(w['title'], 50)}")
        for w in res["unprocessed"]:
            typer.secho(_("cli.plan_unprocessed", title=w["title"], code=w["code"]), fg="yellow")
        n = sum(w["counts"].get("to_review", 0) for w in res["papers"])
        typer.echo(_("cli.plan_done", papers=len(res["papers"]), n=n, calls=res["calls"], tokens=sum(v for k, v in res["usage"].items() if k != "calls")))
        if res["unprocessed"]:
            raise typer.Exit(1)


def _index_hint(c, scope: str) -> None:
    """Say why something may be missing: files not read yet, or full texts that are not in a snapshot."""
    import httpx

    try:
        st = c.index_status() or {}
    except httpx.HTTPError:  # an app from before 0.1.23
        return
    docs = [x for by in (st.get("documents") or {}).values() for x in by.items()]
    if scope != "assets" and any(name == "not_synced" for name, _n in docs):
        typer.secho(_("cli.not_synced"), fg="yellow", err=True)
    elif scope != "assets" and not docs:
        typer.secho(_("cli.only_rxf"), fg="yellow", err=True)
    elif st.get("records") == "partial" or (scope != "assets" and any(name == "pending" for name, _n in docs)):
        typer.secho(_("cli.index_partial"), fg="yellow", err=True)


@app.command()
def excerpt(chunk_key: str, around: int = typer.Option(1, min=0, max=3, help="Passages before and after")) -> None:
    """One passage or statement in full, by the key a search hit carries, with its neighbours."""
    out = _client(create=False).excerpt(chunk_key, around)
    if out is None:
        typer.echo(_("api.not_found"))
        raise typer.Exit(1)
    if _out(out):
        return
    typer.secho(f"{out['title']} · {out.get('file') or out['source_kind']} · {_where(out)}", bold=True)
    for p in out["before"]:
        typer.secho(p["text"] + "\n", dim=True)
    typer.echo(out["text"])
    for p in out["after"]:
        typer.secho("\n" + p["text"], dim=True)


@app.command()
def attach(work: str, files: list[Path] = typer.Argument(..., exists=True, dir_okay=False),
           role: str = typer.Option("supplement", help="supplement, report or main (the paper's PDF)"),
           doc: Optional[str] = typer.Option(None, help="Short name for one file, e.g. si1")) -> None:
    """Add files to a paper the library has (id, key or DOI): supplements, a reading report, its PDF.
    They are kept in raw/ and indexed for search on this computer."""
    _require_writable()
    out = _client().attach(work, [(p.name, p.read_bytes()) for p in files], role, doc)
    if out.get("ok") is False:
        err = out.get("error")
        code = err.get("code") if isinstance(err, dict) else None
        typer.secho((f"{err['file']}: " if code and err.get("file") else "") + (_(f"doc.{code}") if code else str(err)), fg="red", err=True)
        raise typer.Exit(1)
    if _out(out):
        return
    for d in out["documents"]:
        why = (d["detail"] or {}).get("reason")
        typer.echo(f"  {d['role']:<11} {d['doc']:<10} {_clip(d['name'], 60)}  {d['status']}" + (f" ({_('doc.' + why)})" if why else ""))


@app.command()
def reindex(scope: str = typer.Option("missing", help="missing: what the index lacks; all: read everything again"),
            work: Optional[str] = typer.Option(None, help="Only this paper (id, key or DOI)"),
            wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait until it is done")) -> None:
    """Bring the evidence and full-text index up to date. Runs on this computer; can be stopped and
    run again: it goes on where it was."""
    _require_writable()
    if scope not in ("missing", "all"):
        raise typer.BadParameter("missing, all", param_hint="--scope")
    j = _client().reindex(scope, work, wait)
    if j.get("ok") is False:
        typer.secho(_("api.not_found"), fg="red", err=True)
        raise typer.Exit(1)
    if j.get("status") == "failed":
        typer.secho(j.get("error") or "failed", fg="red", err=True)
        raise typer.Exit(1)
    if _out(j):
        return
    r = j.get("result") or {}
    if not r:
        typer.echo(_("cli.reindex_queued", id=j["id"]))
        return
    files = r.get("files") or {}
    typer.echo(_("cli.reindex_done", papers=r.get("records_papers", 0), files=sum(files.values()), vectors=r.get("vectors", 0)))
    for st, n in files.items():
        if st != "ready":
            typer.secho(f"  {n} × {st}", fg="yellow")


@app.command()
def get(ref: str) -> None:
    """Show a paper or asset card by id, key, DOI, accession, repository or name."""
    c = _client(create=False)
    card = c.get(int(ref)) if ref.isdigit() else c.get_by_key(ref)
    if card is None:
        typer.echo(_("api.not_found"))
        raise typer.Exit(1)
    if _out(card):
        return
    typer.secho(f"{card['type']}: {card['name']}", bold=True)
    typer.echo(f"key: {card['key']}" + (f"   id: {card['external_id']}" if card.get("external_id") else ""))
    for t in (card.get("attrs") or {}).get("tldr", []):
        typer.echo(f"  • {t}")
    for etype, edges in sorted(card["edges"].items()):
        typer.echo(f"{etype}:")
        for e in edges[:15]:
            arrow = "→" if e["direction"] == "out" else "←"
            ev = f"  ({e['evidence']})" if e.get("evidence") else ""
            typer.echo(f"  {arrow} [{e['other']['id']}] {e['other']['type']}: {_clip(e['other']['name'], 80)}{ev}")


@app.command()
def data(accession: str) -> None:
    """How to download a dataset and which papers it is linked to."""
    info = _client(create=False).data(accession)
    if info is None:
        typer.echo(_("api.not_found"))
        raise typer.Exit(1)
    if _out(info):
        return
    typer.secho(f"{info['name']}  [{accession}]", bold=True)
    a = info.get("attrs") or {}
    typer.echo("  " + " · ".join(str(a[k]) for k in ("organism", "tissue", "modality", "scale") if a.get(k)))
    if info.get("download"):
        typer.echo(f"{_('cli.dataset_howto')}: {info['download']}")
    typer.echo(f"{_('cli.used_by')}:")
    for p in info["papers"]:
        typer.echo(f"  [{p['id']}] {p['edge']}: {p['name'][:90]}")


@app.command()
def recall(text: Optional[str] = typer.Argument(None), from_file: Optional[Path] = typer.Option(None),
           limit: Optional[int] = None) -> None:
    """Recall assets relevant to some text or to a script (imports + comments)."""
    c = _client(create=False)
    if from_file:
        res = c.recall_code(from_file.read_text(encoding="utf-8", errors="replace"), limit)
    else:
        res = c.recall_plan(text or sys.stdin.read(), limit)
    hits, questions = res["results"], res.get("questions") or []
    if _out(hits):
        return
    if not hits:
        typer.echo(_("cli.no_results"))
    for n, q in enumerate(questions if len(questions) > 1 else [None]):
        # every result once, under the question it answers best
        mine = [h for h in hits if q is None or h["matches"][0]["n"] == n]
        if q is not None:
            typer.secho(_clip(q["text"], 110), bold=True)
            if not mine:
                typer.echo("  " + _("cli.recall_above" if q["results"] else "cli.no_results"))
        for h in mine:
            typer.echo(_hit_line(h))
            for v in (h.get("matched_evidence") or [])[:1]:
                typer.echo(_evidence_line(v))
            for x in h.get("conflicts") or []:
                key = "cli.recall_unreviewed" if x["status"] == "unreviewed" else "cli.recall_conflict"
                what = x["name"] or (x["papers"][0]["title"] if x["papers"] else "")
                typer.secho("        " + _(key, what=_clip(what, 90), n=x["papers_total"]), fg="yellow")


# ---- maintenance -----------------------------------------------------------------------------

@app.command()
def queue(kind: Optional[str] = None, limit: int = 20) -> None:
    """List the review queue."""
    q = _client(create=False).queue(kind, limit)
    if _out(q):
        return
    if not q["items"]:
        typer.echo(_("cli.queue_empty"))
    for it in q["items"]:
        p = it["payload"]
        desc = p.get("a_name") or p.get("name") or p.get("new_text") or p.get("src_name") or p.get("statement") or (p.get("finding") or {}).get("text") \
            or p.get("concept_name") or ", ".join(m["name"] for m in p.get("members") or [])
        other = p.get("b_name") or p.get("topic_name") or p.get("claim_text") or p.get("dst_name") or p.get("work_name") or p.get("type") or p.get("axis") or ""
        typer.echo(f"#{it['id']:<5} {it['kind']:<15} {it['score']:.2f}  {desc[:50]}  ⇄  {other[:50]}"
                   f"   [{' / '.join(it['actions'])}]")
        v = p.get("agent") or {}
        if v.get("action"):
            typer.secho(f"       Claude: {v['action']} ({v.get('confidence', 0):.0%}) {v.get('reason', '')[:140]}", fg="cyan")
    typer.echo(f"({q['total']})")


@app.command()
def organise(topic: str) -> None:
    """Let Claude organise one topic: proposed definition, aliases, parent / child topics, merges and
    misfiled items go to the review queue as suggestions (needs the Anthropic backend)."""
    _require_writable()
    job = _client().run_job("organise_topic", {"topic": topic})
    res = job.get("result") or {}
    if job.get("status") == "failed":
        typer.secho(job.get("error") or "failed", fg="red", err=True)
        raise typer.Exit(1)
    if _out(res):
        return
    if res.get("skipped") or res.get("stopped") or res.get("error"):
        typer.secho(_("cli.agent_skipped", reason=res.get("skipped") or res.get("stopped") or res.get("error")), fg="yellow")
        raise typer.Exit(1)
    if res.get("summary"):
        typer.echo(res["summary"])
    typer.echo(_("cli.organise_done", n=res.get("queued", 0),
                 what=", ".join(f"{k} {v}" for k, v in (res.get("by_what") or {}).items()) or "-"))


@app.command("organise-tree")
def organise_tree_cmd() -> None:
    """Let Claude organise the whole topic tree: merges, hierarchy, new broader topics, candidates
    to confirm or hide go to the review queue as suggestions (needs the Anthropic backend)."""
    _require_writable()
    job = _client().run_job("organise_tree", {})
    res = job.get("result") or {}
    if job.get("status") == "failed":
        typer.secho(job.get("error") or "failed", fg="red", err=True)
        raise typer.Exit(1)
    if _out(res):
        return
    if res.get("skipped") or res.get("stopped") or res.get("error"):
        typer.secho(_("cli.agent_skipped", reason=res.get("skipped") or res.get("stopped") or res.get("error")), fg="yellow")
        raise typer.Exit(1)
    if res.get("summary"):
        typer.echo(res["summary"])
    typer.echo(_("cli.organise_done", n=res.get("queued", 0),
                 what=", ".join(f"{k} {v}" for k, v in (res.get("by_what") or {}).items()) or "-"))


@app.command("agent-review")
def agent_review(limit: Optional[int] = typer.Option(None, help="Items to judge in this run (default: the agent_review_limit setting)"),
                 force: bool = typer.Option(False, help="Judge again items that already have a verdict"),
                 apply_min: Optional[float] = typer.Option(None, "--apply-min",
                                                           help="Then apply every suggestion at least this confident (e.g. 0.8)")) -> None:
    """Let Claude judge pending topic and claim questions (needs the Anthropic backend)."""
    _require_writable()
    c = _client()
    job = c.run_job("agent_review", {"force": force, **({"limit": limit} if limit else {})})
    res = job.get("result") or {}
    if _out(res):
        return
    if res.get("skipped"):
        typer.secho(_("cli.agent_skipped", reason=res["skipped"]), fg="yellow")
        raise typer.Exit(1)
    typer.echo(_("cli.agent_done", judged=res.get("judged", 0), cached=res.get("from_cache", 0),
                 failed=res.get("failed", 0), remaining=res.get("remaining", 0)))
    if res.get("stopped"):
        typer.secho(res["stopped"], fg="red", err=True)
    if apply_min is not None:
        r = c.apply_agent(apply_min)
        typer.echo(_("cli.agent_applied", n=r.get("applied", 0)))


@app.command()
def decide(item_id: int, action: str, note: Optional[str] = None) -> None:
    """Resolve a review-queue item (e.g. `rhz decide 12 merge`)."""
    _out(_client().resolve(item_id, action, note)) or typer.echo("ok")


# ---- corrections (human decisions; every one can be undone with `rhz undo ID`) ---------------------

def _decide(op: str, payload: dict[str, Any]) -> None:
    r = _client().decide(op, payload)
    if _out(r):
        return
    if r.get("ok") is False:
        typer.secho(str(r.get("error")), fg="red", err=True)
        raise typer.Exit(1)
    typer.echo(_("cli.decided", id=r["id"], op=r["op"]))


@app.command()
def decisions(limit: int = 30) -> None:
    """Your decisions, newest first (merges, renames, rejections, ...); `rhz undo ID` reverts one."""
    rows = _client(create=False).decisions(limit)["decisions"]
    if _out(rows):
        return
    for d in rows:
        mark = " (undone)" if d["revoked_at"] else ""
        typer.echo(f"#{d['id']:<5} {d['created_at'][:16]}  {d['op']:<13} {json.dumps(d['payload'], ensure_ascii=False)[:100]}{mark}")


@app.command()
def undo(decision_id: int) -> None:
    """Revert a decision; the graph is rebuilt without it."""
    r = _client().revoke(decision_id)
    if _out(r):
        return
    if r.get("ok") is False:
        typer.secho(_("api.not_found"), fg="red", err=True)
        raise typer.Exit(1)
    typer.echo(_("cli.undone", id=decision_id) if r.get("changed") else _("cli.undo_noop", id=decision_id))


@app.command()
def retract(work: str) -> None:
    """Withdraw a paper's exports (e.g. a wrong or duplicate export); undo with `rhz undo`."""
    _decide("retract", {"work": work})


@app.command()
def reject(key: str) -> None:
    """Hide a wrong asset (e.g. a hallucinated dataset) everywhere; undo with `rhz undo`."""
    _decide("reject_entity", {"key": key})


@app.command()
def rename(key: str, name: str) -> None:
    """Rename an entity (the old name stays an alias)."""
    _decide("rename", {"key": key, "name": name})


@app.command()
def alias(key: str, alias_text: str, lang: Optional[str] = None) -> None:
    """Add an alias (another name it should be found by)."""
    _decide("add_alias", {"key": key, "alias": alias_text, **({"lang": lang} if lang else {})})


@app.command()
def edit(key: str, text: str) -> None:
    """Rewrite one of your insights (or any idea / claim) in your own words; the export keeps the
    original and `rhz undo` restores it."""
    _decide("edit_text", {"key": key, "text": text})


@app.command()
def merge(source: str, into: str) -> None:
    """Merge one entity into another (same type); undo with `rhz undo`."""
    _decide("merge", {"from": source, "into": into})


@app.command()
def review(limit: int = 20) -> None:
    """Spaced-repetition review in the terminal (FSRS)."""
    from .db.session import init_db, session_scope
    from .services.cards import due_cards, grade, suspend

    init_db()
    with session_scope() as s:
        cards = due_cards(s, limit)
    if not cards:
        typer.echo(_("cli.no_cards"))
        return
    typer.echo(_("cli.card_prompt"))
    for c in cards:
        typer.secho(f"\nQ: {c['q']}", bold=True)
        typer.prompt("…", default="", show_default=False)
        typer.echo(f"A: {c['a']}")
        r = typer.prompt(">", default="3")
        if r == "q":
            break
        if r == "k":
            continue
        if r in ("s", "S"):  # S: never make cards for this asset again
            with session_scope() as s:
                suspend(s, c["id"], entity=r == "S")
            typer.echo(_("cli.card_suspended"))
            continue
        with session_scope() as s:
            res = grade(s, c["id"], int(r))
        typer.echo(f"   → {res['interval_days']} d")


@app.command("topic")
def topic_add(name: str, definition: Optional[str] = typer.Option(None, "--definition", "-d"),
              example: list[str] = typer.Option([], "--example", "-e"),
              counter: list[str] = typer.Option([], "--not", help="counter-example"),
              parent: Optional[str] = None, no_retro: bool = False, k: Optional[int] = None) -> None:
    """Create a topic and retro-tag the library with it."""
    r = _client(prefer_http=True).create_topic(name=name, definition=definition, examples=example,
                                               counter_examples=counter, parent=parent, retro_tag=not no_retro, k=k)
    _out(r) or typer.echo(json.dumps(r, ensure_ascii=False))


@app.command()
def rebuild(no_backup: bool = False,
            force: bool = typer.Option(False, help="Rebuild even if some stored exports cannot be replayed")) -> None:
    """Recompute L2/L3 from L1 (after model / mapping / schema changes). Stored exports are checked
    first; one the current version cannot read stops the rebuild unless --force (it is then listed
    and left out)."""
    from .client import HttpClient

    c = _client(prefer_http=True)
    if isinstance(c, HttpClient):  # the app is running: its worker does it, no second writer
        j = c.run_job("rebuild", {"backup": not no_backup, "force": force})
        if j.get("status") != "done":
            typer.secho(j.get("error") or j.get("status"), fg="red", err=True)
            raise typer.Exit(1)
        summary = j["result"]
    else:
        from .db.session import init_db, session_scope
        from .pipeline.rebuild import RebuildAborted
        from .pipeline.rebuild import rebuild as do_rebuild

        init_db()
        try:
            with session_scope() as s:
                summary = do_rebuild(s, backup=not no_backup, force=force)
        except RebuildAborted as e:
            typer.secho(_("cli.rebuild_aborted", n=len(e.failures)), fg="red", err=True)
            for f in e.failures:
                typer.echo(f"  #{f['extraction_id']}  {f['work_key']}  {f['error']}", err=True)
            raise typer.Exit(1) from None
    if _out(summary):
        raise typer.Exit(1 if summary.get("failed") else 0)
    typer.echo(_("cli.rebuild_done", summary=json.dumps({k: v for k, v in summary.items()
                                                          if k not in ("warnings", "decisions_skipped", "failed")})))
    for w in summary.get("warnings", []):
        typer.secho(w, fg="yellow")
    for f in summary.get("failed", []):
        typer.secho(f"  #{f['extraction_id']}  {f['work_key']}  {f['error']}", fg="red", err=True)
    if summary.get("failed"):
        raise typer.Exit(1)


@app.command()
def nightly(force_synthesis: bool = False) -> None:
    """Run the nightly batch now (communities, topic promotion, weekly synthesis candidates)."""
    j = _client(prefer_http=True).run_job("nightly", {"force_synthesis": force_synthesis})
    _out(j) or typer.echo(json.dumps(j.get("result") if j.get("status") == "done" else j, ensure_ascii=False))


@app.command()
def enrich(limit: int = 200) -> None:
    """Fetch OpenAlex metadata (abstract, venue, references) for papers whose lookup failed at
    ingest time (offline, rate limit, outage)."""
    j = _client(prefer_http=True).run_job("enrich", {"limit": limit})
    _out(j) or typer.echo(json.dumps(j.get("result") if j.get("status") == "done" else j, ensure_ascii=False))


@app.command()
def doctor() -> None:
    """Check the network path to OpenAlex, NCBI and GitHub (proxy, certificates, rate limits)."""
    import os

    from .external.verify import get

    rows = []
    for name, url in (("OpenAlex", "https://api.openalex.org/works?per-page=1"),
                      ("NCBI E-utilities", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/einfo.fcgi?retmode=json"),
                      ("GitHub API", "https://api.github.com/rate_limit"),
                      ("BioStudies", "https://www.ebi.ac.uk/biostudies/api/v1/search?pageSize=1")):
        try:
            r = get(url, retries=0)
            rows.append({"service": name, "ok": r.status_code < 400, "status": r.status_code})
        except Exception as e:  # noqa: BLE001
            rows.append({"service": name, "ok": False, "error": f"{type(e).__name__}: {e}"[:200]})
    proxy = {k: v for k, v in os.environ.items() if k.lower() in ("https_proxy", "http_proxy", "no_proxy")}
    try:
        import truststore  # noqa: F401

        certs = "system certificate store"
    except ImportError:
        certs = "certifi bundle"
    out = {"offline_setting": get_settings().offline, "proxy": proxy, "certificates": certs, "checks": rows}
    if _out(out):
        return
    typer.echo(f"offline: {out['offline_setting']}   proxy: {proxy or '-'}   certificates: {certs}")
    for r in rows:
        typer.secho(f"  {'OK ' if r['ok'] else 'FAIL'} {r['service']:<18} {r.get('status') or r.get('error')}",
                    fg="green" if r["ok"] else "red")


@app.command()
def digest(days: int = 7) -> None:
    """Weekly digest: unlinked cross-field pairs and new contradictions."""
    d = _client(create=False).digest(days)
    if _out(d):
        return
    for p in d["pairs"]:
        typer.echo(f"#{p['item_id']}  {p['a']['name'][:60]}  ⇄  {p['b']['name'][:60]}  ({p['score']:.2f})")
    for c in d["contradictions"]:
        typer.secho(f"!  {c['work']['name'][:60]}  ⟂  {c['claim']['name'][:60]}", fg="yellow")


@app.command()
def bench(spec: Path, k: int = 10) -> None:
    """Score retrieval against pre-registered benchmark questions (gate G2)."""
    from .services.bench import run

    with _local_session() as s:
        res = run(s, spec.read_text(encoding="utf-8"), k)
    if not _out(res):
        for r in res["questions"]:
            typer.echo(f"{r['rank'] or '-':>3}  {r['q'][:80]}")
        typer.echo(json.dumps(res["metrics"]) + ("  PASS" if res["passed"] else "  FAIL"))
    raise typer.Exit(0 if res["passed"] else 1)


@app.command("bench-extraction")
def bench_extraction(folder: Path = typer.Argument(..., exists=True, file_okay=False, help="manifest.yaml, gold.jsonl, queries.jsonl, judgements.jsonl, runs/"),
                     out: Optional[Path] = typer.Option(None, "--out", "-o", help="Where metrics.json, per-paper.tsv, losses.jsonl and summary.md go"),
                     offline: bool = typer.Option(False, "--offline", help="Forbid every network request (scoring needs none)"),
                     sheet: bool = typer.Option(False, "--sheet", help="Write what is still to be judged, shuffled and without its origin, instead of scoring"),
                     add_run: Optional[str] = typer.Option(None, "--add-run", help="Copy the outputs of a finished reading into the folder (the number rhz read printed)"),
                     paper: Optional[str] = typer.Option(None, help="With --add-run: the paper's id in manifest.yaml")) -> None:
    """Score what readings of a paper keep and where the rest is lost, on finished outputs; nothing is
    read again and your library is not touched. Exit code 1: a bar in manifest.yaml was missed; 2: the
    folder cannot be scored."""
    from .config import set_overrides
    from .services import extraction_bench as kb

    if offline:
        set_overrides(offline=True)
    try:
        if add_run:
            if not paper:
                raise typer.BadParameter(_("cli.kbench_paper"), param_hint="--paper")
            with _local_session() as s:
                files = kb.add_run(s, add_run, folder, paper)
            if not _out({"written": files}):
                typer.echo("\n".join(files))
            return
        if out is None:
            raise typer.BadParameter(_("cli.kbench_out"), param_hint="--out")
        if sheet:
            n = kb.write_sheet(folder, out)
            if not _out(n):
                typer.echo(_("cli.kbench_sheet", path=out, **n))
            return
        res = kb.run(folder)
        kb.write(res, out)
    except kb.BenchError as e:
        typer.echo(_("cli.kbench_bad", problem=e), err=True)
        raise typer.Exit(2) from e
    if not _out({k: res[k] for k in ("synthetic", "groups", "paired", "gate", "passed", "losses")}):
        typer.echo((out / "summary.md").read_text("utf-8"))
        typer.echo(_("cli.kbench_done", path=out))
    raise typer.Exit(0 if res["passed"] else 1)


@app.command()
def vocab(output: Path = typer.Option(Path("rhizome-vocab.yaml"), "-o"),
          candidates: bool = typer.Option(True, help="Include candidate topics that at least one paper is on")) -> None:
    """Export rhizome-vocab.yaml for the chat Project knowledge."""
    from .services.vocab import export_vocab

    with _local_session() as s:
        output.write_text(export_vocab(s, include_candidates=candidates), encoding="utf-8")
    typer.echo(_("cli.vocab_done", path=output))


@app.command()
def snapshot(path: Path) -> None:
    """Write a consistent read-only snapshot (SQLite file incl. vectors)."""
    from .services.snapshot import make_snapshot

    make_snapshot(get_settings(), path)
    typer.echo(_("cli.snapshot_done", path=path))


@app.command()
def sync(remote: str, dry_run: bool = False) -> None:
    """Push a snapshot to a remote configured in settings, in one SSH session (one password / 2FA
    prompt; reuses an SSH ControlMaster if set)."""
    from .services.snapshot import SyncError, sync_warnings
    from .services.snapshot import sync as do_sync

    st = get_settings()
    target = next((r for r in st.remotes if r.name == remote), None)
    if target is None:
        typer.echo(_("cli.unknown_remote", name=remote))
        raise typer.Exit(1)
    for w in sync_warnings(target):
        typer.secho(w, fg="yellow", err=True)
    try:
        cmds = do_sync(st, target, dry_run=dry_run)
    except SyncError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(1) from None
    if dry_run:
        for c in cmds:
            typer.echo(" ".join(c))
    else:
        typer.echo(_("cli.synced", remote=remote))
        typer.echo(_("cli.synced_hint", path=target.path))


@app.command("data-dir")
def data_dir_cmd(reset: bool = typer.Option(False, "--reset", help="Go back to the default location")) -> None:
    """Show where the library is (and why), or go back to the default location."""
    from .config import POINTER_FILE, data_dir_source, platform_data_dir, set_data_dir_pointer

    if reset:
        set_data_dir_pointer(None)
        typer.echo(str(platform_data_dir()))
        return
    source, path = data_dir_source()
    typer.echo(f"{path}  ({source}; pointer: {platform_data_dir() / POINTER_FILE})")


@app.command()
def backups() -> None:
    """List backups (newest first) with their schema revision."""
    from datetime import datetime as dt

    from .db.session import backup_revision, list_backups

    rows = [{"file": str(p), "modified": dt.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
             "mb": round(p.stat().st_size / 1048576, 1), "revision": backup_revision(p)}
            for p in list_backups(get_settings())]
    if _out(rows):
        return
    for r in rows:
        typer.echo(f"{r['modified']}  {r['mb']:>7} MB  rev {r['revision']}  {r['file']}")


@app.command()
def restore(backup_file: Path, yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask")) -> None:
    """Replace the library with a backup (the app and Claude Desktop must be closed)."""
    from .db.session import RestoreError, restore_database

    if not yes and not typer.confirm(_("cli.restore_confirm", backup=str(backup_file))):
        raise typer.Exit(1)
    try:
        pre = restore_database(get_settings(), backup_file)
    except RestoreError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(2) from None
    typer.echo(_("cli.restore_done", pre=str(pre)))


@app.command()
def backup() -> None:
    """Copy the database into the backups directory."""
    from .db.session import backup_database

    typer.echo(_("cli.backup_done", path=backup_database(get_settings(), tag="manual")))


@app.command()
def diag(output: Path = typer.Option(None, "-o")) -> None:
    """Export a diagnostic bundle (logs, settings without secrets, counts). No paper content."""
    import sqlite3

    from . import __version__
    from .services.views import home_stats

    st = get_settings()
    output = output or Path(f"rhizome-diag-{datetime.now():%Y%m%d-%H%M%S}.zip")
    from . import rawstore

    with _local_session() as s:
        stats = home_stats(s)
        raw = rawstore.check(s) if _state["snapshot"] is None else None
    info = {"version": __version__, "python": sys.version, "platform": sys.platform,
            "sqlite": sqlite3.sqlite_version, "snapshot": str(_state["snapshot"] or ""), "stats": stats, "raw": raw,
            "settings": {**st.model_dump(mode="json", exclude={"contact_email", "remotes"}),
                         "database_url": redact_url(st.database_url)},
            "remotes": [r.name for r in st.remotes]}
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("info.json", json.dumps(info, indent=2, ensure_ascii=False, default=str))
        for log in sorted(st.logs_dir.glob("rhizome*.log*")):
            z.write(log, f"logs/{log.name}")
        console = os.environ.get("RHIZOME_CONSOLE_LOG")  # the desktop shell's capture of stdout/stderr
        for name in ([console, console.replace(".log", ".prev.log")] if console else []):
            if name and Path(name).is_file():
                z.write(name, f"logs/{Path(name).name}")
    typer.echo(f"Rhizome {__version__} · Python {sys.version.split()[0]} · SQLite {sqlite3.sqlite_version}")
    if raw and not raw["ok"]:
        typer.secho(_("cli.raw_problems", missing=len(raw["missing"]), empty=len(raw["empty"]),
                      tmp=len(raw["stray_tmp"])), fg="yellow")
    typer.echo(_("cli.diag_done", path=output))


@app.command()
def recover(from_raw: bool = typer.Option(False, "--from-raw", help="Replay the raw/ folder into this library")) -> None:
    """Rebuild a library from its raw/ folder alone (the captured exports, PDFs and metadata
    responses), e.g. into a fresh data dir after the database was lost. Offline; keeps the
    original capture times; skips captures the database already has."""
    from .db.session import init_db
    from .pipeline.ingest import recover_from_raw

    _require_writable()
    if not from_raw:
        typer.echo(_("cli.recover_usage"))
        raise typer.Exit(2)
    init_db()
    from .db.session import session_scope

    with session_scope() as s:
        out = recover_from_raw(s)
    if _out(out):
        return
    typer.echo(_("cli.recover_done", **{k: out[k] for k in ("recovered", "already_present", "failed")}))
    for pr in out["problems"]:
        typer.secho(f"  {pr['sha'][:12]}  {pr['error']}", fg="red", err=True)
    if out["failed"]:
        raise typer.Exit(1)


@app.command()
def check() -> None:
    """Check the library's files: raw objects the database knows but the folder lacks, empty or
    leftover files, and the backups. Exit code 1 when something is wrong."""
    from . import rawstore
    from .db.session import backup_status

    st = get_settings()
    with _local_session() as s:
        raw = rawstore.check(s)
    out = {"raw": raw, "backups": backup_status(st)}
    if _out(out):
        raise typer.Exit(0 if raw["ok"] else 1)
    if raw["ok"]:
        typer.echo(_("cli.check_raw_ok"))
    else:
        typer.secho(_("cli.raw_problems", missing=len(raw["missing"]), empty=len(raw["empty"]), tmp=len(raw["stray_tmp"])),
                    fg="yellow")
        for name in raw["missing"][:20]:
            typer.echo(f"  missing  {name}")
    b = out["backups"]
    typer.echo(_("cli.check_backups", n=b["count"], last=b["last"] or "-", dir=b["dir"]))
    raise typer.Exit(0 if raw["ok"] else 1)


@app.command()
def export(out: Path = typer.Option(Path("rhizome-export"), "-o", help="Folder for the JSONL files")) -> None:
    """Export the library in an open format: entities, edges, aliases, decisions and cards as
    JSONL keyed by entity key (never by row id), plus an index of the PDFs in raw/. Read-only:
    nothing is marked as seen."""
    from .services.export import export_library

    with _local_session() as s:
        counts = export_library(s, out)
    _out(counts) or typer.echo(_("cli.export_done", path=out, **{k: counts[k] for k in ("entities", "edges", "decisions", "cards")}))


@app.command()
def gc() -> None:
    """Compact the library: drop cached vectors nothing uses any more and reclaim the space."""
    from sqlalchemy import text as sql

    from .db.session import init_db, session_scope
    from .pipeline.graph import prune_vector_cache

    _require_writable()
    init_db()
    with session_scope() as s:
        pruned = prune_vector_cache(s)
    with session_scope() as s:
        before = s.execute(sql("select page_count * page_size from pragma_page_count(), pragma_page_size()")).scalar_one()
        s.commit()
        s.connection().exec_driver_sql("COMMIT")  # VACUUM needs no open transaction
        s.connection().exec_driver_sql("VACUUM")
        after = s.execute(sql("select page_count * page_size from pragma_page_count(), pragma_page_size()")).scalar_one()
    _out({"vector_cache_pruned": pruned, "bytes_before": before, "bytes_after": after}) or typer.echo(
        _("cli.gc_done", pruned=pruned, mb=round((before - after) / 1e6, 1)))


# ---- rxf -------------------------------------------------------------------------------------------

@rxf_app.command("schema")
def rxf_schema(output: Optional[Path] = typer.Option(None, "-o"),
               version: int = typer.Option(1, "--version", min=1, max=2, help="Version of the format")) -> None:
    """Print (or write) the RXF JSON Schema."""
    from .rxf.schema import json_schema

    text = json.dumps(json_schema(version), indent=2, ensure_ascii=False) + "\n"
    if output:
        output.write_text(text, encoding="utf-8")
    else:
        typer.echo(text)


@rxf_app.command("validate")
def rxf_validate(files: list[Path]) -> None:
    """Validate RXF files without ingesting them."""
    from .rxf.loader import load_rxf, report_for

    bad = 0
    for f in files:
        r = load_rxf(f.read_text(encoding="utf-8-sig"))
        if r.ok:
            typer.secho(f"OK  {f}", fg="green")
        else:
            bad += 1
            typer.echo(report_for(f.name, r))
    raise typer.Exit(1 if bad else 0)


@rxf_app.command("instructions")
def rxf_instructions(lang: Optional[str] = None,
                     version: int = typer.Option(1, "--version", min=1, max=2, help="Version of the format")) -> None:
    """Print the export instructions to paste into the Claude / ChatGPT Project."""
    from .rxf.guide import instructions

    typer.echo(instructions(lang, version))


# ---- settings / models -------------------------------------------------------------------------

@settings_app.command("secret")
def settings_secret(name: str, clear: bool = typer.Option(False, "--clear", help="Remove the stored value")) -> None:
    """Store an API key (e.g. anthropic_api_key) in the system credential store; the value is asked
    for without echo. ANTHROPIC_API_KEY in the environment takes precedence when set."""
    from .secrets import ENV_VARS, SecretStoreUnavailable, secret_source, set_secret

    if name not in ENV_VARS:
        typer.secho(_("cli.unknown_secret", name=name, names=", ".join(sorted(ENV_VARS))), fg="red", err=True)
        raise typer.Exit(2)
    value = None if clear else typer.prompt(_("cli.secret_prompt", name=name), hide_input=True)
    try:
        set_secret(name, value)
    except SecretStoreUnavailable as e:
        typer.secho(_("cli.secret_store_unavailable", error=str(e), var=ENV_VARS[name]), fg="red", err=True)
        raise typer.Exit(2) from None
    typer.echo(_("cli.secret_cleared" if clear else "cli.secret_stored", name=name))
    if secret_source(name) == "env":
        typer.secho(_("cli.secret_env_wins", var=ENV_VARS[name]), fg="yellow")
    from .client import HttpClient

    c = _client(prefer_http=True)
    if isinstance(c, HttpClient):
        c.set_secret(name, value)  # the running app picks it up at once


@app.command("read")
def read_cmd(pdfs: Optional[list[Path]] = typer.Argument(None, help="PDF files"),
             force: bool = typer.Option(False, "--force", help="Read a paper the library already has"),
             mode: Optional[str] = typer.Option(None, help="legacy | open | deep | dual (default: the reading_mode setting)"),
             supplement: Optional[list[Path]] = typer.Option(None, "--supplement", help=(
                 "A file of the same paper (PDF, md, txt, csv, tsv), read with it; repeat for more. One PDF only")),
             resume: Optional[int] = typer.Option(None, "--resume", help="Go on with a stopped reading (its job number)")) -> None:
    """Read new papers with the Anthropic API: identify, skip what the library has, read, export RXF,
    validate and ingest. Needs the Anthropic backend selected and a key (rhz settings secret). dual reads
    a paper twice, independently, and compares: about five requests instead of three."""
    from .db.models import Job
    from .db.session import session_scope
    from .inference.reader import availability
    from .services.readings import ReadingRefused, go_on, start

    _require_writable()
    pdfs, supplement = pdfs or [], supplement or []
    if (resume is None) == (not pdfs) or (supplement and len(pdfs) != 1):
        typer.secho("give PDF files, or --resume with a job number; --supplement goes with exactly one PDF", fg="red", err=True)
        raise typer.Exit(2)
    avail = availability()
    if not avail["enabled"]:
        typer.secho(f"reader unavailable: {avail['reason']}", fg="red", err=True)
        raise typer.Exit(2)
    failed = 0
    for path in pdfs or [None]:
        typer.echo(f"== {path.name if path else f'job {resume}'}")
        try:
            with session_scope() as s:
                if path is None:
                    old = s.get(Job, resume)
                    if old is None or old.kind != "read_paper":
                        raise ReadingRefused("no_such_reading")
                    job_id = go_on(s, old).id
                else:
                    files = [(p.name, p.read_bytes()) for p in (path, *supplement)]
                    manifest = {"papers": [{"main": 0, "attachments": [{"file": i} for i in range(1, len(files))]}]}
                    job_id = start(s, files, mode=mode, force=force, manifest=manifest)["jobs"][0]["id"]
        except ReadingRefused as e:
            typer.secho(f"   refused: {e.code}{' ' + json.dumps(e.detail, ensure_ascii=False) if e.detail else ''}", fg="red", err=True)
            raise typer.Exit(2) from None
        out = _read_now(job_id)
        if _state["json"]:
            typer.echo(json.dumps(out, ensure_ascii=False, indent=2))
        u = out.get("usage") or {}
        ok = out["status"] in ("done", "needs_review", "duplicate")
        failed += not ok
        if _state["json"]:
            continue
        if out["status"] == "duplicate":
            typer.echo(f"   already in the library: {out['work']['name']} ({out['work']['key']})")
        elif out["status"] == "invalid":
            typer.secho("   the export did not validate:", fg="red")
            typer.echo(out.get("errors"))
        elif ok:
            typer.echo(f"   ingested {out['work']['key']}")
            if out.get("review_items"):
                typer.echo(f"   {out['review_items']} point(s) to check: rhz queue --kind evidence_review")
        else:
            typer.secho(f"   {out['status']}: {out.get('error_code') or out.get('error')}", fg="red", err=True)
            typer.echo(f"   go on with: rhz read --resume {job_id}", err=True)
        typer.echo(f"   reading {job_id}: {u.get('calls', 0)} requests, tokens: {u.get('input', 0)} in / {u.get('output', 0)} out / {u.get('cache_read', 0)} cached")
    if failed:
        raise typer.Exit(1)


def _read_now(job_id: int) -> dict[str, Any]:
    """Run a queued reading here and say where it is; the running app may have taken it already."""
    import threading
    import time

    from . import jobs
    from .db.models import Job
    from .db.session import session_scope

    over = threading.Event()

    def follow() -> None:
        last = None
        while not over.wait(0.3):
            with session_scope(read_only=True) as s:
                step = (jobs.progress_of(s, job_id) or {}).get("step")
            if step and step != last:
                typer.echo(f"   {step}…", err=True)
                last = step

    t = threading.Thread(target=follow, daemon=True)
    t.start()
    try:
        jobs.run_job(job_id)
        while True:
            with session_scope(read_only=True) as s:
                j = s.get(Job, job_id)
                assert j is not None
                if j.status == "done":
                    return dict(j.result or {})
                if j.status == "failed":
                    return {"status": "failed", "error": (j.error or "").splitlines()[0][:300], "usage": (jobs.job_view(j).get("run") or {}).get("usage")}
            time.sleep(1.0)
    finally:
        over.set()
        t.join(2)


@settings_app.command("test-anthropic")
def settings_test_anthropic() -> None:
    """Send one tiny request with the stored key and the configured model and report what happened
    (exit code 1 when it failed)."""
    from .inference import anthropic_api
    from .secrets import get_secret

    out = anthropic_api.check(get_settings().anthropic_model, get_secret("anthropic_api_key"))
    typer.echo(json.dumps(out, indent=2, ensure_ascii=False))
    if not out["ok"]:
        raise typer.Exit(1)


@settings_app.command("show")
def settings_show() -> None:
    typer.echo(json.dumps(get_settings().model_dump(mode="json"), indent=2, ensure_ascii=False))


@settings_app.command("set")
def settings_set(key: str, value: str) -> None:
    """Set a setting, e.g. `rhz settings set language zh_CN` or `thresholds.merge_auto 0.92`.
    `rhz settings set <key> default` goes back to the built-in default."""
    _require_writable()
    try:
        parsed: Any = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    if value == "default":
        parsed = None
    from .config import Settings, Thresholds

    parts = key.split(".")
    known = {"thresholds": Thresholds.model_fields}
    if parts[0] not in Settings.model_fields or (len(parts) > 1 and parts[1] not in known.get(parts[0], {})):
        typer.secho(_("cli.unknown_setting", name=key, keys=", ".join(sorted(Settings.model_fields))), fg="red", err=True)
        raise typer.Exit(2)
    patch: dict[str, Any] = {}
    cur = patch
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = parsed
    from .client import HttpClient

    from .api.app import SettingsPatch

    c = _client(prefer_http=True)
    live = isinstance(c, HttpClient)
    try:
        if live and parts[0] in SettingsPatch.model_fields:
            c.patch_settings(patch)  # the running app writes it and uses it right away
        else:
            update_settings(patch)
            if live:
                typer.secho(_("cli.restart_app_for_setting", key=key), fg="yellow")
    except ValueError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"{key} = {parsed!r}")


@models_app.command("list")
def models_list() -> None:
    """The optional models: size, whether they are downloaded, and whether this program can run them."""
    from .ml.registry import catalogue, configured

    try:
        import onnxruntime
        import tokenizers

        runtime = {"ok": True, "onnxruntime": onnxruntime.__version__, "tokenizers": tokenizers.__version__}
    except Exception as e:  # noqa: BLE001 - not installed, or its libraries do not load
        runtime = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    rows = catalogue()
    if _out({"runtime": runtime, "models": rows, "configured": configured()}):
        return
    typer.echo(f"onnxruntime {runtime['onnxruntime']}, tokenizers {runtime['tokenizers']}" if runtime["ok"]
               else _("cli.download_hint"))
    used = set(configured().values())
    for r in rows:
        typer.echo(f"{'*' if r['key'] in used else ' '} {r['key']:<20} {r['kind']:<9} {int(str(r['bytes'])) // 1_000_000:>5} MB"
                   f"  {'downloaded' if r['downloaded'] else '-'}")


@models_app.command("download")
def models_download(name: str = typer.Argument(..., help="e5-small | bge-m3 | bge-reranker-v2-m3 | mdeberta")) -> None:
    """Download an optional model into the data directory (never bundled with the installer)."""
    from .ml.hf import MODELS, ModelFilesMissing, download
    from .ml.registry import missing_runtime

    if name not in MODELS:
        typer.secho(f"unknown model {name}; one of: {', '.join(MODELS)}", fg="red", err=True)
        raise typer.Exit(2)
    shown = -1

    def progress(done: int, total: int) -> None:
        nonlocal shown
        if (pct := done * 100 // max(total, 1)) != shown and sys.stderr.isatty():
            shown = pct
            typer.echo(f"\r{name}: {pct}% ({done // 1_000_000} / {total // 1_000_000} MB)", nl=done >= total, err=True)

    try:
        path = download(name, get_settings().models_dir, progress)
    except ModelFilesMissing as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(1)
    typer.echo(path)
    if missing_runtime():
        typer.echo(_("cli.download_hint"))


if __name__ == "__main__":  # pragma: no cover
    app()


def _readable_output() -> None:
    """Redirected output (files, pipes) is UTF-8 so Chinese text stays readable; a real console keeps its own
    encoding (and PYTHONIOENCODING is obeyed), and nothing ever crashes on a character the code page cannot
    show: on Windows, Python writes redirected text in the code page and stops at the first such character."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            keep = stream.isatty() or os.environ.get("PYTHONIOENCODING")
            try:
                stream.reconfigure(errors="backslashreplace", **({} if keep else {"encoding": "utf-8"}))
            except (ValueError, OSError):
                pass


def run() -> None:
    """Console entry point (`rhz`, rhz.exe): known user-facing failures print their message, not a
    traceback."""
    from .config import LibraryNotFound
    from .db.session import SchemaTooNew

    _readable_output()
    try:
        app(prog_name="rhz")
    except SchemaTooNew as e:
        typer.secho(str(e), fg="red", err=True)
        raise SystemExit(3) from None
    except LibraryNotFound as e:  # the desktop shell offers Retry / Use default on this exit code
        typer.secho(str(e), fg="red", err=True)
        raise SystemExit(4) from None
