"""The local review page: data it serves, answers it stores, requests it refuses.
Invented pages only."""

import http.client
import json
import re
import socket
import threading

import pytest
from test_clarify import doubtful as doubtful
from test_clarify import extracted as extracted

from lease_desk import clarify, contracts, store, viewer
from lease_desk.cli import main


@pytest.fixture
def review(doubtful):
    ws, _ = doubtful
    main(["private", "extract"])
    return viewer.Review(ws.db, [ws.pdf, ws.photos_pdf])


def test_documents_and_pages_with_their_uncertain_readings(review):
    assert review.documents() == [{"doc_id": "Nachtrag Lager", "pages": 2, "extracted": False,
                                   "readings": 4, "values": 0}]
    doc = review.document("Nachtrag Lager")
    spots = doc["pages"][0]["spots"]
    assert [(s["mark"], s["reading"]) for s in spots] == [("[?3.750,00?]", "3.750,00"),
                                                         ("[unleserlich]", None)]
    text = doc["pages"][0]["text"]
    assert text[spots[0]["start"]:].startswith("[?3.750,00?]")


def test_the_page_image_is_the_photo_inside_the_pdf(review):
    data, kind = review.page_image("Nachtrag Lager", 1)
    assert kind == "image/jpeg" and data[:2] == b"\xff\xd8"
    assert review.page_image("Nachtrag Lager", 9) is None


def test_answers_replace_the_marks(review):
    doc = review.document("Nachtrag Lager")
    first, second = doc["pages"][0]["spots"]
    doc = review.answer_reading({"doc": "Nachtrag Lager", "page": 1, **first,
                                 "action": "confirm"})
    spot = doc["pages"][0]["spots"][0]  # offsets moved: the page is sent back fresh
    assert spot["mark"] == "[unleserlich]" and spot["start"] != second["start"]
    doc = review.answer_reading({"doc": "Nachtrag Lager", "page": 1, **spot,
                                 "action": "text", "text": "Erfundene Bau GmbH"})
    assert doc["pages"][0]["spots"] == []
    assert "3.750,00 EUR und ist auf das Konto der Erfundene Bau GmbH" in doc["pages"][0]["text"]
    page2 = doc["pages"][1]["spots"][1]
    doc = review.answer_reading({"doc": "Nachtrag Lager", "page": 2, **page2,
                                 "action": "unreadable"})
    assert clarify.NOT_IN_ORIGINAL in doc["pages"][1]["text"]


def test_a_stale_spot_is_refused(review):
    spot = review.document("Nachtrag Lager")["pages"][0]["spots"][0]
    review.answer_reading({"doc": "Nachtrag Lager", "page": 1, **spot, "action": "confirm"})
    with pytest.raises(ValueError, match="geändert"):
        review.answer_reading({"doc": "Nachtrag Lager", "page": 1, **spot,
                               "action": "text", "text": "anders"})


def test_value_questions_are_served_and_answered(extracted):
    review = viewer.Review(extracted.db, [extracted.pdf, extracted.photos_pdf])
    doc = review.document("D01")
    question = next(q for q in doc["questions"] if q["field"] == "rent_net_monthly")
    assert question["asked"] == ["Gilt 4.686,00 oder 4.868,00 EUR?"]
    assert question["label"] == "Nettomiete monatlich (EUR)" and question["scalar"]
    doc = review.answer_value({"doc": "D01", "field": "rent_net_monthly", "action": "correct",
                               "text": "4.868,00"})
    assert all(q["field"] != "rent_net_monthly" for q in doc["questions"])
    con = store.connect(extracted.db)
    try:
        assert contracts.terms_of(con, "D01")["rent_net_monthly"]["value"] == "4868.00"
    finally:
        con.close()
    with pytest.raises(ValueError, match="beantwortet"):
        review.answer_value({"doc": "D01", "field": "rent_net_monthly", "action": "confirm"})


# --------------------------------------------------------------------------- over HTTP


@pytest.fixture
def server(review):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = viewer.serve(review, port)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield port
    srv.shutdown()
    srv.server_close()


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, body=None if body is None else json.dumps(body),
                 headers={"Host": f"127.0.0.1:{port}", **(headers or {})})
    response = conn.getresponse()
    return response.status, response.read()


def test_only_the_page_itself_can_post_answers(server):
    status, page = request(server, "GET", "/")
    assert status == 200
    token = re.search(rb'const TOKEN = "([^"]+)"', page).group(1).decode()
    status, docs = request(server, "GET", "/api/documents")
    assert status == 200 and json.loads(docs)[0]["readings"] == 4

    status, data = request(server, "GET", "/api/document/Nachtrag%20Lager")
    spot = json.loads(data)["pages"][0]["spots"][0]
    body = {"doc": "Nachtrag Lager", "page": 1, **spot, "action": "confirm"}
    assert request(server, "POST", "/api/reading", body)[0] == 403  # no token
    assert request(server, "POST", "/api/reading", body,
                   {"X-Token": token, "Host": "evil.example"})[0] == 403
    status, data = request(server, "POST", "/api/reading", body, {"X-Token": token})
    assert status == 200 and len(json.loads(data)["pages"][0]["spots"]) == 1

    status, data = request(server, "POST", "/api/reading", body, {"X-Token": token})
    assert status == 400 and "geändert" in json.loads(data)["error"]
    status, image = request(server, "GET", "/image/Nachtrag%20Lager/1")
    assert status == 200 and image[:2] == b"\xff\xd8"

