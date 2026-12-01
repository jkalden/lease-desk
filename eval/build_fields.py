"""Derive the field goldset from the corpus specs. No model is involved.

    python -m eval.build_fields           write eval/goldset/fields.yaml
    python -m eval.build_fields --check   fail if fields.yaml is out of date

Every field of every document becomes one entry: either the expected value with
the pages that prove it, or `not_found: true` when the document does not contain it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = ROOT / "corpus" / "specs"
FIELDS_PATH = ROOT / "eval" / "goldset" / "fields.yaml"

HEADER = """\
# Field goldset, derived from corpus/specs by eval/build_fields.py. Do not edit by hand.
# One entry per (document, field). not_found: true means the document does not contain it.
"""


def build_entries(spec_dir: Path = SPEC_DIR) -> list[dict]:
    schema = yaml.safe_load((spec_dir / "_fields.yaml").read_text(encoding="utf-8"))
    entries: list[dict] = []
    for path in sorted(spec_dir.glob("D*.yaml")):
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        fields = spec.get("fields") or {}
        absent = set(spec.get("absent") or [])
        for name in schema[spec["doc_type"]]:
            if name in fields:
                gold = fields[name]
                entry = {
                    "doc": spec["id"],
                    "field": name,
                    "value": gold["value"],
                    "pages": sorted({e["page"] for e in gold["evidence"]}),
                    "not_found": False,
                }
                for extra in ("derived", "note"):
                    if extra in gold:
                        entry[extra] = gold[extra]
            elif name in absent:
                entry = {"doc": spec["id"], "field": name, "value": None, "pages": [],
                         "not_found": True}
            else:
                raise ValueError(f"{spec['id']}: field {name} is neither present nor absent")
            entries.append(entry)
    return entries


def render(entries: list[dict]) -> str:
    body = yaml.safe_dump(entries, allow_unicode=True, sort_keys=False, width=100)
    return HEADER + body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    text = render(build_entries())
    if args.check:
        current = FIELDS_PATH.read_text(encoding="utf-8") if FIELDS_PATH.exists() else ""
        ok = current == text
        print(f"build_fields --check: {'ok' if ok else 'FAIL, fields.yaml is out of date'}")
        return 0 if ok else 1
    FIELDS_PATH.parent.mkdir(parents=True, exist_ok=True)
    FIELDS_PATH.write_text(text, encoding="utf-8", newline="\n")
    print(f"build_fields: wrote {FIELDS_PATH.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
