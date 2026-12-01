"""Vector search over chunks, inside the same SQLite file as the full-text index.

Vectors are always stored as float32 BLOBs in `chunk_vectors_blob` (the source of
truth). Two ways to search them, behind one interface:

  SqliteVecIndex  the sqlite-vec extension, a vec0 virtual table with cosine distance
  NumpyIndex      loads all vectors and takes a dot product; exact, no extension needed

With a few hundred chunks both are exact and fast; a test keeps their results equal.
All vectors are L2-normalized, so cosine distance = 1 - dot product.
"""

from __future__ import annotations

import sqlite3
from typing import Protocol

import numpy as np

META_TABLES = """
CREATE TABLE IF NOT EXISTS embed_meta (
    model_id TEXT NOT NULL,
    dim      INTEGER NOT NULL,
    prefix_scheme TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunk_vectors_blob (
    chunk_id  INTEGER PRIMARY KEY REFERENCES chunks(chunk_id),
    embedding BLOB NOT NULL
);
"""


class VectorIndex(Protocol):
    def search(self, query: np.ndarray, k: int) -> list[tuple[int, float]]: ...


def load_sqlite_vec(con: sqlite3.Connection) -> bool:
    """Load the extension into this connection. False when it is not available."""
    try:
        import sqlite_vec

        con.enable_load_extension(True)
        sqlite_vec.load(con)
        con.enable_load_extension(False)
        return True
    except (ImportError, AttributeError, sqlite3.OperationalError):
        return False


def ensure_tables(con: sqlite3.Connection, model_id: str, dim: int) -> None:
    con.executescript(META_TABLES)
    row = con.execute("SELECT model_id, dim FROM embed_meta").fetchone()
    if row is None:
        con.execute("INSERT INTO embed_meta VALUES (?, ?, ?)", (model_id, dim, "e5:query/passage"))
    elif tuple(row) != (model_id, dim):
        raise ValueError(f"database holds vectors from {tuple(row)}, not {(model_id, dim)}")
    if load_sqlite_vec(con):
        con.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS chunk_vectors USING vec0("
            f"embedding float[{dim}] distance_metric=cosine)"
        )


def has_vec_table(con: sqlite3.Connection) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'chunk_vectors' AND type = 'table'"
    ).fetchone()
    return row is not None


def add_vectors(con: sqlite3.Connection, chunk_ids: list[int], vectors: np.ndarray) -> None:
    vectors = np.asarray(vectors, dtype=np.float32)
    use_vec = has_vec_table(con)
    for chunk_id, vector in zip(chunk_ids, vectors, strict=True):
        blob = vector.tobytes()
        con.execute("INSERT OR REPLACE INTO chunk_vectors_blob VALUES (?, ?)", (chunk_id, blob))
        if use_vec:
            con.execute("DELETE FROM chunk_vectors WHERE rowid = ?", (chunk_id,))
            con.execute("INSERT INTO chunk_vectors (rowid, embedding) VALUES (?, ?)",
                        (chunk_id, blob))


def delete_vectors(con: sqlite3.Connection, chunk_ids: list[int]) -> None:
    exists = con.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'chunk_vectors_blob'"
    ).fetchone()
    if not exists:
        return
    con.executemany("DELETE FROM chunk_vectors_blob WHERE chunk_id = ?", [(i,) for i in chunk_ids])
    if has_vec_table(con):
        con.executemany("DELETE FROM chunk_vectors WHERE rowid = ?", [(i,) for i in chunk_ids])


class SqliteVecIndex:
    def __init__(self, con: sqlite3.Connection) -> None:
        if not load_sqlite_vec(con) or not has_vec_table(con):
            raise RuntimeError("sqlite-vec is not available or the vector table is missing")
        self.con = con

    def search(self, query: np.ndarray, k: int) -> list[tuple[int, float]]:
        # vec0 KNN queries allow only ORDER BY distance; ties are ordered by id below.
        rows = self.con.execute(
            "SELECT rowid, distance FROM chunk_vectors WHERE embedding MATCH ? AND k = ? "
            "ORDER BY distance",
            (np.asarray(query, dtype=np.float32).tobytes(), k),
        ).fetchall()
        return sorted(((int(r[0]), float(r[1])) for r in rows), key=lambda r: (r[1], r[0]))


class NumpyIndex:
    def __init__(self, con: sqlite3.Connection) -> None:
        exists = con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'chunk_vectors_blob'"
        ).fetchone()
        if not exists:
            raise RuntimeError("this database has no vectors; ingest with an embedder first")
        rows = con.execute("SELECT chunk_id, embedding FROM chunk_vectors_blob ORDER BY chunk_id")
        rows = rows.fetchall()
        self.ids = np.array([r[0] for r in rows], dtype=np.int64)
        self.matrix = (
            np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
            if rows else np.zeros((0, 1), np.float32)
        )

    def search(self, query: np.ndarray, k: int) -> list[tuple[int, float]]:
        if not len(self.ids):
            return []
        distance = 1.0 - self.matrix @ np.asarray(query, dtype=np.float32)
        order = np.lexsort((self.ids, distance))[:k]  # by distance, ties by chunk id
        return [(int(self.ids[i]), float(distance[i])) for i in order]


def open_index(con: sqlite3.Connection, backend: str = "auto") -> VectorIndex:
    if backend in {"auto", "sqlite-vec"}:
        try:
            return SqliteVecIndex(con)
        except RuntimeError:
            if backend == "sqlite-vec":
                raise
    return NumpyIndex(con)
