"""Rent adjustment calendar: what is due when, computed from verified terms.

For every lease, after all amendments:
  - staffel      the next staffel steps with date and amount
  - index        whether the index clause's threshold is reached, since which month, the
                 resulting rent and from when it can apply (automatic clauses: from the month
                 after the index change, step by step; clauses "on request": from the month
                 after the request is received, not earlier than the minimum interval after
                 the last change)
  - option       the latest day to exercise a renewal option
  - term end     the end of a fixed term, and for renewing terms the latest notice day

The tool proposes dates and amounts. It sends nothing, and it does not judge whether a
clause is valid. Every entry carries the source document, the status of the values it
used (a value from the review list is marked unverified), and its assumptions.

Index values come from a CSV file (month,value). The repository ships an invented series
for the test corpus; real contracts need the official series.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from lease_desk import contracts, deadlines
from lease_desk.normalize import normalize
from lease_desk.values import MONTHS, parse_date, parse_decimal

DISCLAIMER = "Berechnung aus den Vertragswerten, keine Rechtsberatung."


@dataclass
class Event:
    when: date
    doc_id: str
    kind: str  # staffel | index | option | notice | term_end
    title: str
    details: list[str] = field(default_factory=list)
    verified: bool = True
    sources: list[str] = field(default_factory=list)  # "D04 S. 1"

    @property
    def uid(self) -> str:
        return f"{self.doc_id}-{self.kind}-{self.when.isoformat()}"


# --------------------------------------------------------------------------- index series


@dataclass(frozen=True)
class IndexSeries:
    values: dict[str, Decimal]  # "2023-09" -> Decimal("118.6")
    name: str

    @classmethod
    def from_csv(cls, path: Path) -> IndexSeries:
        """month,value lines; also accepts download formats such as "2023;September;118,6",
        "09/2023;118,6" or "2023-09;118,6". Lines without a month and a value are skipped."""
        raw = Path(path).read_bytes()
        text = raw.decode("utf-8") if _is_utf8(raw) else raw.decode("cp1252")
        values: dict[str, Decimal] = {}
        for line in text.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            month = _month_key(line)
            numbers = re.findall(r"(?<![\d/.-])\d{2,3}[.,]\d(?:\d)?(?![\d/-])", line)
            if month and numbers:
                values[month] = Decimal(numbers[-1].replace(",", "."))
        if not values:
            raise ValueError(f"{path}: no 'month,value' lines found")
        return cls(dict(sorted(values.items())), Path(path).name)

    def available(self, as_of: date) -> list[str]:
        """Months whose value is published by `as_of`. Assumption: a month's value is
        available at the end of the following month."""
        def published(month: str) -> date:
            year, mon = map(int, month.split("-"))
            return deadlines.month_end(year, mon + 1)

        return sorted(m for m in self.values if published(m) <= as_of)


def _is_utf8(raw: bytes) -> bool:
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _month_key(line: str) -> str | None:
    if m := re.search(r"\b(\d{4})-(\d{2})\b", line):
        return f"{m[1]}-{m[2]}"
    if m := re.search(r"\b(\d{1,2})/(\d{4})\b", line):
        return f"{m[2]}-{int(m[1]):02d}"
    lowered = line.lower()
    if m := re.search(r"\b(\d{4})\b", lowered):
        for name, number in MONTHS.items():
            if re.search(rf"\b{name}\b", lowered):
                return f"{m[1]}-{number:02d}"
    return None


def _month_label(month: str) -> str:
    year, mon = month.split("-")
    return f"{mon}/{year}"


def _publication(month: str) -> date:
    year, mon = map(int, month.split("-"))
    return deadlines.month_end(year, mon + 1)


def _first_of_next_month(day: date) -> date:
    return deadlines.month_end(day.year, day.month) + timedelta(days=1)


@dataclass
class ClauseWording:
    comparator: str  # ">" ("mehr als") or ">=" ("mindestens", "um ... oder mehr")
    unit: str  # percent | points
    min_months: int | None  # minimum interval since the last change, if the contract says so
    quotes: list[dict]
    # what the patterns could not read and the owner has not answered yet
    unsure: list[str] = field(default_factory=list)
    base_month: str | None = None  # the owner's answer when the clause names no base month
    # "on request" clauses: a request received after this day of the month takes effect a
    # month later ("Zugang bis zum 20. des Monats")
    cutoff_day: int | None = None


def clause_wording(con: sqlite3.Connection, doc_id: str) -> ClauseWording:
    """Comparator, unit and minimum interval of an index clause, read from its wording.
    The owner's answers (private clarify) come first; what neither the answers nor the
    patterns settle is listed in `unsure`."""
    term = contracts.terms_of(con, doc_id).get("index_clause_quotes")
    quotes = term["value"] if term else []
    answers = contracts.answers_of(con, doc_id)
    unsure: list[str] = []

    def answered(name: str):
        answer = answers.get(name)
        return answer["value"] if answer and answer["kind"] == "corrected" else None

    text = normalize(" ".join(q["quote"] for q in quotes)).lower()
    # "mindestens 10 Prozent" includes 10; "mehr als 5 Prozent" / "über 5" does not.
    # \büber\b keeps "gegenüber" (in almost every clause) from counting as "über".
    if answered("index_comparator"):
        comparator = answered("index_comparator")
    elif re.search(r"mindestens|oder mehr", text):
        comparator = ">="
    elif re.search(r"mehr als|\büber\b|übersteig", text):
        comparator = ">"
    else:
        comparator = ">="
        unsure.append("index_comparator")
    if answered("index_unit"):
        unit = answered("index_unit")
    elif re.search(r"\bpunkte?n?\b", text):
        unit = "points"
    elif re.search(r"prozent|%|v\.\s?h\.|vom hundert", text):
        unit = "percent"
    else:
        unit = "percent"
        unsure.append("index_unit")
    # The minimum interval is often in a neighbouring paragraph: search the clause's section.
    min_months = None
    cutoff_day = None
    pages = {q["page"] for q in quotes}
    for page in sorted(pages):
        row = con.execute("SELECT text_raw FROM pages WHERE doc_id = ? AND page_no = ?",
                          (doc_id, page)).fetchone()
        page_text = normalize(row[0]).lower() if row else ""
        if re.search(r"frühestens nach ablauf eines jahres|frühestens nach (zwölf|12) monat",
                     page_text):
            min_months = 12
        # "sofern der Zugang bis zum 20. des Monats erfolgt ist, andernfalls zum 1. des
        # übernächsten Monats"
        if m := re.search(r"zugang[^.]{0,60}?bis zum (\d{1,2})\s*\.\s*(?:des|eines) "
                          r"(?:laufenden )?monats", page_text):
            cutoff_day = int(m[1]) if 1 <= int(m[1]) <= 28 else None
    if answered("index_min_months") is not None:
        min_months = answered("index_min_months") or None  # 0: the contract names none
    elif min_months is None:
        unsure.append("index_min_months")
    return ClauseWording(comparator, unit, min_months, quotes, unsure,
                         answered("index_base_month"), cutoff_day)


def index_event(con: sqlite3.Connection, doc_id: str, state: dict, series: IndexSeries,
                as_of: date) -> Event | None:
    clause_term = state.get("index_clause")
    rent_term = state.get("rent_net_monthly")
    if not clause_term or not rent_term:
        return None
    clause = clause_term["value"] or {}
    wording = clause_wording(con, doc_id)
    base_month = clause.get("base_month") or wording.base_month
    threshold = clause.get("threshold_percent")
    if not base_month or threshold is None or base_month not in series.values:
        missing = "Basismonat" if not base_month else (
            "Schwelle" if threshold is None else
            f"Indexwert für {_month_label(base_month)} in {series.name}")
        return Event(as_of, doc_id, "index", f"Indexklausel: {missing} fehlt",
                     ["Bitte Klausel manuell prüfen."
                      + (" Den Basismonat fragt `private clarify`." if not base_month else "")],
                     verified=False, sources=[f"{doc_id}"])
    base = series.values[base_month]
    threshold = Decimal(str(threshold))
    rent = parse_decimal(rent_term["value"])
    available = [m for m in series.available(as_of) if m > base_month]
    verified = clause_term["status"] == "accepted" and rent_term["status"] == "accepted"
    sources = sorted({f"{clause_term['source_doc']} S. {p}" for p in clause_term["pages"]}
                     | {f"{rent_term['source_doc']} S. {p}" for p in rent_term["pages"]})

    def change(month: str, since: str = base_month) -> Decimal:
        value, start = series.values[month], series.values[since]
        return value - start if wording.unit == "points" else (value / start - 1) * 100

    def reached(month: str, since: str = base_month) -> bool:
        return change(month, since) > threshold if wording.comparator == ">" else \
            change(month, since) >= threshold

    hit = next((m for m in available if reached(m)), None)
    unit = "Punkte" if wording.unit == "points" else "%"
    rule = f"{'mehr als' if wording.comparator == '>' else 'mindestens'} {threshold} {unit}"
    details = [f"Basis: {_month_label(base_month)} = {base} ({series.name})", f"Schwelle: {rule}"]
    assumptions = ["Ein Indexwert gilt am Ende des Folgemonats als veröffentlicht."]
    if not clause.get("base_month"):
        details.append(f"Basismonat {_month_label(base_month)} laut Ihrer Antwort; die Klausel "
                       "nennt keinen.")
    named = str(clause.get("index") or "")
    if named and not re.search(r"verbraucherpreisindex|\bvpi\b", normalize(named).lower()):
        assumptions.append(f"Die Klausel nennt \"{named}\". Gerechnet ist mit der hinterlegten "
                           f"Reihe {series.name}; ob sie an deren Stelle tritt, ist nicht "
                           "geprüft.")
        verified = False
    if "index_comparator" in wording.unsure:
        assumptions.append("Wortlaut der Schwelle nicht erkannt, 'mindestens' angenommen; "
                           "bitte klären (private clarify).")
    if "index_unit" in wording.unsure:
        assumptions.append("Einheit der Schwelle nicht erkannt, Prozent angenommen; "
                           "bitte klären (private clarify).")
    if {"index_comparator", "index_unit"} & set(wording.unsure):
        verified = False

    if hit is None:
        latest = available[-1] if available else base_month
        details.append(f"Stand {_month_label(latest)} = {series.values[latest]}, "
                       f"Veränderung {change(latest):.1f} {unit}: Schwelle nicht erreicht.")
        return Event(as_of, doc_id, "index", "Indexklausel: Schwelle noch nicht erreicht",
                     details + [f"Annahme: {a}" for a in assumptions], verified, sources)

    latest = available[-1]
    factor = series.values[latest] / base
    new_rent = (rent * factor).quantize(Decimal("0.01"), ROUND_HALF_UP)
    details.append(f"Schwelle erreicht mit {_month_label(hit)} = {series.values[hit]} "
                   f"({change(hit):.1f} {unit}), veröffentlicht bis {_publication(hit):%d.%m.%Y}.")
    details.append(f"Neuester Wert {_month_label(latest)} = {series.values[latest]}: "
                   f"Nettomiete {rent:.2f} EUR -> {new_rent:.2f} EUR "
                   f"(Faktor {factor:.4f}).")

    if clause.get("mode") == "automatic":
        # Each change is measured from the previous one ("jeweils gegenüber der letzten
        # Änderung"), so the steps are chained and rounded to cents one by one.
        details.pop()  # the one-step factor above does not apply
        since, current = base_month, rent
        steps = []
        for month in available:
            if month > since and reached(month, since):
                current = (current * series.values[month] / series.values[since]).quantize(
                    Decimal("0.01"), ROUND_HALF_UP)
                steps.append((month, _first_of_next_month(
                    deadlines.month_end(*map(int, month.split("-")))), current))
                since = month
        for month, effective, amount in steps:
            details.append(f"Stufe: {_month_label(month)} = {series.values[month]}, "
                           f"Nettomiete ab {effective:%d.%m.%Y}: {amount:.2f} EUR.")
        details.append(f"Seit {_month_label(since)}: Veränderung {change(latest, since):.1f} "
                       f"{unit} bis {_month_label(latest)}, nächste Stufe noch nicht erreicht.")
        details.append("Klausel: Anpassung ohne Erklärung ab dem Folgemonat der Indexänderung, "
                       "jeweils gegenüber der letzten Änderung.")
        assumptions.append(f"Seit {_month_label(base_month)} ist keine andere Mietänderung "
                           "erfasst.")
        last_effective = steps[-1][1]
        title = (f"Indexmiete laut Klausel {current:.2f} EUR seit {last_effective:%d.%m.%Y} "
                 f"({len(steps)} Stufe{'n' if len(steps) > 1 else ''} seit "
                 f"{_month_label(base_month)})")
        when = max(as_of, last_effective)
    else:
        last_change = parse_date(_last_change(con, doc_id, rent_term, state, as_of))
        cutoff = wording.cutoff_day
        earliest = _first_of_next_month(as_of)
        if cutoff and as_of.day > cutoff:  # too late for next month
            earliest = _first_of_next_month(earliest)
        if last_change and wording.min_months:
            floor = deadlines.add_months(last_change, wording.min_months)
            details.append(f"Letzte Mietänderung {last_change:%d.%m.%Y}; Mindestabstand "
                           f"{wording.min_months} Monate laut Vertrag: frühestens ab "
                           f"{floor:%d.%m.%Y}.")
            earliest = max(earliest, floor)
        elif "index_min_months" in wording.unsure:
            assumptions.append("Kein Mindestabstand seit der letzten Änderung im Vertrag "
                               "gefunden; bitte prüfen (private clarify).")
        before = earliest - timedelta(days=1)
        deadline = before.replace(day=cutoff) if cutoff else before
        title = (f"Indexanpassung verlangen: {new_rent:.2f} EUR ab {earliest:%d.%m.%Y} "
                 f"bei Zugang bis {deadline:%d.%m.%Y}")
        if cutoff:
            details.append(f"Klausel: Anpassung auf schriftliches Verlangen ab dem Folgemonat "
                           f"des Zugangs, wenn es bis zum {cutoff}. zugeht, sonst ab dem "
                           f"übernächsten Monat; nicht rückwirkend.")
        else:
            details.append("Klausel: Anpassung auf schriftliches Verlangen ab dem Folgemonat "
                           "des Zugangs; nicht rückwirkend.")
        when = as_of if _publication(hit) <= as_of else _publication(hit)
    for quote in wording.quotes[:2]:
        details.append(f"Zitat ({doc_id} S. {quote['page']}): \"{quote['quote']}\"")
    details += [f"Annahme: {a}" for a in assumptions]
    return Event(when, doc_id, "index", title, details, verified, sources)


def _last_change(con: sqlite3.Connection, lease_id: str, rent_term: dict,
                 state: dict | None = None, as_of: date | None = None) -> str | None:
    """Date of the last rent change: the amendment's effective date, else the latest staffel
    step that has begun, else the term start."""
    source = rent_term["source_doc"]
    if source != lease_id:
        row = con.execute("SELECT effective_from FROM documents WHERE doc_id = ?",
                          (source,)).fetchone()
        return row[0] if row else None
    steps = [parse_date(s.get("from"))
             for s in ((state or {}).get("staffel_steps", {}).get("value") or [])]
    begun = [s for s in steps if s and (as_of is None or s <= as_of)]
    if begun:
        return max(begun).isoformat()
    start = contracts.terms_of(con, lease_id).get("term_start", {})
    return None if start.get("not_found", True) else start["value"]


# --------------------------------------------------------------------------- other events


def staffel_events(doc_id: str, state: dict, as_of: date) -> list[Event]:
    term = state.get("staffel_steps")
    if not term or not term["value"]:
        return []
    events = []
    for step in term["value"]:
        when = parse_date(step.get("from"))
        if when and when > as_of:
            amount = parse_decimal(step.get("amount"))
            events.append(Event(
                when, doc_id, "staffel", f"Staffelmiete: Nettomiete {amount:.2f} EUR",
                [f"Staffelstufe laut Vertrag ab {when:%d.%m.%Y}."],
                term["status"] == "accepted",
                [f"{term['source_doc']} S. {p}" for p in term["pages"]]))
    return events


def term_events(doc_id: str, state: dict, as_of: date) -> list[Event]:
    events: list[Event] = []

    def value(name):
        term = state.get(name)
        return (term["value"], term) if term else (None, None)

    term_end, end_term = value("term_end")
    end = parse_date(term_end)
    if not end:
        return events
    sources = [f"{end_term['source_doc']} S. {p}" for p in end_term["pages"]]
    verified = end_term["status"] == "accepted"
    months, months_term = value("option_exercise_months")
    count, _ = value("option_count")
    if months and count:
        result = deadlines.option_exercise(end, int(months))
        if result.result and result.result >= as_of:
            events.append(Event(result.result, doc_id, "option",
                                f"Option spätestens ausüben (Mietende {end:%d.%m.%Y})",
                                result.steps, verified and months_term["status"] == "accepted",
                                sources))
    years = renewal_years(state)
    notice, notice_term = value("notice_period_months")
    if years and notice:
        # the first term end whose notice deadline has not passed yet
        while deadlines.latest_receipt(end, int(notice)) < as_of:
            end = deadlines.add_months(end + timedelta(days=1), 12 * years) - timedelta(days=1)
        latest = deadlines.notice_latest(end, int(notice))
        span = "ein Jahr" if years == 1 else f"{years} Jahre"
        events.append(Event(latest.result, doc_id, "notice",
                            f"Letzter Tag für die Kündigung zum {end:%d.%m.%Y}",
                            [*latest.steps, f"Ohne Kündigung verlängert sich der Vertrag "
                             f"um {span}."], verified and notice_term["status"] == "accepted",
                            sources))
    elif end >= as_of:
        events.append(Event(end, doc_id, "term_end", "Ende der festen Mietzeit",
                            [f"Mietende {end:%d.%m.%Y}."], verified, sources))
    return events


def renewal_years(state: dict) -> int | None:
    """Years a fixed term renews by unless notice is given: one for renewal_period 1y,
    otherwise the owner's answer (private clarify; 0 means it does not renew)."""
    renewal = state.get("renewal_period", {}).get("value")
    if renewal == "1y":
        return 1
    answer = state.get("renewal_years", {}).get("value")
    return int(answer) if answer is not None else None


