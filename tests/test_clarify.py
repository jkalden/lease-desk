"""Private mode asks the owner instead of assuming: uncertain readings, unclear values,
and index clause wording. Invented documents and pages only."""

import json
import shutil
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
from test_extract_oracle import OracleTransport
from test_photos import Transcriber, make_photo

from lease_desk import clarify, contracts, extract, ocr, private, rent_schedule, store
from lease_desk.cli import main

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus" / "pdf"


def scripted(*answers: str):
    """An `ask` that types the given answers in order, and a `say` that keeps the lines."""
    queue, prompts, lines = list(answers), [], []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return queue.pop(0)

    return ask, lines.append, prompts, lines


# --------------------------------------------------------------------------- readings


class DoubtfulTranscriber(Transcriber):
    """Transcribes with two marked doubts per page and counts extraction calls."""

    def __init__(self):
        super().__init__()
        self.extract_calls = 0
        self.systems: list[str] = []

    def send(self, request):
        self.systems.append(request.system)
        if request.purpose == "ocr":
            response = super().send(request)
            data = json.loads(response["text"])
            for page in data["pages"]:
                page["text"] = ("Die Kaution beträgt [?3.750,00?] EUR und ist auf das Konto "
                                "der [unleserlich] zu zahlen.")
            response["text"] = json.dumps(data, ensure_ascii=False)
            return response
        self.extract_calls += 1
        return super().send(request)


@pytest.fixture
def doubtful(tmp_path, monkeypatch):
    ws = private.init(tmp_path / "data", allow_api=True)
    for i in (1, 2):
        make_photo(ws.photos / "Nachtrag Lager" / f"IMG_{i}.jpg", f"Erfundene Seite {i}")
    fake = DoubtfulTranscriber()
    monkeypatch.setattr(private, "make_transport", lambda: fake)
    monkeypatch.setenv(private.ENV_DIR, str(ws.root))
    main(["private", "ingest"])
    return ws, fake


def test_uncertain_marks_are_found():
    spots = ocr.uncertain_spots("a [?1.250,00?] b [unleserlich] c [?x\ny?]")
    assert [s.group(1) for s in spots] == ["1.250,00", None, "x\ny"]


def test_extract_waits_until_the_owner_has_answered_the_readings(doubtful, capsys):
    ws, fake = doubtful
    assert main(["private", "extract"]) == 0
    out = capsys.readouterr().out
    assert "Nachtrag Lager: transcribed, 4 uncertain readings; not extracted" in out
    assert fake.extract_calls == 0  # no values from a guessed reading
    assert fake.systems[0] == ocr.SYSTEM_CAREFUL != ocr.SYSTEM
    assert "3.750" not in out  # no page text on the console

    main(["private", "review"])
    assert "4 uncertain readings" in capsys.readouterr().out

    con = store.connect(ws.db)
    try:
        # page 1: reading confirmed, unreadable part typed; page 2: unreadable in the
        # original as well, reading corrected
        ask, say, prompts, lines = scripted("", "Erfundene Bau GmbH", "3.570,00", "x")
        result = clarify.run(con, ask, say)
        assert result["readings"] == 4 and result["spots_left"] == {}
        assert "Enter = stimmt" in prompts[0] and "Enter = stimmt" not in prompts[1]
        assert any("Gelesen: \"3.750,00\"" in line for line in lines)
        assert store.page_text(con, "Nachtrag Lager", 1) == (
            "Die Kaution beträgt 3.750,00 EUR und ist auf das Konto der Erfundene Bau GmbH "
            "zu zahlen.")
        assert "3.570,00 EUR" in store.page_text(con, "Nachtrag Lager", 2)
        assert clarify.NOT_IN_ORIGINAL in store.page_text(con, "Nachtrag Lager", 2)
    finally:
        con.close()

    assert main(["private", "extract"]) == 0
    assert fake.extract_calls == 1 and fake.ocr_calls == [2]  # transcript not paid twice


def test_quitting_keeps_the_answers_given_so_far(doubtful):
    ws, _ = doubtful
    main(["private", "extract"])
    con = store.connect(ws.db)
    try:
        ask, say, _, _ = scripted("", "s", "q")
        result = clarify.run(con, ask, say)
        assert result["stopped"] and result["readings"] == 1
        assert clarify.spots_by_doc(con) == {"Nachtrag Lager": 3}
    finally:
        con.close()


class Overflowing(Transcriber):
    """Truncates every transcription of more than one page; records max_tokens."""

    def __init__(self):
        super().__init__()
        self.max_tokens: dict[str, set[int]] = {}

    def send(self, request):
        self.max_tokens.setdefault(request.purpose, set()).add(request.max_tokens)
        response = super().send(request)
        if request.purpose == "ocr" and self.ocr_calls[-1] > 1:
            response["stop_reason"] = "max_tokens"
        return response


