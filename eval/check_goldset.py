"""Check the goldset programmatically, and freeze it once approved.

    python -m eval.check_goldset           run all checks, print a summary
    python -m eval.check_goldset --lock    run the checks, then write GOLDSET.lock

The lock stores SHA-256 hashes of fields.yaml and questions.yaml. Once it exists,
any change to the goldset fails the tests until a new version is approved.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

import yaml

from eval import build_fields
from eval.graders import parse_date, parse_decimal
from lease_desk.normalize import normalize
from lease_desk.pdf_text import read_pages

ROOT = Path(__file__).resolve().parent.parent
GOLD_DIR = ROOT / "eval" / "goldset"
QUESTIONS_PATH = GOLD_DIR / "questions.yaml"
FIELDS_PATH = GOLD_DIR / "fields.yaml"
LOCK_PATH = GOLD_DIR / "GOLDSET.lock"
MANIFEST_PATH = ROOT / "corpus" / "MANIFEST.json"

EXPECTED_CATEGORIES = {"A": 8, "B": 6, "C": 6, "D": 5, "E": 7, "F": 4, "G": 2, "H": 2}
EXPECTED_DEV = {"A": 2, "B": 2, "C": 2, "D": 1, "E": 2, "F": 1, "G": 1, "H": 1}
ANSWER_TYPES = {"money", "decimal", "date", "int", "bool", "doc_ids", "text"}
_MONTH_NAMES = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
                "September", "Oktober", "November", "Dezember"]


def load_questions() -> list[dict]:
    return yaml.safe_load(QUESTIONS_PATH.read_text(encoding="utf-8"))["questions"]


def _surface_forms(answer: dict) -> list[str]:
    """Ways an expected value can be written on a page."""
    kind, value = answer["type"], answer.get("value")
    if kind in {"money", "decimal"}:
        number = parse_decimal(value)
        whole, cents = f"{number:.2f}".split(".")
        grouped = f"{int(whole):,}".replace(",", ".")
        return [f"{grouped},{cents}", grouped if cents == "00" else f"{grouped},{cents}"]
    if kind == "date":
        d = parse_date(value)
        return [d.strftime("%d.%m.%Y"), f"{d.day}. {_MONTH_NAMES[d.month - 1]} {d.year}",
                d.strftime("%d.%m.%y")]
    return []


def page_texts() -> dict[tuple[str, int], str]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    texts = {}
    for doc_id, entry in manifest["documents"].items():
        for page in read_pages(ROOT / "corpus" / "pdf" / entry["file"]):
            texts[(doc_id, page.page_no)] = page.text
    return texts


def check(questions: list[dict]) -> list[str]:
    problems: list[str] = []
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["documents"]
    texts = page_texts()

    ids = [q["id"] for q in questions]
    if ids != [f"Q{n:02d}" for n in range(1, len(ids) + 1)]:
        problems.append("ids are not Q01..Qnn in order")
    counts = Counter(normalize(q["question"]) for q in questions)
    problems.extend(f"duplicate question: {t}" for t, n in counts.items() if n > 1)

    categories = Counter(q["category"] for q in questions)
    if dict(categories) != EXPECTED_CATEGORIES:
        problems.append(f"category counts {dict(categories)} != {EXPECTED_CATEGORIES}")
    dev = Counter(q["category"] for q in questions if q["split"] == "dev")
    if dict(dev) != EXPECTED_DEV:
        problems.append(f"dev counts {dict(dev)} != {EXPECTED_DEV}")

    for q in questions:
        qid = q["id"]
        if q["split"] not in {"dev", "test"} or q["lang"] not in {"de", "en"}:
            problems.append(f"{qid}: bad split or lang")
        if q["answerable"]:
            if q.get("answer", {}).get("type") not in ANSWER_TYPES:
                problems.append(f"{qid}: missing or unknown answer type")
                continue
            if not q["evidence"]:
                problems.append(f"{qid}: answerable but no evidence pages")
        else:
            if "answer" in q or q["evidence"] or q["category"] != "E":
                problems.append(f"{qid}: unanswerable questions are category E without answer")
        for ev in q["evidence"]:
            doc = manifest.get(ev["doc"])
            if doc is None or not 1 <= ev["page"] <= doc["pages"]:
                problems.append(f"{qid}: evidence {ev} does not exist")
        # The expected value must be printed on an evidence page, or the note must say
        # how it is derived (sums, deadlines, words instead of digits, scanned pages).
        forms = _surface_forms(q["answer"]) if q["answerable"] else []
        if forms and not q.get("note"):
            pages = [normalize(texts.get((e["doc"], e["page"]), "")) for e in q["evidence"]]
            if not any(normalize(form) in page for form in forms for page in pages):
                problems.append(f"{qid}: expected value not on any evidence page and no note")

    if build_fields.render(build_fields.build_entries()) != FIELDS_PATH.read_text(encoding="utf-8"):
        problems.append("fields.yaml is out of date with corpus/specs")
    return problems


def file_hashes() -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (FIELDS_PATH, QUESTIONS_PATH)
    }


def lock_problems() -> list[str]:
    if not LOCK_PATH.exists():
        return []
    locked = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    current = file_hashes()
    return [f"{name} changed since the lock" for name in locked["sha256"]
            if locked["sha256"][name] != current.get(name)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lock", action="store_true", help="write GOLDSET.lock after the checks")
    parser.add_argument("--version", default="goldset-v1")
    args = parser.parse_args(argv)

    questions = load_questions()
    problems = check(questions) + ([] if args.lock else lock_problems())
    for problem in problems:
        print(problem)

    cats = Counter(q["category"] for q in questions)
    splits = Counter(q["split"] for q in questions)
    fields = yaml.safe_load(FIELDS_PATH.read_text(encoding="utf-8"))
    print(f"questions: {len(questions)} {dict(sorted(cats.items()))}, splits {dict(splits)}")
    print(f"fields: {len(fields)} entries, {sum(f['not_found'] for f in fields)} not_found")
    print(f"lock: {'present' if LOCK_PATH.exists() else 'absent'}")
    if problems:
        print(f"check_goldset: FAIL, {len(problems)} problems")
        return 1
    if args.lock:
        lock = {"version": args.version, "sha256": file_hashes()}
        LOCK_PATH.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"check_goldset: ok, wrote {LOCK_PATH.name} ({args.version})")
        return 0
    print("check_goldset: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