def calendar(con: sqlite3.Connection, series: IndexSeries | None, as_of: date,
             horizon_months: int = 36) -> list[Event]:
    return calendar_with_notes(con, series, as_of, horizon_months)[0]


def calendar_with_notes(con: sqlite3.Connection, series: IndexSeries | None, as_of: date,
                        horizon_months: int = 36) -> tuple[list[Event], dict[str, list[str]]]:
    """The events within the horizon, and per lease the reasons it has none (or why part of
    it was not checked), so that a lease never just drops out of the calendar."""
    until = deadlines.add_months(as_of, horizon_months)
    events: list[Event] = []
    notes: dict[str, list[str]] = {}
    leases = [r[0] for r in con.execute(
        "SELECT doc_id FROM documents WHERE doc_type = 'lease' ORDER BY doc_id")]
    for lease in leases:
        state = contracts.state(con, lease, None)
        mine = staffel_events(lease, state, as_of) + term_events(lease, state, as_of)
        if series is not None:
            event = index_event(con, lease, state, series, as_of)
            if event:
                mine.append(event)
        inside = [e for e in mine if e.when <= until]
        events += inside
        lines = _notes(state, as_of, series, inside, [e for e in mine if e.when > until])
        if lines:
            notes[lease] = lines
    return sorted(events, key=lambda e: (e.when, e.doc_id)), notes