def test_a_truncated_batch_is_sent_again_page_by_page(tmp_path, monkeypatch, capsys):
    ws = private.init(tmp_path / "data", allow_api=True)
    for i in range(1, 6):
        make_photo(ws.photos / "Vertrag" / f"IMG_{i}.jpg", f"Erfundene Seite {i}")
    fake = Overflowing()
    monkeypatch.setattr(private, "make_transport", lambda: fake)
    monkeypatch.setenv(private.ENV_DIR, str(ws.root))
    main(["private", "ingest"])
    assert main(["private", "extract"]) == 0
    # batches of 2 in private mode; each truncated batch is repeated page by page
    assert fake.ocr_calls == [2, 1, 1, 2, 1, 1, 1]
    assert fake.max_tokens == {"ocr": {ocr.CAREFUL_MAX_TOKENS},
                               "extract": {extract.CAREFUL_MAX_TOKENS}}
    con = store.connect(ws.db)
    try:
        assert {r["source"] for r in store.pages_of(con, "Vertrag")} == {"ocr_llm"}
        assert store.page_text(con, "Vertrag", 4).startswith("Abschrift Aufruf 6 Seite 1")
    finally:
        con.close()
    assert "1 documents extracted, 0 failed" in capsys.readouterr().out


def test_a_failure_names_the_step(tmp_path, monkeypatch, capsys):
    ws = private.init(tmp_path / "data", allow_api=True)
    make_photo(ws.photos / "Vertrag" / "IMG_1.jpg", "Erfundene Seite")
    fake = Overflowing()
    original = fake.send

    def send(request):
        response = original(request)
        response["stop_reason"] = "max_tokens"
        return response

    fake.send = send
    monkeypatch.setattr(private, "make_transport", lambda: fake)
    monkeypatch.setenv(private.ENV_DIR, str(ws.root))
    main(["private", "ingest"])
    assert main(["private", "extract"]) == 2
    assert "Vertrag: not extracted (truncated during transcription)" in capsys.readouterr().out


# --------------------------------------------------------------------------- values


class UnsureOracle(OracleTransport):
    """The oracle's proposals, plus one doubt about D01's rent."""

    def send(self, request):
        response = super().send(request)
        if request.purpose == "extract" and request.label == "D01":
            data = json.loads(response["text"])
            data["unclear"] = [{"field": "rent_net_monthly", "page": 1, "quote": "Erfunden",
                                "question": "Gilt 4.686,00 oder 4.868,00 EUR?"}]
            response["text"] = json.dumps(data, ensure_ascii=False)
        return response


@pytest.fixture
def extracted(tmp_path, monkeypatch):
    ws = private.init(tmp_path / "data", allow_api=True)
    for doc in ("D01", "D04", "D10"):
        source = next(CORPUS.glob(f"{doc}_*.pdf"))
        shutil.copy(source, ws.pdf / source.name)
    monkeypatch.setattr(private, "make_transport", lambda: UnsureOracle())
    monkeypatch.setenv(private.ENV_DIR, str(ws.root))
    main(["private", "ingest"])
    main(["private", "extract"])
    return ws


def test_a_doubt_of_the_model_becomes_a_question(extracted, capsys):
    con = store.connect(extracted.db)
    try:
        term = contracts.terms_of(con, "D01")["rent_net_monthly"]
        assert (term["status"], term["reason"]) == ("review", "unclear")
        question = next(q for q in clarify.open_questions(con) if q.field == "rent_net_monthly")
        assert question.asked == ["Gilt 4.686,00 oder 4.868,00 EUR?"]
    finally:
        con.close()
    capsys.readouterr()
    main(["private", "review"])
    out = capsys.readouterr().out
    assert "rent_net_monthly" in out and "4.868" not in out  # questions only with --quotes
    main(["private", "review", "--quotes"])
    assert "? Gilt 4.686,00 oder 4.868,00 EUR?" in capsys.readouterr().out


def test_answers_override_the_extracted_terms(extracted):
    con = store.connect(extracted.db)
    try:
        questions = clarify.open_questions(con)
        fields = [(q.doc_id, q.field) for q in questions]
        assert ("D01", "rent_net_monthly") in fields
        answers = {
            ("D01", "rent_net_monthly"): "4.868,00",  # corrected
            ("D01", "signed_on"): "",                 # proposal confirmed
        }
        typed = [answers.get(f, "s") for f in fields]
        typed = [("f" if not q.scalar and t == "s" else t) for q, t in zip(questions, typed,
                                                                           strict=True)]
        ask, say, _, _ = scripted(*typed)
        clarify.clarify_values(con, ask, say)

        terms = contracts.terms_of(con, "D01")
        assert terms["rent_net_monthly"] | {"pages": None, "quote": None} == {
            "value": "4868.00", "not_found": False, "status": "accepted", "reason": "owner",
            "pages": None, "quote": None}
        assert terms["signed_on"]["status"] == "accepted"
        wrong = [q for q in questions if not q.scalar]
        for q in wrong:
            assert contracts.terms_of(con, q.doc_id)[q.field]["reason"] == "owner_says_wrong"
        left = {(q.doc_id, q.field) for q in clarify.open_questions(con)}
        assert ("D01", "rent_net_monthly") not in left and ("D01", "signed_on") not in left
        assert not ({(q.doc_id, q.field) for q in wrong} & left)  # answered: not asked again
    finally:
        con.close()


