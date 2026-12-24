# SPDX-License-Identifier: Apache-2.0
"""What each stage of a reading is sent, and nothing else.

Every function builds a new system prompt and new messages from the arguments it names, so what a
stage cannot see is visible here: the open reading and the structured review get the paper and their
own prompt; the comparison gets the paper and the two sets of notes; the export rules and the library's
vocabulary come in only after the reading is over. No SDK is needed to build or test these."""

from __future__ import annotations

import copy
import json
from typing import Any

from . import prompts

Messages = list[dict[str, Any]]


def language_of(lang: str) -> str:
    return "zh" if lang.lower().startswith("zh") else "en"


def system(lang: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": prompts.READING_SYSTEM.format(language=prompts.LANGUAGE_NAME[language_of(lang)])}]


def paper(sources: list[tuple[str, dict[str, Any]]], cache: bool = True) -> list[dict[str, Any]]:
    """The files of one paper as document blocks, under neutral names (main, si1): a file name or its
    folder may say what the reader is expected to find. The last block ends the part all stages share."""
    out = [{"type": "document", "title": doc, "source": copy.deepcopy(source)} for doc, source in sources]
    if cache and out:
        out[-1]["cache_control"] = {"type": "ephemeral"}
    return out


def _first(sources: list[tuple[str, dict[str, Any]]], text: str, cache: bool = True) -> Messages:
    return [{"role": "user", "content": [*paper(sources, cache), {"type": "text", "text": text}]}]


def fresh(sources: list[tuple[str, dict[str, Any]]], text: str) -> Messages:
    """A new conversation about the paper."""
    return _first(sources, text)


def then(messages: Messages, answer: Any, text: str) -> Messages:
    """The conversation goes on: nothing said before is changed."""
    return [*messages, {"role": "assistant", "content": answer}, {"role": "user", "content": text}]


def identify(sources: list[tuple[str, dict[str, Any]]]) -> Messages:
    return _first(sources[:1], prompts.READER_IDENTIFY, cache=False)


def open_reading(sources: list[tuple[str, dict[str, Any]]], lang: str) -> Messages:
    return _first(sources, prompts.template("open-reading-v1", language_of(lang)))


def deep_review(sources: list[tuple[str, dict[str, Any]]], lang: str) -> Messages:
    return _first(sources, prompts.template("deep-review-v3", language_of(lang)))


def reconcile(sources: list[tuple[str, dict[str, Any]]], notes: list[dict[str, Any]], lang: str) -> Messages:
    from importlib import resources

    text = resources.files("rhizome").joinpath("data", "reconcile-v1.md").read_text("utf-8")
    return _first(sources, text.format(language=prompts.LANGUAGE_NAME[language_of(lang)],
                                       notes=json.dumps(notes, ensure_ascii=False, indent=1)))


def export_request(*, lang: str, today: str, prompt_version: str, depth: str, instructions: str, vocabulary: str,
                   entries: list[dict[str, Any]] | None) -> str:
    """``entries``: what must be in the file, each with an id to account for; None: a report written in
    this conversation is exported as a whole."""
    head = prompts.EXPORT_V2.format(today=today, prompt_version=prompt_version, depth=depth, language=language_of(lang))
    body = prompts.EXPORT_PLAIN if entries is None else prompts.EXPORT_GROUPS.format(
        entries=json.dumps(entries, ensure_ascii=False, indent=1))
    return head + body + prompts.EXPORT_RULES.format(instructions=instructions, vocabulary=vocabulary)
