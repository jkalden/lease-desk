"""Contract state from the goldset values: the amendment chain D01 -> D02 -> D03 and D04 -> D10."""

from datetime import date
from pathlib import Path

import pytest
import yaml

from lease_desk.amendments import Term, contract_state, link_documents

ROOT = Path(__file__).resolve().parent.parent
FIELDS = yaml.safe_load((ROOT / "eval" / "goldset" / "fields.yaml").read_text(encoding="utf-8"))


def gold(doc_id):
    return {f["field"]: f["value"] for f in FIELDS if f["doc"] == doc_id}


def amendment(doc_id):
    values = gold(doc_id)
    return {"doc_id": doc_id, "effective_from": values["effective_from"],
            "changes": values["changes"]}


OFFICE = [amendment("D02"), amendment("D03")]


@pytest.mark.parametrize(
    ("as_of", "rent", "rent_source"),
    [
        (date(2022, 6, 1), "4686.00", "D01"),
        (date(2023, 3, 31), "4686.00", "D01"),
        (date(2023, 4, 1), "4920.30", "D02"),  # same day as staffel step 1: amendment wins
        (date(2024, 6, 1), "4920.30", "D02"),  # staffel step 2 was cancelled by D02
        (date(2025, 6, 1), "4920.30", "D02"),
    ],
)
def test_office_rent_over_time(as_of, rent, rent_source):
    state = contract_state("D01", gold("D01"), OFFICE, as_of)
    assert state["rent_net_monthly"] == (rent, rent_source)


def test_without_amendments_the_staffel_applies():
    state = contract_state("D01", gold("D01"), [], date(2024, 6, 1))
    assert state["rent_net_monthly"] == ("4998.40", "D01")


def test_office_area_and_advance_change_with_d03():
    before = contract_state("D01", gold("D01"), OFFICE, date(2024, 4, 30))
    after = contract_state("D01", gold("D01"), OFFICE, date(2024, 5, 1))
    assert before["area_sqm"] == ("312.40", "D01")
    assert after["area_sqm"] == ("361.00", "D03")
    assert after["service_charge_advance"] == ("1083.00", "D03")
    assert after["term_end"] == ("2029-03-31", "D02")


def test_index_amendment_changes_rent_and_base_month():
    state = contract_state("D04", gold("D04"), [amendment("D10")], date(2024, 1, 1))
    assert state["rent_net_monthly"] == ("2918.40", "D10")
    assert state["index_clause"][0]["base_month"] == "2023-09"
    assert state["index_clause"][0]["threshold_percent"] == 5


def term(value, status="accepted"):
    return Term(value, value is None, status if value is not None else "not_found")


def test_renewal_without_fixed_term_goes_to_review():
    from lease_desk.amendments import NEEDS_FIXED_TERM, check_consistency

    terms = {name: term(None) for name in NEEDS_FIXED_TERM}
    terms["term_end"] = term(None)
    terms["renewal_period"] = term("indefinite")
    check_consistency(terms)
    assert (terms["renewal_period"].status, terms["renewal_period"].reason) == (
        "review", "inconsistent")

    terms["term_end"] = term("2027-03-31")
    terms["renewal_period"] = term("indefinite")
    check_consistency(terms)
    assert terms["renewal_period"].status == "accepted"


def test_link_documents_by_signing_date():
    docs = {
        "D01": ("lease", {"signed_on": term("2022-02-15")}),
        "D12": ("lease", {"signed_on": term("2023-05-22")}),
        "D02": ("amendment", {"amends_reference": term("Gewerbemietvertrag vom 15.02.2022")}),
        "D08": ("utility_statement", {"relates_reference": term("Mietvertrag vom 15.02.2022")}),
        "DX": ("amendment", {"amends_reference": term("Vertrag vom 01.01.2001")}),
    }
    links = link_documents(docs)
    assert links["D02"].value == "D01" and links["D08"].value == "D01"
    assert links["DX"].not_found
