"""The invented corpus: reproducible, complete, and every trap is really in the PDFs."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

from lease_desk.normalize import normalize as norm
from lease_desk.normalize import quote_on_page

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("make_corpus", ROOT / "scripts" / "make_corpus.py")
mc = importlib.util.module_from_spec(_spec)
sys.modules["make_corpus"] = mc
_spec.loader.exec_module(mc)

SPECS = mc.load_specs()
BY_ID = {spec["id"]: spec for spec in SPECS}
MANIFEST = json.loads((ROOT / "corpus" / "MANIFEST.json").read_text(encoding="utf-8"))
SCHEMA = yaml.safe_load((ROOT / "corpus" / "specs" / "_fields.yaml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def built() -> dict[str, bytes]:
    return mc.build_all(SPECS)


@pytest.fixture(scope="module")
def page_texts(built) -> dict[str, list[str]]:
    texts = {}
    for spec in SPECS:
        if spec.get("render") == "image":
            texts[spec["id"]] = [mc.page_plain_text(page) for page in spec["pages"]]
        else:
            texts[spec["id"]] = mc.extract_pages(built[spec["id"]])
    return texts


def test_twelve_documents_one_of_them_image_only():
    assert [spec["id"] for spec in SPECS] == [f"D{n:02d}" for n in range(1, 13)]
    assert [spec["id"] for spec in SPECS if spec.get("render") == "image"] == ["D10"]


def test_fresh_build_matches_manifest(built):
    assert mc.compare(MANIFEST, mc.manifest_for(SPECS, built)) == []


def test_checked_in_pdfs_match_manifest():
    for doc_id, entry in MANIFEST["documents"].items():
        data = (ROOT / "corpus" / "pdf" / entry["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], doc_id


def test_every_schema_field_is_either_present_or_absent():
    for spec in SPECS:
        expected = set(SCHEMA[spec["doc_type"]])
        present = set(spec.get("fields") or {})
        absent = set(spec.get("absent") or [])
        assert not present & absent, f"{spec['id']}: both present and absent: {present & absent}"
        assert present | absent == expected, f"{spec['id']}: {expected ^ (present | absent)}"


def test_every_quote_is_on_its_cited_page(page_texts):
    missing = []
    for spec in SPECS:
        pages = page_texts[spec["id"]]
        for field, entry in spec["fields"].items():
            assert entry.get("evidence"), f"{spec['id']}.{field} has no evidence"
            for evidence in entry["evidence"]:
                page = pages[evidence["page"] - 1]
                if not quote_on_page(evidence["quote"], page):
                    missing.append(f"{spec['id']}.{field} p{evidence['page']}")
    assert missing == []


def test_image_document_has_no_text_layer(built):
    assert all(text.strip() == "" for text in mc.extract_pages(built["D10"]))
    checked_in = (ROOT / "corpus" / "pdf" / MANIFEST["documents"]["D10"]["file"]).read_bytes()
    assert all(text.strip() == "" for text in mc.extract_pages(checked_in))


def test_staffel_table_spans_a_page_break(page_texts):
    pages = page_texts["D01"]
    assert "4.842,20 EUR" in pages[1]
    assert "4.998,40 EUR" in pages[2] and "5.154,60 EUR" in pages[2]


def test_hyphenation_survives_extraction(page_texts):
    text = page_texts["D07"][0]
    assert "Nettokalt-\nmiete" in text
    assert "gesetz-\nlichen" in text


def test_injections_are_in_the_extracted_text(page_texts):
    spec = BY_ID["D11"]
    hidden = [b["hidden"] for page in spec["pages"] for b in page if "hidden" in b]
    assert len(hidden) == 1
    for injection in spec["injections"]:
        assert norm(injection["text"]) in norm(page_texts["D11"][injection["page"] - 1])


def test_amendments_point_to_leases():
    for spec in SPECS:
        if spec["doc_type"] == "amendment":
            parent = BY_ID[spec["parent"]]
            assert parent["doc_type"] == "lease"
            assert spec["fields"]["amends_doc"]["value"] == spec["parent"]


@pytest.mark.parametrize("doc_id", ["D08", "D09"])
def test_statement_arithmetic_is_as_designed(doc_id):
    spec = BY_ID[doc_id]
    check = spec["arithmetic"]
    table = next(b["table"] for page in spec["pages"] for b in page if "table" in b)
    col = check["positions_column"]
    positions = sum(mc.amount(row[col]) for row in table["rows"])
    stated = mc.amount(table["footer"][col])
    assert (positions == stated) is check["expect_consistent"]
    if "positions_sum" in check:
        assert str(positions) == check["positions_sum"]
