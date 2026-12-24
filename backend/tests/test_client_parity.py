# SPDX-License-Identifier: Apache-2.0
"""The command line and the MCP server work through the running app or straight on the library: both ways
must take the same arguments and give the same answers."""

import copy
import inspect
import json

import pytest
from fastapi.testclient import TestClient
from reread_library import QUESTION, SEXES, fill, passage

from rhizome.api.app import create_app
from rhizome.client import Client, HttpClient, LocalClient, connect
from rhizome.services.snapshot import make_snapshot

METHODS = sorted(n for n, f in vars(Client).items() if inspect.isfunction(f) and not n.startswith("_"))
READING = ("concepts", "data", "decisions", "digest", "documents", "excerpt", "get", "get_by_key", "index_status", "neighbors", "queue", "recall",
           "recall_code", "recall_plan", "rediscover", "related", "search", "stats", "topic_assets", "topic_changes", "vocab")
LIBRARY_WIDE = {"digest", "stats"}  # they say when they were asked


@pytest.fixture()
def lib(session):
    works = fill(session)
    ids = {k: (w.id, w.key) for k, w in works.items()}
    session.commit()
    return ids


@pytest.fixture()
def http(lib, settings):
    app = create_app(settings, start_worker=False)
    c = HttpClient("http://testserver", app.state.token)
    c._c = TestClient(app, headers={"Authorization": f"Bearer {app.state.token}"})
    return c


@pytest.fixture()
def local(lib, settings):
    return LocalClient(settings)


@pytest.mark.parametrize("name", METHODS)
def test_both_take_the_same_arguments(name):
    want = [p for p in inspect.signature(getattr(Client, name)).parameters if p != "self"]
    for cls in (HttpClient, LocalClient):
        have = inspect.signature(getattr(cls, name)).parameters
        for p in want:
            assert p in have or any(x.kind is x.VAR_KEYWORD for x in have.values()), f"{cls.__name__}.{name} has no {p}"


def same(a, b) -> bool:
    return json.loads(json.dumps(a, default=str)) == json.loads(json.dumps(b, default=str))


def test_reading_gives_the_same_either_way(http, local, lib):
    one, key = lib["one"]
    chunk = passage(local.rediscover(QUESTION), SEXES)["chunk_key"]
    topic = next(h["id"] for h in local.search("wallabine", types="topic"))
    calls = {"concepts": (), "data": ("GSE1",), "decisions": (), "digest": (7,), "documents": (one,), "excerpt": (chunk, 1), "get": (one, False),
             "get_by_key": (key, False), "index_status": (), "neighbors": (one,), "queue": (), "recall": (QUESTION,), "recall_code": ("import scanpy",),
             "recall_plan": (QUESTION, None, "all"), "rediscover": (QUESTION, "wallabine"), "related": (one,), "search": ("tumour burden",), "stats": (),
             "topic_assets": (topic,), "topic_changes": (topic,), "vocab": ()}
    assert set(calls) == set(READING)
    for name, args in calls.items():
        a, b = getattr(http, name)(*args), getattr(local, name)(*args)
        if name in LIBRARY_WIDE:
            assert set(b) <= set(a), name
        elif name == "rediscover":
            assert a["plan_hash"] == b["plan_hash"] and same({**a, "created_at": 0}, {**b, "created_at": 0})
        else:
            if name == "topic_assets":
                assert set(a.pop("ai")) == {"enabled", "last_run"}  # for the button on the page; no part of the topic
            if name == "topic_changes":
                assert a.pop("since")[:16] == b.pop("since")[:16]  # the moment of the call
            assert same(a, b), name


def test_refusals_look_the_same(http, local, lib):
    p = local.rediscover(QUESTION)
    keys = [passage(p, SEXES)["chunk_key"]]
    altered = {**copy.deepcopy(p), "asked": "Something else"}
    for name, args in (("rediscover", ("",)), ("rediscover", ("x", "no such topic")), ("reread", (altered, keys, "m", 1, 1, 1)),
                       ("reread", (p, keys, "m", 1, 1, 1)), ("reindex", ("missing", "work:none")), ("get_by_key", ("work:none",)),
                       ("excerpt", ("0" * 40,)), ("documents", ("work:none",))):
        a, b = getattr(http, name)(*args), getattr(local, name)(*args)
        assert same(a, b), (name, a, b)


def test_a_snapshot_refuses_every_change(lib, settings, tmp_path):
    snap = make_snapshot(settings, tmp_path / "s" / "rhizome.db")
    c = connect(settings, snapshot=snap)
    writes = {"ingest": ("x",), "revoke": (1,), "attach": (lib["one"][1], [("a.md", b"# A")], "report"), "reindex": (), "resolve": (1, "skip"), "discover": (),
              "reread": ({}, ["x"], "m", 1, 1, 1), "decide": ("rename", {}), "apply_agent": (), "run_job": ("nightly",)}
    assert set(writes) | {"create_topic"} | set(READING) == set(METHODS)  # a new method has to say which one it is
    for name, args in writes.items():
        with pytest.raises(Exception, match="read-only"):
            getattr(c, name)(*args)
    with pytest.raises(Exception, match="read-only"):
        c.create_topic(name="x")
    for name in ("stats", "queue", "concepts"):
        getattr(c, name)()
