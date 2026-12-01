"""Write the results tables into README.md from the published runs. Never by hand.

    python -m eval.readme_table          rewrite the block between the markers
    python -m eval.readme_table --check  exit 1 if README.md differs from the runs

The published runs are listed in eval/published_runs.yaml. A test runs --check.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
PUBLISHED = ROOT / "eval" / "published_runs.yaml"
RESULTS = ROOT / "eval" / "results"
START, END = "<!-- results:start -->", "<!-- results:end -->"
MODEL_NAMES = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-opus-5-5": "Claude Opus 5.5"}


def _pct(value: float) -> str:
    return f"{100 * value:.0f} %"


def _usd(value: float) -> str:
    return f"${value:.4f}" if value < 0.01 else f"${value:.3f}"


def _summary(run: str) -> dict:
    return json.loads((RESULTS / run / "summary.json").read_text(encoding="utf-8"))


def render(published: dict) -> str:
    lines: list[str] = []
    retrieval = _summary(published["retrieval"])
    n = retrieval["retrieval"]["fts"]["test"]["n"]
    lines += [
        f"**Search** (test split, {n} questions with a known answer page)",
        "",
        "| Search | Recall@1 | Recall@5 | Recall@10 | MRR |",
        "|---|---:|---:|---:|---:|",
    ]
    names = {"fts": "Full text (SQLite FTS5)", "trigram": "Full text, trigram tokenizer",
             "vector": "Vectors (multilingual-e5-small, sqlite-vec)",
             "hybrid": "Hybrid (BM25 + vectors, RRF)"}
    for mode, label in names.items():
        s = retrieval["retrieval"][mode]["test"]
        lines.append(f"| {label} | {_pct(s['recall@1'])} | {_pct(s['recall@5'])} | "
                     f"{_pct(s['recall@10'])} | {s['mrr']:.2f} |")

    short = {"fts": "full-text", "vector": "vector", "hybrid": "hybrid"}
    rows = []
    for model, run in published["answers"].items():
        block = _summary(run)["answers"]
        for mode in ("fts", "vector", "hybrid"):
            if mode in block:
                s = block[mode]["test"]
                rows.append((f"Pipeline, {short[mode]} search", model, s,
                             s["cost_usd"] / s["n"]))
    for model, run in published["agent"].items():
        s = _summary(run)["agent"]["test"]
        rows.append(("Agent, 5 read-only tools", model, s, s["cost_usd_per_question"]))
    n_q, n_abstain = rows[0][2]["n"], rows[0][2]["n_unanswerable"]
    lines += [
        "",
        f"**Answers** (test split, {n_q} questions; correct means the right value backed by a "
        f"verified quote, or a correct \"not in the documents\")",
        "",
        f"| Setup | Model | Correct | Correct abstentions (n={n_abstain}) | "
        "Quotes verbatim on cited page | Cost per question |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for setup, model, s, cost in rows:
        lines.append(f"| {setup} | {MODEL_NAMES[model]} | {_pct(s['overall_correct'])} | "
                     f"{_pct(s['correct_abstention_rate'])} | "
                     f"{_pct(s['citations']['verbatim_on_cited_page'])} | {_usd(cost)} |")
    questions = yaml.safe_load((ROOT / "eval" / "goldset" / "questions.yaml")
                               .read_text(encoding="utf-8"))["questions"]
    deadline_test = sum(1 for q in questions if q["category"] == "D" and q["split"] == "test")
    lines += [
        "",
        f"The pipeline reads at most four pages and does not calculate deadlines by design, so the "
        f"{deadline_test} deadline questions in the test split count as missed for it. The agent "
        "calls the deadline calculator instead.",
    ]

    lines += [
        "",
        "**Extraction** (196 goldset fields in 12 documents)",
        "",
        "| Model | Field accuracy | Auto-accepted | Wrong among auto-accepted | Sent to review "
        "| Scan transcription error rate | Cost per document |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for model, run in published["extraction"].items():
        e = _summary(run)["extraction"]
        f = e["fields"]
        cer = max(e["transcription_cer"].values()) if e["transcription_cer"] else 0.0
        lines.append(f"| {MODEL_NAMES[model]} | {_pct(f['field_accuracy'])} | "
                     f"{_pct(f['auto_accepted_share'])} | "
                     f"{100 * f['wrong_among_auto_accepted']:.1f} % | {_pct(f['review_share'])} | "
                     f"{100 * cer:.1f} % | {_usd(e['cost_usd_per_document'])} |")

    dates = sorted({_summary(r)["meta"]["created_at"][:10] for r in _all_runs(published)})
    lines += [
        "",
        f"Measured {', '.join(dates)} on goldset v1 (hashes in `eval/goldset/GOLDSET.lock`). "
        "With 28 test questions a share has a 95 % margin of roughly ±18 points. "
        "Costs are computed from the token counts returned with each response.",
        "",
        "Published runs in `eval/results/`: "
        + ", ".join(f"`{r}`" for r in _all_runs(published)) + ".",
    ]
    return "\n".join(lines)


def _all_runs(published: dict) -> list[str]:
    runs = [published["retrieval"]]
    for key in ("extraction", "answers", "agent"):
        runs += list(published[key].values())
    return runs


def updated_readme(text: str, table: str) -> str:
    start, end = text.index(START) + len(START), text.index(END)
    return text[:start] + "\n" + table + "\n" + text[end:]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    published = yaml.safe_load(PUBLISHED.read_text(encoding="utf-8"))
    current = README.read_text(encoding="utf-8")
    wanted = updated_readme(current, render(published))
    if args.check:
        ok = current == wanted
        print(f"readme_table --check: {'ok' if ok else 'FAIL, README.md differs from the runs'}")
        return 0 if ok else 1
    README.write_text(wanted, encoding="utf-8", newline="\n")
    print("readme_table: README.md updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
