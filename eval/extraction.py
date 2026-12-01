"""Extraction suite: extract every corpus document, verify, grade against fields.yaml.

Rows go to results.jsonl (one per goldset field of a document that produced output);
documents that failed (refusal, truncation, API error, missing replay, budget) go to
errors.jsonl and are not counted as wrong answers.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import yaml

from eval.graders import grade_field
from eval.metrics import field_summary
from lease_desk import extract, ocr, store
from lease_desk.amendments import Term, assemble, link_documents
from lease_desk.llm import LLM, LLMError
from lease_desk.normalize import normalize

ROOT = Path(__file__).resolve().parent.parent
CORPUS_PDF = ROOT / "corpus" / "pdf"


def _make_corpus():
    path = ROOT / "scripts" / "make_corpus.py"
    spec = importlib.util.spec_from_file_location("make_corpus", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["make_corpus"] = module
    spec.loader.exec_module(module)
    return module


def reference_page_text(doc_id: str, page_no: int) -> str:
    """What a perfect transcription of an image page would contain (text plus footer)."""
    mc = _make_corpus()
    spec = next(s for s in mc.load_specs() if s["id"] == doc_id)
    footer = mc.FOOTER.format(doc_id=doc_id, page=page_no, pages=len(spec["pages"]))
    return mc.page_plain_text(spec["pages"][page_no - 1]) + "\n" + footer


def character_error_rate(reference: str, hypothesis: str) -> float:
    """Levenshtein distance / reference length, on normalized text.

    Signature lines (runs of underscores) are removed on both sides: they are not text,
    and their length would dominate the rate. Everything else counts, the footer included.
    """
    ref = normalize(re.sub(r"_{3,}", " ", reference))
    hyp = normalize(re.sub(r"_{3,}", " ", hypothesis))
    previous = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, start=1):
        current = [i]
        for j, h in enumerate(hyp, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (r != h)))
        previous = current
    return previous[-1] / max(len(ref), 1)


def _gold() -> list[dict]:
    path = ROOT / "eval" / "goldset" / "fields.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def run(llm: LLM, model: str, effort: str, run_id: str) -> tuple[list[dict], list[dict], dict]:
    manifest = json.loads((ROOT / "corpus" / "MANIFEST.json").read_text(encoding="utf-8"))
    import tempfile

    rows: list[dict] = []
    errors: list[dict] = []
    outcomes: dict[str, extract.DocExtraction] = {}
    cer: dict[str, float] = {}

    with tempfile.TemporaryDirectory() as tmp:
        con = store.connect(Path(tmp) / "extract.db")
        try:
            store.ingest_folder(con, CORPUS_PDF)
            for doc_id, entry in manifest["documents"].items():
                try:
                    transcribed = ocr.transcribe_missing(con, doc_id, CORPUS_PDF / entry["file"],
                                                         llm, model)
                    for page_no in transcribed:
                        cer[f"{doc_id}:{page_no}"] = character_error_rate(
                            reference_page_text(doc_id, page_no),
                            store.page_text(con, doc_id, page_no))
                    outcomes[doc_id] = extract.extract_document(con, doc_id, llm, model, effort,
                                                                run_id)
                except LLMError as exc:
                    errors.append({"suite": "extraction", "doc": doc_id, "kind": exc.kind,
                                   "error": str(exc)})
        finally:
            con.close()

    assembled = {d: (o.doc_type, assemble(o.checked, o.doc_type)) for d, o in outcomes.items()}
    links = link_documents(assembled)
    for gold in _gold():
        doc_id = gold["doc"]
        if doc_id not in outcomes:
            continue
        doc_type, terms = assembled[doc_id]
        if gold["field"] in {"amends_doc", "relates_to_doc"}:
            term = links.get(doc_id, Term(None, True, "not_found"))
        else:
            term = terms.get(gold["field"], Term(None, True, "not_found"))
        rows.append({
            "suite": "extraction", "model": model, "doc": doc_id, "field": gold["field"],
            "doc_type_gold": manifest["documents"][doc_id]["doc_type"], "doc_type": doc_type,
            "gold_value": gold["value"], "gold_not_found": gold["not_found"],
            "value": term.value, "not_found": term.not_found, "status": term.status,
            "reason": term.reason, "pages": list(term.pages),
            "correct": grade_field(gold, term.value, term.not_found),
        })

    cost_by_doc: dict[str, float] = defaultdict(float)
    for result in llm.results:
        cost_by_doc[result.label] += result.cost_usd
    summary = {
        "fields": field_summary(rows),
        "fields_by_doc_type": {
            t: field_summary([r for r in rows if r["doc_type_gold"] == t])
            for t in sorted({r["doc_type_gold"] for r in rows})
        },
        "review_reasons": dict(
            sorted(_count(r["reason"] for r in rows if r["status"] == "review"))),
        "doc_type_correct": sum(
            outcomes[d].doc_type == manifest["documents"][d]["doc_type"] for d in outcomes
        ) / max(len(outcomes), 1),
        "instructions_flagged": {
            d: {"model": o.model_flagged_instructions, "code": o.code_flagged_instructions}
            for d, o in outcomes.items()
            if o.model_flagged_instructions or o.code_flagged_instructions
        },
        "transcription_cer": cer,
        "documents_ok": len(outcomes),
        "documents_failed": len(errors),
        "cost_usd_total": round(sum(cost_by_doc.values()), 6),
        "cost_usd_per_document": round(sum(cost_by_doc.values()) / max(len(manifest["documents"]),
                                                                         1), 6),
        "cost_usd_by_document": {d: round(c, 6) for d, c in sorted(cost_by_doc.items())},
        "tokens": {
            "input": sum(r.usage.input_tokens for r in llm.results),
            "output": sum(r.usage.output_tokens for r in llm.results),
        },
        "replayed_calls": sum(r.replayed for r in llm.results),
        "live_calls": sum(not r.replayed for r in llm.results),
        "served_models": sorted({r.model_served for r in llm.results}),
    }
    return rows, errors, summary


def _count(items):
    counts: dict[str, int] = defaultdict(int)
    for item in items:
        counts[item] += 1
    return counts.items()
