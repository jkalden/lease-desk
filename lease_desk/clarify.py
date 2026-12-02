"""Ask the owner instead of assuming (private mode, `lease-desk private clarify`).

Three kinds of questions, asked in this order:

1. Uncertain readings. The careful transcription marks every doubt as [?reading?] or
   [unleserlich]. The owner types what the paper shows; the mark in the page text is
   replaced by the answer. Extract skips a document while its pages still have marks, so
   no value is ever read from a guess.
2. Values code could not confirm: everything on the review list (a quote from a
   transcript, a conflict, a value that does not follow from its quote) and every field
   the model listed as unclear, with the model's question. The owner confirms the value,
   types the right one, says the contract does not contain it, or (for lists such as
   staffel steps) marks it as wrong.
3. Wording the rent calendar could not read from an index clause: "mehr als" or
   "mindestens", percent or points, and the minimum interval between two adjustments.

Answers go into the `answers` table with the document's SHA-256 and override the
extracted term (contracts.terms_of). A changed file makes its answers void, so they are
asked again. Every answer is saved as soon as it is given; `q` stops and keeps them.
Questions and quotes are shown on screen only, never written to a file.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from lease_desk import contracts, ocr, rent_schedule, store
from lease_desk.embed import Embedder
from lease_desk.schemas import ENUM_VALUES, FIELD_KINDS
from lease_desk.values import months_in, parse_date, parse_decimal, parse_int

NOT_IN_ORIGINAL = "[im Original unleserlich]"

LABELS = {
    "landlord": "Vermieter", "tenant": "Mieter", "object_address": "Adresse des Objekts",
    "object_unit": "Mieteinheit", "usage": "Nutzung", "area_sqm": "Fläche (m²)",
    "rent_net_monthly": "Nettomiete monatlich (EUR)",
    "service_charge_advance": "Nebenkostenvorauszahlung monatlich (EUR)",
    "vat_applies": "Umsatzsteuer", "rent_adjustment_type": "Mietanpassung",
    "staffel_steps": "Staffelstufen", "index_clause": "Indexklausel",
    "term_start": "Mietbeginn", "term_end": "Ende der festen Mietzeit",
    "renewal_period": "Verlängerung", "notice_period_months": "Kündigungsfrist (Monate)",
    "notice_to": "Kündigung zum", "notice_statutory": "Gesetzliche Kündigungsfrist",
    "notice_waiver_months": "Kündigungsverzicht (Monate)", "option_count": "Anzahl Optionen",
    "option_years": "Jahre je Option", "option_exercise_months":
        "Option ausüben spätestens (Monate vor Ende)",
    "deposit_amount": "Kaution (EUR)", "deposit_form": "Form der Kaution",
    "signed_on": "Unterschrieben am", "amends_reference": "Bezug auf Vertrag",
    "effective_from": "Gilt ab", "changes": "Änderungen", "amends_doc": "Ändert Vertrag",
    "relates_reference": "Bezug auf Vertrag", "relates_to_doc": "Gehört zu Vertrag",
    "period_from": "Abrechnungszeitraum von", "period_to": "Abrechnungszeitraum bis",
    "total_costs": "Gesamtkosten (EUR)", "tenant_share": "Anteil Mieter (EUR)",
    "advance_payments": "Vorauszahlungen (EUR)", "balance": "Saldo (EUR)",
    "balance_type": "Nachzahlung oder Guthaben",
    "index_comparator": "Indexklausel: Schwelle", "index_unit": "Indexklausel: Einheit",
    "index_min_months": "Indexklausel: Mindestabstand zwischen zwei Anpassungen (Monate)",
    "index_base_month": "Indexklausel: Basismonat (ab diesem Indexstand wird gerechnet)",
    "renewal_years": "Verlängerung nach Ablauf der festen Mietzeit (Jahre, 0 = keine)",
}

# Questions that have no extracted value to confirm; the owner types the answer.
OWNER_FIELDS = {"index_min_months", "index_base_month", "renewal_years"}

ENUM_LABELS = {
    "commercial": "Gewerbe", "residential": "Wohnen", "true": "ja", "false": "nein",
    "none": "keine", "staffel": "Staffelmiete", "index": "Indexmiete",
    "automatic": "automatisch", "on_request": "auf Verlangen", "indefinite": "unbestimmte Zeit",
    "1y": "jeweils ein Jahr", "month_end": "Monatsende", "quarter_end": "Quartalsende",
    "year_end": "Jahresende", "term_end": "Ende der Mietzeit", "cash": "Barkaution",
    "bank_guarantee": "Bürgschaft", "additional_payment": "Nachzahlung", "credit": "Guthaben",
}

# Questions about the index clause's wording: field -> [(stored value, label)]
WORDING_CHOICES = {
    "index_comparator": [(">", "mehr als (die Schwelle selbst reicht nicht)"),
                         (">=", "mindestens (die Schwelle selbst reicht)")],
    "index_unit": [("percent", "Prozent"), ("points", "Indexpunkte")],
}
_BOOL_FIELDS = {"vat_applies", "notice_statutory"}
_INT_KINDS = {"int"}
# proposal field -> term field, where they differ
_TERM_OF = {name: term for term, names in contracts.SOURCE_FIELDS.items() for name in names
            if term in ("staffel_steps", "index_clause", "changes")}

REASONS = {
    "ocr_source": "Wert stammt aus einer Abschrift (Scan oder Foto)",
    "quote_not_found": "Zitat steht so nicht auf der Seite",
    "value_not_in_quote": "Wert folgt nicht aus dem Zitat",
    "injection": "Zitat steht in einem Text, der sich an KI-Systeme richtet",
    "conflict": "Dokument nennt verschiedene Werte",
    "unclear": "Text ist nicht eindeutig",
    "inconsistent": "passt nicht zu den übrigen Werten",
    "link_ambiguous": "mehrere Verträge passen",
    "owner_says_wrong": "von Ihnen als falsch markiert",
    "wording": "Wortlaut der Klausel nicht sicher erkannt",
    "base_month": "Die Klausel nennt keinen Basismonat; der Kalender braucht einen. Steht er "
                  "nicht im Vertrag, legen Sie fest, ab welchem Monat gerechnet wird (z. B. "
                  "der Monat der letzten Mietänderung).",
    "term_over": "Die feste Mietzeit liegt in der Vergangenheit. Steht im Vertrag, dass er "
                 "sich ohne Kündigung verlängert, und um wie viele Jahre?",
}


@dataclass
class Question:
    doc_id: str
    field: str
    value: Any
    not_found: bool
    reason: str
    pages: list[int]
    quote: str
    asked: list[str] = field(default_factory=list)  # the model's questions, if any

    @property
    def has_proposal(self) -> bool:
        """Wording questions have no extracted value to confirm."""
        return self.field not in WORDING_CHOICES and self.field not in OWNER_FIELDS

    @property
    def scalar(self) -> bool:
        return (self.field in WORDING_CHOICES or self.field in OWNER_FIELDS
                or FIELD_KINDS.get(self.field, "json") != "json")


class Stop(Exception):
    """The owner typed q."""


# --------------------------------------------------------------------------- finding questions


def spots_by_doc(con: sqlite3.Connection) -> dict[str, int]:
    """Documents whose transcribed pages still contain uncertain readings."""
    counts: dict[str, int] = {}
    for doc_id, text in con.execute("SELECT doc_id, text_raw FROM pages WHERE source = "
                                    "'ocr_llm' ORDER BY doc_id, page_no"):
        n = len(ocr.uncertain_spots(text))
        if n:
            counts[doc_id] = counts.get(doc_id, 0) + n
    return counts


def _unclear_rows(con: sqlite3.Connection, doc_id: str) -> dict[str, list[sqlite3.Row]]:
    try:
        rows = con.execute("SELECT field, page_no, quote, question FROM unclear "
                           "WHERE doc_id = ?", (doc_id,)).fetchall()
    except sqlite3.OperationalError:
        return {}
    out: dict[str, list] = {}
    for row in rows:
        out.setdefault(_TERM_OF.get(row[0], row[0]), []).append(row)
    return out


def open_questions(con: sqlite3.Connection) -> list[Question]:
    questions: list[Question] = []
    docs = con.execute("SELECT doc_id, doc_type FROM documents WHERE doc_type IS NOT NULL "
                       "ORDER BY doc_id").fetchall()
    for doc_id, doc_type in docs:
        terms = contracts.terms_of(con, doc_id)
        answered = contracts.answers_of(con, doc_id)
        unclear = _unclear_rows(con, doc_id)
        for name, term in terms.items():
            if name == "index_clause_quotes" or name in answered:
                continue
            if term["status"] != "review" and name not in unclear:
                continue
            rows = unclear.get(name, [])
            pages = term["pages"] or sorted({r[1] for r in rows})
            quote = term["quote"] or (rows[0][2] if rows else "")
            reason = "unclear" if rows and term["status"] != "review" else term["reason"]
            questions.append(Question(doc_id, name, term["value"], term["not_found"], reason,
                                      pages, quote, [r[3] for r in rows]))
        if doc_type == "lease":
            questions += _wording_questions(con, doc_id, terms, answered)
            questions += _renewal_question(doc_id, terms, answered)
    return questions


def _wording_questions(con, doc_id, terms, answered) -> list[Question]:
    clause = terms.get("index_clause")
    if not clause or clause["not_found"] or not clause["value"]:
        return []
    wording = rent_schedule.clause_wording(con, doc_id)
    wanted = [n for n in wording.unsure if n not in answered]
    if clause["value"].get("mode") == "automatic":
        wanted = [n for n in wanted if n != "index_min_months"]
    quote = " … ".join(q["quote"] for q in wording.quotes[:3])
    pages = sorted({q["page"] for q in wording.quotes})
    questions = [Question(doc_id, n, None, False, "wording", pages, quote) for n in wanted]
    # an amendment may set the base month (contract state), the lease itself may not
    current = contracts.state(con, doc_id, None).get("index_clause", {}).get("value") or {}
    if not current.get("base_month") and "index_base_month" not in answered:
        questions.append(Question(doc_id, "index_base_month", None, False, "base_month",
                                  pages, quote))
    return questions


def _renewal_question(doc_id, terms, answered, today: date | None = None) -> list[Question]:
    """A fixed term that has ended: does the contract renew, and by how many years? The
    calendar cannot compute the next notice deadline without it."""
    end_term = terms.get("term_end")
    end = parse_date(end_term["value"]) if end_term and not end_term["not_found"] else None
    renewal = terms.get("renewal_period", {}).get("value")
    if (end is None or end >= (today or date.today()) or renewal in ("1y", "indefinite")
            or "renewal_years" in answered):
        return []
    return [Question(doc_id, "renewal_years", None, False, "term_over", end_term["pages"],
                     end_term["quote"])]


# --------------------------------------------------------------------------- answers


def parse_value(name: str, text: str) -> Any:
    """The owner's input as the term stores it. Raises ValueError with a hint."""
    text = text.strip()
    if name in WORDING_CHOICES:
        return _choice(text, WORDING_CHOICES[name])
    if name == "index_min_months":
        if text in ("-", "0", "kein", "keiner"):
            return 0
        months = parse_int(text)
        if months is None or months < 0:
            raise ValueError("Bitte Anzahl Monate eingeben, 0 wenn der Vertrag keinen nennt.")
        return months
    if name == "renewal_years":
        if text.lower() in ("-", "nein", "kein", "keine"):
            return 0
        years = parse_int(text)
        if years is None or years < 0:
            raise ValueError("Bitte Anzahl Jahre eingeben, 0 wenn er sich nicht verlängert.")
        return years
    kind = "month" if name == "index_base_month" else FIELD_KINDS[name]
    if kind in ("money", "decimal"):
        number = parse_decimal(text)
        if number is None:
            raise ValueError("Bitte eine Zahl eingeben, z. B. 1.250,00")
        return f"{number:.2f}" if kind == "money" else format(number.normalize(), "f")
    if kind in _INT_KINDS:
        number = parse_int(text)
        if number is None:
            raise ValueError("Bitte eine ganze Zahl eingeben.")
        return number
    if kind == "date":
        day = parse_date(text)
        if day is None:
            raise ValueError("Bitte ein Datum eingeben, z. B. 31.12.2027")
        return day.isoformat()
    if kind == "month":
        found = months_in(text) | set(re.findall(r"\b\d{4}-\d{2}\b", text))
        if len(found) != 1:
            raise ValueError("Bitte einen Monat eingeben, z. B. 10/2021")
        return found.pop()
    if kind == "enum":
        value = _choice(text, [(v, ENUM_LABELS.get(v, v)) for v in ENUM_VALUES[name]])
        return value == "true" if name in _BOOL_FIELDS else value
    return text  # text fields: as typed


