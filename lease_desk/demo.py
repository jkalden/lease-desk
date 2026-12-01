"""Offline demo: no API key, no network, no embedding model.

Everything the models said is replayed from recordings/ (recorded on the invented corpus
with Claude Haiku 5.5), and the embedding vectors are replayed from
recordings/embeddings/. The code that checks quotes, applies amendments and computes
deadlines runs for real.

    python -m lease_desk demo
"""

from __future__ import annotations

import json
import tempfile
from datetime import date
from pathlib import Path

import yaml

from lease_desk import (
    agent,
    contracts,
    deadlines,
    extract,
    ocr,
    rent_schedule,
    store,
    tools,
    vector_index,
)
from lease_desk.embed import ReplayEmbedder
from lease_desk.llm import LLM, Budget, CostLedger

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus" / "pdf"
RECORDINGS = ROOT / "recordings"
VECTORS = RECORDINGS / "embeddings" / "multilingual-e5-small.json"
MODEL = "claude-haiku-5-5"
QUESTIONS = ["Q15", "Q21", "Q24", "Q37", "Q26"]
INDEX_CSV = ROOT / "corpus" / "index" / "beispielindex.csv"
CALENDAR_AS_OF = date(2026, 12, 1)  # fixed, so the demo shows the same dates every time


def _line(text: str = "") -> None:
    print(text)


def _heading(text: str) -> None:
    print(f"\n== {text}")


def build(db_path: Path, llm: LLM, embedder: ReplayEmbedder) -> None:
    manifest = json.loads((ROOT / "corpus" / "MANIFEST.json").read_text(encoding="utf-8"))
    con = store.connect(db_path)
    try:
        store.ingest_folder(con, CORPUS, embedder)
        outcomes = {}
        for doc_id, entry in manifest["documents"].items():
            ocr.transcribe_missing(con, doc_id, CORPUS / entry["file"], llm, MODEL, embedder)
            outcomes[doc_id] = extract.extract_document(con, doc_id, llm, MODEL,
                                                        run_id="agent-setup")
        contracts.save_terms(con, outcomes)
    finally:
        con.close()


def run() -> int:
    questions = yaml.safe_load(
        (ROOT / "eval" / "goldset" / "questions.yaml").read_text(encoding="utf-8"))["questions"]
    by_id = {q["id"]: q for q in questions}
    embedder = ReplayEmbedder(VECTORS)

    with tempfile.TemporaryDirectory() as tmp:
        llm = LLM(mode="replay", recordings=RECORDINGS, ledger=CostLedger(Path(tmp) / "x.jsonl"),
                  budget=Budget(0.0, 0.0))
        db_path = Path(tmp) / "demo.db"
        _line("lease-desk offline demo: 12 invented documents, replayed model answers")
        build(db_path, llm, embedder)
        con = store.connect(db_path, read_only=True)
        try:
            _heading("Documents (extracted and linked by code)")
            for c in contracts.list_contracts(con):
                refers = f" -> refers to {c['refers_to']}" if c["refers_to"] else ""
                who = c["tenant"] or ""
                _line(f"{c['doc_id']}  {c['doc_type'] or '?':17} {who[:38]:38}{refers}")

            _heading("Review list (values code could not confirm)")
            rows = con.execute("SELECT doc_id, field, reason FROM terms WHERE status = 'review' "
                               "ORDER BY doc_id, field").fetchall()
            for doc_id, field, reason in rows:
                _line(f"{doc_id}  {field:24} {reason}")

            _heading("Terms after all amendments")
            for lease, field in [("D01", "rent_net_monthly"), ("D01", "area_sqm"),
                                 ("D01", "term_end"), ("D04", "rent_net_monthly")]:
                term = contracts.state(con, lease)[field]
                _line(f"{lease} {field:18} {term['value']:>12}  from {term['source_doc']} "
                      f"({term['status']})")

            _heading("Deadline calculator (code, not the model)")
            result = deadlines.calculate("bgb_580a_2", {"receipt": "2026-02-10"})
            _line(f"Shop lease D04, notice received 10.02.2026 -> ends "
                  f"{result.result.strftime('%d.%m.%Y')} ({result.legal_basis})")

            _heading(f"Rent calendar as of {CALENDAR_AS_OF:%d.%m.%Y} (invented index series)")
            series = rent_schedule.IndexSeries.from_csv(INDEX_CSV)
            for event in rent_schedule.calendar(con, series, CALENDAR_AS_OF):
                mark = "" if event.verified else "  [unverified]"
                _line(f"{event.when:%d.%m.%Y}  {event.doc_id}  {event.title}{mark}")

            _heading("Agent answers (replayed)")
            ctx = tools.ToolContext(con, embedder, vector_index.open_index(con))
            for qid in QUESTIONS:
                q = by_id[qid]
                answer = agent.run(ctx, q["question"], llm, MODEL, label=qid)
                _line(f"\n{qid}: {q['question']}")
                _line(f"  tools: {', '.join(s.tool for s in answer.steps) or '-'}")
                if answer.answerable:
                    _line(f"  answer: {answer.value}  {answer.text}")
                else:
                    why = f" ({answer.reason})" if answer.reason else ""
                    _line(f"  not in the documents{why}: {answer.text}")
                for c in answer.citations:
                    mark = "verified" if c["verified"] else "NOT verified"
                    _line(f"  [{c['doc']} p.{c['page']}, {mark}] {c['quote'][:100]}")
        finally:
            con.close()
    _line("\nAll model output above was replayed; no API call was made.")
    return 0
