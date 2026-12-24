# SPDX-License-Identifier: Apache-2.0
"""A scripted stand-in for the API: every request is copied when it is made, answers come from a list or a
function. Needs nothing installed."""

from __future__ import annotations

import copy
import json
from contextlib import contextmanager
from types import SimpleNamespace

IDENT = {"doi": "10.5555/rhz.reading.1", "arxiv_id": None, "title": "Velocity from snapshots", "year": 2026, "first_author": "Lin", "venue": None}

PAGES = [
    ["Velocity from snapshots", "Abstract. We infer RNA velocity in mouse retina from single snapshots.", "Results",
     "Pseudotime orders cells along the trajectory in 12 samples."],
    ["Figure 1. Overview of the method.", "The estimate fails when sampling is sparse below 50 cells.", "Figure 3. Velocity field with uncertainty."],
    ["Table 2. Accessions of all datasets, GSE900001.", "Methods. Runtime grows as n log n up to 1e6 cells."],
]


def pdf(pages: list[list[str]] | None = None, note: str = "") -> bytes:
    """A small text PDF: one list of lines per page. ``note`` only makes the bytes differ."""
    pages = PAGES if pages is None else pages
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        text = "BT /F1 11 Tf 14 TL 60 740 Td " + " ".join(f"({ln.replace(chr(92), '').replace('(', '[').replace(')', ']')}) Tj T*" for ln in lines) + " ET"
        objs.append(f"<< /Length {len(text)} >>\nstream\n{text}\nendstream".encode("latin-1"))
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>".encode())
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    out = b"%PDF-1.4\n" + (f"% {note}\n".encode() if note else b"")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    at = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    return out + f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{at}\n%%EOF\n".encode()


class Client:
    """``answers``: per stage (see :func:`stage_of`) a list of answers, or one list for all requests. An answer
    is a text, a dict (sent as JSON), (stop_reason, text), or an exception to raise."""

    def __init__(self, answers):
        self.answers = {k: list(v) for k, v in answers.items()} if isinstance(answers, dict) else list(answers)
        self.calls: list[dict] = []
        self.stages: list[str] = []
        self.uploads, self.deleted = [], []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create, stream=self.stream))
        self.files = SimpleNamespace(upload=self.upload, delete=self.deleted.append)
        self.on_call = None

    def upload(self, file):
        self.uploads.append(file)
        return SimpleNamespace(id=f"file_{len(self.uploads)}")

    @contextmanager
    def stream(self, **kw):
        answer = self.create(**kw)
        yield SimpleNamespace(get_final_message=lambda: answer)

    def create(self, **kw):
        self.calls.append(copy.deepcopy(kw))
        stage = stage_of(kw)
        self.stages.append(stage)
        if self.on_call:
            self.on_call(stage, kw)
        todo = self.answers[stage] if isinstance(self.answers, dict) else self.answers
        nxt = todo.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        stop = "end_turn"
        if isinstance(nxt, tuple):
            stop, nxt = nxt
        text = nxt if isinstance(nxt, str) else json.dumps(nxt, ensure_ascii=False)
        return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text=text)], _request_id=f"req_{len(self.calls)}",
                               usage=SimpleNamespace(input_tokens=100, output_tokens=10, cache_read_input_tokens=5, cache_creation_input_tokens=50))


def said(kw) -> str:
    """All text of a request."""
    out = [b["text"] for b in kw["system"]]
    for m in kw["messages"]:
        for b in [m["content"]] if isinstance(m["content"], str) else m["content"]:
            out.append(b if isinstance(b, str) else b.get("text") or "" if isinstance(b, dict) else getattr(b, "text", ""))
            if isinstance(b, dict):
                out.append(str(b.get("title") or ""))
    return "\n".join(out)


def stage_of(kw) -> str:
    last = kw["messages"][-1]["content"]
    last = last if isinstance(last, str) else last[-1]["text"]
    for mark, stage in (("Identify this paper", "identify"), ("书签", "open"), ("bookmark", "open"), ("NOTES\n", "reconcile"),
                        ("does not account for the notes", "reconcile"), ("EXPORT INSTRUCTIONS", "export"), ("not accepted yet", "export"),
                        ('"passages": [', "reread"), ("does not account for the passages", "reread")):
        if mark in last:
            return stage
    return "review"


def use(monkeypatch, client):
    """The app reads with this client."""
    import anthropic

    from rhizome.inference import reader

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: client)
    monkeypatch.setattr(reader, "availability", lambda: {"enabled": True, "reason": None, "model": "claude-opus-5-5"})
    return client