def _choice(text: str, choices: list[tuple[str, str]]) -> str:
    lowered = text.lower()
    for i, (value, label) in enumerate(choices, 1):
        if lowered in (str(i), value.lower(), label.lower(), label.lower().split(" (")[0]):
            return value
    options = ", ".join(f"{i} = {label}" for i, (_, label) in enumerate(choices, 1))
    raise ValueError(f"Bitte wählen: {options}")


def show(name: str, value: Any, not_found: bool = False) -> str:
    """A value as the owner reads it."""
    if not_found:
        return "steht nicht im Vertrag"
    if value is None:
        return "kein Wert"
    if isinstance(value, bool):
        return "ja" if value else "nein"
    if name == "staffel_steps" and isinstance(value, list):
        return "; ".join(f"ab {_date(s.get('from'))}: {s.get('amount')} EUR" for s in value) \
            or "keine"
    if name == "changes" and isinstance(value, list):
        return "; ".join(f"{LABELS.get(str(c.get('field')), c.get('field'))} -> "
                         f"{c.get('value')}" for c in value) or "keine"
    if name == "index_clause" and isinstance(value, dict):
        mode = ENUM_LABELS.get(str(value.get("mode")), value.get("mode"))
        return (f"Index {value.get('index')}, Basis {value.get('base_month')}, "
                f"Schwelle {value.get('threshold_percent')}, Anpassung {mode}")
    if isinstance(value, str) and FIELD_KINDS.get(name) == "date":
        return _date(value)
    if isinstance(value, str) and value in ENUM_LABELS and FIELD_KINDS.get(name) == "enum":
        return ENUM_LABELS[value]
    return str(value)


