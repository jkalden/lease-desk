"""Split page text into paragraph chunks. A chunk never crosses a page boundary,
so every search hit maps to exactly one citable page.

Rules, in order:
  - Lines that repeat on every page of a multi-page document (headers, footers)
    are boilerplate and dropped. Digits are masked first, so "Seite 1 von 4" and
    "Seite 2 von 4" count as the same line.
  - A line starting with "§ <number>" is a section heading. It starts a new
    paragraph and becomes the section label of the following chunks, also across
    the next page, until the next heading.
  - A line starting with "(<number>)" starts a new paragraph.
  - Other lines continue the current paragraph, up to MAX_CHARS.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from lease_desk.normalize import normalize

MAX_CHARS = 800
_HEADING = re.compile(r"^§\s*\d+[a-z]?\b")
_PARAGRAPH = re.compile(r"^\(\d+\)")
_DIGITS = re.compile(r"\d+")


@dataclass(frozen=True)
class Chunk:
    doc_id: str
    page_no: int
    para_no: int
    section_label: str
    text: str  # paragraph as extracted (line breaks kept)

    @property
    def index_text(self) -> str:
        """What the search index sees: the section label gives a paragraph its context."""
        label = f"{self.section_label}\n" if self.section_label else ""
        return normalize(label + self.text)


def boilerplate_lines(pages: list[str]) -> set[str]:
    if len(pages) < 2:
        return set()
    counts: Counter[str] = Counter()
    for text in pages:
        counts.update({_DIGITS.sub("#", ln.strip()) for ln in text.splitlines() if ln.strip()})
    return {line for line, n in counts.items() if n == len(pages)}


def _paragraphs(lines: list[str], label: str) -> tuple[list[tuple[str, list[str]]], str]:
    """Group the lines of one page into (section label, lines) paragraphs.

    Returns the paragraphs and the section label that is open at the end of the page.
    """
    paragraphs: list[tuple[str, list[str]]] = []
    current: list[str] = []
    current_label = label
    for line in lines:
        if _HEADING.match(line) and len(line) <= 80:
            paragraphs.append((current_label, current))
            current, label, current_label = [], line, line
            continue
        if _PARAGRAPH.match(line) or sum(map(len, current)) + len(line) > MAX_CHARS:
            paragraphs.append((current_label, current))
            current, current_label = [], label
        current.append(line)
    paragraphs.append((current_label, current))
    return [(lbl, body) for lbl, body in paragraphs if body], label


def chunk_document(doc_id: str, pages: list[str]) -> list[Chunk]:
    skip = boilerplate_lines(pages)
    chunks: list[Chunk] = []
    label = ""
    for page_no, text in enumerate(pages, start=1):
        lines = [ln.strip() for ln in text.splitlines()]
        lines = [ln for ln in lines if ln and _DIGITS.sub("#", ln) not in skip]
        paragraphs, label = _paragraphs(lines, label)
        for para_no, (section_label, body) in enumerate(paragraphs, start=1):
            chunks.append(Chunk(doc_id, page_no, para_no, section_label, "\n".join(body)))
    return chunks
