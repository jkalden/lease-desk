"""Record the embedding vectors the offline demo needs. Costs nothing: the model calls
are replayed, only the local embedding model runs.

    python scripts/record_vectors.py

Replays the Haiku agent suite with a RecordingEmbedder around the real model, so every
chunk and every search query the recorded runs used gets its exact vector saved to
recordings/embeddings/multilingual-e5-small.json.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eval import agent_suite  # noqa: E402
from eval.run import make_llm  # noqa: E402
from lease_desk.demo import MODEL, VECTORS  # noqa: E402
from lease_desk.embed import OnnxE5Embedder, RecordingEmbedder  # noqa: E402


def main() -> int:
    recorder = RecordingEmbedder(OnnxE5Embedder())
    llm = make_llm("replay", 0.0, "record-vectors")
    rows, errors, _ = agent_suite.run(llm, llm, MODEL, "medium", recorder, {"dev", "test"})
    if errors:
        print(f"replay errors: {errors}")
        return 1
    recorder.save(VECTORS)
    print(f"saved {len(recorder.vectors)} vectors for {len(rows)} replayed questions to "
          f"{VECTORS.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
