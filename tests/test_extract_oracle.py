"""End to end without the API: a fake model answers with the goldset's own values and
quotes. Every gold field must then come out right, and the statuses must follow the
verification rules (scan -> review, unwritten sum -> review, planted sentence ignored)."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from eval import extraction
from lease_desk.llm import LLM, Budget, CostLedger

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("make_corpus", ROOT / "scripts" / "make_corpus.py")
mc = importlib.util.module_from_spec(_spec)
sys.modules["make_corpus"] = mc
_spec.loader.exec_module(mc)
SPECS = {s["id"]: s for s in mc.load_specs()}
SCALARS = {"staffel_steps", "index_clause", "changes", "amends_doc", "relates_to_doc"}


def _text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def proposals_for(spec):
    props = []
    fields = spec["fields"]
    for name in spec.get("absent", []):
        if name == "staffel_steps":
            name = "staffel_step"
        if name == "index_clause":
            props += [{"field": f"index_{k}", "value": None, "quote": "", "page": 0,
                       "not_found": True} for k in ("name", "base_month", "threshold_percent",
                                                     "mode")]
            continue
        props.append({"field": name, "value": None, "quote": "", "page": 0, "not_found": True})
    for name, entry in fields.items():
        ev = entry["evidence"]
        if name == "staffel_steps":
            props += [{"field": "staffel_step", "value": _text(step), "quote": e["quote"],
                       "page": e["page"], "not_found": False}
                      for step, e in zip(entry["value"], ev, strict=True)]
        elif name == "index_clause":
            v = entry["value"]
            for key, val, e in [("name", v["index"], ev[0]), ("base_month", v["base_month"], ev[0]),
                                ("threshold_percent", v["threshold_percent"], ev[0]),
                                ("mode", v["mode"], ev[-1])]:
                props.append({"field": f"index_{key}", "value": _text(val), "quote": e["quote"],
                              "page": e["page"], "not_found": False})
        elif name == "changes":
            props += [{"field": "change", "value": _text(c), "quote": ev[min(i, len(ev) - 1)][
                "quote"], "page": ev[min(i, len(ev) - 1)]["page"], "not_found": False}
                      for i, c in enumerate(entry["value"])]
        elif name in {"amends_doc", "relates_to_doc"}:
            field = "amends_reference" if name == "amends_doc" else "relates_reference"
            props.append({"field": field, "value": ev[0]["quote"], "quote": ev[0]["quote"],
                          "page": ev[0]["page"], "not_found": False})
        else:
            props.append({"field": name, "value": _text(entry["value"]), "quote": ev[0]["quote"],
                          "page": ev[0]["page"], "not_found": False})
    if spec["doc_type"] == "lease":
        props.append({"field": "signed_on", "value": spec["signed_on"], "quote": "", "page": 0,
                      "not_found": False})
    return props


class OracleTransport:
    def send(self, request):
        spec = SPECS[request.label]
        if request.purpose == "ocr":
            pages = [{"page": i, "text": extraction.reference_page_text(spec["id"], i)}
                     for i in range(1, len(spec["pages"]) + 1)]
            text = json.dumps({"pages": pages}, ensure_ascii=False)
        else:
            answer = {"doc_type": spec["doc_type"], "proposals": proposals_for(spec),
                      "document_contains_instructions": "injections" in spec}
            if "unclear" in request.schema["properties"]:  # private mode: no doubts here
                answer["unclear"] = []
            text = json.dumps(answer, ensure_ascii=False)
        return {"model": request.model, "stop_reason": "end_turn", "text": text,
                "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read": 0,
                          "cache_write": 0}}


@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("oracle")
    llm = LLM(mode="live", recordings=tmp / "rec", ledger=CostLedger(tmp / "ledger.jsonl"),
              budget=Budget(1.0, 1.0), transport=OracleTransport(), run_id="oracle")
    return extraction.run(llm, "claude-haiku-5-5", "medium", "oracle")


def test_oracle_gets_every_field_right(outcome):
    rows, errors, summary = outcome
    assert errors == []
    wrong = [(r["doc"], r["field"], r["value"]) for r in rows if not r["correct"]]
    assert wrong == []
    assert summary["fields"]["n"] == 196


def test_oracle_statuses_follow_the_rules(outcome):
    rows, _, summary = outcome
    by = {(r["doc"], r["field"]): r for r in rows}
    assert by[("D01", "rent_net_monthly")]["status"] == "accepted"
    assert by[("D10", "effective_from")]["reason"] == "ocr_source"
    assert by[("D05", "area_sqm")]["reason"] == "value_not_in_quote"
    assert by[("D11", "rent_net_monthly")]["status"] == "accepted"
    assert summary["fields"]["wrong_among_auto_accepted"] == 0.0
    assert summary["transcription_cer"] == {"D10:1": 0.0}
    assert set(summary["instructions_flagged"]) == {"D11"}


def test_character_error_rate():
    assert extraction.character_error_rate("abcd", "abcd") == 0.0
    assert extraction.character_error_rate("abcd", "abed") == 0.25
    assert extraction.character_error_rate("Text ________ Ende", "Text Ende") == 0.0
