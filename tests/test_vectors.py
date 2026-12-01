"""Vector search with the fake embedder. The real model is never used in tests."""

from pathlib import Path

import numpy as np
import pytest

from lease_desk import retrieve, store, vector_index
from lease_desk.embed import FakeEmbedder, ModelFileError, verify_model_files

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus" / "pdf"
EMBEDDER = FakeEmbedder()


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("vec") / "vec.db"
    con = store.connect(path)
    store.ingest_folder(con, CORPUS, EMBEDDER)
    con.close()
    return path


@pytest.fixture
def con(db):
    connection = store.connect(db, read_only=True)
    yield connection
    connection.close()


def test_fake_embedder_is_deterministic_and_normalized():
    a = EMBEDDER.embed_passages(["Die Kaution beträgt 100 EUR", "etwas anderes"])
    b = EMBEDDER.embed_passages(["Die Kaution beträgt 100 EUR", "etwas anderes"])
    assert np.array_equal(a, b)
    assert np.allclose(np.linalg.norm(a, axis=1), 1.0)
    query = EMBEDDER.embed_query("Kaution")
    assert query @ a[0] > query @ a[1]


def test_every_chunk_has_one_vector(con):
    n_chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert con.execute("SELECT COUNT(*) FROM chunk_vectors_blob").fetchone()[0] == n_chunks
    meta = con.execute("SELECT model_id, dim FROM embed_meta").fetchone()
    assert tuple(meta) == ("fake-trigram-hash", 64)


def test_sqlite_vec_and_numpy_return_the_same_top_k(con):
    vec = vector_index.SqliteVecIndex(con)
    exact = vector_index.NumpyIndex(con)
    for question in ["Kaution Lagerhalle", "Kündigungsfrist Wohnung", "Indexklausel",
                     "What is the notice period?"]:
        query = EMBEDDER.embed_query(question)
        a, b = vec.search(query, 10), exact.search(query, 10)
        assert [cid for cid, _ in a] == [cid for cid, _ in b], question
        assert np.allclose([d for _, d in a], [d for _, d in b], atol=1e-5)


def test_vectors_follow_reingest(tmp_path):
    path = tmp_path / "re.db"
    con = store.connect(path)
    pdf = next(CORPUS.glob("D02_*.pdf"))
    first = store.ingest_pdf(con, pdf, EMBEDDER)
    store.ingest_pdf(con, pdf, EMBEDDER)
    assert con.execute("SELECT COUNT(*) FROM chunk_vectors_blob").fetchone()[0] == first["chunks"]
    assert con.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0] == first["chunks"]
    con.close()


def test_mixing_embedders_in_one_database_is_refused(tmp_path):
    con = store.connect(tmp_path / "mix.db")
    store.ingest_pdf(con, next(CORPUS.glob("D02_*.pdf")), EMBEDDER)
    with pytest.raises(ValueError, match="holds vectors"):
        store.ingest_pdf(con, next(CORPUS.glob("D03_*.pdf")), FakeEmbedder(dim=32))
    con.close()


def test_vector_search_needs_vectors(tmp_path):
    con = store.connect(tmp_path / "plain.db")
    store.ingest_pdf(con, next(CORPUS.glob("D02_*.pdf")))
    with pytest.raises(RuntimeError, match="no vectors"):
        retrieve.search(con, "Miete", mode="vector", embedder=EMBEDDER)
    con.close()


@pytest.mark.parametrize("mode", ["vector", "hybrid"])
def test_vector_and_hybrid_modes_return_hits(con, mode):
    hits = retrieve.search(con, "Barkaution Lagerhalle", mode=mode, embedder=EMBEDDER, limit=20)
    assert hits
    assert len({h.chunk_id for h in hits}) == len(hits)


def test_rrf_prefers_items_ranked_well_in_both_lists():
    fused = retrieve.rrf([1, 2, 3], [3, 1, 4])
    assert [cid for cid, _ in fused][:2] == [1, 3]
    assert {cid for cid, _ in fused} == {1, 2, 3, 4}


def test_recorded_vectors_replay_bit_for_bit(tmp_path):
    from lease_desk.embed import RecordingEmbedder, ReplayEmbedder

    recorder = RecordingEmbedder(EMBEDDER)
    passages = recorder.embed_passages(["Die Kaution beträgt 100 EUR", "Zweiter Absatz"])
    query = recorder.embed_query("Wie hoch ist die Kaution?")
    recorder.save(tmp_path / "vectors.json")
    replay = ReplayEmbedder(tmp_path / "vectors.json")
    assert replay.model_id == EMBEDDER.model_id
    assert np.array_equal(replay.embed_passages(["Die Kaution beträgt 100 EUR",
                                                 "Zweiter Absatz"]), passages)
    assert np.array_equal(replay.embed_query("Wie hoch ist die Kaution?"), query)
    with pytest.raises(KeyError, match="no recorded vector"):
        replay.embed_query("Eine Frage, die nie gestellt wurde")


def test_missing_model_files_are_reported(tmp_path):
    with pytest.raises(ModelFileError, match="missing"):
        verify_model_files(tmp_path)


def test_wrong_model_file_is_rejected(tmp_path):
    (tmp_path / "onnx").mkdir()
    (tmp_path / "onnx" / "model.onnx").write_bytes(b"not a model")
    (tmp_path / "onnx" / "tokenizer.json").write_bytes(b"{}")
    with pytest.raises(ModelFileError, match="SHA-256"):
        verify_model_files(tmp_path)
