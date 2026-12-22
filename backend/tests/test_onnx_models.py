# SPDX-License-Identifier: Apache-2.0
"""The optional models: download (pinned, resumable, verified), ONNX inference on tiny models built
here, and what the app does with them. No test needs the network or the real files."""

import hashlib
import http.server
import json
import threading

import numpy as np
import pytest
from fastapi.testclient import TestClient

from rhizome.ml import hf, registry

onnx = pytest.importorskip("onnx")
pytest.importorskip("onnxruntime")

WORDS = ["[UNK]", "[CLS]", "[SEP]", "query", ":", "root", "growth", "rises", "falls", "leaf"]


def tiny_tokenizer() -> bytes:
    from tokenizers import Tokenizer, models, pre_tokenizers, processors

    t = Tokenizer(models.WordLevel({w: i for i, w in enumerate(WORDS)}, unk_token="[UNK]"))
    t.pre_tokenizer = pre_tokenizers.Whitespace()
    t.post_processor = processors.TemplateProcessing(
        single="[CLS] $A [SEP]", pair="[CLS] $A [SEP] $B:1 [SEP]:1", special_tokens=[("[CLS]", 1), ("[SEP]", 2)])
    return t.to_str().encode()


def tiny_model(kind: str) -> bytes:
    """embedder: (1, tokens, 4) token vectors; reranker: (1, 1) logit; nli: (1, 3) logits."""
    from onnx import TensorProto, helper, numpy_helper

    rng = np.random.default_rng(0)
    width = {"embedder": 4, "reranker": 1, "nli": 3}[kind]
    table = numpy_helper.from_array(rng.normal(size=(len(WORDS), width)).astype(np.float32), "table")
    nodes = [helper.make_node("Gather", ["table", "input_ids"], ["tokens"])]
    if kind != "embedder":
        nodes.append(helper.make_node("ReduceMean", ["tokens"], ["out"], axes=[1], keepdims=0))
    inputs = [helper.make_tensor_value_info(n, TensorProto.INT64, ["b", "n"]) for n in ("input_ids", "attention_mask")]
    out = helper.make_tensor_value_info("tokens" if kind == "embedder" else "out", TensorProto.FLOAT, None)
    model = helper.make_model(helper.make_graph(nodes, kind, inputs, [out], [table]),
                              opset_imports=[helper.make_opsetid("", 13)], ir_version=8)
    return model.SerializeToString()


def spec_for(kind: str, **kw) -> tuple[hf.ModelSpec, dict[str, bytes]]:
    files = {"onnx/model.onnx": tiny_model(kind), "tokenizer.json": tiny_tokenizer()}
    pinned = tuple(hf.ModelFile(p, len(b), hashlib.sha256(b).hexdigest()) for p, b in files.items())
    return hf.ModelSpec(kind, f"test/{kind}", "a" * 40, pinned, max_tokens=8, **kw), files


@pytest.fixture()
def tiny(monkeypatch):
    """The real settings names, backed by tiny models: {repo: {path: bytes}}."""
    served, specs = {}, {}
    for key, kind, kw in (("e5-small", "embedder", {"pooling": "mean", "prefix": "query: "}),
                          ("bge-m3", "embedder", {"pooling": "cls"}), ("bge-reranker-v2-m3", "reranker", {}),
                          ("mdeberta", "nli", {})):
        specs[key], files = spec_for(kind, **kw)
        specs[key] = hf.ModelSpec(**{**specs[key].__dict__, "repo": f"test/{key}"})
        served[f"test/{key}"] = files
    monkeypatch.setattr(hf, "MODELS", specs)
    registry.reset_models()
    yield served
    registry.reset_models()


