import sqlite3
from pathlib import Path

import pytest

from lease_desk import retrieve, store
from lease_desk.chunking import boilerplate_lines, chunk_document
from lease_desk.cli import main

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus" / "pdf"


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "test.db"
    con = store.connect(path)
    store.ingest_folder(con, CORPUS)
    con.close()
    return path


@pytest.fixture
def con(db):
    connection = store.connect(db, read_only=True)
    yield connection
    connection.close()


def test_chunks_follow_paragraphs_and_keep_section_labels():
    pages = [
        "Titel\n§ 1 Gegenstand\n(1) Erster Absatz,\nder weitergeht.\n(2) Zweiter Absatz.\n"
        "Fuß 1 von 2",
        "(3) Dritter Absatz auf Seite 2.\n§ 2 Miete\nDie Miete beträgt 100,00 EUR.\nFuß 2 von 2",
    ]
    chunks = chunk_document("X", pages)
    assert [(c.page_no, c.section_label, c.text.split("\n")[0]) for c in chunks] == [
        (1, "", "Titel"),
        (1, "§ 1 Gegenstand", "(1) Erster Absatz,"),
        (1, "§ 1 Gegenstand", "(2) Zweiter Absatz."),
        (2, "§ 1 Gegenstand", "(3) Dritter Absatz auf Seite 2."),
        (2, "§ 2 Miete", "Die Miete beträgt 100,00 EUR."),
    ]
    assert "§ 2 Miete" in chunks[-1].index_text


def test_boilerplate_needs_every_page():
    assert boilerplate_lines(["a\nSeite 1", "b\nSeite 2"]) == {"Seite #"}
    assert boilerplate_lines(["only one page\nSeite 1"]) == set()


def test_ingest_counts(con):
    docs = {r["doc_id"]: dict(r) for r in con.execute("SELECT * FROM documents")}
    assert len(docs) == 12
    assert docs["D10"]["text_source"] == "none"
    assert docs["D01"]["page_count"] == 4
    assert con.execute("SELECT COUNT(*) FROM chunks WHERE doc_id = 'D10'").fetchone()[0] == 0
    n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert con.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == n_chunks
    assert con.execute("SELECT COUNT(*) FROM chunks_tri").fetchone()[0] == n_chunks


def test_no_chunk_contains_the_page_footer(con):
    texts = [row[0] for row in con.execute("SELECT text FROM chunks WHERE doc_id = 'D01'")]
    assert not any("Erfundenes Testdokument" in t for t in texts)


def test_reingest_replaces_instead_of_duplicating(tmp_path):
    path = tmp_path / "x.db"
    con = store.connect(path)
    pdf = next(CORPUS.glob("D02_*.pdf"))
    first = store.ingest_pdf(con, pdf)
    store.ingest_pdf(con, pdf)
    assert con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == first["chunks"]
    assert con.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == first["chunks"]
    con.close()


def test_read_only_connection_cannot_write(con):
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM chunks")


def test_query_terms_drop_stopwords():
    assert retrieve.query_terms("Wie hoch ist die Kaution für die Lagerhalle?") == [
        "kaution", "lagerhalle"]


def test_fts_finds_exact_words(con):
    pages = retrieve.ranked_pages(retrieve.search(con, "Kaution Lagerhalle Barkaution"))
    assert ("D05", 2) in pages[:3]


def test_trigram_finds_parts_of_compounds(con):
    # D07 page 1 only has the compound "Betriebskostenvorauszahlung".
    word = retrieve.ranked_pages(retrieve.search(con, "Vorauszahlung", mode="fts"))
    sub = retrieve.ranked_pages(retrieve.search(con, "Vorauszahlung", mode="trigram"))
    assert ("D07", 1) not in word
    assert ("D07", 1) in sub
    assert set(word) <= set(sub)


def test_query_with_only_stopwords_returns_nothing(con):
    assert retrieve.search(con, "Wie ist das?") == []


def test_cli_ingest_and_search(tmp_path, capsys):
    db_path = tmp_path / "cli.db"
    pdf = next(CORPUS.glob("D05_*.pdf"))
    assert main(["ingest", str(pdf), "--db", str(db_path)]) == 0
    assert "D05: 2 pages" in capsys.readouterr().out
    assert main(["search", "Barkaution", "--db", str(db_path), "-k", "1"]) == 0
    assert "D05 p.2" in capsys.readouterr().out
