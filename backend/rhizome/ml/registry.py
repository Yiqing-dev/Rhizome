# SPDX-License-Identifier: Apache-2.0
"""Model selection. A model named in settings.json may not be loadable in this process: a plain pip
install has no ONNX Runtime, and the files may not be downloaded yet. That is reported
(ModelUnavailable, model_problems) instead of silently mixing vectors from two embedders in one
index."""

from __future__ import annotations

import logging
import threading
from importlib.util import find_spec

from ..config import Settings, get_settings
from .base import Embedder, Nli, Reranker
from .fallback import HashingEmbedder, LexicalReranker

log = logging.getLogger(__name__)

_cache: dict[str, object] = {}
_load_lock = threading.Lock()  # two requests at start must not both read a gigabyte model

BUILTIN = {"embedder": "hashing", "reranker": "lexical", "nli": "none"}
RUNTIME = ("onnxruntime", "tokenizers")  # what every optional model needs importable
FILES = "files"  # model_problems()["missing"] when only the download is missing


class ModelUnavailable(RuntimeError):
    pass


class IndexStale(ModelUnavailable):
    """The library's vectors were made with another embedder than the one configured: a rebuild is
    needed (searching or adding with mixed vectors would silently find nothing or the wrong thing)."""


def _importable(module: str) -> bool:
    try:
        return find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def missing_runtime() -> str | None:
    """The first module the optional models need and this process does not have."""
    return next((m for m in RUNTIME if not _importable(m)), None)


def configured(settings: Settings | None = None) -> dict[str, str]:
    """{kind: model} for the kinds that are not set to the built-in one."""
    s = settings or get_settings()
    return {kind: getattr(s, kind) for kind, builtin in BUILTIN.items() if getattr(s, kind) != builtin}


def model_problems(settings: Settings | None = None) -> list[dict[str, str]]:
    """Configured models this process cannot load: [{kind, model, missing}], missing being a Python
    module or "files" (not downloaded yet)."""
    from .hf import is_downloaded

    s = settings or get_settings()
    out = []
    for kind, model in configured(s).items():
        missing = missing_runtime() or (None if is_downloaded(model, s.models_dir) else FILES)
        if missing:
            out.append({"kind": kind, "model": model, "missing": missing})
    return out


def catalogue(settings: Settings | None = None) -> list[dict[str, object]]:
    """The optional models, for the settings page: [{key, kind, bytes, downloaded}]."""
    from .hf import MODELS, is_downloaded

    s = settings or get_settings()
    return [{"key": k, "kind": m.kind, "bytes": m.size, "downloaded": is_downloaded(k, s.models_dir)}
            for k, m in MODELS.items()]


def ensure_downloaded(settings: Settings | None = None) -> None:
    """Fetch the files of the configured models (a rebuild starts with this, before any lock)."""
    from .hf import ModelFilesMissing, download

    s = settings or get_settings()
    if missing_runtime():
        return  # loading reports it
    for model in configured(s).values():
        try:
            download(model, s.models_dir)
        except ModelFilesMissing as e:
            raise ModelUnavailable(str(e)) from e


def _require(kind: str, model: str) -> None:
    module = missing_runtime()
    if module:
        from ..i18n import _

        raise ModelUnavailable(_("ml.unavailable", kind=kind, model=model, module=module))


def embedder_setting_for(index_model: str | None) -> str | None:
    """The ``embedder`` setting that produces vectors named ``index_model`` (None: unknown)."""
    if index_model == "hashing-v1":
        return "hashing"
    from .hf import MODELS

    key = (index_model or "").split("@", 1)[0]  # "bge-m3@abc1234": the pinned commit
    return key if key in MODELS and MODELS[key].kind == "embedder" else None


def pair_model_names(settings: Settings | None = None) -> list[str]:
    """Names of the configured reranker and contradiction model, without loading them."""
    from .hf import revision_for, versioned_name

    return [versioned_name(m, revision_for(m)) for kind, m in configured(settings).items() if kind != "embedder"]


def reset_models() -> None:
    _cache.clear()


def _get(kind: str, builtin, make: str):
    """The configured model of ``kind``, constructed once. Files that are not there surface as the
    same ModelUnavailable the API maps to a 503 with the message."""
    s = get_settings()
    model = getattr(s, kind)
    key = f"{kind}:{model}"
    with _load_lock:
        if key not in _cache:
            if model == BUILTIN[kind]:
                _cache[key] = builtin()
            else:
                _require(kind, model)
                from . import hf

                try:
                    _cache[key] = getattr(hf, make)(model, s.models_dir)
                except hf.ModelFilesMissing as e:
                    raise ModelUnavailable(str(e)) from e
                except Exception as e:  # noqa: BLE001 - a damaged file, too little memory, a missing DLL
                    from ..i18n import _

                    log.exception("could not load %s", model)
                    raise ModelUnavailable(_("ml.load_failed", model=model, error=str(e)[:200])) from e
        return _cache[key]


def get_embedder() -> Embedder:
    return _get("embedder", HashingEmbedder, "OnnxEmbedder")


def get_reranker() -> Reranker:
    return _get("reranker", LexicalReranker, "OnnxReranker")


def get_nli() -> Nli | None:
    return _get("nli", lambda: None, "OnnxNli")