def _notes(state: dict, as_of: date, series: IndexSeries | None, inside: list[Event],
           later: list[Event]) -> list[str]:
    def value(name):
        return state.get(name, {}).get("value")

    lines = []
    clause = value("index_clause")
    if clause and series is None:
        lines.append("Indexklausel vorhanden, aber keine Indexreihe hinterlegt (CSV im Ordner "
                     "index bzw. --index): nicht geprüft.")
    kinds = {e.kind for e in inside}
    steps = [parse_date(s.get("from")) for s in value("staffel_steps") or []]
    steps = [s for s in steps if s]
    if steps and max(steps) <= as_of and "staffel" not in kinds:
        lines.append(f"Staffelmiete: alle Stufen liegen zurück (letzte ab "
                     f"{max(steps):%d.%m.%Y}).")
    end = parse_date(value("term_end"))
    notice, to = value("notice_period_months"), value("notice_to")
    terms = f"Kündigungsfrist {notice} Monate" + (f" zum {_NOTICE_TO.get(to, to)}" if to else "") \
        if notice else "keine Kündigungsfrist ausgelesen"
    if kinds & {"option", "notice", "term_end"}:
        pass  # the term has a date in the calendar
    elif end is None:
        lines.append(f"Kein festes Mietende ausgelesen (unbestimmte Zeit); {terms}.")
        start, waiver = parse_date(value("term_start")), value("notice_waiver_months")
        if start and waiver:
            last = deadlines.add_months(start, int(waiver)) - timedelta(days=1)
            lines.append(f"Kündigungsverzicht {waiver} Monate ab Mietbeginn: Kündigung "
                         f"frühestens zum {last:%d.%m.%Y}"
                         + (" (abgelaufen)." if last < as_of else "."))
    elif end < as_of and renewal_years(state) is None:
        lines.append(f"Feste Mietzeit endete am {end:%d.%m.%Y}. Ob und um wie viel sich der "
                     "Vertrag verlängert, steht nicht in den Werten; `private clarify` fragt "
                     "danach.")
    elif end < as_of and renewal_years(state) == 0:
        lines.append(f"Feste Mietzeit endete am {end:%d.%m.%Y}; laut Ihrer Antwort ohne "
                     f"automatische Verlängerung. {terms}.")
    for event in sorted((e for e in later if e.kind not in kinds), key=lambda e: e.when)[:2]:
        lines.append(f"Nächster Termin außerhalb des Zeitraums: {event.when:%d.%m.%Y} "
                     f"{event.title}.")
    if clause and series is not None and "index" not in kinds:
        lines.append("Indexklausel: keine Prüfung möglich.")
    return lines or ([] if inside else ["Keine Termine aus den ausgelesenen Werten."])


_NOTICE_TO = {"month_end": "Monatsende", "quarter_end": "Quartalsende",
              "year_end": "Jahresende", "term_end": "Ende der Mietzeit"}