def test_an_answer_is_void_once_the_file_changes(extracted):
    con = store.connect(extracted.db)
    try:
        contracts.save_answer(con, "D01", "rent_net_monthly", "corrected", "4868.00")
        assert contracts.terms_of(con, "D01")["rent_net_monthly"]["value"] == "4868.00"
        con.execute("UPDATE documents SET sha256 = 'changed' WHERE doc_id = 'D01'")
        assert contracts.terms_of(con, "D01")["rent_net_monthly"]["reason"] == "unclear"
    finally:
        con.close()


def test_bad_input_is_asked_again(extracted):
    con = store.connect(extracted.db)
    try:
        first = clarify.open_questions(con)[0]
        assert first.scalar
        bad = "kein Datum" if first.field == "signed_on" else "abc"
        ask, say, _, lines = scripted(bad, "s", "q")
        clarify.run(con, ask, say)
        assert any("Bitte" in line for line in lines)
    finally:
        con.close()


@pytest.mark.parametrize(("field", "typed", "stored"), [
    ("rent_net_monthly", "1.250,00 EUR", "1250.00"),
    ("area_sqm", "312,4", "312.4"),
    ("term_end", "31.12.2027", "2027-12-31"),
    ("notice_period_months", "sechs Monate", 6),
    ("index_base_month", "10/2021", "2021-10"),
    ("usage", "Gewerbe", "commercial"),
    ("vat_applies", "ja", True),
    ("notice_to", "2", "quarter_end"),
    ("landlord", "Erfundene Verwaltung GmbH", "Erfundene Verwaltung GmbH"),
    ("index_comparator", "mehr als", ">"),
    ("index_unit", "2", "points"),
    ("index_min_months", "-", 0),
])
def test_typed_values_are_stored_in_the_terms_format(field, typed, stored):
    assert clarify.parse_value(field, typed) == stored


@pytest.mark.parametrize(("field", "typed"), [
    ("rent_net_monthly", "viel"), ("term_end", "Ende 2027"), ("usage", "Lager"),
    ("index_base_month", "2021"), ("index_comparator", "3"),
])
def test_unusable_input_is_refused(field, typed):
    with pytest.raises(ValueError, match="Bitte"):
        clarify.parse_value(field, typed)


# --------------------------------------------------------------------------- clause wording


def test_clause_wording_answers_come_before_patterns(extracted):
    con = store.connect(extracted.db)
    try:
        before = rent_schedule.clause_wording(con, "D04")
        flipped = ">" if before.comparator == ">=" else ">="
        contracts.save_answer(con, "D04", "index_comparator", "corrected", flipped)
        contracts.save_answer(con, "D04", "index_min_months", "corrected", 0)
        after = rent_schedule.clause_wording(con, "D04")
        assert after.comparator == flipped
        assert after.min_months is None and "index_min_months" not in after.unsure
    finally:
        con.close()


def test_wording_the_patterns_cannot_read_is_asked(extracted):
    con = store.connect(extracted.db)
    try:
        quotes = [{"page": 1, "quote": "Die Miete folgt dem Index ab einer Änderung von 5."}]
        con.execute("UPDATE terms SET value_json = ? WHERE doc_id = 'D04' "
                    "AND field = 'index_clause_quotes'", (json.dumps(quotes),))
        wording = rent_schedule.clause_wording(con, "D04")
        assert {"index_comparator", "index_unit"} <= set(wording.unsure)
        asked = {q.field for q in clarify.open_questions(con) if q.doc_id == "D04"}
        assert {"index_comparator", "index_unit"} <= asked
    finally:
        con.close()


def test_owner_answers_for_base_month_and_renewal_are_parsed():
    assert clarify.parse_value("renewal_years", "5") == 5
    assert clarify.parse_value("renewal_years", "nein") == 0
    with pytest.raises(ValueError, match="Bitte"):
        clarify.parse_value("renewal_years", "lange")


