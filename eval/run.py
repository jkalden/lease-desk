"""Run a measurement suite and write results.jsonl, errors.jsonl and summary.json.

    python -m eval.run --suite retrieval --modes fts,trigram

Each run gets its own folder under eval/results/. The summary records the git
commit, the goldset version and the corpus manifest hash, so a number can always
be traced back to the code and data that produced it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import yaml

from eval.metrics import first_hit_rank, gold_pages, retrieval_summary
from lease_desk import retrieve, store, vector_index
from lease_desk.extract import PROMPT_VERSION
from lease_desk.llm import LLM, AnthropicTransport, Budget, CostLedger
from lease_desk.pricing import CHECKED_ON as PRICES_CHECKED_ON

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "eval" / "results"
CORPUS_PDF = ROOT / "corpus" / "pdf"
GOLD_DIR = ROOT / "eval" / "goldset"
KS = (1, 3, 5, 10)
CHUNK_LIMIT = 60  # chunks fetched per query; enough to fill 10 distinct pages


def load_questions() -> list[dict]:
    return yaml.safe_load((GOLD_DIR / "questions.yaml").read_text(encoding="utf-8"))["questions"]


def run_meta(suite: str, extra: dict) -> dict:
    def git(*args: str) -> str:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
        return out.stdout.strip()

    lock = json.loads((GOLD_DIR / "GOLDSET.lock").read_text(encoding="utf-8"))
    manifest = (ROOT / "corpus" / "MANIFEST.json").read_bytes()
    return {
        "suite": suite,
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": git("rev-parse", "HEAD"),
        # Files a run writes itself (recordings, results, the ledger) do not count as dirty.
        "git_dirty": bool(git("status", "--porcelain", "--", ".", ":!recordings",
                              ":!eval/results", ":!eval/cost_ledger.jsonl")),
        "goldset": lock["version"],
        "corpus_manifest_sha256": hashlib.sha256(manifest).hexdigest(),
        **extra,
    }


def build_index(db_path: Path, embedder=None) -> list[dict]:
    con = store.connect(db_path)
    try:
        return store.ingest_folder(con, CORPUS_PDF, embedder)
    finally:
        con.close()


def make_embedder(name: str):
    from lease_desk.embed import FakeEmbedder, OnnxE5Embedder

    return OnnxE5Embedder() if name == "onnx" else FakeEmbedder()


def run_retrieval(modes: list[str], db_path: Path, embedder=None) -> tuple[list[dict], dict]:
    questions = load_questions()
    con = store.connect(db_path, read_only=True)
    index = vector_index.open_index(con) if embedder is not None else None
    rows: list[dict] = []
    try:
        for mode in modes:
            for q in questions:
                hits = retrieve.search(con, q["question"], mode=mode, limit=CHUNK_LIMIT,
                                       embedder=embedder, index=index)
                ranked = retrieve.ranked_pages(hits)[: max(KS)]
                gold = gold_pages(q)
                rows.append({
                    "suite": "retrieval",
                    "mode": mode,
                    "question_id": q["id"],
                    "split": q["split"],
                    "category": q["category"],
                    "gold_pages": sorted([list(p) for p in gold]),
                    "ranked_pages": [list(p) for p in ranked],
                    "first_hit_rank": first_hit_rank(gold, ranked) if gold else None,
                })
    finally:
        con.close()

    summary: dict = {}
    by_id = {q["id"]: q for q in questions}
    for mode in modes:
        mode_rows = [r for r in rows if r["mode"] == mode]
        summary[mode] = {}
        for split in ("dev", "test", "all"):
            selected = [r for r in mode_rows if split == "all" or r["split"] == split]
            ranked = {r["question_id"]: [tuple(p) for p in r["ranked_pages"]] for r in selected}
            summary[mode][split] = retrieval_summary(
                [by_id[r["question_id"]] for r in selected], ranked, KS
            )
    return rows, summary


def write_run(name: str, rows: list[dict], errors: list[dict], summary: dict) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"{stamp}-{name}"
    out.mkdir(parents=True, exist_ok=False)

    def jsonl(path: Path, items: list[dict]) -> None:
        text = "".join(json.dumps(it, ensure_ascii=False, sort_keys=True) + "\n" for it in items)
        path.write_text(text, encoding="utf-8", newline="\n")

    jsonl(out / "results.jsonl", rows)
    jsonl(out / "errors.jsonl", errors)
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    return out


def print_retrieval_table(summary: dict) -> None:
    print(f"{'mode':10} {'split':5} {'n':>3} " + " ".join(f"{'R@' + str(k):>6}" for k in KS)
          + f" {'MRR':>6}")
    for mode, splits in summary.items():
        for split, s in splits.items():
            cells = " ".join(f"{s[f'recall@{k}']:6.3f}" for k in KS)
            print(f"{mode:10} {split:5} {s['n']:3} {cells} {s['mrr']:6.3f}")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--suite", choices=["retrieval", "extraction", "answers", "agent"],
                        required=True)
    parser.add_argument("--modes", default="fts,trigram,vector,hybrid")
    parser.add_argument("--embedder", choices=["onnx", "fake"], default="onnx",
                        help="fake is for smoke tests only, never for reported numbers")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--llm", choices=["record", "replay", "live"], default="replay",
                        help="record: call the API and save responses; replay: use saved ones")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--max-usd", type=float, default=1.0, help="budget for this run")
    parser.add_argument("--k", type=int, default=8, help="chunks given to the model")
    parser.add_argument("--splits", default="dev,test")
    parser.add_argument("--context", choices=["chunk", "page"], default="chunk",
                        help="answers: give the model the found paragraphs or their whole pages")
    parser.add_argument("--max-pages", type=int, default=4)
    args = parser.parse_args(argv)
    if args.suite == "extraction":
        return main_extraction(args)
    if args.suite == "answers":
        return main_answers(args)
    if args.suite == "agent":
        return main_agent(args)
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    needs_vectors = bool({"vector", "hybrid"} & set(modes))
    embedder = make_embedder(args.embedder) if needs_vectors else None

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "eval.db"
        ingest_report = build_index(db_path, embedder)
        rows, retrieval = run_retrieval(modes, db_path, embedder)
        backend = "none"
        if embedder is not None:
            con = store.connect(db_path, read_only=True)
            backend = type(vector_index.open_index(con)).__name__
            con.close()

    meta = run_meta(args.suite, {
        "modes": modes,
        "embedder": embedder.model_id if embedder else None,
        "vector_backend": backend,
        "rrf_k": retrieve.RRF_K,
        "ks": list(KS),
        "chunks_indexed": sum(r["chunks"] for r in ingest_report),
        "pages_without_text": sum(r["pages_without_text"] for r in ingest_report),
    })
    summary = {"meta": meta, "retrieval": retrieval}
    out = write_run(args.suite, rows, [], summary)
    print_retrieval_table(retrieval)
    print(f"wrote {out.relative_to(ROOT).as_posix()}")
    return 0


TOTAL_BUDGET_USD = float(os.environ.get("LEASE_DESK_BUDGET_USD", "5.0"))
LEDGER_PATH = ROOT / "eval" / "cost_ledger.jsonl"
RECORDINGS = ROOT / "recordings"


def make_llm(mode: str, max_usd: float, run_id: str) -> LLM:
    transport = None if mode == "replay" else AnthropicTransport()
    return LLM(mode=mode, recordings=RECORDINGS, ledger=CostLedger(LEDGER_PATH),
               budget=Budget(max_run_usd=max_usd, max_total_usd=TOTAL_BUDGET_USD),
               transport=transport, run_id=run_id)


def main_extraction(args: argparse.Namespace) -> int:
    from eval import extraction

    run_name = f"extraction-{args.model}"
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{run_name}"
    llm = make_llm(args.llm, args.max_usd, run_id)
    ledger_before = llm.ledger.total()
    rows, errors, result = extraction.run(llm, args.model, args.effort, run_id)
    meta = run_meta("extraction", {
        "model": args.model, "llm_mode": args.llm, "effort": args.effort,
        "prompt_version": PROMPT_VERSION, "prices_checked_on": PRICES_CHECKED_ON,
        "max_usd_run": args.max_usd, "budget_total_usd": TOTAL_BUDGET_USD,
        "ledger_before_usd": round(ledger_before, 6),
        "ledger_after_usd": round(llm.ledger.total(), 6),
    })
    out = write_run(run_name, rows, errors, {"meta": meta, "extraction": result})
    fields = result["fields"]
    print(f"model {args.model} ({args.llm}), documents ok {result['documents_ok']}, "
          f"failed {result['documents_failed']}")
    print(f"field accuracy {fields['field_accuracy']:.3f} (n={fields['n']}), "
          f"auto-accepted {fields['auto_accepted_share']:.3f}, "
          f"wrong among auto-accepted {fields['wrong_among_auto_accepted']:.3f}, "
          f"review {fields['review_share']:.3f}, not_found correct "
          f"{fields['not_found_correct']:.3f}")
    print(f"cost {result['cost_usd_total']:.4f} USD, per document "
          f"{result['cost_usd_per_document']:.4f} USD, ledger total "
          f"{meta['ledger_after_usd']:.4f} USD")
    print(f"transcription CER {result['transcription_cer']}, review reasons "
          f"{result['review_reasons']}")
    print(f"wrote {out.relative_to(ROOT).as_posix()}")
    return 0 if not errors else 2


def main_answers(args: argparse.Namespace) -> int:
    from eval import answers
    from lease_desk.ask import PROMPT_VERSION as ASK_PROMPT_VERSION

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    splits = {s.strip() for s in args.splits.split(",") if s.strip()}
    run_name = f"answers-{args.context}-{args.model}"
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{run_name}"
    llm = make_llm(args.llm, args.max_usd, run_id)
    embedder = make_embedder(args.embedder)
    ledger_before = llm.ledger.total()
    rows, errors, result = answers.run(llm, args.model, modes, args.k, args.effort, embedder,
                                       splits, args.context, args.max_pages)
    meta = run_meta("answers", {
        "model": args.model, "llm_mode": args.llm, "effort": args.effort, "modes": modes,
        "k": args.k, "context": args.context, "max_pages": args.max_pages,
        "splits": sorted(splits), "embedder": embedder.model_id,
        "prompt_version": ASK_PROMPT_VERSION, "prices_checked_on": PRICES_CHECKED_ON,
        "max_usd_run": args.max_usd, "budget_total_usd": TOTAL_BUDGET_USD,
        "ledger_before_usd": round(ledger_before, 6),
        "ledger_after_usd": round(llm.ledger.total(), 6),
    })
    out = write_run(run_name, rows, errors, {"meta": meta, "answers": result})
    print(f"{'mode':8} {'split':5} {'n':>3} {'correct':>8} {'acc(ans)':>9} {'abst ok':>8} "
          f"{'false ab':>9} {'cit ok':>7} {'raw acc':>8}")
    for mode in modes:
        for split in ("dev", "test"):
            s = result.get(mode, {}).get(split)
            if not s or not s["n"]:
                continue
            print(f"{mode:8} {split:5} {s['n']:3} {s['overall_correct']:8.3f} "
                  f"{s['answer_accuracy']:9.3f} {s['correct_abstention_rate']:8.3f} "
                  f"{s['false_abstention_rate']:9.3f} "
                  f"{s['citations']['verbatim_on_cited_page']:7.3f} "
                  f"{s['raw']['answer_accuracy']:8.3f}")
    print(f"errors {len(errors)}, cost {sum(result['_cost_usd_by_purpose'].values()):.4f} USD, "
          f"ledger total {meta['ledger_after_usd']:.4f} USD")
    print(f"wrote {out.relative_to(ROOT).as_posix()}")
    return 0 if not errors else 2


def main_agent(args: argparse.Namespace) -> int:
    from eval import agent_suite
    from lease_desk.agent import MAX_ROUNDS
    from lease_desk.agent import PROMPT_VERSION as AGENT_PROMPT_VERSION

    splits = {s.strip() for s in args.splits.split(",") if s.strip()}
    run_name = f"agent-{args.model}"
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{run_name}"
    llm = make_llm(args.llm, args.max_usd, run_id)
    setup_llm = make_llm("replay", 0.0, run_id)  # OCR and extraction from recordings, free
    embedder = make_embedder(args.embedder)
    ledger_before = llm.ledger.total()
    rows, errors, result = agent_suite.run(llm, setup_llm, args.model, args.effort, embedder,
                                           splits)
    meta = run_meta("agent", {
        "model": args.model, "llm_mode": args.llm, "effort": args.effort,
        "splits": sorted(splits), "embedder": embedder.model_id, "max_rounds": MAX_ROUNDS,
        "prompt_version": AGENT_PROMPT_VERSION, "prices_checked_on": PRICES_CHECKED_ON,
        "max_usd_run": args.max_usd, "budget_total_usd": TOTAL_BUDGET_USD,
        "ledger_before_usd": round(ledger_before, 6),
        "ledger_after_usd": round(llm.ledger.total(), 6),
    })
    out = write_run(run_name, rows, errors, {"meta": meta, "agent": result})
    for split in ("dev", "test"):
        s = result[split]
        if s["n"]:
            print(f"{split:5} n {s['n']:2}  correct {s['overall_correct']:.3f}  answer acc "
                  f"{s['answer_accuracy']:.3f}  abstain ok {s['correct_abstention_rate']:.3f}  "
                  f"false abst {s['false_abstention_rate']:.3f}  citations ok "
                  f"{s['citations']['verbatim_on_cited_page']:.3f}  rounds "
                  f"{s['mean_rounds']:.1f}  tools {s['mean_tool_calls']:.1f}  "
                  f"cost/q {s['cost_usd_per_question']:.4f}")
    print(f"errors {result['_errors']}, ledger total {meta['ledger_after_usd']:.4f} USD")
    print(f"wrote {out.relative_to(ROOT).as_posix()}")
    return 0 if not errors else 2


if __name__ == "__main__":
    sys.exit(main())