def _date(value: Any) -> str:
    day = parse_date(value)
    return f"{day:%d.%m.%Y}" if day else str(value)


# --------------------------------------------------------------------------- answering


def answer(con: sqlite3.Connection, q: Question, action: str, text: str = "") -> Any:
    """Store the owner's answer to a value question. action: confirm | correct | absent |
    wrong. Raises ValueError (with a hint for the owner) when the answer does not fit."""
    if action == "confirm":
        if not q.has_proposal or (q.value is None and not q.not_found):
            raise ValueError("Es gibt keinen Vorschlag zum Bestätigen. Bitte Wert eingeben.")
        if q.not_found:
            contracts.save_answer(con, q.doc_id, q.field, "absent")
            return None
        contracts.save_answer(con, q.doc_id, q.field, "confirmed", q.value)
        return q.value
    if action == "absent":
        if not (q.scalar and q.has_proposal):
            raise ValueError("Diese Frage braucht eine Auswahl.")
        contracts.save_answer(con, q.doc_id, q.field, "absent")
        return None
    if action == "wrong":
        if q.scalar:
            raise ValueError("Bitte den richtigen Wert eingeben.")
        contracts.save_answer(con, q.doc_id, q.field, "wrong", q.value)
        return q.value
    if action == "correct":
        if not q.scalar:
            raise ValueError("Listen lassen sich nur bestätigen oder als falsch markieren.")
        value = parse_value(q.field, text)
        contracts.save_answer(con, q.doc_id, q.field, "corrected", value)
        return value
    raise ValueError(f"Unbekannte Aktion {action!r}.")


