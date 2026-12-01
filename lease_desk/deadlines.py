"""Deadline calculator. Code computes dates; a model never does.

Every rule takes typed parameters and returns the result, the steps that lead to it,
the assumptions it made and, for statutory rules, the provision. It calculates; it does
not judge whether a clause is valid or how a court would read it.

Rules:
  option_exercise      latest day an option must be received (N months before term end)
  notice_latest        latest receipt for a notice to a given end date (N months before)
  contract_notice      earliest end for a notice received on a date, contractual period
                       (to month, quarter or year end, or to the end of a renewing term)
  bgb_580a_2           commercial premises, statutory: by the 3rd working day of a quarter
                       to the end of the next quarter (§ 580a Abs. 2 BGB)
  bgb_573c_1           residential, statutory: by the 3rd working day of a month to the end
                       of the month after next; +3 months for the landlord after 5 and 8 years
                       of tenancy (§ 573c Abs. 1 BGB)

Working days: Monday to Friday, plus Saturday where it counts, minus public holidays.
Whether Saturday counts is a legal question; when the answer changes the result, both
variants are returned and `result` is None. Holidays are the nationwide ones unless a
federal state (e.g. "BY", "NW") is given.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

import holidays
from pydantic import BaseModel, ConfigDict

DISCLAIMER = "Berechnung auf Grundlage der angegebenen Werte, keine Rechtsberatung."
SAT_YES, SAT_NO = "samstag_zaehlt", "samstag_zaehlt_nicht"


@dataclass
class DeadlineResult:
    rule: str
    result: date | None
    variants: dict[str, date] = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    legal_basis: str | None = None
    disclaimer: str = DISCLAIMER

    def as_dict(self) -> dict:
        return {
            "rule": self.rule,
            "result": self.result.isoformat() if self.result else None,
            "variants": {k: v.isoformat() for k, v in self.variants.items()},
            "steps": self.steps, "assumptions": self.assumptions,
            "legal_basis": self.legal_basis, "disclaimer": self.disclaimer,
        }


# --------------------------------------------------------------------------- calendar


def add_months(day: date, months: int) -> date:
    """Same day n months later; clamps to the month's last day (31.08. - 6 -> 28./29.02.)."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last))


