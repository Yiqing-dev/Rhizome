# SPDX-License-Identifier: Apache-2.0
"""Optional real models, run by ONNX Runtime (pip install 'rhizome[models]'; the desktop app has it).

A model is a tokenizer plus an ONNX file from the Hugging Face Hub, downloaded on demand and never
bundled. Every file is pinned: the commit, its size and its SHA-256, so what runs is what was
measured. Which weights produced a library's vectors must be unambiguous too: an embedder is named
``<key>@<commit7>``, so vectors from two revisions are never mixed in one index.
``RHIZOME_MODEL_REVISION_<KEY>`` picks another commit (its files are then taken as they come).

The variants are deliberate. bge-m3 publishes no safetensors, only a .bin pickle and this ONNX
export. The contradiction model stays at full precision: its 8-bit files miss most contradictions
and its 16-bit ones do not load. The embedder and the reranker are 8-bit: vectors and scores stay
close to full precision, also on processors without VNNI instructions.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import httpx
import numpy as np

from ..config import get_settings

log = logging.getLogger(__name__)

Progress = Callable[[int, int], None]  # bytes done, bytes in total; may raise to stop the download


@dataclass(frozen=True)
class ModelFile:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelSpec:
    kind: str  # embedder | reranker | nli
    repo: str
    revision: str
    files: tuple[ModelFile, ...]  # the ONNX graph first, then its external data; the tokenizer last
    max_tokens: int
    pooling: str = ""  # embedders: "cls" | "mean"
    prefix: str = ""

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)


MODELS: dict[str, ModelSpec] = {
    # multilingual-e5-small: "query: " on both sides, as its card asks for symmetric comparisons
    "e5-small": ModelSpec("embedder", "Xenova/multilingual-e5-small", "761b726dd34fb83930e26aab4e9ac3899aa1fa78", (
        ModelFile("onnx/model_quantized.onnx", 118308185, "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193"),
        ModelFile("tokenizer.json", 17082730, "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
    ), max_tokens=512, pooling="mean", prefix="query: "),
    "bge-m3": ModelSpec("embedder", "BAAI/bge-m3", "5617a9f61b028005a4858fdac845db406aefb181", (
        ModelFile("onnx/model.onnx", 724923, "f84251230831afb359ab26d9fd37d5936d4d9bb5d1d5410e66442f630f24435b"),
        ModelFile("onnx/model.onnx_data", 2266820608, "1eebfb28493f67bba03ce0ef64bfdc7fc5a3bd9d7493f818bb1d78cd798416b4"),
        ModelFile("onnx/Constant_7_attr__value", 65552, "cdf16f72c5d07b36484056e601ed9687f78477e5d85cee85a34f2406b7fb5906"),
        ModelFile("tokenizer.json", 17098108, "21106b6d7dab2952c1d496fb21d5dc9db75c28ed361a05f5020bbba27810dd08"),
    ), max_tokens=1024, pooling="cls"),
    "bge-reranker-v2-m3": ModelSpec(
        "reranker", "onnx-community/bge-reranker-v2-m3-ONNX", "6f5ff65298512715a1e669753bc754d2bc8f367b", (
            ModelFile("onnx/model_int8.onnx", 570727094, "912fc1215c2dbff6499700534bd8d31253af01573861abbfc43afd1fab6cce5d"),
            ModelFile("tokenizer.json", 17082900, "8bf8afbfd11306bd872018c53bfdf2e160a56f8edbcf49933324404791c148d3"),
        ), max_tokens=384),
    "mdeberta": ModelSpec(
        "nli", "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7", "b5113eb38ab63efdd7f280f8c144ea8b13f978ce", (
            ModelFile("onnx/model.onnx", 1116115065, "e9238a33e07411eae1d1cef1d5f22e5f556717ce586c827581bb59598a45fe37"),
            ModelFile("tokenizer.json", 16316151, "e23095eb61ba944c7be3a5d3e8ec19e37ce7ced0daa03550bde03e83c21b3f8a"),
        ), max_tokens=256),
}


class ModelFilesMissing(RuntimeError):
    pass


class ChecksumError(RuntimeError):
    pass


# ---- files -----------------------------------------------------------------------------------

def revision_for(key: str) -> str:
    return os.environ.get(f"RHIZOME_MODEL_REVISION_{key.upper().replace('-', '_')}") or MODELS[key].revision


def model_dir(key: str, models_dir: Path) -> Path:
    return models_dir / key / revision_for(key)


def _missing(key: str, models_dir: Path) -> list[ModelFile]:
    """Files are written under a .part name and renamed when complete, so a file that exists is
    whole; the size check catches one damaged since (a cut-off copy to another machine)."""
    folder, pinned = model_dir(key, models_dir), revision_for(key) == MODELS[key].revision
    out = []
    for f in MODELS[key].files:
        p = folder / f.path
        if not p.is_file() or (pinned and p.stat().st_size != f.size):
            out.append(f)
    return out


def is_downloaded(key: str, models_dir: Path) -> bool:
    return not _missing(key, models_dir)


def versioned_name(key: str, revision: str) -> str:
    return f"{key}@{revision[:7]}"


def local_files(key: str, models_dir: Path) -> Path:
    """The model's folder. Loading never downloads (a search request must not wait for gigabytes):
    ``download`` is called by the settings page's job, `rhz models download` and a rebuild."""
    if not is_downloaded(key, models_dir):
        from ..i18n import _

        raise ModelFilesMissing(_("ml.files_missing", model=key, command=f"rhz models download {key}"))
    return model_dir(key, models_dir)


