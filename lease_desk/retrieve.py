"""Search over chunks: full text, vectors, or both fused.

fts      FTS5 unicode61, BM25. The question is reduced to content words (stop words
         removed) and sent as an OR query, so a chunk does not need every word.
trigram  the same over the trigram index: substring matches inside compounds.
vector   cosine similarity between the question embedding and chunk embeddings.
hybrid   Reciprocal Rank Fusion of fts and vector: each list contributes
         1 / (RRF_K + rank) per chunk. No weights to tune, scores need no calibration.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from lease_desk import vector_index
from lease_desk.embed import Embedder
from lease_desk.normalize import normalize

MODES = ("fts", "trigram", "vector", "hybrid")
RRF_K = 60

_STOPWORD_TEXT = """
    a ab als am an auf aus bei bis da das dem den der des die dies diese dieser dieses du durch
    ein eine einem einen einer eines er es für gilt hat hoch ihr ihre im in ist ja jeden kann
    mit muss nach nicht noch nur ob oder sein seit sich sie so soll über um und uns unter vom von
    vor war was wann warum welche welchem welchen welcher welches wer wie wieviel viel viele
    wird zu zum zur zusammen insgesamt spätestens frühestens
    did does do for how in is it its of on the to what when which who
"""
STOPWORDS = frozenset(_STOPWORD_TEXT.split())
_TOKEN = re.compile(r"[0-9a-zäöüß]+")


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    doc_id: str
    page_no: int
    score: float  # lower is better in every mode
    text: str


def query_terms(question: str) -> list[str]:
    seen: list[str] = []
    for token in _TOKEN.findall(normalize(question).lower()):
        if token in STOPWORDS or len(token) < 2 or token in seen:
            continue
        seen.append(token)
    return seen


def fts_query(terms: list[str], *, trigram: bool) -> str:
    usable = [t for t in terms if len(t) >= 3] if trigram else terms
    return " OR ".join(f'"{t}"' for t in usable)


def _fts(con: sqlite3.Connection, question: str, table: str, limit: int) -> list[Hit]:
    match = fts_query(query_terms(question), trigram=table == "chunks_tri")
    if not match:
        return []
    rows = con.execute(
        f"SELECT c.chunk_id, c.doc_id, c.page_no, bm25({table}) AS score, c.text "
        f"FROM {table} JOIN chunks c ON c.chunk_id = {table}.rowid "
        f"WHERE {table} MATCH ? ORDER BY score, c.chunk_id LIMIT ?",
        (match, limit),
    ).fetchall()
    return [Hit(r[0], r[1], r[2], r[3], r[4]) for r in rows]


def _hits_for(con: sqlite3.Connection, scored: list[tuple[int, float]]) -> list[Hit]:
    if not scored:
        return []
    ids = [chunk_id for chunk_id, _ in scored]
    marks = ",".join("?" * len(ids))
    rows = {
        r[0]: r
        for r in con.execute(
            f"SELECT chunk_id, doc_id, page_no, text FROM chunks WHERE chunk_id IN ({marks})", ids
        )
    }
    return [Hit(cid, rows[cid][1], rows[cid][2], score, rows[cid][3]) for cid, score in scored]


def _vector(con, question, limit, embedder, index) -> list[Hit]:
    if embedder is None:
        raise ValueError("vector and hybrid search need an embedder")
    index = index or vector_index.open_index(con)
    return _hits_for(con, index.search(embedder.embed_query(question), limit))


def rrf(*rankings: list[int], k: int = RRF_K) -> list[tuple[int, float]]:
    """Fuse ranked chunk id lists. Returns (chunk_id, -score), best first."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return sorted(((cid, -s) for cid, s in scores.items()), key=lambda item: (item[1], item[0]))


def search(
    con: sqlite3.Connection,
    question: str,
    mode: str = "fts",
    limit: int = 50,
    embedder: Embedder | None = None,
    index: vector_index.VectorIndex | None = None,
) -> list[Hit]:
    if mode == "fts":
        return _fts(con, question, "chunks_fts", limit)
    if mode == "trigram":
        return _fts(con, question, "chunks_tri", limit)
    if mode == "vector":
        return _vector(con, question, limit, embedder, index)
    if mode == "hybrid":
        words = [h.chunk_id for h in _fts(con, question, "chunks_fts", limit)]
        vectors = [h.chunk_id for h in _vector(con, question, limit, embedder, index)]
        return _hits_for(con, rrf(words, vectors)[:limit])
    raise ValueError(f"unknown mode {mode!r}, expected one of {MODES}")


def ranked_pages(hits: list[Hit]) -> list[tuple[str, int]]:
    """Pages in order of their best chunk, each page once."""
    pages: list[tuple[str, int]] = []
    for hit in hits:
        page = (hit.doc_id, hit.page_no)
        if page not in pages:
            pages.append(page)
    return pages
