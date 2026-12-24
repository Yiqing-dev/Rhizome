# SPDX-License-Identifier: Apache-2.0
"""One client interface over the API, used by the CLI and the MCP server.

* HttpClient  - talks to a running Rhizome (desktop app / `rhz serve`) over REST.
* LocalClient - runs the same service functions in-process; used when no server is running and
                on remote machines against a read-only snapshot (no API reachable there).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import httpx

from . import __version__
from .config import Settings, get_settings


class Client(Protocol):
    def ingest(self, text: str, filename: str = "inline.yaml", pdf: bytes | None = None,
               repair: bool = False, replace: bool = False) -> dict[str, Any]: ...
    def decisions(self, limit: int = 50, offset: int = 0) -> dict[str, Any]: ...
    def revoke(self, decision_id: int) -> dict[str, Any]: ...
    def search(self, q: str, **filters: Any) -> list[dict[str, Any]]: ...
    def get(self, entity_id: int, touch: bool = True) -> dict[str, Any] | None: ...
    def get_by_key(self, key: str, touch: bool = True) -> dict[str, Any] | None: ...
    def related(self, entity_id: int) -> list[dict[str, Any]]: ...
    def neighbors(self, entity_id: int, hops: int = 1) -> dict[str, Any]: ...
    def recall(self, text: str, limit: int | None = None) -> list[dict[str, Any]]: ...
    def recall_plan(self, text: str, limit: int | None = None, scope: str = "assets") -> dict[str, Any]: ...
    def excerpt(self, chunk_key: str, around: int = 1) -> dict[str, Any] | None: ...
    def documents(self, work: str | int) -> dict[str, Any] | None: ...
    def attach(self, work: str | int, files: list[tuple[str, bytes]], role: str = "supplement",
               doc: str | None = None) -> dict[str, Any]: ...
    def reindex(self, scope: str = "missing", work: str | int | None = None, wait: bool = True) -> dict[str, Any]: ...
    def index_status(self) -> dict[str, Any]: ...
    def recall_code(self, source: str, limit: int | None = None) -> dict[str, Any]: ...
    def data(self, accession: str) -> dict[str, Any] | None: ...
    def queue(self, kind: str | None = None, limit: int = 20, offset: int = 0) -> dict[str, Any]: ...
    def resolve(self, item_id: int, action: str, note: str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def concepts(self) -> dict[str, Any]: ...
    def discover(self, kind: str = "concepts", full: bool = False, ask: bool = False, wait: bool = True) -> dict[str, Any]: ...
    def rediscover(self, query: str = "", topic: str | None = None, within: bool = False, works: list[str] | None = None,
                   limit: int = 30) -> dict[str, Any]: ...
    def reread(self, plan: dict[str, Any], chunks: list[str], model: str, max_papers: int, max_chunks: int, max_calls: int,
               again: str | None = None, resend: bool = False, wait: bool = True) -> dict[str, Any]: ...
    def decide(self, op: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def digest(self, days: int = 7) -> dict[str, Any]: ...
    def topic_assets(self, topic_id: int, role: str | None = None) -> dict[str, Any] | None: ...
    def topic_changes(self, topic_id: int, days: int = 30) -> dict[str, Any] | None: ...
    def apply_agent(self, min_confidence: float = 0.8) -> dict[str, Any]: ...
    def create_topic(self, **body: Any) -> dict[str, Any]: ...
    def stats(self) -> dict[str, Any]: ...
    def vocab(self) -> str: ...
    def run_job(self, kind: str, payload: dict[str, Any] | None = None, wait: bool = True) -> dict[str, Any]: ...


class HttpClient:
    def __init__(self, base_url: str, token: str, timeout: float = 60.0):
        self._c = httpx.Client(base_url=base_url, timeout=timeout, headers={"Authorization": f"Bearer {token}"})

    def _get(self, path: str, **params: Any) -> Any:
        r = self._c.get(path, params={k: v for k, v in params.items() if v is not None})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, body: dict[str, Any]) -> Any:
        r = self._c.post(path, json=body)
        if r.status_code in (404, 422):  # the same shape LocalClient returns for these
            return {"ok": False, "error": r.json().get("detail")}
        r.raise_for_status()
        return r.json()

    def ingest(self, text, filename="inline.yaml", pdf=None, repair=False, replace=False):
        if pdf is not None:
            files = {"file": (filename, text.encode("utf-8"), "application/yaml"),
                     "pdf": (Path(filename).with_suffix(".pdf").name, pdf, "application/pdf")}
            r = self._c.post("/ingest", files=files, data={"repair": str(repair).lower(), "replace": str(replace).lower()})
        else:
            r = self._c.post("/ingest", json={"text": text, "filename": filename, "repair": repair, "replace": replace})
        if r.status_code == 422:
            return r.json()["detail"]
        r.raise_for_status()
        return r.json()

    def search(self, q, **filters):
        if filters.get("limit"):
            filters["limit"] = min(int(filters["limit"]), MAX_LIMIT)
        return self._get("/search", q=q, **filters)["results"]

    def get(self, entity_id, touch=True):
        return self._get(f"/entity/{entity_id}", **({} if touch else {"touch": "false"}))

    def get_by_key(self, key, touch=True):
        return self._get("/entity/by-key", key=key, **({} if touch else {"touch": "false"}))

    def related(self, entity_id):
        r = self._get(f"/entity/{entity_id}/related")
        return r["related"] if r else []

    def neighbors(self, entity_id, hops=1):
        return self._get(f"/entity/{entity_id}/neighbors", hops=hops)

    def recall(self, text, limit=None):
        return self.recall_plan(text, limit)["results"]

    def recall_plan(self, text, limit=None, scope="assets"):
        # a server older than 0.1.22 searches the text as one question and names none
        return {"questions": [], **self._post("/recall", {"text": text, "limit": limit, **({} if scope == "assets" else {"scope": scope})})}

    def excerpt(self, chunk_key, around=1):
        return self._get(f"/chunks/{chunk_key}", around=around)

    def _work_id(self, work):
        if isinstance(work, int) or str(work).isdigit():
            return int(work)
        card = self.get_by_key(work, touch=False)
        return card["id"] if card else None

    def documents(self, work):
        i = self._work_id(work)
        return self._get(f"/entity/{i}/documents") if i is not None else None

    def attach(self, work, files, role="supplement", doc=None):
        i = self._work_id(work)
        if i is None:
            return {"ok": False, "error": {"code": "no_paper"}}
        r = self._c.post(f"/entity/{i}/documents", files=[("files", (name, data)) for name, data in files],
                         data={"role": role, **({"doc": doc} if doc else {})})
        if r.status_code in (404, 409, 422):
            return {"ok": False, "error": r.json().get("detail")}
        r.raise_for_status()
        return r.json()

    def reindex(self, scope="missing", work=None, wait=True):
        i = self._work_id(work) if work is not None else None
        if work is not None and i is None:
            return {"ok": False, "error": {"code": "no_paper"}}
        j = self._post("/index/rebuild", {"scope": scope, "work_id": i})
        return self._follow(j) if wait and "id" in j else j

    def index_status(self):
        return self._get("/index/status")

    def recall_code(self, source, limit=None):
        return self._post("/recall/code", {"text": source, "limit": limit})

    def data(self, accession):
        return self._get(f"/data/{accession}")

    def queue(self, kind=None, limit=20, offset=0):
        return self._get("/review", kind=kind, limit=limit, offset=offset)

    def resolve(self, item_id, action, note=None, data=None):
        return self._post(f"/review/{item_id}", {"action": action, "note": note, **({"data": data} if data else {})})

    def concepts(self):
        return self._get("/concepts")

    def discover(self, kind="concepts", full=False, ask=False, wait=True):
        j = self._post("/discovery", {"kind": kind, "full": full, "ask": ask})
        return self._follow(j) if wait and "id" in j else j

    def _asked(self, path, body):
        r = self._c.post(path, json=body, timeout=300.0)
        if r.status_code in (404, 409, 422):
            return {"ok": False, "error": r.json().get("detail")}
        r.raise_for_status()
        return r.json()

    def rediscover(self, query="", topic=None, within=False, works=None, limit=30):
        return self._asked("/rediscover", {"query": query, "topic": topic, "within": within, "works": works, "limit": limit})

    def reread(self, plan, chunks, model, max_papers, max_chunks, max_calls, again=None, resend=False, wait=True):
        out = self._asked("/reread", {"plan": plan, "chunks": chunks, "model": model, "max_papers": max_papers, "max_chunks": max_chunks,
                                      "max_calls": max_calls, "again": again, "resend": resend})
        if wait and out.get("jobs"):
            out["jobs"] = [self._follow(j) for j in out["jobs"]]
        return out

    def decide(self, op, payload):
        return self._post("/decision", {"op": op, "payload": payload})

    def decisions(self, limit=50, offset=0):
        return self._get("/decisions", limit=limit, offset=offset)

    def revoke(self, decision_id):
        r = self._c.delete(f"/decision/{decision_id}")
        if r.status_code == 404:
            return {"ok": False, "error": "not found"}
        r.raise_for_status()
        return r.json()

    def digest(self, days=7):
        return self._get("/digest", days=days)

    def topic_assets(self, topic_id, role=None):
        return self._get(f"/topic/{topic_id}/assets", role=role)

    def topic_changes(self, topic_id, days=30):
        from datetime import datetime, timedelta

        since = (datetime.utcnow() - timedelta(days=days)).isoformat()
        return self._get(f"/topic/{topic_id}/changes", since=since)

    def set_secret(self, name, value):
        return self._post("/settings/secret", {"name": name, "value": value})

    def apply_agent(self, min_confidence=0.8):
        return self._post("/review/agent/apply", {"min_confidence": min_confidence})

    def create_topic(self, **body):
        return self._post("/topic", body)

    def stats(self):
        return self._get("/stats")

    def vocab(self):
        r = self._c.get("/vocab")
        r.raise_for_status()
        return r.text

    def run_job(self, kind, payload=None, wait=True, poll=1.0):
        """Queue on the running app's worker (never a second writer next to it) and follow it."""
        j = self._post("/jobs", {"kind": kind, "payload": payload or {}})
        return self._follow(j, poll) if wait else j

    def _follow(self, j, poll=1.0):
        """Until the job is done, and the ones it handed the rest of its work to."""
        import time

        while True:
            while j.get("status") in ("queued", "running"):
                time.sleep(poll)
                j = self._get(f"/jobs/{j['id']}")
            after = (j.get("result") or {}).get("next_job")
            if not after:
                return j
            j = self._get(f"/jobs/{after}")

    def patch_settings(self, patch):
        r = self._c.patch("/settings", json=patch)
        if r.status_code == 422:
            raise ValueError(r.json().get("detail"))
        r.raise_for_status()
        return r.json()