def apply_reading(con: sqlite3.Connection, doc_id: str, page_no: int, start: int, mark: str,
                  new: str, embedder: Embedder | None = None) -> str:
    """Replace one uncertain mark in a page's text by what the owner read. `mark` must
    still stand at `start`, so a stale page never gets the wrong spot replaced. Returns
    the new page text."""
    text = store.page_text(con, doc_id, page_no)
    if text[start:start + len(mark)] != mark or not ocr.UNCERTAIN.fullmatch(mark):
        raise ValueError("Die Stelle hat sich geändert. Bitte Seite neu laden.")
    text = text[:start] + new + text[start + len(mark):]
    store.replace_page_texts(con, doc_id, {page_no: text}, source="ocr_llm", embedder=embedder)
    return text


def find_question(con: sqlite3.Connection, doc_id: str, field: str) -> Question:
    for q in open_questions(con):
        if q.doc_id == doc_id and q.field == field:
            return q
    raise ValueError("Diese Frage ist schon beantwortet oder gibt es nicht mehr.")

# --------------------------------------------------------------------------- dialogue


Ask = Callable[[str], str]
Say = Callable[[str], None]


def _read(ask: Ask, prompt: str) -> str:
    answer = ask(prompt).strip()
    if answer.lower() == "q":
        raise Stop
    return answer


