# SPDX-License-Identifier: Apache-2.0
"""The export instructions the user puts into the Claude / ChatGPT Project (served by the CLI, the
API, the UI and the MCP server, so the installed app needs nothing on PATH)."""

from __future__ import annotations

from importlib import resources


def instructions(lang: str | None = None, version: int | None = None) -> str:
    """``version``: of the format the export is asked for in; 1 when nobody says."""
    from .schema import RXF_VERSION, SCHEMAS

    version = RXF_VERSION if version is None else version
    if version not in SCHEMAS:
        raise ValueError(f"unknown RXF version {version}; supported: {', '.join(map(str, SCHEMAS))}")
    if lang is None:
        from ..config import ui_language

        lang = ui_language()
    name = f"export-instructions{'' if version == 1 else f'-v{version}'}.{'zh' if lang.lower().startswith('zh') else 'en'}.md"
    return resources.files("rhizome").joinpath("data", name).read_text("utf-8")