MAX_LIMIT = 100  # result page cap shared by the API (Query le=) and the in-process client


class NoLibrary(FileNotFoundError):
    """A read-only command found no library (and must not create an empty one)."""


class LocalClient:
    def __init__(self, settings: Settings | None = None, read_only: bool = False, create: bool = True):
        from .config import set_settings
        from .db.session import init_db

        if settings is not None:
            set_settings(settings)
        self.read_only = read_only
        st = get_settings()
        if not create and st.db_url.startswith("sqlite:///") and not Path(st.db_url[len("sqlite:///"):]).is_file():
            from .i18n import _

            raise NoLibrary(_("cli.no_library", path=st.db_url[len("sqlite:///"):]))
        if not read_only:
            st.ensure_dirs()
            init_db()

    def _s(self):
        from .db.session import session_scope

        return session_scope(read_only=self.read_only)

    def _rw(self) -> None:
        if self.read_only:
            from .i18n import _

            raise PermissionError(_("cli.read_only"))

    def ingest(self, text, filename="inline.yaml", pdf=None, repair=False, replace=False):
        self._rw()
        from .pipeline.ingest import ingest_text

        with self._s() as s:
            out = ingest_text(s, text, filename, pdf, repair=repair, replace=replace).to_dict()
        if out.get("rebuild_job"):
            from . import jobs

            jobs.run_job(out["rebuild_job"])
        return out

    def search(self, q, **filters):
        from .services.search import DEFAULT_TYPES, Filters, search

        types = filters.pop("types", None)
        limit = min(int(filters.pop("limit", 20) or 20), MAX_LIMIT)  # the API's cap
        offset = filters.pop("offset", 0)
        f = Filters(types=tuple(types.split(",")) if isinstance(types, str) else (tuple(types) if types else DEFAULT_TYPES),
                    **{k: v for k, v in filters.items() if v is not None})
        with self._s() as s:
            return search(s, q, f, limit=limit, offset=offset)

    def get(self, entity_id, touch=True):
        from .services.views import entity_card

        with self._s() as s:
            return entity_card(s, entity_id, touch_access=touch and not self.read_only)

    def get_by_key(self, key, touch=True):
        from .pipeline.graph import Graph
        from .services.views import entity_card

        with self._s() as s:
            e = Graph(s).resolve_ref(key)
            return entity_card(s, e.id, touch_access=touch and not self.read_only) if e else None

    def related(self, entity_id):
        from .db.models import Entity
        from .pipeline.graph import entity_text
        from .services.recall import recall, related_to_work

        with self._s() as s:
            e = s.get(Entity, entity_id)
            if e is None:
                return []
            if e.type == "work":
                return related_to_work(s, entity_id)
            return [h for h in recall(s, entity_text(e), limit=8, min_relevance=0.0) if h["id"] != e.id]

    def neighbors(self, entity_id, hops=1):
        from .services.views import neighbors

        with self._s() as s:
            return neighbors(s, entity_id, hops=hops)

    def recall(self, text, limit=None):
        return self.recall_plan(text, limit)["results"]

    def recall_plan(self, text, limit=None, scope="assets"):
        from .services.recall import recall_plan

        with self._s() as s:
            return recall_plan(s, text, limit, scope)

    def excerpt(self, chunk_key, around=1):
        from .services.document_search import excerpt

        with self._s() as s:
            return excerpt(s, chunk_key, around)

    @staticmethod
    def _work(s, work):
        from .pipeline.graph import Graph

        g = Graph(s)
        e = g.by_id(int(work)) if isinstance(work, int) or str(work).isdigit() else g.resolve_ref(work)
        return e if e is not None and e.type == "work" and e.status != "rejected" else None

    def documents(self, work):
        from .services.documents import documents_of

        with self._s() as s:
            e = self._work(s, work)
            return {"documents": documents_of(s, e.key)} if e is not None else None

    def attach(self, work, files, role="supplement", doc=None):
        self._rw()
        from .services.documents import DocumentError, attach_files, documents_of, index_all

        with self._s() as s:
            e = self._work(s, work)
            if e is None:
                return {"ok": False, "error": {"code": "no_paper"}}
            try:
                made = attach_files(s, e, files, role, doc)
            except DocumentError as err:
                s.rollback()
                return {"ok": False, "error": {"code": err.code, "file": err.file}}
            s.commit()
            index_all(s, only=made)
            return {"ok": True, "documents": documents_of(s, e.key), "attached": made, "job": None}

    def reindex(self, scope="missing", work=None, wait=True):
        key = None
        if work is not None:
            with self._s() as s:
                e = self._work(s, work)
                if e is None:
                    return {"ok": False, "error": {"code": "no_paper"}}
                key = e.key
        return self.run_job("index_documents", {"scope": scope, **({"work": key} if key else {})}, wait=wait)

    def index_status(self):
        from .services.evidence_search import status

        with self._s() as s:
            return status(s)

    def recall_code(self, source, limit=None):
        from .services.recall import context_from_code, recall_plan

        ctx = context_from_code(source)
        with self._s() as s:
            return {"context": ctx, **recall_plan(s, ctx, limit)}

    def data(self, accession):
        from .services.datasets import dataset_info

        with self._s() as s:
            return dataset_info(s, accession)

    def queue(self, kind=None, limit=20, offset=0):
        from .services.review import list_items

        with self._s() as s:
            return list_items(s, kind, limit, offset)

    def apply_agent(self, min_confidence=0.8):
        self._rw()
        from .services.review import apply_agent

        with self._s() as s:
            return apply_agent(s, min_confidence)

    def concepts(self):
        from .services.concepts import overview

        with self._s() as s:
            return overview(s)

    def discover(self, kind="concepts", full=False, ask=False, wait=True):
        if kind == "relations" and ask:
            return self.run_job("judge_relations", {}, wait=wait)
        return self.run_job(f"discover_{kind}", {k: v for k, v in (("full", full), ("ask", ask)) if v}, wait=wait)

    def rediscover(self, query="", topic=None, within=False, works=None, limit=30):
        from .services.rediscover import PlanRefused, plan

        try:
            with self._s() as s:
                return plan(s, query, topic=topic, within=within, works=works, limit=limit)
        except PlanRefused as e:
            return {"ok": False, "error": {"code": e.code, **e.detail}}

    def reread(self, plan, chunks, model, max_papers, max_chunks, max_calls, again=None, resend=False, wait=True):
        self._rw()
        from .inference.reread import start
        from .services.rediscover import PlanRefused

        try:
            with self._s() as s:
                out = start(s, plan, chunks=chunks, model=model, max_papers=max_papers, max_chunks=max_chunks, max_calls=max_calls, again=again,
                            resend=resend)
        except PlanRefused as e:
            return {"ok": False, "error": {"code": e.code, **e.detail}}
        if wait:
            out["jobs"] = [self._run(j["id"]) for j in out["jobs"]]
        return out

    def resolve(self, item_id, action, note=None, data=None):
        self._rw()
        from .services.review import resolve

        try:
            with self._s() as s:
                return resolve(s, item_id, action, note, data)
        except LookupError:  # the API's 404 / 422 shapes, so MCP tools behave the same either way
            from .i18n import _

            return {"ok": False, "error": _("api.not_found")}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    def decide(self, op, payload):
        self._rw()
        from .pipeline import decisions
        from .pipeline.graph import Graph
        from .services import concepts

        try:
            with self._s() as s:
                d = decisions.record(Graph(s), op, payload)
                concepts.follow_decision(s, d)
                job = None
                if op in decisions.NEEDS_REBUILD:
                    from . import jobs

                    job = jobs.enqueue(s, "rebuild", {}).id
                out = {"id": d.id, "op": d.op, "rebuild_job": job}
        except decisions.DecisionError as e:  # same shape as the API's 422
            return {"ok": False, "error": str(e)}
        if job:
            from . import jobs

            jobs.run_job(job)
        return out

    def decisions(self, limit=50, offset=0):
        from .services.views import decision_list

        with self._s() as s:
            return decision_list(s, limit, offset)

    def revoke(self, decision_id):
        self._rw()
        from . import jobs
        from .pipeline import decisions
        from .pipeline.graph import Graph

        with self._s() as s:
            try:
                changed = decisions.revoke(Graph(s), decision_id)
            except decisions.DecisionError:
                return {"ok": False, "error": "not found"}
            job = jobs.enqueue(s, "rebuild", {}).id if changed else None
        if job:
            jobs.run_job(job)
        return {"revoked": decision_id, "changed": changed, "rebuild_job": job}

    def digest(self, days=7):
        from .services.synthesis import weekly_digest

        with self._s() as s:
            return weekly_digest(s, days)

    def topic_assets(self, topic_id, role=None):
        from .services.views import topic_assets

        with self._s() as s:
            return topic_assets(s, topic_id, role)

    def topic_changes(self, topic_id, days=30):
        from datetime import datetime, timedelta

        from .db.models import Entity
        from .services.views import topic_changes

        with self._s() as s:
            if s.get(Entity, topic_id) is None:
                return None
            return topic_changes(s, topic_id, datetime.utcnow() - timedelta(days=days))

    def create_topic(self, **body):
        self._rw()
        from . import jobs
        from .pipeline import decisions
        from .pipeline.canonicalize import free_key
        from .pipeline.graph import Graph

        retro = body.pop("retro_tag", True)
        k = body.pop("k", None)
        with self._s() as s:
            g = Graph(s)
            d = decisions.record(g, "create_topic", body)
            t = g.by_alias("topic", body["name"]) or g.by_key(free_key("topic", body["name"]))
            job = jobs.enqueue(s, "retro_tag", {"topic": t.key, "k": k}) if retro else None
            out = {"topic_id": t.id, "key": t.key, "decision_id": d.id, "job_id": job.id if job else None}
        if retro:
            jobs.run_job(out["job_id"])
        return out

    def stats(self):
        from .services.views import home_stats

        with self._s() as s:
            return home_stats(s)

    def vocab(self):
        from .services.vocab import export_vocab

        with self._s() as s:
            return export_vocab(s)

    def run_job(self, kind, payload=None, wait=True):
        self._rw()
        from . import jobs

        with self._s() as s:
            jid = jobs.enqueue(s, kind, payload).id
        return self._run(jid, wait)

    def _run(self, jid, wait=True):
        from . import jobs
        from .db.models import Job

        while wait:
            j = jobs.run_job(jid)
            after = (j.result or {}).get("next_job") if j is not None else None
            if not after:
                break
            jid = after
        with self._s() as s:
            return jobs.job_view(s.get(Job, jid))