def test_percent_written_as_vom_hundert_is_read(extracted):
    con = store.connect(extracted.db)
    try:
        quotes = [{"page": 1, "quote": "um jeweils 10 v.H. erhöhen oder ermäßigen"}]
        con.execute("UPDATE terms SET value_json = ? WHERE doc_id = 'D04' "
                    "AND field = 'index_clause_quotes'", (json.dumps(quotes),))
        wording = rent_schedule.clause_wording(con, "D04")
        assert wording.unit == "percent" and "index_unit" not in wording.unsure
    finally:
        con.close()


def test_a_missing_base_month_is_asked_and_the_automatic_clause_is_chained(extracted):
    series = rent_schedule.IndexSeries.from_csv(ROOT / "corpus" / "index" / "beispielindex.csv")
    as_of = date(2026, 12, 1)
    con = store.connect(extracted.db)
    try:
        # D10 (amendment) sets the clause with a base month; without it there is none
        clause = contracts.state(con, "D04", None)["index_clause"]["value"] | {
            "base_month": None, "mode": "automatic"}
        for doc_id, field in (("D04", "index_clause"), ("D10", "changes")):
            row = con.execute("SELECT value_json FROM terms WHERE doc_id = ? AND field = ?",
                              (doc_id, field)).fetchone()
            value = json.loads(row[0])
            if field == "changes":
                value = [c for c in value if not c["field"].startswith("index_clause")]
            else:
                value = clause
            con.execute("UPDATE terms SET value_json = ? WHERE doc_id = ? AND field = ?",
                        (json.dumps(value), doc_id, field))
        state = contracts.state(con, "D04", None)
        missing = rent_schedule.index_event(con, "D04", state, series, as_of)
        assert missing.title == "Indexklausel: Basismonat fehlt" and not missing.verified
        assert ("D04", "index_base_month") in {(q.doc_id, q.field)
                                               for q in clarify.open_questions(con)}

        q = clarify.find_question(con, "D04", "index_base_month")
        assert not q.has_proposal and q.scalar
        clarify.answer(con, q, "correct", "10/2021")
        assert "index_base_month" not in {q.field for q in clarify.open_questions(con)
                                          if q.doc_id == "D04"}

        state = contracts.state(con, "D04", None)
        event = rent_schedule.index_event(con, "D04", state, series, as_of)
        # the chain by hand: each step measured from the previous one, "mehr als 5 Prozent"
        rent = Decimal(state["rent_net_monthly"]["value"])
        since, steps = "2021-10", []
        for month in series.available(as_of):
            if month > since and (series.values[month] / series.values[since] - 1) * 100 > 5:
                rent = (rent * series.values[month] / series.values[since]).quantize(
                    Decimal("0.01"), ROUND_HALF_UP)
                steps.append(month)
                since = month
        assert steps and f"{rent:.2f} EUR" in event.title
        text = "\n".join(event.details)
        assert text.count("Stufe: ") == len(steps)
        assert "Basismonat 10/2021 laut Ihrer Antwort" in text
    finally:
        con.close()


def test_an_ended_term_asks_whether_it_renews(extracted):
    con = store.connect(extracted.db)
    try:
        terms = contracts.terms_of(con, "D01")
        terms["renewal_period"] = {"value": None, "not_found": True}
        end = date.fromisoformat(terms["term_end"]["value"])
        later = date(end.year + 1, 1, 1)
        (q,) = clarify._renewal_question("D01", terms, {}, today=later)
        assert q.field == "renewal_years" and q.reason == "term_over"
        assert clarify._renewal_question("D01", terms, {}, today=end) == []
        assert clarify._renewal_question("D01", terms, {"renewal_years": {}}, today=later) == []
    finally:
        con.close()


def test_a_request_cutoff_day_moves_the_deadline(extracted):
    series = rent_schedule.IndexSeries.from_csv(ROOT / "corpus" / "index" / "beispielindex.csv")
    con = store.connect(extracted.db)
    try:
        page = {q["page"] for q in rent_schedule.clause_wording(con, "D04").quotes}.pop()
        text = store.page_text(con, "D04", page) + (
            "\nDie Änderung tritt mit dem 1. des folgenden Monats in Kraft, sofern der Zugang "
            "bis zum 20. des Monats erfolgt ist, andernfalls zum 1. des übernächsten Monats.")
        con.execute("UPDATE pages SET text_raw = ? WHERE doc_id = 'D04' AND page_no = ?",
                    (text, page))
        assert rent_schedule.clause_wording(con, "D04").cutoff_day == 20
        state = contracts.state(con, "D04", None)
        early = rent_schedule.index_event(con, "D04", state, series, date(2026, 12, 1))
        late = rent_schedule.index_event(con, "D04", state, series, date(2026, 12, 21))
        assert "ab 01.01.2027 bei Zugang bis 20.12.2026" in early.title
        assert "ab 01.02.2027 bei Zugang bis 20.01.2027" in late.title
        assert any("bis zum 20. zugeht" in line for line in early.details)
    finally:
        con.close()