@pytest.fixture()
def hub(tiny, monkeypatch):
    """A hub on localhost that serves the tiny files, with byte ranges."""
    log = []

    class H(http.server.BaseHTTPRequestHandler):
        cut = 0  # close the connection after this many bytes, once

        def do_GET(self):
            repo, path = self.path[1:].split("/resolve/" + "a" * 40 + "/")
            body, start = tiny[repo][path], 0
            rng = self.headers.get("Range")
            log.append((path, rng, self.headers.get("User-Agent")))
            if rng:
                start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206 if rng else 200)
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            if H.cut:
                part, H.cut = body[start:start + H.cut], 0
                self.wfile.write(part)
                self.wfile.flush()
                self.connection.close()
                return
            self.wfile.write(body[start:])

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("HF_ENDPOINT", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    H.log = log
    yield H
    srv.shutdown()


@pytest.fixture()
def online(settings, monkeypatch):
    from rhizome.config import set_settings

    monkeypatch.setenv("RHIZOME_OFFLINE", "0")  # settings are read again after a change

    st = settings.model_copy(update={"offline": False, "contact_email": "someone@example.test"})
    set_settings(st)
    return st


def put_files(served, models_dir, *keys) -> None:
    for key in keys:
        for path, body in served[f"test/{key}"].items():
            p = hf.model_dir(key, models_dir) / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(body)


# ---- the catalogue and the downloader ----------------------------------------------------------

def test_the_catalogue_is_pinned_and_matches_the_settings():
    from typing import get_args

    from rhizome.config import Settings

    for key, m in hf.MODELS.items():
        assert len(m.revision) == 40 and all(len(f.sha256) == 64 and f.size > 0 for f in m.files)
        assert m.files[0].path.endswith(".onnx") and m.files[-1].path == "tokenizer.json"
        assert key in get_args(Settings.model_fields[m.kind].annotation)
        assert len(hf.versioned_name(key, m.revision)) <= 64  # the column's width


def test_download_resumes_verifies_and_reports(hub, online):
    seen = []
    hub.cut = 100  # the connection drops inside the first file
    folder = hf.download("e5-small", online.models_dir, lambda done, total: seen.append((done, total)))
    assert hf.is_downloaded("e5-small", online.models_dir) and folder.name == "a" * 40
    assert [r for _, r, _ in hub.log[:2]] == [None, "bytes=100-"]  # picked up where it stopped
    assert seen[-1][0] == seen[-1][1] == hf.MODELS["e5-small"].size
    assert not any("example.test" in ua for *_, ua in hub.log)  # the contact address stays home
    n = len(hub.log)
    hf.download("e5-small", online.models_dir)
    assert len(hub.log) == n  # nothing left to fetch


def test_a_file_that_does_not_match_is_refused(hub, tiny, online):
    good = tiny["test/e5-small"]["tokenizer.json"]
    tiny["test/e5-small"]["tokenizer.json"] = b"x" * len(good)
    with pytest.raises(hf.ModelFilesMissing, match="checksum"):
        hf.download("e5-small", online.models_dir)
    assert not hf.is_downloaded("e5-small", online.models_dir)
    tiny["test/e5-small"]["tokenizer.json"] = good
    hf.download("e5-small", online.models_dir)  # the bad copy was dropped, so a retry works


def test_nothing_is_downloaded_offline(hub, settings):
    with pytest.raises(hf.ModelFilesMissing):
        hf.download("e5-small", settings.models_dir)
    assert hub.log == []


# ---- inference ---------------------------------------------------------------------------------

def test_vectors_do_not_depend_on_the_batch(tiny, settings):
    put_files(tiny, settings.models_dir, "e5-small", "bge-m3")
    for key in ("e5-small", "bge-m3"):
        m = hf.OnnxEmbedder(key, settings.models_dir)
        texts = ["root growth rises", "leaf", "root " * 50]
        v = m.embed(texts)
        assert v.shape == (3, 4) and np.allclose(np.linalg.norm(v, axis=1), 1)
        assert all((m.embed([t])[0] == row).all() for t, row in zip(texts, v))
        assert m.embed([]).shape == (0, 4)


def test_pooling_and_prefix(tiny, settings):
    put_files(tiny, settings.models_dir, "e5-small", "bge-m3")
    table = onnx.numpy_helper.to_array(onnx.load_from_string(tiny["test/e5-small"]["onnx/model.onnx"]).graph.initializer[0])
    ids = [WORDS.index(w) for w in ("[CLS]", "query", ":", "root", "[SEP]")]
    mean = table[ids].mean(axis=0)
    assert np.allclose(hf.OnnxEmbedder("e5-small", settings.models_dir).embed(["root"])[0], mean / np.linalg.norm(mean))
    cls = table[1]
    assert np.allclose(hf.OnnxEmbedder("bge-m3", settings.models_dir).embed(["root"])[0], cls / np.linalg.norm(cls))


def test_reranker_and_nli_outputs(tiny, settings):
    put_files(tiny, settings.models_dir, "bge-reranker-v2-m3", "mdeberta")
    rr = hf.OnnxReranker("bge-reranker-v2-m3", settings.models_dir)
    a = rr.score("root", ["leaf", "growth", "leaf"])
    assert a[0] == a[2] != a[1] and all(0 <= x <= 1 for x in a)
    rr._forward = None  # the second time nothing is computed
    assert rr.score("root", ["growth", "leaf"]) == [a[1], a[0]]
    p = hf.OnnxNli("mdeberta", settings.models_dir).probs([("root", "leaf"), ("leaf", "root growth")])
    assert p.shape == (2, 3) and np.allclose(p.sum(axis=1), 1)
    assert hf.OnnxNli("mdeberta", settings.models_dir).probs([]).shape == (0, 3)


def test_a_damaged_model_is_a_message_not_a_traceback(tiny, settings):
    from rhizome.config import set_settings
    from rhizome.ml import ModelUnavailable, get_embedder, model_problems

    set_settings(settings.with_embedder("e5-small"))
    assert model_problems() == [{"kind": "embedder", "model": "e5-small", "missing": "files"}]
    with pytest.raises(ModelUnavailable, match="rhz models download e5-small"):
        get_embedder()
    put_files(tiny, settings.models_dir, "e5-small")
    f = hf.model_dir("e5-small", settings.models_dir) / "onnx/model.onnx"
    f.write_bytes(b"\0" * f.stat().st_size)
    with pytest.raises(ModelUnavailable, match="could not be loaded"):
        get_embedder()


# ---- the app -----------------------------------------------------------------------------------

@pytest.fixture()
def client(online):
    from rhizome.api.app import create_app

    app = create_app(online, start_worker=False)
    c = TestClient(app)
    c.headers["Authorization"] = f"Bearer {app.state.token}"
    return c


def test_choosing_a_model_downloads_then_switches_then_rebuilds(library, hub, client):
    from rhizome import jobs
    from rhizome.config import get_settings
    from rhizome.db.session import session_scope
    from rhizome.pipeline.graph import index_model

    r = client.patch("/settings", json={"embedder": "e5-small", "theme": "dark"}).json()
    assert r["model_job"] and r["rebuild_job"] is None
    assert r["embedder"] == "hashing" and r["theme"] == "dark"  # the library keeps working meanwhile
    assert jobs.run_next() is None  # the queue does not wait for a download
    done = jobs.job_view(jobs.run_job(r["model_job"]))
    assert done["status"] == "done" and done["result"]["applied"] == {"embedder": "e5-small"}
    assert get_settings().embedder == "e5-small" and done["result"]["rebuild_job"]
    assert {m["key"]: m["downloaded"] for m in client.get("/system").json()["models"]}["e5-small"]
    assert jobs.run_job(done["result"]["rebuild_job"]).status == "done"
    with session_scope() as s:
        assert index_model(s) == "e5-small@aaaaaaa"
    assert client.get("/search", params={"q": "root"}).status_code == 200
    # files are here now: switching back and forth needs no download
    assert client.patch("/settings", json={"embedder": "hashing"}).json()["rebuild_job"]
    assert client.patch("/settings", json={"embedder": "e5-small"}).json()["model_job"] is None


def test_a_newer_choice_cancels_the_download(hub, client):
    from rhizome import jobs
    from rhizome.config import get_settings

    job = client.patch("/settings", json={"nli": "mdeberta"}).json()["model_job"]
    assert client.patch("/settings", json={"nli": "none"}).json()["model_job"] is None
    assert jobs.run_job(job).result == {"applied": {}, "rebuild_job": None}
    assert hub.log == [] and get_settings().nli == "none"


def test_an_invalid_patch_starts_nothing(hub, client):
    assert client.patch("/settings", json={"nli": "mdeberta", "embedder": "nonsense"}).status_code == 422
    assert client.get("/jobs", params={"active": True}).json()["jobs"] == []


def test_offline_mode_refuses_the_download_at_once(tiny, settings):
    from rhizome.api.app import create_app

    app = create_app(settings, start_worker=False)
    r = TestClient(app).patch("/settings", json={"embedder": "e5-small"},
                              headers={"Authorization": f"Bearer {app.state.token}"})
    assert r.status_code == 422 and "e5-small" in r.json()["detail"]


def test_a_failed_download_leaves_the_setting_alone(hub, client, tiny, monkeypatch):
    from rhizome import jobs
    from rhizome.config import get_settings

    monkeypatch.setattr(hf, "_ATTEMPTS", 1)
    tiny["test/e5-small"]["tokenizer.json"] = b"broken"
    job = client.patch("/settings", json={"embedder": "e5-small"}).json()["model_job"]
    assert jobs.run_job(job).status == "failed" and get_settings().embedder == "hashing"


def test_a_rebuild_does_not_compute_the_same_pairs_twice(tiny, library, session, settings, monkeypatch):
    from sqlalchemy import func, select

    from rhizome.config import get_settings, set_settings
    from rhizome.db.models import VectorCache
    from rhizome.pipeline.rebuild import rebuild

    put_files(tiny, settings.models_dir, "e5-small", "bge-reranker-v2-m3", "mdeberta")
    (settings.data_dir / "settings.json").write_text(json.dumps(
        {"embedder": "e5-small", "reranker": "bge-reranker-v2-m3", "nli": "mdeberta"}), "utf-8")
    set_settings(get_settings().model_copy(update={"reranker": "bge-reranker-v2-m3", "nli": "mdeberta"}))
    session.commit()
    steps = []
    rebuild(session, backup=False, progress=lambda *a: steps.append(a))
    session.commit()
    assert {s for s, *_ in steps} == {"vectors", "pairs", "graph"} and all(done <= total for _, done, total in steps)
    rows = dict(session.execute(select(VectorCache.model, func.count()).group_by(VectorCache.model)).all())
    assert set(rows) == {"e5-small@aaaaaaa", "bge-reranker-v2-m3@aaaaaaa", "mdeberta@aaaaaaa"}

    asked = []
    for cls in (hf.OnnxReranker, hf.OnnxNli, hf.OnnxEmbedder):
        real = cls._forward
        monkeypatch.setattr(cls, "_forward", lambda self, t, real=real: asked.append(t) or real(self, t))
    rebuild(session, backup=False)
    assert [t for batch in asked for t in batch] == ["query: dimension"]  # loading asks for the width only
