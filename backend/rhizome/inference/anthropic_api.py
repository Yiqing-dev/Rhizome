# SPDX-License-Identifier: Apache-2.0
"""Optional generative backend on the Anthropic API (the "API plugin" of the design).

Off by default. When selected it answers only the three narrow judgements of the inference
interface, each as one short structured-output request; paper text never leaves the machine for
anything else. The API key comes from ``rhizome.secrets`` (environment variable or the system
credential store), never from settings.json. Any failure answers None, which sends the item to the
review queue exactly as the queue backend would.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from .prompts import CARD, CONCEPT, CONCEPT_AXIS, TOPIC_RELATION, concept_answer

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
PAUSE_AFTER_FAILURE = 60.0  # seconds without requests after a rate limit / server / network error


def available() -> bool:
    try:
        import anthropic  # noqa: F401

        return True
    except ImportError:
        return False


class AnthropicBackend:
    name = "anthropic"

    def __init__(self, model: str = DEFAULT_MODEL, api_key: str | None = None, client: Any = None):
        self.model = model or DEFAULT_MODEL
        self._api_key = api_key
        self._client = client  # tests inject a fake; otherwise created on first use
        self._disabled: str | None = None  # an authentication / permission failure: say it once
        self._paused_until = 0.0
        self.last_error: str | None = None

    @property
    def client(self):
        if self._client is None:
            import anthropic

            # max_retries=0: a judgement that fails is queued for the user, not retried for minutes
            self._client = anthropic.Anthropic(api_key=self._api_key, max_retries=0, timeout=60.0)
        return self._client

    def _ask(self, system: str, user: str, schema: dict, max_tokens: int = 512) -> dict | None:
        if self._disabled or time.monotonic() < self._paused_until:
            return None
        import anthropic

        try:
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
                # a safety refusal on a judgement is re-run on a fallback model inside the same call
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            self._disabled = self.last_error = f"{type(e).__name__}: {getattr(e, 'message', e)}"
            log.warning("Anthropic backend disabled until the key is fixed: %s", self._disabled)
            return None
        except anthropic.BadRequestError as e:  # a wrong model name, a rejected parameter: not transient
            self._disabled = self.last_error = f"BadRequestError: {getattr(e, 'message', e)}"
            log.warning("Anthropic backend disabled: %s", self._disabled)
            return None
        except (anthropic.RateLimitError, anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            self.last_error = f"{type(e).__name__}: {getattr(e, 'message', e)}"
            self._paused_until = time.monotonic() + PAUSE_AFTER_FAILURE
            log.warning("Anthropic request failed, items go to the review queue for a minute: %s", self.last_error)
            return None
        if resp.stop_reason == "refusal":
            return None
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
        if not text:
            return None
        try:
            out = json.loads(text)
        except json.JSONDecodeError:
            return None
        return out if isinstance(out, dict) else None

    def classify_topic_relation(self, asset_text, topic_def):
        system, schema = TOPIC_RELATION
        r = self._ask(system, f"TOPIC:\n{topic_def}\n\nASSET:\n{asset_text}", schema)
        return (r["relation"], float(r["confidence"])) if r else None

    def judge_breadth(self, a, b):
        """None: every candidate pair is queued, and the topic agent (``inference.agent``) judges it
        afterwards with the library at hand, which two bare names cannot give."""
        return None

    def make_card(self, asset_text):
        system, schema = CARD
        r = self._ask(system, asset_text, schema)
        return (r["q"], r["a"]) if r else None

    def propose_concept(self, axis, members):
        system, schema = CONCEPT
        return concept_answer(self._ask(system.format(axis=CONCEPT_AXIS[axis]), members, schema, max_tokens=4000))


CHECK_PROMPT = "Reply with the single word OK."


def check(model: str, api_key: str | None, client: Any = None) -> dict[str, Any]:
    """One cheap round trip to prove the stored key and the chosen model work together: the model
    is looked up (no tokens), then one tiny message is sent exactly the way the judgements are
    (same betas, same fallback). The result never contains the key; ``code`` names the first thing
    that failed so the settings page can say what to fix."""
    out: dict[str, Any] = {"ok": False, "model": model or DEFAULT_MODEL}
    if not available():
        out["code"] = "sdk_missing"
        return out
    if not api_key:
        out["code"] = "no_key"
        return out
    import anthropic

    client = client or anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=30.0)
    t0 = time.monotonic()
    try:
        m = client.models.retrieve(out["model"])
        out["display_name"] = getattr(m, "display_name", None)
        resp = client.beta.messages.create(
            model=out["model"], max_tokens=256, messages=[{"role": "user", "content": CHECK_PROMPT}],
            output_config={"effort": "low"}, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
    except anthropic.AuthenticationError as e:
        code, err = "auth", e
    except anthropic.PermissionDeniedError as e:
        code, err = "permission", e
    except anthropic.NotFoundError as e:
        code, err = "model_not_found", e
    except anthropic.BadRequestError as e:
        code, err = "bad_request", e
    except anthropic.RateLimitError as e:
        code, err = "rate_limit", e
    except anthropic.APIStatusError as e:
        code, err = ("server" if e.status_code >= 500 else "bad_request"), e
    except anthropic.APIConnectionError as e:
        code, err = "network", e
    else:
        usage = getattr(resp, "usage", None)
        out.update(ok=True, latency_ms=int((time.monotonic() - t0) * 1000), stop_reason=getattr(resp, "stop_reason", None),
                   usage={"input": getattr(usage, "input_tokens", None), "output": getattr(usage, "output_tokens", None)})
        return out
    out.update(code=code, latency_ms=int((time.monotonic() - t0) * 1000),
               error=f"{type(err).__name__}: {getattr(err, 'message', None) or err}")
    return out
