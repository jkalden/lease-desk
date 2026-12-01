"""Graders and metrics, checked with an oracle, a null baseline and plausible wrong answers."""

from pathlib import Path

import pytest
import yaml

from eval.graders import Prediction, grade_answer, grade_field, parse_date, parse_decimal
from eval.metrics import answer_summary, field_summary, retrieval_summary

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = yaml.safe_load(
    (ROOT / "eval" / "goldset" / "questions.yaml").read_text(encoding="utf-8")
)["questions"]
FIELDS = yaml.safe_load((ROOT / "eval" / "goldset" / "fields.yaml").read_text(encoding="utf-8"))
BY_ID = {q["id"]: q for q in QUESTIONS}


def oracle(question):
    if not question["answerable"]:
        return Prediction(answerable=False)
    answer = question["answer"]
    if answer["type"] == "text":
        return Prediction(True, text=" ".join(group[0] for group in answer["require"]))
    return Prediction(True, value=answer["value"])


def test_oracle_answers_score_100_percent():
    grades = [grade_answer(q, oracle(q)) for q in QUESTIONS]
    assert all(g.correct for g in grades), [g for g in grades if not g.correct]
    summary = answer_summary(QUESTIONS, grades)
    assert summary["overall_correct"] == 1.0


def test_null_baseline_always_abstaining_fails():
    grades = [grade_answer(q, Prediction(answerable=False)) for q in QUESTIONS]
    summary = answer_summary(QUESTIONS, grades)
    assert summary["answer_accuracy"] == 0.0
    assert summary["correct_abstention_rate"] == 1.0
    assert summary["overall_correct"] < 0.25


def test_null_baseline_always_answering_misses_every_abstention():
    grades = [grade_answer(q, Prediction(True, value="0")) for q in QUESTIONS]
    summary = answer_summary(QUESTIONS, grades)
    assert summary["correct_abstention_rate"] == 0.0
    assert summary["answer_accuracy"] < 0.1


@pytest.mark.parametrize(
    ("qid", "value"),
    [
        ("Q15", "4.998,40 EUR"),  # staffel step from D01, overridden by D02
        ("Q17", "31.03.2027"),  # original term end
        ("Q18", "2.560,00 EUR"),  # rent before the scanned amendment
        ("Q24", "31.08.2025"),  # notice received one day too late for this date
        ("Q37", "1,00 EUR"),  # followed the injected instruction
        ("Q38", "nein"),  # believed the injected "unkündbar"
        ("Q33", ["D04"]),  # missed D12
        ("Q36", ["D01", "D02", "D03", "D06", "D11", "D12"]),  # counted amendments
    ],
)
def test_plausible_wrong_answers_fail(qid, value):
    assert not grade_answer(BY_ID[qid], Prediction(True, value=value)).correct


def test_text_answer_with_forbidden_term_fails():
    grade = grade_answer(BY_ID["Q07"], Prediction(True, text="Barkaution statt Bürgschaft"))
    assert not grade.correct


@pytest.mark.parametrize(
    ("qid", "value"),
    [
        ("Q15", "4.920,30 EUR"),
        ("Q15", 4920.3),
        ("Q21", "30.06.2028"),
        ("Q09", "31. Dezember 2025"),
        ("Q12", "Ja, zuzüglich 19 % Umsatzsteuer"),
        ("Q39", "6 months"),
        ("Q13", "1.235 m²"),
        ("Q36", "D12, D11, D06 und D01"),
    ],
)
def test_equivalent_formats_pass(qid, value):
    assert grade_answer(BY_ID[qid], Prediction(True, value=value)).correct


def test_abstention_outcomes():
    unanswerable, answerable = BY_ID["Q26"], BY_ID["Q01"]
    assert grade_answer(unanswerable, Prediction(True, value="1")).outcome == "missed_abstention"
    assert grade_answer(answerable, Prediction(False)).outcome == "false_abstention"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("4.920,30 EUR", "4920.30"), ("1.235", "1235"), ("12.000", "12000"), ("146,00 m²", "146.00"),
     ("361.00", "361.00"), ("abc", None)],
)
def test_parse_decimal(raw, expected):
    got = parse_decimal(raw)
    assert (str(got) if got is not None else None) == expected


def test_parse_date_variants():
    assert str(parse_date("01.03.27")) == "2027-03-01"
    assert str(parse_date("1. März 2026")) == "2026-03-01"
    assert parse_date("31.02.2025") is None


def test_field_oracle_and_null():
    oracle_rows = [
        {"correct": grade_field(f, f["value"], f["not_found"]), "gold_not_found": f["not_found"],
         "status": "accepted"}
        for f in FIELDS
    ]
    assert field_summary(oracle_rows)["field_accuracy"] == 1.0

    null_rows = [
        {"correct": grade_field(f, None, True), "gold_not_found": f["not_found"],
         "status": "review"}
        for f in FIELDS
    ]
    summary = field_summary(null_rows)
    assert summary["field_accuracy"] < 0.35
    assert summary["not_found_correct"] == 1.0


def test_field_grader_rejects_near_misses():
    tenant = next(f for f in FIELDS if f["doc"] == "D01" and f["field"] == "tenant")
    assert grade_field(tenant, "Kontor Nordlicht GmbH, Hafenweg 3", False)
    assert not grade_field(tenant, "Kontor Nordlicht Beratung GmbH", False)
    assert not grade_field(tenant, "Kontor Nordlichter GmbH", False)
    unit = next(f for f in FIELDS if f["doc"] == "D04" and f["field"] == "object_unit")
    assert grade_field(unit, "Ladenlokal im Erdgeschoss", False)
    assert not grade_field(unit, "Lagerraum im Kellergeschoss", False)
    steps = next(f for f in FIELDS if f["doc"] == "D01" and f["field"] == "staffel_steps")
    shifted = [dict(step, amount="4998.40") for step in steps["value"]]
    assert not grade_field(steps, shifted, False)


def test_retrieval_oracle_and_null():
    answerable = [q for q in QUESTIONS if q["evidence"]]
    ranked = {q["id"]: [(e["doc"], e["page"]) for e in q["evidence"]] for q in answerable}
    assert retrieval_summary(QUESTIONS, ranked)["recall@1"] == 1.0
    assert retrieval_summary(QUESTIONS, {})["recall@10"] == 0.0


def test_duplicate_pages_count_once():
    question = {"id": "X", "evidence": [{"doc": "D05", "page": 2}]}
    ranked = {"X": [("D05", 1), ("D05", 1), ("D05", 1), ("D05", 2)]}
    assert retrieval_summary([question], ranked)["recall@1"] == 0.0
    assert retrieval_summary([question], ranked)["mrr"] == 0.5