def clarify_readings(con: sqlite3.Connection, ask: Ask, say: Say,
                     embedder: Embedder | None = None, tally: dict | None = None) -> int:
    """Ask about every [?...?] and [unleserlich] mark. Returns the number answered."""
    tally = tally if tally is not None else {}
    tally.setdefault("readings", 0)
    pages = con.execute("SELECT doc_id, page_no, text_raw FROM pages WHERE source = 'ocr_llm' "
                        "ORDER BY doc_id, page_no").fetchall()
    for doc_id, page_no, text in pages:
        spots = ocr.uncertain_spots(text)
        if not spots:
            continue
        replacements: list[tuple[int, int, str]] = []
        try:
            for spot in spots:
                reading = spot.group(1)
                say("")
                say(f"{doc_id}, Seite {page_no}: unsichere Stelle in der Abschrift")
                say(f"  … {_context(text, spot)} …")
                say(f"  Gelesen: \"{reading}\"" if reading else "  Gelesen: nicht lesbar")
                options = ("Enter = stimmt, " if reading else "") + \
                    "Text eingeben = so steht es da, x = auch im Original nicht lesbar, " \
                    "s = später, q = beenden"
                while True:
                    answer = _read(ask, f"  Was steht dort? ({options}): ")
                    if answer == "" and not reading:
                        continue
                    break
                if answer.lower() == "s":
                    continue
                new = reading if answer == "" else (
                    NOT_IN_ORIGINAL if answer.lower() == "x" else answer)
                replacements.append((spot.start(), spot.end(), new))
        finally:
            if replacements:
                for start, end, new in sorted(replacements, reverse=True):
                    text = text[:start] + new + text[end:]
                store.replace_page_texts(con, doc_id, {page_no: text}, source="ocr_llm",
                                         embedder=embedder)
                tally["readings"] += len(replacements)
    return tally["readings"]


def _context(text: str, spot: re.Match, width: int = 70) -> str:
    before = text[max(0, spot.start() - width):spot.start()]
    after = text[spot.end():spot.end() + width]
    return " ".join(f"{before}>>{spot.group(0)}<<{after}".split())


def clarify_values(con: sqlite3.Connection, ask: Ask, say: Say,
                   tally: dict | None = None) -> int:
    """Ask about every open value. Returns the number answered."""
    tally = tally if tally is not None else {}
    tally.setdefault("values", 0)
    questions = open_questions(con)
    for i, q in enumerate(questions, 1):
        say("")
        say(f"[{i}/{len(questions)}] {q.doc_id}, Seite {', '.join(map(str, q.pages)) or '?'}: "
            f"{LABELS.get(q.field, q.field)}")
        say(f"  Grund: {REASONS.get(q.reason, q.reason)}")
        for text in q.asked:
            say(f"  Frage: {text}")
        if q.quote:
            say(f"  Text: \"{q.quote}\"")
        has_proposal = q.has_proposal
        if has_proposal:
            say(f"  Vorschlag: {show(q.field, q.value, q.not_found)}")
        if q.field in WORDING_CHOICES:
            say("  " + ", ".join(f"{n} = {label}"
                                 for n, (_, label) in enumerate(WORDING_CHOICES[q.field], 1)))
        if q.scalar:
            options = ("Enter = Vorschlag stimmt, " if has_proposal else "") + \
                "Wert eingeben = Korrektur, " + \
                ("- = steht nicht im Vertrag, " if has_proposal else "") + "s = später, q = beenden"
        else:
            options = "Enter = stimmt, f = falsch, s = später, q = beenden"
        while True:
            typed = _read(ask, f"  Was steht im Vertrag? ({options}): ")
            if typed.lower() == "s":
                break
            if typed == "":
                action = "confirm"
            elif typed == "-" and q.scalar:
                action = "absent"
            elif typed.lower() == "f" and not q.scalar:
                action = "wrong"
            elif q.scalar:
                action = "correct"
            else:
                say(f"  Bitte: {options}")
                continue
            try:
                value = answer(con, q, action, typed)
            except ValueError as exc:
                say(f"  {exc}")
                continue
            if action == "correct":
                say(f"  gespeichert: {show(q.field, value)}")
            tally["values"] += 1
            break
    return tally["values"]


def run(con: sqlite3.Connection, ask: Ask = input, say: Say = print,
        embedder: Embedder | None = None) -> dict:
    tally = {"readings": 0, "values": 0}
    stopped = False
    try:
        clarify_readings(con, ask, say, embedder, tally)
        clarify_values(con, ask, say, tally)
    except Stop:
        stopped = True
    return {**tally, "stopped": stopped, "spots_left": spots_by_doc(con),
            "questions_left": len(open_questions(con))}