_DOWNLOAD_LOCK = threading.Lock()
_ATTEMPTS = 4


def download(key: str, models_dir: Path, progress: Progress | None = None) -> Path:
    """Fetch what is missing (resuming a partial file), verify it, and return the model's folder."""
    from ..i18n import _

    with _DOWNLOAD_LOCK:
        todo = _missing(key, models_dir)
        folder = model_dir(key, models_dir)
        if not todo:
            return folder
        if get_settings().offline:
            raise ModelFilesMissing(_("ml.files_missing", model=key, command=f"rhz models download {key}"))
        total = sum(f.size for f in todo)
        folder.mkdir(parents=True, exist_ok=True)
        have = sum(p.stat().st_size for f in todo if (p := _part(folder / f.path)).is_file())
        free = shutil.disk_usage(folder).free
        if free < total - have + 200_000_000:
            raise ModelFilesMissing(_("ml.no_space", model=key, need=round((total - have) / 1e6), free=round(free / 1e6)))
        pinned = revision_for(key) == MODELS[key].revision
        base = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
        url = f"{base}/{MODELS[key].repo}/resolve/{revision_for(key)}"
        done = 0
        try:
            for f in todo:
                _fetch(f"{url}/{f.path}", folder / f.path, f if pinned else None,
                       (lambda n, start=done: progress(start + n, total)) if progress else None)
                done += f.size
        except (httpx.HTTPError, OSError, ChecksumError) as e:  # network, proxy, mirror or disk: one hint
            raise ModelFilesMissing(_("ml.download_failed", model=key, error=str(e)[:200])) from e
        return folder


def _part(target: Path) -> Path:
    return target.with_name(target.name + ".part")


def _fetch(url: str, target: Path, expect: ModelFile | None, progress: Callable[[int], None] | None) -> None:
    from .. import __version__
    from ..external.http import tls_context

    target.parent.mkdir(parents=True, exist_ok=True)
    part = _part(target)
    # no contact address here: that is for OpenAlex and NCBI only
    with httpx.Client(timeout=60.0, follow_redirects=True, verify=tls_context(),
                      headers={"User-Agent": f"Rhizome/{__version__}", "Accept-Encoding": "identity"}) as c:
        for attempt in range(_ATTEMPTS):
            start = part.stat().st_size if part.is_file() else 0
            if expect is not None and start >= expect.size:
                break  # complete (or wrong: the checksum decides)
            try:
                with c.stream("GET", url, headers={"Range": f"bytes={start}-"} if start else {}) as r:
                    if start and r.status_code == 200:  # the server ignored the range
                        start = 0
                    r.raise_for_status()
                    with part.open("ab" if start else "wb") as out:
                        for block in r.iter_raw():  # as it arrives: a lost connection loses nothing
                            out.write(block)
                            start += len(block)
                            if progress:
                                progress(start)
                break
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
                if attempt == _ATTEMPTS - 1 or (status is not None and status < 500 and status != 429):
                    raise
                log.warning("model download interrupted (%s), resuming: %s", e, url)
    if expect is not None:
        digest = hashlib.sha256()
        with part.open("rb") as fh:
            while block := fh.read(1 << 23):
                digest.update(block)
        if digest.hexdigest() != expect.sha256:
            part.unlink()
            raise ChecksumError(f"{target.name}: checksum mismatch")
    os.replace(part, target)