def month_end(year: int, month: int) -> date:
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def _fmt(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def is_working_day(day: date, saturday_counts: bool, state: str | None = None) -> bool:
    if day.weekday() == 6 or (day.weekday() == 5 and not saturday_counts):
        return False
    return day not in holidays.country_holidays("DE", subdiv=state, years=day.year)


def nth_working_day(year: int, month: int, n: int, saturday_counts: bool,
                    state: str | None = None) -> date:
    day, count = date(year, month, 1), 0
    while True:
        if is_working_day(day, saturday_counts, state):
            count += 1
            if count == n:
                return day
        day += timedelta(days=1)


def latest_receipt(end: date, months: int) -> date:
    """A notice period of N months to `end` must start (be received) by this day."""
    return add_months(end + timedelta(days=1), -months) - timedelta(days=1)


# --------------------------------------------------------------------------- contractual


def option_exercise(term_end: date, months_before: int) -> DeadlineResult:
    latest = latest_receipt(term_end, months_before)
    return DeadlineResult(
        "option_exercise", latest,
        steps=[f"Mietende {_fmt(term_end)}", f"{months_before} Monate vor Ablauf",
               f"Erklärung muss spätestens am {_fmt(latest)} zugehen"],
        assumptions=["Maßgeblich ist der Zugang der Erklärung beim Vertragspartner."],
    )


def notice_latest(end: date, months: int) -> DeadlineResult:
    latest = latest_receipt(end, months)
    return DeadlineResult(
        "notice_latest", latest,
        steps=[f"gewünschtes Ende {_fmt(end)}", f"Kündigungsfrist {months} Monate",
               f"Kündigung muss spätestens am {_fmt(latest)} zugehen"],
        assumptions=["Maßgeblich ist der Zugang der Kündigung."],
    )


def _period_ends(start: date, notice_to: str):
    step = {"month_end": 1, "quarter_end": 3, "year_end": 12}[notice_to]
    month = start.month
    if notice_to == "quarter_end":
        month = ((start.month - 1) // 3 + 1) * 3
    elif notice_to == "year_end":
        month = 12
    while True:
        yield month_end(start.year, month)
        month += step


def contract_notice(receipt: date, months: int,
                    notice_to: Literal["month_end", "quarter_end", "year_end", "term_end"],
                    term_end: date | None = None, renewal_years: int | None = None,
                    not_before: date | None = None) -> DeadlineResult:
    steps = [f"Zugang der Kündigung {_fmt(receipt)}", f"Frist {months} Monate"]
    assumptions = ["Maßgeblich ist der Zugang der Kündigung."]
    if notice_to == "term_end":
        if term_end is None:
            raise ValueError("notice_to term_end needs term_end")
        end = term_end
        while latest_receipt(end, months) < receipt:
            deadline = _fmt(latest_receipt(end, months))
            if not renewal_years:
                steps.append(f"Zugang nach dem {deadline}: zu spät für das Mietende "
                             f"{_fmt(end)}, keine Verlängerung vereinbart")
                return DeadlineResult("contract_notice", None, steps=steps,
                                      assumptions=assumptions)
            steps.append(f"zu spät für {_fmt(end)} (Zugang bis {deadline}), "
                         f"Verlängerung um {renewal_years} Jahr(e)")
            end = add_months(end + timedelta(days=1), 12 * renewal_years) - timedelta(days=1)
    else:
        for end in _period_ends(receipt, notice_to):
            if latest_receipt(end, months) >= receipt and (not_before is None
                                                           or end >= not_before):
                break
    if not_before is not None:
        assumptions.append(f"Kündigung frühestens zum {_fmt(not_before)} zulässig.")
    steps.append(f"frühestes Ende {_fmt(end)} (Zugang bis {_fmt(latest_receipt(end, months))})")
    return DeadlineResult("contract_notice", end, steps=steps, assumptions=assumptions)


# --------------------------------------------------------------------------- statutory


def _variants(compute) -> tuple[date | None, dict[str, date], list[str]]:
    """Run a computation with and without Saturday as working day."""
    yes_end, yes_steps = compute(True)
    no_end, no_steps = compute(False)
    if yes_end == no_end:
        return yes_end, {}, no_steps
    steps = [f"Samstag als Werktag: {s}" for s in yes_steps]
    steps += [f"Samstag kein Werktag: {s}" for s in no_steps]
    return None, {SAT_YES: yes_end, SAT_NO: no_end}, steps


def _state_note(state: str | None) -> str:
    return (f"Feiertage: bundesweit und Bundesland {state}." if state
            else "Feiertage: nur bundesweite; landesrechtliche Feiertage nicht berücksichtigt.")


def bgb_580a_2(receipt: date, state: str | None = None) -> DeadlineResult:
    quarter_start_month = ((receipt.month - 1) // 3) * 3 + 1

    def compute(saturday: bool):
        third = nth_working_day(receipt.year, quarter_start_month, 3, saturday, state)
        quarters_ahead = 1 if receipt <= third else 2
        end = month_end(receipt.year, quarter_start_month + 3 * quarters_ahead + 2)
        timely = "rechtzeitig" if receipt <= third else "nach dem dritten Werktag"
        return end, [f"dritter Werktag des Quartals: {_fmt(third)}, Zugang {timely}",
                     f"Ende {_fmt(end)}"]

    result, variants, steps = _variants(compute)
    return DeadlineResult(
        "bgb_580a_2", result, variants,
        steps=[f"Zugang der Kündigung {_fmt(receipt)}", *steps],
        assumptions=["Gesetzliche Frist für Geschäftsräume, weil der Vertrag keine eigene "
                     "Frist nennt.", _state_note(state)],
        legal_basis="§ 580a Abs. 2 BGB",
    )


def bgb_573c_1(receipt: date, party: Literal["tenant", "landlord"] = "tenant",
               handover: date | None = None, not_before: date | None = None,
               state: str | None = None) -> DeadlineResult:
    extra_months, assumptions = 0, ["Gesetzliche Frist für Wohnraum.", _state_note(state)]
    if party == "landlord":
        if handover is None:
            raise ValueError("a landlord's notice needs the handover date")
        years = (receipt - handover).days / 365.25
        extra_months = 6 if years >= 8 else 3 if years >= 5 else 0
        assumptions.append(f"Überlassung seit {_fmt(handover)}, rund {int(years)} Jahre bis zum "
                           f"Zugang: Verlängerung um {extra_months} Monate.")

    def compute(saturday: bool):
        third = nth_working_day(receipt.year, receipt.month, 3, saturday, state)
        start_month = receipt.month if receipt <= third else receipt.month + 1
        end = month_end(receipt.year, start_month + 2 + extra_months)
        steps = [f"dritter Werktag des Monats: {_fmt(third)}, Zugang "
                 f"{'rechtzeitig' if receipt <= third else 'nach dem dritten Werktag'}",
                 f"Ende {_fmt(end)}"]
        if not_before is not None and end < not_before:
            months_later = (not_before.year - end.year) * 12 + not_before.month - end.month
            end = month_end(end.year, end.month + months_later)
            steps.append(f"Kündigungsverzicht bis {_fmt(not_before)}: erstes Monatsende danach "
                         f"{_fmt(end)}")
        return end, steps

    if not_before is not None:
        assumptions.append(f"Kündigungsverzicht bis {_fmt(not_before)}; als Endtermin gilt das "
                           "erste Monatsende danach.")
    result, variants, steps = _variants(compute)
    return DeadlineResult(
        "bgb_573c_1", result, variants,
        steps=[f"Zugang der Kündigung {_fmt(receipt)}",
               f"kündigende Partei: {'Mieter' if party == 'tenant' else 'Vermieter'}", *steps],
        assumptions=assumptions, legal_basis="§ 573c Abs. 1 BGB",
    )


# --------------------------------------------------------------------------- typed entry point


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OptionExercise(_Params):
    term_end: date
    months_before: int


class NoticeLatest(_Params):
    end: date
    months: int


class ContractNotice(_Params):
    receipt: date
    months: int
    notice_to: Literal["month_end", "quarter_end", "year_end", "term_end"]
    term_end: date | None = None
    renewal_years: int | None = None
    not_before: date | None = None


class Bgb580a2(_Params):
    receipt: date
    state: str | None = None


class Bgb573c1(_Params):
    receipt: date
    party: Literal["tenant", "landlord"] = "tenant"
    handover: date | None = None
    not_before: date | None = None
    state: str | None = None


RULES = {
    "option_exercise": (OptionExercise, option_exercise),
    "notice_latest": (NoticeLatest, notice_latest),
    "contract_notice": (ContractNotice, contract_notice),
    "bgb_580a_2": (Bgb580a2, bgb_580a_2),
    "bgb_573c_1": (Bgb573c1, bgb_573c_1),
}


def calculate(rule: str, params: dict) -> DeadlineResult:
    """Validate the parameters for `rule` and compute. Unknown rules or fields raise."""
    if rule not in RULES:
        raise ValueError(f"unknown rule {rule!r}; known: {', '.join(RULES)}")
    model, function = RULES[rule]
    return function(**model.model_validate(params).model_dump())
