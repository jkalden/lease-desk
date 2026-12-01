"""From checked proposals to contract terms, and from a lease plus its amendments to
the terms that apply on a given day. All of this is code, not model output.

assemble()        proposals -> one value per field (staffel steps and changes as lists,
                  the index clause as one object); status is the worst status of its parts
link_documents()  amendments and cost statements -> the lease they refer to, by the date
                  in their reference ("Mietvertrag vom 15.02.2022") and the lease's signing date
contract_state()  lease + amendments -> terms on a date, with the document each term comes from
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Any

from lease_desk.values import parse_date, parse_decimal, parse_int
from lease_desk.verify import Checked

_STATUS_ORDER = {"accepted": 0, "not_found": 1, "review": 2}
_BOOL_FIELDS = {"vat_applies", "notice_statutory"}
_INT_FIELDS = {"notice_period_months", "notice_waiver_months", "option_count", "option_years",
               "option_exercise_months"}


@dataclass
class Term:
    value: Any
    not_found: bool
    status: str  # accepted | review | not_found
    reason: str = ""
    pages: tuple[int, ...] = ()


def _typed(field: str, raw: str | None) -> Any:
    if raw is None:
        return None
    if field in _BOOL_FIELDS:
        return raw.strip().lower() == "true"
    if field in _INT_FIELDS:
        return parse_int(raw)
    return raw.strip()


def _merge(parts: list[Checked], value: Any) -> Term:
    found = [c for c in parts if not c.proposal.not_found]
    if not found:
        return Term(None, True, "not_found")
    worst = max(found, key=lambda c: _STATUS_ORDER[c.status])
    return Term(value, False, worst.status, worst.reason,
                tuple(sorted({c.proposal.page for c in found})))


def _json(raw: str | None) -> Any:
    try:
        return json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return None


def assemble(checked: list[Checked], doc_type: str) -> dict[str, Term]:
    by_field: dict[str, list[Checked]] = {}
    for item in checked:
        by_field.setdefault(item.proposal.field, []).append(item)

    def scalar(name: str) -> Term:
        parts = by_field.get(name, [])
        found = [c for c in parts if not c.proposal.not_found]
        if not found:
            return Term(None, True, "not_found")
        best = min(found, key=lambda c: _STATUS_ORDER[c.status])  # prefer an accepted one
        term = _merge(found, _typed(name, best.proposal.value))
        return term

    terms: dict[str, Term] = {}
    if doc_type == "lease":
        for name in ("landlord", "tenant", "object_address", "object_unit", "usage", "area_sqm",
                     "rent_net_monthly", "service_charge_advance", "vat_applies",
                     "rent_adjustment_type", "term_start", "term_end", "renewal_period",
                     "notice_period_months", "notice_to", "notice_statutory",
                     "notice_waiver_months", "option_count", "option_years",
                     "option_exercise_months", "deposit_amount", "deposit_form", "signed_on"):
            terms[name] = scalar(name)
        steps = [c for c in by_field.get("staffel_step", []) if not c.proposal.not_found]
        values = [s for s in (_json(c.proposal.value) for c in steps) if isinstance(s, dict)]
        terms["staffel_steps"] = _merge(steps, sorted(values, key=lambda s: str(s.get("from"))))
        parts = {k: scalar(f"index_{k}") for k in ("name", "base_month", "threshold_percent",
                                                    "mode")}
        index_parts = [c for k in parts for c in by_field.get(f"index_{k}", [])]
        threshold = parts["threshold_percent"].value
        number = parse_decimal(threshold) if threshold is not None else None
        terms["index_clause"] = _merge(index_parts, {
            "index": parts["name"].value,
            "base_month": parts["base_month"].value,
            "threshold_percent": int(number) if number is not None and number == int(number)
            else number,
            "mode": parts["mode"].value,
        })
        check_consistency(terms)
    elif doc_type == "amendment":
        for name in ("signed_on", "effective_from", "amends_reference"):
            terms[name] = scalar(name)
        changes = [c for c in by_field.get("change", []) if not c.proposal.not_found]
        values = [v for v in (_json(c.proposal.value) for c in changes) if isinstance(v, dict)]
        terms["changes"] = _merge(changes, values)
    elif doc_type == "utility_statement":
        for name in ("relates_reference", "period_from", "period_to", "total_costs",
                     "tenant_share", "advance_payments", "balance", "balance_type"):
            terms[name] = scalar(name)
    return terms


NEEDS_FIXED_TERM = ("renewal_period", "option_count", "option_years", "option_exercise_months")


def check_consistency(terms: dict[str, Term]) -> None:
    """Terms that only make sense together. A renewal or an option needs a fixed term;
    without a term_end they go to review instead of being accepted."""
    if not terms["term_end"].not_found:
        return
    for name in NEEDS_FIXED_TERM:
        term = terms[name]
        if not term.not_found and term.status == "accepted":
            term.status, term.reason = "review", "inconsistent"


def link_documents(docs: dict[str, tuple[str, dict[str, Term]]]) -> dict[str, Term]:
    """docs: doc_id -> (doc_type, terms). Returns doc_id -> Term with the linked lease id
    for every amendment and statement."""
    signed = {
        doc_id: parse_date(terms["signed_on"].value)
        for doc_id, (doc_type, terms) in docs.items()
        if doc_type == "lease" and not terms["signed_on"].not_found
    }
    links: dict[str, Term] = {}
    for doc_id, (doc_type, terms) in docs.items():
        key = {"amendment": "amends_reference", "utility_statement": "relates_reference"}.get(
            doc_type)
        if key is None:
            continue
        reference = terms[key]
        when = parse_date(reference.value) if not reference.not_found else None
        matches = [lease for lease, day in signed.items() if when and day == when]
        if len(matches) == 1:
            links[doc_id] = Term(matches[0], False, reference.status, reference.reason,
                                 reference.pages)
        elif matches:
            links[doc_id] = Term(None, False, "review", "link_ambiguous", reference.pages)
        else:
            links[doc_id] = Term(None, True, "not_found", "link_not_found")
    return links


def contract_state(lease_id: str, lease: dict[str, Any], amendments: list[dict],
                   as_of: date) -> dict[str, tuple[Any, str]]:
    """Terms on `as_of`: field -> (value, doc id it comes from).

    lease: field -> value (staffel_steps as a list of {from, amount}).
    amendments: [{doc_id, effective_from, changes: [{field, value}]}].
    Staffel steps and amendments are applied in date order; on the same date the
    amendment wins. A change {"field": "staffel_steps", "value": []} cancels later steps.
    """
    state = {k: (v, lease_id) for k, v in lease.items() if v is not None}
    steps = [dict(s) for s in lease.get("staffel_steps") or []]
    events: list[tuple[date, int, Any]] = [(parse_date(s["from"]), 0, s) for s in steps]
    events += [(parse_date(a["effective_from"]), 1, a) for a in amendments]
    for when, kind, event in sorted(events, key=lambda e: (e[0], e[1])):
        if when is None or when > as_of:
            continue
        if kind == 0:
            if event in steps:  # not cancelled by an earlier amendment
                state["rent_net_monthly"] = (event["amount"], lease_id)
            continue
        for change in event["changes"]:
            target, value = change["field"], change["value"]
            if target == "staffel_steps" and value == []:
                steps.clear()
                state["staffel_steps"] = ([], event["doc_id"])
            elif target == "index_clause.base_month":
                clause = dict(state.get("index_clause", ({}, lease_id))[0])
                clause["base_month"] = value
                state["index_clause"] = (clause, event["doc_id"])
            else:
                state[target] = (value, event["doc_id"])
    return state
