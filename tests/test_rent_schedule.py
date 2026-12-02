"""Rent adjustment calendar on the extraction oracle's database and the invented index."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_extract_oracle import OracleTransport

from eval import agent_suite
from lease_desk import ics, rent_schedule, store
from lease_desk.embed import FakeEmbedder
from lease_desk.llm import LLM, Budget, CostLedger

ROOT = Path(__file__).resolve().parent.parent
SERIES = rent_schedule.IndexSeries.from_csv(ROOT / "corpus" / "index" / "beispielindex.csv")
AS_OF = date(2026, 12, 1)


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("calendar")
    setup = LLM(mode="live", recordings=tmp / "rec", ledger=CostLedger(tmp / "l.jsonl"),
                budget=Budget(1.0, 1.0), transport=OracleTransport(), run_id="setup")
    agent_suite.build_db(tmp / "c.db", setup, "claude-haiku-5-5", FakeEmbedder())
    connection = store.connect(tmp / "c.db", read_only=True)
    yield connection
    connection.close()


@pytest.fixture(scope="module")
def events(con):
    return rent_schedule.calendar(con, SERIES, AS_OF)


def by(events, doc_id, kind):
    return [e for e in events if e.doc_id == doc_id and e.kind == kind]


def test_invented_series_matches_the_scanned_amendment():
    assert SERIES.values["2021-10"] == Decimal("104.0")
    assert SERIES.values["2023-09"] == Decimal("118.6")


def test_series_availability_lags_one_month():
    assert SERIES.available(AS_OF)[-1] == "2026-10"


def test_index_on_request_proposes_new_rent(con, events):
    (event,) = by(events, "D04", "index")
    factor = SERIES.values["2026-10"] / SERIES.values["2023-09"]
    expected = (Decimal("2918.40") * factor).quantize(Decimal("0.01"))
    assert f"{expected:.2f} EUR ab 01.01.2027" in event.title
    text = "\n".join(event.details)
    assert "Schwelle erreicht mit 08/2025" in text
    assert "frühestens ab 01.01.2025" in text  # one year after the D10 change
    assert not event.verified  # the rent comes from the scanned amendment (review list)


def test_threshold_wording_decides_the_comparator(con):
    assert rent_schedule.clause_wording(con, "D04").comparator == ">"  # "mehr als 5 Prozent"
    assert rent_schedule.clause_wording(con, "D12").comparator == ">="  # "mindestens 10 Prozent"


def test_index_not_yet_reached(events):
    (event,) = by(events, "D12", "index")
    assert "noch nicht erreicht" in event.title
    details = "\n".join(event.details)
    assert "Stand 10/2026 = 128.2, Veränderung 8.7 %" in details
    assert "mindestens 10 %" in details


def test_cancelled_staffel_produces_nothing_and_future_steps_appear(events):
    assert by(events, "D01", "staffel") == []
    (step,) = by(events, "D07", "staffel")
    assert step.when == date(2027, 3, 1) and "740.00 EUR" in step.title


def test_option_and_term_dates(events):
    assert [e.when for e in by(events, "D01", "option")] == [date(2028, 6, 30)]
    assert [e.when for e in by(events, "D12", "option")] == [date(2027, 12, 31)]
    assert [e.when for e in by(events, "D12", "term_end")] == [date(2028, 6, 30)]
    assert by(events, "D11", "option") == []  # 2032 is beyond the 36-month horizon


def test_renewing_term_moves_to_the_next_open_notice_deadline(events):
    (notice,) = by(events, "D05", "notice")
    assert notice.when == date(2027, 6, 30) and "31.12.2027" in notice.title


def test_events_are_sorted(events):
    assert [e.when for e in events] == sorted(e.when for e in events)


def test_ics_is_valid_and_folded(events):
    text = ics.to_ics(events, stamp=datetime(2026, 12, 1, tzinfo=UTC))
    lines = text.split("\r\n")
    assert lines[0] == "BEGIN:VCALENDAR" and text.endswith("END:VCALENDAR\r\n")
    assert text.count("BEGIN:VEVENT") == len(events)
    assert all(len(line.encode("utf-8")) <= 75 for line in lines)
    assert "DTSTART;VALUE=DATE:20270301" in text
    assert "[ungeprüft]" in text.replace("\r\n ", "")
    assert "\n" not in text.replace("\r\n", "")  # no bare line feeds


def test_cli_calendar_writes_ics(con, tmp_path, capsys):
    from lease_desk.cli import main

    db = con.execute("PRAGMA database_list").fetchone()[2]
    out = tmp_path / "termine.ics"
    assert main(["calendar", "--db", db, "--index", str(ROOT / "corpus" / "index" /
                 "beispielindex.csv"), "--as-of", "2026-12-01", "--ics", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "01.03.2027  D07  Staffelmiete" in printed and "keine Rechtsberatung" in printed
    assert out.read_bytes().startswith(b"BEGIN:VCALENDAR\r\n")


def test_ics_escapes_text():
    event = rent_schedule.Event(date(2027, 1, 1), "DX", "staffel", "Miete; neu, hoch",
                                ["Zeile 1", "Zeile 2"])
    text = ics.to_ics([event], stamp=datetime(2026, 12, 1, tzinfo=UTC)).replace("\r\n ", "")
    assert "SUMMARY:DX: Miete\\; neu\\, hoch" in text
    assert "Zeile 1\\nZeile 2" in text


def test_every_lease_without_a_date_says_why(con):
    events, notes = rent_schedule.calendar_with_notes(con, None, AS_OF)
    assert not any(e.kind == "index" for e in events)
    assert any("keine Indexreihe hinterlegt" in line for line in notes["D04"])
    with_events = {e.doc_id for e in events}
    leases = {r[0] for r in con.execute("SELECT doc_id FROM documents WHERE doc_type = 'lease'")}
    assert leases <= with_events | set(notes)


def test_notes_for_an_open_ended_lease():
    state = {"staffel_steps": {"value": [{"from": "2022-04-01", "amount": "850.00"}]},
             "term_start": {"value": "2020-04-01"}, "notice_waiver_months": {"value": 120},
             "notice_period_months": {"value": 3}, "notice_to": {"value": "quarter_end"}}
    lines = rent_schedule._notes(state, AS_OF, SERIES, [], [])
    assert "alle Stufen liegen zurück (letzte ab 01.04.2022)" in lines[0]
    assert "unbestimmte Zeit); Kündigungsfrist 3 Monate zum Quartalsende" in lines[1]
    assert "frühestens zum 31.03.2030." in lines[2]


def test_a_term_renewing_by_five_years_moves_in_five_year_steps():
    state = {"term_end": {"value": "2004-03-31", "source_doc": "DX", "status": "accepted",
                          "pages": [1]},
             "renewal_years": {"value": 5},
             "notice_period_months": {"value": 12, "status": "accepted"}}
    (notice,) = rent_schedule.term_events("DX", state, date(2026, 12, 2))
    assert "zum 31.03.2029" in notice.title and notice.when == date(2028, 3, 31)
    assert "um 5 Jahre" in "\n".join(notice.details)
    state["renewal_years"]["value"] = 0
    assert rent_schedule.term_events("DX", state, date(2026, 12, 2)) == []
    assert "ohne automatische Verlängerung" in rent_schedule._notes(
        state, date(2026, 12, 2), None, [], [])[0]


def test_the_last_change_is_the_latest_staffel_step_that_has_begun():
    state = {"staffel_steps": {"value": [{"from": "2019-04-01"}, {"from": "2030-01-01"}]}}
    assert rent_schedule._last_change(None, "DX", {"source_doc": "DX"}, state,
                                      date(2026, 12, 2)) == "2019-04-01"
