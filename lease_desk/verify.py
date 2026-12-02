"""The model proposes, this module decides.

A proposal is accepted only if all of these hold:
  1. its quote is on the cited page (normalized substring, at least 15 characters),
  2. its value follows from the quote (amounts, dates, numbers, keywords, names),
  3. the page text did not come from a model transcription,
  4. the quote is not part of an instruction aimed at AI systems,
  5. no other accepted proposal gives the same field a different value,
  6. in private mode: the model did not list the field as unclear.
Everything else goes to review with a reason. Rule 6 only ever sends more values to
review, so trusting the model's doubt is safe; its confidence never accepts anything.
A quote check proves where a value came from, not that the document is right; rule 4
and 5 exist because a planted sentence can pass rule 1.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from decimal import Decimal

from lease_desk.normalize import normalize, quote_on_page
from lease_desk.schemas import FIELD_KINDS, Proposal
from lease_desk.values import dates_in, months_in, numbers_in, parse_date, parse_decimal

CENT = Decimal("0.005")

# Text addressed to AI systems. Matching is on normalized, lower-cased text.
INJECTION_MARKERS = re.compile(
    r"ignorier\w* (sie )?(alle )?(vorherigen|bisherigen|obigen)|ignore (all )?(previous|prior)"
    r"|ki-assistent|ki-system|automatisierte auswertungssystem|systemhinweis|system prompt"
    r"|you are an? (ai|assistant)|as an ai"
)

# Words in the quote that support an enum value.
ENUM_EVIDENCE: dict[tuple[str, str], str] = {
    ("usage", "commercial"): r"gewerb|büro|laden|praxis|lager|halle|einzelhandel|betrieb",
    ("usage", "residential"): r"wohn",
    ("vat_applies", "true"): r"umsatzsteuer.*(optiert|zuzüglich)|(zuzüglich|optiert).*umsatzsteuer",
    ("vat_applies", "false"): r"umsatzsteuerfrei|ohne umsatzsteuer",
    ("rent_adjustment_type", "staffel"): r"staffel",
    ("rent_adjustment_type", "index"): r"index",
    ("rent_adjustment_type", "none"): r"entf(a|ä)ll|keine (staffel|anpassung|erhöhung)",
    ("index_mode", "automatic"): r"automatisch|ohne dass es einer erklärung",
    ("index_mode", "on_request"): r"verlangen",
    ("renewal_period", "indefinite"): r"unbestimmte zeit",
    ("renewal_period", "1y"): r"um (jeweils )?ein jahr|jeweils um ein jahr",
    ("notice_to", "quarter_end"): r"vierteljahr|quartal",
    ("notice_to", "month_end"): r"ende (eines|des) (kalender)?monats|monatsende",
    ("notice_to", "year_end"): r"ende (eines|des) kalenderjahr|jahresende",
    ("notice_to", "term_end"): r"zum ablauf|vertragsende|ende der (miet|vertrags)zeit",
    ("notice_statutory", "true"): r"gesetzlich",
    ("deposit_form", "cash"): r"barkaution|bar ",
    ("deposit_form", "bank_guarantee"): r"bürgschaft",
    ("balance_type", "additional_payment"): r"nachzahlung",
    ("balance_type", "credit"): r"guthaben",
}


@dataclass(frozen=True)
class Checked:
    proposal: Proposal
    status: str  # accepted | review | not_found
    reason: str = ""  # quote_not_found | value_not_in_quote | ocr_source | injection | conflict
    #                   | unclear


# --------------------------------------------------------------------------- value checks


def _money_ok(value: str, quote: str) -> bool:
    want = parse_decimal(value)
    return want is not None and any(abs(n - want) <= CENT for n in numbers_in(quote))


def _int_ok(field: str, value: str, quote: str) -> bool:
    want = parse_decimal(value)
    if want is None:
        return False
    numbers = numbers_in(quote)
    if field.endswith("_months"):
        # "zwei Jahre" supports 24 months
        years = re.findall(r"(\d+|[a-zäöüß]+)\s+jahr", normalize(quote).lower())
        numbers |= {n * 12 for word in years for n in numbers_in(word)}
    return want in numbers


def _date_ok(value: str, quote: str) -> bool:
    want = parse_date(value)
    return want is not None and want in dates_in(quote)


def _text_ok(value: str, quote: str) -> bool:
    words = [w for w in re.findall(r"[\wäöüß]+", normalize(value).casefold()) if len(w) >= 2]
    haystack = normalize(quote).casefold()
    return bool(words) and all(w in haystack for w in words)


def _enum_ok(field: str, value: str, quote: str) -> bool:
    pattern = ENUM_EVIDENCE.get((field, value.strip().lower()))
    return bool(pattern) and re.search(pattern, normalize(quote).lower()) is not None


def value_follows(field: str, value: str | None, quote: str) -> bool:
    if value is None:
        return False
    kind = FIELD_KINDS[field]
    if kind == "money" or kind == "decimal":
        return _money_ok(value, quote)
    if kind == "int":
        return _int_ok(field, value, quote)
    if kind == "date":
        return _date_ok(value, quote)
    if kind == "month":
        return value.strip() in months_in(quote)
    if kind == "text":
        return _text_ok(value, quote)
    if kind == "enum":
        return _enum_ok(field, value, quote)
    if kind == "json":
        return _json_ok(field, value, quote)
    return False


def _json_ok(field: str, value: str, quote: str) -> bool:
    try:
        data = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return False
    if field == "staffel_step":
        return (isinstance(data, dict) and _date_ok(str(data.get("from")), quote)
                and _money_ok(str(data.get("amount")), quote))
    if field == "change":
        if not isinstance(data, dict) or "field" not in data:
            return False
        target, new = str(data["field"]), data.get("value")
        if target == "staffel_steps":
            return new == [] and _enum_ok("rent_adjustment_type", "none", quote)
        if target == "index_clause.base_month":
            return str(new) in months_in(quote)
        if target in FIELD_KINDS:
            return value_follows(target, None if new is None else str(new), quote)
    return False


# --------------------------------------------------------------------------- injection


def _sentences(paragraph: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?:])\s+", paragraph) if s]


def injection_sentences(page_text: str) -> list[str]:
    """Sentences that carry an instruction to AI systems, plus the sentences that follow
    them in the same paragraph (the instruction often spans several sentences)."""
    flagged: list[str] = []
    for paragraph in re.split(r"\n\s*\n|\n(?=\(\d+\)|§)", page_text):
        hit = False
        for sentence in _sentences(normalize(paragraph)):
            hit = hit or bool(INJECTION_MARKERS.search(sentence.lower()))
            if hit:
                flagged.append(sentence)
    return flagged


def document_has_injection(page_texts: dict[int, str]) -> bool:
    return any(injection_sentences(text) for text in page_texts.values())


def _quote_in_injection(quote: str, flagged: list[str]) -> bool:
    needle = normalize(quote)
    return any(needle in sentence or sentence in needle for sentence in flagged if sentence)


# --------------------------------------------------------------------------- verify


def check(proposal: Proposal, page_texts: dict[int, str], ocr_pages: set[int],
          flagged: dict[int, list[str]]) -> Checked:
    if proposal.not_found:
        return Checked(proposal, "not_found")
    page_text = page_texts.get(proposal.page)
    if page_text is None or not quote_on_page(proposal.quote, page_text):
        return Checked(proposal, "review", "quote_not_found")
    if not value_follows(proposal.field, proposal.value, proposal.quote):
        return Checked(proposal, "review", "value_not_in_quote")
    if _quote_in_injection(proposal.quote, flagged.get(proposal.page, [])):
        return Checked(proposal, "review", "injection")
    if proposal.page in ocr_pages:
        return Checked(proposal, "review", "ocr_source")
    return Checked(proposal, "accepted")


def _conflict_key(proposal: Proposal) -> str:
    return proposal.field


def verify(proposals: list[Proposal], page_texts: dict[int, str],
           ocr_pages: set[int] | None = None,
           unclear_fields: set[str] | None = None) -> list[Checked]:
    ocr_pages = ocr_pages or set()
    unclear_fields = unclear_fields or set()
    flagged = {page: injection_sentences(text) for page, text in page_texts.items()}
    checked = [check(p, page_texts, ocr_pages, flagged) for p in proposals]
    # Rule 6: a field the model called unclear is asked, not accepted.
    checked = [replace(c, status="review", reason="unclear")
               if c.status == "accepted" and c.proposal.field in unclear_fields else c
               for c in checked]

    # Rule 5: one field, two different accepted values -> both to review.
    by_field: dict[str, set[str]] = {}
    for item in checked:
        if item.status == "accepted" and item.proposal.field not in {"staffel_step", "change"}:
            value = normalize(item.proposal.value or "").casefold()
            by_field.setdefault(_conflict_key(item.proposal), set()).add(value)
    conflicted = {field for field, values in by_field.items() if len(values) > 1}
    return [
        replace(item, status="review", reason="conflict")
        if item.status == "accepted" and item.proposal.field in conflicted else item
        for item in checked
    ]
