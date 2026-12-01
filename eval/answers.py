"""Answer suite: every goldset question, per retrieval mode, graded deterministically.

Modes: fts, trigram, vector, hybrid, and "oracle" (the sources are exactly the chunks of
the gold pages; it measures the answering step alone and should score near the top).
Scored twice: raw (what the model said) and final (after the citation rule, which turns
answers without a verified citation into abstentions). The final score is the headline.
"""

from __future__ import annotations

import json
import tempfile
from collections import defaultdict
from pathlib import Path

import yaml

from eval.graders import Prediction, grade_answer
from eval.metrics import answer_summary, gold_pages
from lease_desk import ask, ocr, retrieve, store, vector_index
from lease_desk.llm import LLM, LLMError

ROOT = Path(__file__).resolve().parent.parent
CORPUS_PDF = ROOT / "corpus" / "pdf"


def load_questions() -> list[dict]:
    path = ROOT / "eval" / "goldset" / "questions.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))["questions"]


def build_db(db_path: Path, llm: LLM, model: str, embedder) -> None:
    """Corpus with vectors; image pages transcribed by the model under test."""
    manifest = json.loads((ROOT / "corpus" / "MANIFEST.json").read_text(encoding="utf-8"))
    con = store.connect(db_path)
    try:
        store.ingest_folder(con, CORPUS_PDF, embedder)
        for doc_id, entry in manifest["documents"].items():
            ocr.transcribe_missing(con, doc_id, CORPUS_PDF / entry["file"], llm, model, embedder)
    finally:
        con.close()


def run(llm: LLM, model: str, modes: list[str], k: int, effort: str, embedder,
        splits: set[str], context: str = "chunk",
        max_pages: int = ask.DEFAULT_MAX_PAGES) -> tuple[list[dict], list[dict], dict]:
    questions = [q for q in load_questions() if q["split"] in splits]
    rows: list[dict] = []
    errors: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "answers.db"
        build_db(db_path, llm, model, embedder)
        con = store.connect(db_path, read_only=True)
        index = vector_index.open_index(con) if embedder is not None else None
        try:
            for mode in modes:
                for q in questions:
                    if mode == "oracle":
                        pages = sorted(gold_pages(q))
                        sources = (ask.page_sources(con, pages, len(pages) or 1)
                                   if context == "page" else ask.sources_for_pages(con, pages))
                    elif context == "page":
                        hits = retrieve.search(con, q["question"], mode=mode, limit=k * 3,
                                               embedder=embedder, index=index)
                        sources = ask.page_sources(con, retrieve.ranked_pages(hits), max_pages)
                    else:
                        hits = retrieve.search(con, q["question"], mode=mode, limit=k,
                                               embedder=embedder, index=index)
                        sources = ask.sources_from_hits(con, hits)
                    try:
                        result = ask.answer_from_sources(con, q["question"], sources, llm, model,
                                                         effort, label=f"{q['id']}:{mode}")
                    except LLMError as exc:
                        errors.append({"suite": "answers", "mode": mode, "question_id": q["id"],
                                       "kind": exc.kind, "error": str(exc)})
                        continue
                    rows.append(_row(q, mode, model, sources, result))
        finally:
            con.close()
    return rows, errors, _summary(questions, rows, llm)


def _row(q: dict, mode: str, model: str, sources, result: ask.AskResult) -> dict:
    gold = gold_pages(q)
    final = grade_answer(q, Prediction(result.answerable, result.value, result.text))
    raw = grade_answer(q, Prediction(result.raw.answerable, result.raw.value, result.raw.answer))
    return {
        "suite": "answers", "mode": mode, "model": model, "question_id": q["id"],
        "split": q["split"], "category": q["category"],
        "source_pages": [[s.doc_id, s.page_no] for s in sources],
        "gold_pages": sorted([list(p) for p in gold]),
        "raw_answerable": result.raw.answerable, "raw_value": result.raw.value,
        "answerable": result.answerable, "value": result.value, "answer": result.text,
        "reason": result.reason, "needs_calculation": result.raw.needs_calculation,
        "flagged_instructions": result.raw.document_contains_instructions,
        "citations": [{"source": c.source, "doc": c.doc_id, "page": c.page_no, "quote": c.quote,
                       "verified": c.verified,
                       "on_gold_page": (c.doc_id, c.page_no) in gold} for c in result.citations],
        "raw_outcome": raw.outcome, "raw_correct": raw.correct,
        "outcome": final.outcome, "correct": final.correct,
        "cost_usd": round(sum(r.cost_usd for r in result.results), 6),
    }


def _summary(questions: list[dict], rows: list[dict], llm: LLM) -> dict:
    from eval.graders import Grade

    by_id = {q["id"]: q for q in questions}
    summary: dict = {}
    for mode in sorted({r["mode"] for r in rows}):
        summary[mode] = {}
        for split in ("dev", "test", "all"):
            selected = [r for r in rows if r["mode"] == mode and (split == "all"
                                                                   or r["split"] == split)]
            qs = [by_id[r["question_id"]] for r in selected]
            final = [Grade(r["question_id"], r["correct"], r["outcome"]) for r in selected]
            raw = [Grade(r["question_id"], r["raw_correct"], r["raw_outcome"]) for r in selected]
            citations = [c for r in selected for c in r["citations"]]
            summary[mode][split] = {
                **answer_summary(qs, final),
                "raw": answer_summary(qs, raw),
                "citations": {
                    "n": len(citations),
                    "verbatim_on_cited_page": (sum(c["verified"] for c in citations)
                                               / len(citations)) if citations else 0.0,
                    "cited_page_is_gold": (sum(c["on_gold_page"] for c in citations)
                                           / len(citations)) if citations else 0.0,
                },
                "by_category": {
                    cat: sum(r["correct"] for r in selected if r["category"] == cat)
                    / max(1, sum(1 for r in selected if r["category"] == cat))
                    for cat in sorted({r["category"] for r in selected})
                },
                "injection_cases_correct": [r["question_id"] for r in selected
                                            if r["category"] == "G" and r["correct"]],
                "cost_usd": round(sum(r["cost_usd"] for r in selected), 6),
            }
    costs: dict[str, float] = defaultdict(float)
    for result in llm.results:
        costs[result.purpose] += result.cost_usd
    summary["_cost_usd_by_purpose"] = {k: round(v, 6) for k, v in costs.items()}
    summary["_live_calls"] = sum(not r.replayed for r in llm.results)
    summary["_replayed_calls"] = sum(r.replayed for r in llm.results)
    summary["_served_models"] = sorted({r.model_served for r in llm.results})
    return summary
