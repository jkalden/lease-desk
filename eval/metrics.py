"""Metrics computed from per-case rows. Every headline number is recomputed from rows."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from eval.graders import Grade
from lease_desk.normalize import quote_on_page

Page = tuple[str, int]  # (doc id, 1-based page)


def gold_pages(question: dict) -> set[Page]:
    return {(e["doc"], int(e["page"])) for e in question.get("evidence", [])}


def first_hit_rank(gold: set[Page], ranked: Sequence[Page]) -> int | None:
    seen: set[Page] = set()
    rank = 0
    for page in ranked:
        if page in seen:
            continue  # several chunks of one page count as one result
        seen.add(page)
        rank += 1
        if page in gold:
            return rank
    return None


def retrieval_summary(
    questions: Iterable[dict], ranked_by_id: dict[str, Sequence[Page]], ks=(1, 3, 5, 10)
) -> dict:
    """Recall@k and MRR over questions that have evidence pages."""
    ranks = []
    for question in questions:
        gold = gold_pages(question)
        if not gold:
            continue
        ranks.append(first_hit_rank(gold, ranked_by_id.get(question["id"], [])))
    n = len(ranks)
    summary = {"n": n}
    for k in ks:
        summary[f"recall@{k}"] = sum(1 for r in ranks if r is not None and r <= k) / n if n else 0.0
    summary["mrr"] = sum(1 / r for r in ranks if r is not None) / n if n else 0.0
    return summary


def answer_summary(questions: Sequence[dict], grades: Sequence[Grade]) -> dict:
    by_id = {q["id"]: q for q in questions}
    answerable = [g for g in grades if by_id[g.question_id]["answerable"]]
    unanswerable = [g for g in grades if not by_id[g.question_id]["answerable"]]

    def share(items, outcome):
        return sum(1 for g in items if g.outcome == outcome) / len(items) if items else 0.0

    return {
        "n": len(grades),
        "n_answerable": len(answerable),
        "n_unanswerable": len(unanswerable),
        "overall_correct": sum(g.correct for g in grades) / len(grades) if grades else 0.0,
        "answer_accuracy": share(answerable, "correct"),
        "false_abstention_rate": share(answerable, "false_abstention"),
        "correct_abstention_rate": share(unanswerable, "correct_abstention"),
    }


def field_summary(rows: Sequence[dict]) -> dict:
    """rows: {correct: bool, gold_not_found: bool, status: accepted|review|rejected}."""
    n = len(rows)
    accepted = [r for r in rows if r.get("status") == "accepted"]
    review = [r for r in rows if r.get("status") == "review"]
    not_found = [r for r in rows if r["gold_not_found"]]
    return {
        "n": n,
        "field_accuracy": sum(r["correct"] for r in rows) / n if n else 0.0,
        "auto_accepted_share": len(accepted) / n if n else 0.0,
        "wrong_among_auto_accepted": (
            sum(not r["correct"] for r in accepted) / len(accepted) if accepted else 0.0
        ),
        "review_share": len(review) / n if n else 0.0,
        "not_found_correct": (
            sum(r["correct"] for r in not_found) / len(not_found) if not_found else 0.0
        ),
    }


def citation_summary(citations: Sequence[dict], page_text: dict[Page, str]) -> dict:
    """citations: {doc, page, quote, gold_pages: set[Page]}."""
    n = len(citations)
    verbatim = 0
    on_gold = 0
    for citation in citations:
        key = (citation["doc"], int(citation["page"]))
        if quote_on_page(citation["quote"], page_text.get(key, "")):
            verbatim += 1
        if key in citation.get("gold_pages", set()):
            on_gold += 1
    return {
        "n": n,
        "verbatim_on_cited_page": verbatim / n if n else 0.0,
        "cited_page_is_gold": on_gold / n if n else 0.0,
    }
