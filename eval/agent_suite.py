"""Agent suite: the goldset questions answered by the agent, graded like the pipeline.

Setup (OCR of the scanned page and extraction of all documents) is replayed from the
recordings of the same model, so the agent's tools see that model's verified terms and
the setup costs nothing. Only the agent's own calls are live or recorded.
"""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from pathlib import Path

from eval.answers import load_questions
from eval.graders import Grade, Prediction, grade_answer
from eval.metrics import answer_summary, gold_pages
from lease_desk import agent, contracts, extract, ocr, store, tools, vector_index
from lease_desk.llm import LLM, LLMError

ROOT = Path(__file__).resolve().parent.parent
CORPUS_PDF = ROOT / "corpus" / "pdf"


def build_db(db_path: Path, setup_llm: LLM, model: str, embedder) -> None:
    manifest = json.loads((ROOT / "corpus" / "MANIFEST.json").read_text(encoding="utf-8"))
    con = store.connect(db_path)
    try:
        store.ingest_folder(con, CORPUS_PDF, embedder)
        outcomes = {}
        for doc_id, entry in manifest["documents"].items():
            ocr.transcribe_missing(con, doc_id, CORPUS_PDF / entry["file"], setup_llm, model,
                                   embedder)
            outcomes[doc_id] = extract.extract_document(con, doc_id, setup_llm, model,
                                                        run_id="agent-setup")
        contracts.save_terms(con, outcomes)
    finally:
        con.close()


def run(llm: LLM, setup_llm: LLM, model: str, effort: str, embedder,
        splits: set[str]) -> tuple[list[dict], list[dict], dict]:
    questions = [q for q in load_questions() if q["split"] in splits]
    rows, errors = [], []
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "agent.db"
        build_db(db_path, setup_llm, model, embedder)
        con = store.connect(db_path, read_only=True)
        ctx = tools.ToolContext(con, embedder, vector_index.open_index(con) if embedder else None)
        try:
            for q in questions:
                try:
                    result = agent.run(ctx, q["question"], llm, model, effort, label=q["id"])
                except LLMError as exc:
                    errors.append({"suite": "agent", "question_id": q["id"], "kind": exc.kind,
                                   "error": str(exc)})
                    continue
                rows.append(_row(q, model, result))
        finally:
            con.close()
    return rows, errors, _summary(questions, rows, errors, llm)


def _row(q: dict, model: str, result: agent.AgentResult) -> dict:
    gold = gold_pages(q)
    final = grade_answer(q, Prediction(result.answerable, result.value, result.text))
    raw = grade_answer(q, Prediction(result.raw.answerable, result.raw.value, result.raw.answer))
    for citation in result.citations:
        citation["on_gold_page"] = (citation["doc"], citation["page"]) in gold
    return {
        "suite": "agent", "model": model, "question_id": q["id"], "split": q["split"],
        "category": q["category"], "gold_pages": sorted([list(p) for p in gold]),
        "raw_answerable": result.raw.answerable, "raw_value": result.raw.value,
        "answerable": result.answerable, "value": result.value, "answer": result.text,
        "reason": result.reason, "flagged_instructions": result.raw.document_contains_instructions,
        "citations": result.citations, "rounds": result.rounds,
        "tool_calls": len(result.steps), "tool_errors": sum(s.is_error for s in result.steps),
        "tools_used": dict(Counter(s.tool for s in result.steps)),
        "trace": agent.trace(result),
        "raw_outcome": raw.outcome, "raw_correct": raw.correct,
        "outcome": final.outcome, "correct": final.correct,
        "cost_usd": round(sum(r.cost_usd for r in result.results), 6),
        "input_tokens": sum(r.usage.input_tokens for r in result.results),
        "cache_read_tokens": sum(r.usage.cache_read for r in result.results),
        "output_tokens": sum(r.usage.output_tokens for r in result.results),
    }


def _summary(questions, rows, errors, llm: LLM) -> dict:
    by_id = {q["id"]: q for q in questions}
    summary: dict = {}
    for split in ("dev", "test", "all"):
        selected = [r for r in rows if split == "all" or r["split"] == split]
        qs = [by_id[r["question_id"]] for r in selected]
        citations = [c for r in selected for c in r["citations"]]
        summary[split] = {
            **answer_summary(qs, [Grade(r["question_id"], r["correct"], r["outcome"])
                                  for r in selected]),
            "raw": answer_summary(qs, [Grade(r["question_id"], r["raw_correct"],
                                             r["raw_outcome"]) for r in selected]),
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
            "reasons": dict(Counter(r["reason"] for r in selected if r["reason"])),
            "mean_rounds": sum(r["rounds"] for r in selected) / max(1, len(selected)),
            "mean_tool_calls": sum(r["tool_calls"] for r in selected) / max(1, len(selected)),
            "tool_errors": sum(r["tool_errors"] for r in selected),
            "cost_usd": round(sum(r["cost_usd"] for r in selected), 6),
            "cost_usd_per_question": round(sum(r["cost_usd"] for r in selected)
                                           / max(1, len(selected)), 6),
        }
    summary["_errors"] = dict(Counter(e["kind"] for e in errors))
    summary["_live_calls"] = sum(not r.replayed for r in llm.results)
    summary["_served_models"] = sorted({r.model_served for r in llm.results})
    return summary
