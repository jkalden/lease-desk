"""One SQLite file holds documents, page text, chunks and the full-text indexes.

Two FTS5 indexes over the same chunks:
  chunks_fts   tokenizer unicode61 with diacritics removed: word matches
  chunks_tri   tokenizer trigram: substring matches, so "Vorauszahlung" also finds
               "Nebenkostenvorauszahlung" (German compounds)
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path

from lease_desk import vector_index
from lease_desk.chunking import Chunk, chunk_document
from lease_desk.embed import Embedder
from lease_desk.normalize import normalize
from lease_desk.pdf_text import read_pages

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id        TEXT PRIMARY KEY,
    sha256        TEXT NOT NULL,
    filename      TEXT NOT NULL,
    page_count    INTEGER NOT NULL,
    text_source   TEXT NOT NULL,          -- text | ocr_llm | mixed | none
    doc_type      TEXT,                   -- filled by extraction
    title         TEXT,
    parent_doc_id TEXT,
    sequence_no   INTEGER,
    signed_on     TEXT,
    effective_from TEXT
);
CREATE TABLE IF NOT EXISTS pages (
    doc_id    TEXT NOT NULL REFERENCES documents(doc_id),
    page_no   INTEGER NOT NULL,
    text_raw  TEXT NOT NULL,
    text_norm TEXT NOT NULL,
    source    TEXT NOT NULL,              -- text | ocr_llm | none
    PRIMARY KEY (doc_id, page_no)
);
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id      INTEGER PRIMARY KEY,
    doc_id        TEXT NOT NULL REFERENCES documents(doc_id),
    page_no       INTEGER NOT NULL,
    para_no       INTEGER NOT NULL,
    section_label TEXT NOT NULL,
    text          TEXT NOT NULL,
    text_norm     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_by_page ON chunks(doc_id, page_no);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text_norm, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_tri USING fts5(
    text_norm, tokenize = 'trigram'
);
CREATE TABLE IF NOT EXISTS extractions (
    run_id    TEXT NOT NULL,
    doc_id    TEXT NOT NULL REFERENCES documents(doc_id),
    field     TEXT NOT NULL,
    value     TEXT,
    quote     TEXT NOT NULL,
    page_no   INTEGER NOT NULL,
    not_found INTEGER NOT NULL,
    status    TEXT NOT NULL,              -- accepted | review | not_found
    reason    TEXT NOT NULL,
    model     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS extractions_by_doc ON extractions(run_id, doc_id);
CREATE TABLE IF NOT EXISTS terms (
    doc_id     TEXT NOT NULL REFERENCES documents(doc_id),
    field      TEXT NOT NULL,
    value_json TEXT,
    not_found  INTEGER NOT NULL,
    status     TEXT NOT NULL,              -- accepted | review | not_found
    reason     TEXT NOT NULL,
    pages_json TEXT NOT NULL,
    quote      TEXT NOT NULL,
    PRIMARY KEY (doc_id, field)
);
-- private mode: doubts the model listed, and what the owner answered
CREATE TABLE IF NOT EXISTS unclear (
    doc_id   TEXT NOT NULL,
    field    TEXT NOT NULL,
    page_no  INTEGER NOT NULL,
    quote    TEXT NOT NULL,
    question TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS answers (
    doc_id      TEXT NOT NULL,
    field       TEXT NOT NULL,
    sha256      TEXT NOT NULL,            -- the document version the answer is about
    kind        TEXT NOT NULL,            -- confirmed | corrected | absent | wrong
    value_json  TEXT,
    answered_at TEXT NOT NULL,
    PRIMARY KEY (doc_id, field)
);
"""

_CORPUS_ID = re.compile(r"^[A-Z]\d{2,}$")


def doc_id_for(path: Path) -> str:
    """'D01_mietvertrag_beispielstr12_b21.pdf' -> 'D01'; any other name -> its stem."""
    prefix = path.stem.split("_", 1)[0]
    return prefix if _CORPUS_ID.match(prefix) else path.stem


def connect(db_path: Path | str, *, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        uri = f"{Path(db_path).resolve().as_uri()}?mode=ro"
        con = sqlite3.connect(uri, uri=True)
    else:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(db_path)
        con.executescript(SCHEMA)
    con.row_factory = sqlite3.Row
    return con


def _delete_document(con: sqlite3.Connection, doc_id: str) -> None:
    ids = [row[0] for row in con.execute("SELECT chunk_id FROM chunks WHERE doc_id = ?", (doc_id,))]
    vector_index.delete_vectors(con, ids)
    con.executemany("DELETE FROM chunks_fts WHERE rowid = ?", [(i,) for i in ids])
    con.executemany("DELETE FROM chunks_tri WHERE rowid = ?", [(i,) for i in ids])
    con.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
    con.execute("DELETE FROM pages WHERE doc_id = ?", (doc_id,))
    con.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))


def insert_chunks(con: sqlite3.Connection, chunks: list[Chunk]) -> list[int]:
    ids = []
    for chunk in chunks:
        cur = con.execute(
            "INSERT INTO chunks (doc_id, page_no, para_no, section_label, text, text_norm) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (chunk.doc_id, chunk.page_no, chunk.para_no, chunk.section_label, chunk.text,
             chunk.index_text),
        )
        con.execute("INSERT INTO chunks_fts (rowid, text_norm) VALUES (?, ?)",
                    (cur.lastrowid, chunk.index_text))
        con.execute("INSERT INTO chunks_tri (rowid, text_norm) VALUES (?, ?)",
                    (cur.lastrowid, chunk.index_text))
        ids.append(cur.lastrowid)
    return ids


