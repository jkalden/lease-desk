"""One normalization for indexing and for quote checks.

Indexing and verification must agree on what "the same text" means, otherwise
a quote that is really on the page fails the check, or the search index and the
verifier see different words. Case is preserved: "Miete" and "miete" differ.
"""

from __future__ import annotations

import re
import unicodedata

SOFT_HYPHEN = chr(0x00AD)

# Typographic quotes, dashes and the no-break space, written as code points so the
# source stays unambiguous.
_TRANSLATE = str.maketrans(
    {
        0x201E: '"', 0x201C: '"', 0x201D: '"', 0x00AB: '"', 0x00BB: '"',  # „ " " « »
        0x201A: "'", 0x2018: "'", 0x2019: "'",  # single quotes
        0x2013: "-", 0x2014: "-", 0x2212: "-",  # en dash, em dash, minus sign
        0x00A0: " ",  # no-break space
    }
)
# "Büro- und Sozialfläche" may break after "Büro-"; joining that would produce "Büround".
_KEEP_HYPHEN_BEFORE = r"(?!(?:und|oder|bzw|sowie|bis)\b)"
_LINE_END_HYPHEN = re.compile(rf"([a-zäöüß])-[ \t]*\n[ \t]*{_KEEP_HYPHEN_BEFORE}([a-zäöüß])")
_WHITESPACE = re.compile(r"\s+")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace(SOFT_HYPHEN, "")
    text = text.translate(_TRANSLATE)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _LINE_END_HYPHEN.sub(r"\1\2", text)
    return _WHITESPACE.sub(" ", text).strip()


def quote_on_page(quote: str, page_text: str, min_chars: int = 15) -> bool:
    """True when the normalized quote is a substring of the normalized page text."""
    needle = normalize(quote)
    return len(needle) >= min_chars and needle in normalize(page_text)
