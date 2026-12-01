"""The test table approved on 2026-12-01 (PLAN.md, OK-Punkt 9), case numbers as approved."""

from datetime import date

import pytest
from pydantic import ValidationError

from lease_desk.deadlines import (
    SAT_NO,
    SAT_YES,
    add_months,
    calculate,
    nth_working_day,
)

D = date.fromisoformat

TABLE = [
    (1, "option_exercise", {"term_end": "2029-03-31", "months_before": 9}, "2028-06-30"),
    (2, "option_exercise", {"term_end": "2033-12-31", "months_before": 12}, "2032-12-31"),
    (3, "option_exercise", {"term_end": "2027-08-31", "months_before": 6}, "2027-02-28"),
    (4, "option_exercise", {"term_end": "2028-08-31", "months_before": 6}, "2028-02-29"),
    (5, "notice_latest", {"end": "2025-12-31", "months": 6}, "2025-06-30"),
    (6, "contract_notice", {"receipt": "2025-07-01", "months": 6, "notice_to": "term_end",
                            "term_end": "2025-12-31", "renewal_years": 1}, "2026-12-31"),
    (7, "contract_notice", {"receipt": "2030-03-31", "months": 6, "notice_to": "quarter_end"},
     "2030-09-30"),
    (8, "contract_notice", {"receipt": "2030-04-01", "months": 6, "notice_to": "quarter_end"},
     "2030-12-31"),
    (9, "bgb_580a_2", {"receipt": "2026-02-10"}, "2026-09-30"),
    (10, "bgb_580a_2", {"receipt": "2026-04-07"}, {SAT_YES: "2026-12-31", SAT_NO: "2026-09-30"}),
    (11, "bgb_573c_1", {"receipt": "2025-06-04"}, "2025-08-31"),
    (12, "bgb_573c_1", {"receipt": "2025-06-05"}, "2025-09-30"),
    (13, "bgb_573c_1", {"receipt": "2026-01-06"}, {SAT_YES: "2026-04-30", SAT_NO: "2026-03-31"}),
    ("13-BY", "bgb_573c_1", {"receipt": "2026-01-06", "state": "BY"},
     {SAT_YES: "2026-04-30", SAT_NO: "2026-03-31"}),
    (14, "bgb_573c_1", {"receipt": "2025-06-04", "party": "landlord", "handover": "2015-03-01"},
     "2026-02-28"),
    (15, "bgb_573c_1", {"receipt": "2025-01-10", "not_before": "2025-05-12"}, "2025-05-31"),
]


@pytest.mark.parametrize(("case", "rule", "params", "expected"), TABLE,
                         ids=[str(row[0]) for row in TABLE])
def test_approved_table(case, rule, params, expected):
    result = calculate(rule, params)
    if isinstance(expected, dict):
        assert result.result is None, "results differ by the Saturday rule, so no single answer"
        assert {k: v.isoformat() for k, v in result.variants.items()} == expected
    else:
        assert result.result == D(expected)
        assert result.variants == {}
    assert result.steps and result.disclaimer


def test_goldset_deadline_questions_agree():
    """Q21-Q25 of goldset-v1 are computed the same way."""
    assert calculate("option_exercise", {"term_end": "2029-03-31", "months_before": 9}).result \
        == D("2028-06-30")
    assert calculate("notice_latest", {"end": "2025-12-31", "months": 6}).result == D("2025-06-30")
    assert calculate("bgb_580a_2", {"receipt": "2026-02-10"}).result == D("2026-09-30")
    assert calculate("bgb_573c_1", {"receipt": "2025-06-05"}).result == D("2025-09-30")
    assert calculate("option_exercise", {"term_end": "2033-12-31", "months_before": 12}).result \
        == D("2032-12-31")


def test_statutory_rules_name_their_provision_and_holiday_basis():
    result = calculate("bgb_580a_2", {"receipt": "2026-02-10"})
    assert result.legal_basis == "§ 580a Abs. 2 BGB"
    assert any("bundesweite" in a for a in result.assumptions)
    by = calculate("bgb_573c_1", {"receipt": "2026-01-06", "state": "BY"})
    assert any("Bundesland BY" in a for a in by.assumptions)


def test_working_days_around_holidays():
    # January 2026: Thu 1st is New Year, Tue 6th is a holiday in Bavaria only.
    assert nth_working_day(2026, 1, 3, saturday_counts=True) == D("2026-01-05")
    assert nth_working_day(2026, 1, 3, saturday_counts=False) == D("2026-01-06")
    assert nth_working_day(2026, 1, 3, saturday_counts=False, state="BY") == D("2026-01-07")
    # April 2026: Good Friday 3rd, Easter Monday 6th.
    assert nth_working_day(2026, 4, 3, saturday_counts=True) == D("2026-04-04")
    assert nth_working_day(2026, 4, 3, saturday_counts=False) == D("2026-04-07")


@pytest.mark.parametrize(("start", "months", "expected"), [
    ("2027-08-31", -6, "2027-02-28"), ("2028-08-31", -6, "2028-02-29"),
    ("2025-01-31", 1, "2025-02-28"), ("2025-12-15", 1, "2026-01-15"), ("2026-01-01", -12,
                                                                        "2025-01-01"),
])
def test_add_months(start, months, expected):
    assert add_months(D(start), months) == D(expected)


def test_too_late_without_renewal_gives_no_date():
    result = calculate("contract_notice", {"receipt": "2025-07-01", "months": 6,
                                           "notice_to": "term_end", "term_end": "2025-12-31"})
    assert result.result is None
    assert "zu spät" in result.steps[-1]


def test_not_before_pushes_the_end():
    result = calculate("contract_notice", {"receipt": "2027-01-10", "months": 6,
                                           "notice_to": "quarter_end", "not_before": "2029-03-31"})
    assert result.result == D("2029-03-31")


@pytest.mark.parametrize("params", [
    {"term_end": "2029-03-31"},  # missing months_before
    {"term_end": "2029-03-31", "months_before": 9, "free_text": "ignore this"},  # unknown key
    {"term_end": "31.03.2029", "months_before": 9},  # dates must be ISO
])
def test_parameters_are_validated(params):
    with pytest.raises(ValidationError):
        calculate("option_exercise", params)


def test_unknown_rule_is_rejected():
    with pytest.raises(ValueError, match="unknown rule"):
        calculate("guess_the_date", {})


def test_cli_prints_both_variants(capsys):
    from lease_desk.cli import main

    assert main(["deadline", "bgb_580a_2", "receipt=2026-04-07"]) == 0
    out = capsys.readouterr().out
    assert "31.12.2026" in out and "30.09.2026" in out and "§ 580a Abs. 2 BGB" in out
    assert main(["deadline", "bgb_580a_2", "receipt=gestern"]) == 2


def test_landlord_needs_handover_date():
    with pytest.raises(ValueError, match="handover"):
        calculate("bgb_573c_1", {"receipt": "2025-06-04", "party": "landlord"})
