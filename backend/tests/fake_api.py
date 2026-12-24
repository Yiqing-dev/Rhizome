# SPDX-License-Identifier: Apache-2.0
"""A stand-in for the Messages API on this computer, for tests that go through the real SDK: plain answers
and event streams. ``answer(request) -> (stop_reason, text)`` decides what it says; ``delay`` slows it down."""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def events(text: str, stop: str, model: str):
    usage = {"input_tokens": 1200, "output_tokens": 1, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 900}
    yield {"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
                                                "stop_reason": None, "stop_sequence": None, "usage": usage}}
    yield {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}
    for i in range(0, len(text), 400):
        yield {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text[i:i + 400]}}
    yield {"type": "content_block_stop", "index": 0}
    yield {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": max(1, len(text) // 4)}}
    yield {"type": "message_stop"}


class FakeApi:
    def __init__(self, answer, delay: float = 0.0):
        self.answer, self.delay = answer, delay
        self.requests: list[dict] = []
        self.cut = False  # break the next stream in the middle
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                time.sleep(outer.delay)
                stop, text = outer.answer(body)
                self.send_response(200)
                self.send_header("request-id", f"req_{len(outer.requests)}")
                if body.get("stream"):
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    sent = list(events(text, stop, body["model"]))
                    cut, outer.cut = outer.cut, False
                    for e in sent[:3] if cut else sent:
                        self.wfile.write(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode())
                        self.wfile.flush()
                    return
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "stop_sequence": None,
                                             "content": [{"type": "text", "text": text}], "stop_reason": stop,
                                             "usage": {"input_tokens": 1200, "output_tokens": max(1, len(text) // 4), "cache_read_input_tokens": 300,
                                                       "cache_creation_input_tokens": 900}}).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@contextmanager
def fake_api(answer, monkeypatch, delay: float = 0.0):
    api = FakeApi(answer, delay)
    threading.Thread(target=api.server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-key")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    try:
        yield api
    finally:
        api.server.shutdown()
        api.server.server_close()