def connect(settings: Settings | None = None, snapshot: Path | None = None, prefer_http: bool = True,
            create: bool = True) -> Client:
    """HTTP if a server is up, else in-process. ``snapshot`` forces read-only local mode on that
    file, keeping the user's own settings (language, thresholds, models) and following the model the
    snapshot was indexed with. ``create=False`` (read commands): no library means an error, not a new
    empty one."""
    if snapshot is not None:
        from .config import snapshot_settings
        from .services.snapshot import snapshot_meta

        from .ml.registry import embedder_setting_for

        st = snapshot_settings(snapshot)
        key = embedder_setting_for(snapshot_meta(snapshot).get("index_model"))
        if key and key != st.embedder:
            st = st.with_embedder(key)
        return LocalClient(st, read_only=True, create=False)
    st = settings or get_settings()
    if prefer_http:
        from .config import token_path

        from .system import running_server_url

        tp = token_path(st)
        if tp.exists():
            token = tp.read_text("utf-8-sig").strip()
            marker = running_server_url()
            # the default port is tried only when nothing better is known (an explicit api_url,
            # or a live marker): a stranger's server on :8765 must not be mistaken for the app
            bases = [marker] if marker else [st.base_url]
            if st.api_url:
                bases.insert(0, st.base_url)
            for base in dict.fromkeys(filter(None, bases)):
                try:
                    r = httpx.get(base + "/health", timeout=2.0, headers={"Authorization": f"Bearer {token}"})
                    h = r.json() if r.status_code == 200 else {}
                    if h.get("app") != "rhizome" or h.get("read_only"):
                        continue
                    if h.get("version") and h["version"] != __version__:
                        _version_warning(h["version"])
                    return HttpClient(base, token)
                except (httpx.HTTPError, ValueError):
                    continue
    return LocalClient(st, create=create)


_warned_versions: set[str] = set()


def _version_warning(server: str) -> None:
    if server in _warned_versions:
        return
    _warned_versions.add(server)
    import logging
    import sys

    from .i18n import _

    msg = _("cli.version_mismatch", server=server, client=__version__)
    logging.getLogger(__name__).warning(msg)
    print(msg, file=sys.stderr)