# ---- inference -------------------------------------------------------------------------------

class _OnnxModel:
    """One text (or pair) per run, several runs side by side. In an 8-bit model a text's result
    depends on what shares its batch (reranker scores moved by up to 0.27), and a merge must not:
    alone, the same text always gives the same numbers, and on a CPU it is no slower."""

    def __init__(self, key: str, models_dir: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        spec = MODELS[key]
        folder = local_files(key, models_dir)
        self.name = versioned_name(key, folder.name)
        self.spec = spec
        self._tok = Tokenizer.from_file(str(folder / spec.files[-1].path))
        self._tok.no_padding()
        self._tok.enable_truncation(spec.max_tokens)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 3
        self._session = ort.InferenceSession(str(folder / spec.files[0].path), opts,
                                             providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._session.get_inputs()}
        # a shared cluster node has a hundred cores: leave them alone
        self._pool = ThreadPoolExecutor(min(8, os.cpu_count() or 4), thread_name_prefix=f"rhizome-{key}")

    def _one(self, text: str | tuple[str, str]) -> np.ndarray:
        enc = self._tok.encode(text) if isinstance(text, str) else self._tok.encode(*text)
        feed = {"input_ids": enc.ids, "attention_mask": enc.attention_mask, "token_type_ids": enc.type_ids}
        out = self._session.run(None, {k: np.array([v], dtype=np.int64) for k, v in feed.items() if k in self._inputs})
        row = np.asarray(out[0], dtype=np.float32)[0]
        if self.spec.pooling:
            row = row[0] if self.spec.pooling == "cls" else row.mean(axis=0)
        return row

    def _forward(self, texts: Sequence[str | tuple[str, str]]) -> np.ndarray:
        """The graph's first output per text, one row each."""
        return np.stack(list(self._pool.map(self._one, texts)))


class OnnxEmbedder(_OnnxModel):
    def __init__(self, key: str, models_dir: Path):
        super().__init__(key, models_dir)
        self.dim = int(self.embed(["dimension"]).shape[1])

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        v = self._forward([self.spec.prefix + t for t in texts])
        return v / np.linalg.norm(v, axis=1, keepdims=True)


class OnnxReranker(_OnnxModel):
    """Scores are remembered per process: opening the same page or repeating a search asks for the
    same pairs again. (What a rebuild needs is kept in the library, pipeline.graph.pair_outputs.)"""

    MEMORY = 20_000

    def __init__(self, key: str, models_dir: Path):
        super().__init__(key, models_dir)
        self._seen: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._lock = threading.Lock()

    def score(self, query: str, docs: list[str]) -> list[float]:
        with self._lock:
            got = {d: self._seen[(query, d)] for d in docs if (query, d) in self._seen}
        todo = [d for d in dict.fromkeys(docs) if d not in got]
        if todo:
            logits = self._forward([(query, d) for d in todo]).ravel()
            got.update(zip(todo, (1.0 / (1.0 + np.exp(-logits.astype(np.float64)))).tolist()))
            with self._lock:
                for d in todo:
                    self._seen[(query, d)] = got[d]
                while len(self._seen) > self.MEMORY:
                    self._seen.popitem(last=False)
        return [got[d] for d in docs]


class OnnxNli(_OnnxModel):
    def probs(self, pairs: list[tuple[str, str]]) -> np.ndarray:
        if not pairs:
            return np.zeros((0, 3), dtype=np.float32)
        x = self._forward(pairs)  # columns: entailment, neutral, contradiction (the model's config)
        e = np.exp(x - x.max(axis=1, keepdims=True))
        return (e / e.sum(axis=1, keepdims=True)).astype(np.float32)
