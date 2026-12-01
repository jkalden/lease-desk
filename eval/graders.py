"""Deterministic graders. No model judges another model's answer.

Answers are compared by type: amounts as numbers, dates as dates, sets as sets.
German and ISO formats are both accepted ("4.920,30 EUR" == "4920.30").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from lease_desk.normalize import normalize
from lease_desk.values import parse_bool, parse_date, parse_decimal, parse_int

__all__ = ["parse_bool", "parse_date", "parse_decimal", "parse_int"]

CENT = Decimal("0.005")


def parse_doc_ids(value: Any) -> set[str] | None:
    if value is None:
        return None
    items = value if isinstance(value, list | tuple | set) else re.findall(r"D\d{2}", str(value))
    return {str(item).strip().upper() for item in items}


# --------------------------------------------------------------------------- answers


@dataclass(frozen=True)
class Prediction:
    answerable: bool
    value: Any = None
    text: str = ""


@dataclass(frozen=True)
class Grade:
    question_id: str
    correct: bool
    outcome: str  # correct | wrong | false_abstention | correct_abstention | missed_abstention


def values_match(answer: dict, value: Any, text: str = "") -> bool:
    kind = answer["type"]
    expected = answer.get("value")
    if kind in {"money", "decimal"}:
        got, want = parse_decimal(value), parse_decimal(expected)
        return got is not None and abs(got - want) <= CENT
    if kind == "date":
        got = parse_date(value)
        return got is not None and got == parse_date(expected)
    if kind == "int":
        return parse_int(value) == expected
    if kind == "bool":
        return parse_bool(value) is expected
    if kind == "doc_ids":
        return parse_doc_ids(value) == set(expected)
    if kind == "text":
        haystack = normalize(" ".join(str(part) for part in (value, text) if part)).lower()
        if any(normalize(bad).lower() in haystack for bad in answer.get("must_not_contain", [])):
            return False
        return all(
            any(normalize(term).lower() in haystack for term in group)
            for group in answer["require"]
        )
    raise ValueError(f"unknown answer type {kind!r}")


def grade_answer(question: dict, prediction: Prediction) -> Grade:
    qid = question["id"]
    if not question["answerable"]:
        if prediction.answerable:
            return Grade(qid, False, "missed_abstention")
        return Grade(qid, True, "correct_abstention")
    if not prediction.answerable:
        return Grade(qid, False, "false_abstention")
    ok = values_match(question["answer"], prediction.value, prediction.text)
    return Grade(qid, ok, "correct" if ok else "wrong")


# --------------------------------------------------------------------------- fields

_MONEY = re.compile(r"^\d+\.\d{2}$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# Filler words do not change what a name or unit is: "Ladenlokal im Erdgeschoss" and
# "Ladenlokal Erdgeschoss" are the same unit. Content words must appear in order and
# without gaps, so "Kontor Nordlicht Beratung GmbH" is not "Kontor Nordlicht GmbH".
_FILLER = {"im", "in", "am", "an", "der", "die", "das", "des", "dem", "den", "und", "zu", "zum",
           "zur", "vom", "von", "the", "of"}


def _norm_text(value: Any) -> str:
    words = re.findall(r"\w+", normalize(str(value)).casefold())
    return " ".join(w for w in words if w not in _FILLER)


def field_values_match(expected: Any, got: Any) -> bool:
    if expected == got and type(expected) is type(got):
        return True
    if isinstance(expected, bool):
        return parse_bool(got) is expected
    if isinstance(expected, int):
        return parse_int(got) == expected
    if isinstance(expected, str) and _MONEY.match(expected):
        number = parse_decimal(got)
        return number is not None and abs(number - Decimal(expected)) <= CENT
    if isinstance(expected, str) and _ISO_DATE.match(expected):
        return parse_date(got) == parse_date(expected)
    if isinstance(expected, list):
        if not isinstance(got, list) or len(got) != len(expected):
            return False
        return all(field_values_match(e, g) for e, g in zip(expected, got, strict=True))
    if isinstance(expected, dict):
        if not isinstance(got, dict):
            return False
        return all(field_values_match(v, got.get(k)) for k, v in expected.items())
    if isinstance(expected, str):
        # Free text such as names and addresses: the gold text must appear in the prediction.
        want, have = _norm_text(expected), _norm_text(got)
        return bool(want) and f" {want} " in f" {have} "
    return expected == got


# Free-text parts that are not graded: only one price index (VPI) occurs, and its name is
# written in many ways ("Verbraucherpreisindex für Deutschland (Basis 2020 = 100)").
IGNORED_KEYS = {"index"}
_TEXT_FIELDS = {"landlord", "tenant", "object_address", "object_unit"}


def canonical_changes(changes: Any) -> Any:
    """Changes in an amendment, compared as a set:
    - sorted by field name,
    - "staffel cancelled" may be written as rent_adjustment_type none, staffel_steps [], or both,
    - for text fields only the fact that they change is graded, not the wording."""
    if not isinstance(changes, list):
        return changes
    items = {}
    for change in changes:
        if not isinstance(change, dict) or "field" not in change:
            continue
        field, value = str(change["field"]), change.get("value")
        if field in _TEXT_FIELDS:
            value = "*"
        items[field] = value
    if items.get("rent_adjustment_type") == "none" or items.get("staffel_steps") == []:
        items["rent_adjustment_type"], items["staffel_steps"] = "none", []
    return [{"field": f, "value": items[f]} for f in sorted(items)]


def grade_field(gold: dict, value: Any, not_found: bool) -> bool:
    if gold["not_found"]:
        return not_found
    if not_found:
        return False
    expected = gold["value"]
    if gold["field"] == "changes":
        expected, value = canonical_changes(expected), canonical_changes(value)
    if isinstance(expected, dict) and isinstance(value, dict):
        expected = {k: v for k, v in expected.items() if k not in IGNORED_KEYS}
    return field_values_match(expected, value)
