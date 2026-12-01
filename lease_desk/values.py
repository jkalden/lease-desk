"""Parse values the way German contracts write them. Shared by verification and grading.

Amounts:  "4.920,30 EUR", "4920.30", "zwölftausend Euro"
Dates:    "01.04.2023", "1. März 2026", "01.03.27", "2023-04-01"
Numbers:  "6", "sechs", "zweimal", "drei Nettokaltmieten"
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from lease_desk.normalize import normalize

MONTHS = {
    "januar": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4, "mai": 5, "juni": 6,
    "juli": 7, "august": 8, "september": 9, "oktober": 10, "november": 11, "dezember": 12,
}
MONTH_NAMES = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
               "September", "Oktober", "November", "Dezember"]

_UNITS = {
    "null": 0, "ein": 1, "eins": 1, "eine": 1, "einen": 1, "einem": 1, "einer": 1, "zwei": 2,
    "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8, "neun": 9,
}
_TEENS = {
    "zehn": 10, "elf": 11, "zwölf": 12, "dreizehn": 13, "vierzehn": 14, "fünfzehn": 15,
    "sechzehn": 16, "siebzehn": 17, "achtzehn": 18, "neunzehn": 19,
}
_TENS = {
    "zwanzig": 20, "dreißig": 30, "vierzig": 40, "fünfzig": 50, "sechzig": 60,
    "siebzig": 70, "achtzig": 80, "neunzig": 90,
}
_TIMES = {"einmal": 1, "zweimal": 2, "dreimal": 3, "viermal": 4, "fünfmal": 5}


# --------------------------------------------------------------------------- number words


def _below_hundred(word: str) -> int | None:
    if word in _UNITS:
        return _UNITS[word]
    if word in _TEENS:
        return _TEENS[word]
    if word in _TENS:
        return _TENS[word]
    if "und" in word:  # "sechsunddreißig"
        unit, _, tens = word.partition("und")
        if unit in _UNITS and tens in _TENS:
            return _UNITS[unit] + _TENS[tens]
    return None


def _below_thousand(word: str) -> int | None:
    if not word:
        return 0
    if "hundert" in word:
        head, _, tail = word.partition("hundert")
        hundreds = 1 if head in {"", "ein"} else _UNITS.get(head)
        rest = _below_hundred(tail) if tail else 0
        if hundreds is None or rest is None:
            return None
        return hundreds * 100 + rest
    return _below_hundred(word)


def number_word(word: str) -> int | None:
    """'zwölftausend' -> 12000, 'sechsunddreißigtausend' -> 36000, 'zweimal' -> 2."""
    word = word.lower().strip()
    if word in _TIMES:
        return _TIMES[word]
    if "tausend" in word:
        head, _, tail = word.partition("tausend")
        thousands = 1 if head in {"", "ein"} else _below_thousand(head)
        rest = _below_thousand(tail)
        if thousands is None or rest is None:
            return None
        return thousands * 1000 + rest
    return _below_thousand(word)


def numbers_in(text: str) -> set[Decimal]:
    """Every number written in the text, in digits or as a German number word."""
    text = normalize(text)
    found: set[Decimal] = set()
    for token in re.findall(r"\d[\d.,]*\d|\d", text):
        value = parse_decimal(token)
        if value is not None:
            found.add(value)
    for word in re.findall(r"[a-zäöüß]+", text.lower()):
        value = number_word(word)
        if value is not None:
            found.add(Decimal(value))
    return found


# --------------------------------------------------------------------------- parsing


def parse_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float | Decimal):
        return Decimal(str(value))
    text = normalize(str(value))
    text = re.sub(r"(?i)eur|€|euro|m2|m²|qm", "", text).strip()
    match = re.search(r"-?\d[\d.,]*", text)
    if not match:
        word = number_word(text.split()[0]) if text.split() else None
        return Decimal(word) if word is not None else None
    number = match.group(0).rstrip(".,")
    if "," in number:
        number = number.replace(".", "").replace(",", ".")
    elif number.count(".") > 1 or re.fullmatch(r"-?\d{1,3}(\.\d{3})+", number):
        number = number.replace(".", "")  # thousands separators only
    try:
        return Decimal(number)
    except InvalidOperation:
        return None


def _safe_date(year: int, month: int | None, day: int) -> date | None:
    try:
        return date(year, month, day) if month else None
    except ValueError:
        return None


def parse_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = normalize(str(value)).lower()
    if m := re.search(r"(\d{4})-(\d{2})-(\d{2})", text):
        return _safe_date(int(m[1]), int(m[2]), int(m[3]))
    if m := re.search(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4}|\d{2})\b", text):
        year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        return _safe_date(year, int(m[2]), int(m[1]))
    if m := re.search(r"(\d{1,2})\.\s*([a-zä]+)\s+(\d{4})", text):
        return _safe_date(int(m[3]), MONTHS.get(m[2]), int(m[1]))
    return None


def dates_in(text: str) -> set[date]:
    text = normalize(text).lower()
    found: set[date] = set()
    patterns = [r"\d{4}-\d{2}-\d{2}", r"\d{1,2}\.\s*\d{1,2}\.\s*(?:\d{4}|\d{2})\b",
                r"\d{1,2}\.\s*[a-zä]+\s+\d{4}"]
    for pattern in patterns:
        for match in re.findall(pattern, text):
            parsed = parse_date(match)
            if parsed:
                found.add(parsed)
    return found


def months_in(text: str) -> set[str]:
    """'Oktober 2021' or '10/2021' -> {'2021-10'}."""
    text = normalize(text).lower()
    found = {f"{int(y)}-{MONTHS[m]:02d}" for m, y in re.findall(r"([a-zä]+)\s+(\d{4})", text)
             if m in MONTHS}
    found |= {f"{int(y)}-{int(m):02d}" for m, y in re.findall(r"\b(\d{1,2})[./](\d{4})\b", text)}
    return found


def parse_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if value is None:
        return None
    match = re.search(r"-?\d+", str(value))
    if match:
        return int(match.group(0))
    words = re.findall(r"[a-zäöüß]+", str(value).lower())
    return next((n for n in map(number_word, words) if n is not None), None)


def parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = normalize(str(value)).lower() if value is not None else ""
    if re.match(r"^(ja|yes|true|wahr)\b", text):
        return True
    if re.match(r"^(nein|no|false|falsch)\b", text):
        return False
    return None


def money(value: Decimal) -> str:
    return f"{value:.2f}"