def embed_chunks(con: sqlite3.Connection, chunk_ids: list[int], chunks: list[Chunk],
                 embedder: Embedder) -> None:
    vector_index.ensure_tables(con, embedder.model_id, embedder.dim)
    if chunks:
        vectors = embedder.embed_passages([c.index_text for c in chunks])
        vector_index.add_vectors(con, chunk_ids, vectors)


def ingest_pdf(con: sqlite3.Connection, path: Path, embedder: Embedder | None = None, *,
               keep_transcripts: bool = False) -> dict:
    """Read one PDF, replace any earlier version of it, return a short report.

    With an embedder, the chunks also get vectors for vector and hybrid search. With
    keep_transcripts, pages the model already transcribed keep that text when the file
    is unchanged (same SHA-256), so ingesting again does not mean paying for it again.
    """
    data = Path(path).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    doc_id = doc_id_for(Path(path))
    pages = read_pages(data)
    kept: dict[int, str] = {}
    if keep_transcripts:
        old = con.execute("SELECT sha256 FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        if old is not None and old[0] == sha:
            kept = {row[0]: row[1] for row in con.execute(
                "SELECT page_no, text_raw FROM pages WHERE doc_id = ? AND source = 'ocr_llm'",
                (doc_id,))}
    rows = []
    for page in pages:
        if page.has_text_layer:
            rows.append((page.page_no, page.text, "text"))
        elif page.page_no in kept:
            rows.append((page.page_no, kept[page.page_no], "ocr_llm"))
        else:
            rows.append((page.page_no, page.text, "none"))
    sources = {s for _, _, s in rows}
    source = sources.pop() if len(sources) == 1 else ("mixed" if sources else "text")

    with con:
        _delete_document(con, doc_id)
        con.execute(
            "INSERT INTO documents (doc_id, sha256, filename, page_count, text_source) "
            "VALUES (?, ?, ?, ?, ?)",
            (doc_id, sha, Path(path).name, len(pages), source),
        )
        for page_no, text, page_source in rows:
            con.execute(
                "INSERT INTO pages (doc_id, page_no, text_raw, text_norm, source) "
                "VALUES (?, ?, ?, ?, ?)",
                (doc_id, page_no, text, normalize(text), page_source),
            )
        chunks = chunk_document(doc_id, [t if s != "none" else "" for _, t, s in rows])
        chunk_ids = insert_chunks(con, chunks)
        if embedder is not None:
            embed_chunks(con, chunk_ids, chunks, embedder)
    return {
        "doc_id": doc_id,
        "pages": len(pages),
        "pages_without_text": sum(s == "none" for _, _, s in rows),
        "transcripts_kept": len([1 for _, _, s in rows if s == "ocr_llm"]),
        "chunks": len(chunks),
    }


def replace_page_texts(con: sqlite3.Connection, doc_id: str, texts: dict[int, str],
                       source: str, embedder: Embedder | None = None) -> int:
    """Store text for pages that had none (e.g. a transcription) and rebuild the chunks.

    Returns the number of chunks the document has afterwards.
    """
    with con:
        for page_no, text in texts.items():
            con.execute(
                "UPDATE pages SET text_raw = ?, text_norm = ?, source = ? "
                "WHERE doc_id = ? AND page_no = ?",
                (text, normalize(text), source, doc_id, page_no),
            )
        sources = {r[0] for r in con.execute("SELECT source FROM pages WHERE doc_id = ?",
                                             (doc_id,))}
        doc_source = sources.pop() if len(sources) == 1 else "mixed"
        con.execute("UPDATE documents SET text_source = ? WHERE doc_id = ?", (doc_source, doc_id))

        old = [r[0] for r in con.execute("SELECT chunk_id FROM chunks WHERE doc_id = ?", (doc_id,))]
        vector_index.delete_vectors(con, old)
        con.executemany("DELETE FROM chunks_fts WHERE rowid = ?", [(i,) for i in old])
        con.executemany("DELETE FROM chunks_tri WHERE rowid = ?", [(i,) for i in old])
        con.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))

        pages = [r[0] for r in con.execute(
            "SELECT text_raw FROM pages WHERE doc_id = ? ORDER BY page_no", (doc_id,))]
        chunks = chunk_document(doc_id, pages)
        chunk_ids = insert_chunks(con, chunks)
        if embedder is not None:
            embed_chunks(con, chunk_ids, chunks, embedder)
    return len(chunks)


def pages_of(con: sqlite3.Connection, doc_id: str) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT page_no, text_raw, source FROM pages WHERE doc_id = ? ORDER BY page_no", (doc_id,)
    ).fetchall()


def ingest_folder(con: sqlite3.Connection, folder: Path,
                  embedder: Embedder | None = None) -> list[dict]:
    return [ingest_pdf(con, path, embedder) for path in sorted(Path(folder).glob("*.pdf"))]


def page_text(con: sqlite3.Connection, doc_id: str, page_no: int) -> str:
    row = con.execute("SELECT text_raw FROM pages WHERE doc_id = ? AND page_no = ?",
                      (doc_id, page_no)).fetchone()
    return row[0] if row else ""
