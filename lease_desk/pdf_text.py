"""Text per page from a PDF. Pages without a text layer are reported, not guessed."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

# A page with fewer visible characters than this counts as having no text layer.
MIN_TEXT_CHARS = 20


@dataclass(frozen=True)
class PageText:
    page_no: int  # 1-based, as printed in citations
    text: str

    @property
    def has_text_layer(self) -> bool:
        return len(self.text.strip()) >= MIN_TEXT_CHARS


def read_pages(source: Path | bytes) -> list[PageText]:
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    reader = PdfReader(io.BytesIO(data))
    return [
        PageText(page_no=index, text=page.extract_text() or "")
        for index, page in enumerate(reader.pages, start=1)
    ]
