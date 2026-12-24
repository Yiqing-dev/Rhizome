# SPDX-License-Identifier: Apache-2.0
"""The text of a PDF, page by page. Local only: nothing here renders, runs or fetches anything a file
asks for, and a page without text is reported, never sent away to be recognised."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

PDF_PARSER = "pdfium-1"
_LOCK = threading.Lock()  # PDFium is not thread-safe
_BROKEN_WORD = re.compile(r"(?<=\w)[\ufffe\u00ad]\s*\n?\s*(?=\w)")  # a hyphen at a line end, as PDFium marks it


@dataclass
class Pages:
    """``status``: ready, or error with a ``reason``. ``pages[i]`` is the text of page i + 1."""

    status: str
    pages: list[str] = field(default_factory=list)
    reason: str | None = None

    @property
    def without_text(self) -> list[int]:
        return [i for i, p in enumerate(self.pages, 1) if len("".join(p.split())) < 20]


def read_pages(data: bytes) -> Pages:
    try:
        import pypdfium2 as pdfium
    except ImportError:  # pragma: no cover - a dependency of the package
        return Pages("error", reason="reader_missing")
    with _LOCK:
        try:
            doc = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            return Pages("error", reason="password" if "password" in str(e).lower() else "unreadable")
        try:
            return Pages("ready", [_page(doc, i) for i in range(len(doc))])
        finally:
            doc.close()


def _page(doc, i: int) -> str:
    import pypdfium2 as pdfium

    try:
        page = doc[i]
    except pdfium.PdfiumError:
        return ""  # one broken page: the others still count
    try:
        text_page = page.get_textpage()
        try:
            text = text_page.get_text_bounded()
        finally:
            text_page.close()
    except pdfium.PdfiumError:
        return ""
    finally:
        page.close()
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return _BROKEN_WORD.sub("", text).strip()
