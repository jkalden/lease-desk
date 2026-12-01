"""Text embeddings.

OnnxE5Embedder   the real model, multilingual-e5-small run with onnxruntime. About 40 lines:
                 tokenize, run the ONNX graph, average over non-padding positions,
                 scale to unit length.
FakeEmbedder     deterministic hashed character trigrams. Used by tests and CI, never in
                 a measured run.
RecordingEmbedder / ReplayEmbedder
                 record the real model's vectors once, replay them in the offline demo.

E5 models expect a prefix: "query: " for questions, "passage: " for indexed text.
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from pathlib import Path
from typing import Protocol

import numpy as np

E5_MODEL_ID = "intfloat/multilingual-e5-small"
E5_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
# SHA-256 of the public model files (not secrets).
E5_FILES = {
    "onnx/model.onnx": "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
    "onnx/tokenizer.json": (
        "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"  # gitleaks:allow
    ),
}
DEFAULT_MODEL_DIR = Path("models") / "multilingual-e5-small"
MAX_TOKENS = 512


class Embedder(Protocol):
    model_id: str
    dim: int

    def embed_passages(self, texts: list[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


def l2_normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    return (matrix / np.maximum(norms, 1e-12)).astype(np.float32)


class ModelFileError(RuntimeError):
    pass


def verify_model_files(model_dir: Path = DEFAULT_MODEL_DIR) -> None:
    for name, expected in E5_FILES.items():
        path = Path(model_dir) / name
        if not path.exists():
            raise ModelFileError(f"{path} is missing. See README: download the embedding model.")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != expected:
            raise ModelFileError(f"{path} has SHA-256 {digest}, expected {expected}")


class OnnxE5Embedder:
    model_id = f"{E5_MODEL_ID}@{E5_REVISION[:8]}"
    dim = 384

    def __init__(self, model_dir: Path = DEFAULT_MODEL_DIR, batch_size: int = 16,
                 verify: bool = True) -> None:
        import onnxruntime
        from tokenizers import Tokenizer

        if verify:
            verify_model_files(model_dir)
        self.session = onnxruntime.InferenceSession(
            str(Path(model_dir) / "onnx" / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        self.tokenizer = Tokenizer.from_file(str(Path(model_dir) / "onnx" / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=MAX_TOKENS)
        self.tokenizer.enable_padding()
        self.batch_size = batch_size

    def _embed(self, texts: list[str]) -> np.ndarray:
        out = []
        for start in range(0, len(texts), self.batch_size):
            batch = self.tokenizer.encode_batch(texts[start : start + self.batch_size])
            ids = np.array([e.ids for e in batch], dtype=np.int64)
            mask = np.array([e.attention_mask for e in batch], dtype=np.int64)
            feeds = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            hidden = self.session.run(["last_hidden_state"], feeds)[0]  # (batch, tokens, 384)
            weights = mask[..., None].astype(np.float32)  # ignore padding tokens
            pooled = (hidden * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1e-9)
            out.append(pooled)
        return l2_normalize(np.vstack(out)) if out else np.zeros((0, self.dim), np.float32)

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        return self._embed([f"passage: {t}" for t in texts])

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed([f"query: {text}"])[0]


class FakeEmbedder:
    """Hashed character trigrams. Similar strings get similar vectors; meaning does not."""

    model_id = "fake-trigram-hash"

    def __init__(self, dim: int = 64) -> None:
        self.dim = dim

    def _vector(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        padded = f"  {text.lower()}  "
        for i in range(len(padded) - 2):
            vec[zlib.crc32(padded[i : i + 3].encode("utf-8")) % self.dim] += 1.0
        return vec

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), np.float32)
        return l2_normalize(np.vstack([self._vector(t) for t in texts]))

    def embed_query(self, text: str) -> np.ndarray:
        return l2_normalize(self._vector(text)[None, :])[0]


def _text_key(kind: str, text: str) -> str:
    return hashlib.sha256(f"{kind}\x00{text}".encode()).hexdigest()


class RecordingEmbedder:
    """Wraps the real embedder and keeps every vector it returns, keyed by a hash of the
    text. Vectors are stored as exact float32 bytes, so a replay ranks exactly the same."""

    def __init__(self, inner: Embedder) -> None:
        self.inner, self.model_id, self.dim = inner, inner.model_id, inner.dim
        self.vectors: dict[str, str] = {}

    def _keep(self, kind: str, text: str, vector: np.ndarray) -> None:
        raw = np.asarray(vector, dtype=np.float32).tobytes()
        self.vectors[_text_key(kind, text)] = base64.b64encode(raw).decode("ascii")

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        out = self.inner.embed_passages(texts)
        for text, vector in zip(texts, out, strict=True):
            self._keep("passage", text, vector)
        return out

    def embed_query(self, text: str) -> np.ndarray:
        vector = self.inner.embed_query(text)
        self._keep("query", text, vector)
        return vector

    def save(self, path: Path) -> None:
        data = {"model_id": self.model_id, "dim": self.dim,
                "vectors": dict(sorted(self.vectors.items()))}
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(data, indent=0) + "\n", encoding="utf-8", newline="\n")


class ReplayEmbedder:
    """Vectors recorded from the real model (see RecordingEmbedder). Lets the offline demo
    search exactly as the recorded runs did, without the 470 MB model or onnxruntime."""

    def __init__(self, path: Path) -> None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.model_id, self.dim = data["model_id"], data["dim"]
        self._vectors: dict[str, str] = data["vectors"]

    def _get(self, kind: str, text: str) -> np.ndarray:
        try:
            raw = base64.b64decode(self._vectors[_text_key(kind, text)])
        except KeyError:
            raise KeyError(f"no recorded vector for this {kind}: {text[:60]!r}") from None
        return np.frombuffer(raw, dtype=np.float32).copy()

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), np.float32)
        return np.vstack([self._get("passage", t) for t in texts])

    def embed_query(self, text: str) -> np.ndarray:
        return self._get("query", text)
