# Decisions

| Decision | Why | Alternative kept in reserve |
|---|---|---|
| Goldset fixed and hashed before any search code | Numbers cannot be tuned after the fact without it showing in git | A v2 goldset with a change log |
| Invented corpus from YAML specs | No personal data anywhere; every value, quote and page is known in advance | Private evaluation on real contracts, reported as totals only |
| Code decides, the model proposes | A model's confidence is not evidence; a verbatim quote on a page is checkable | Human review list for everything code cannot confirm |
| One normalization for index and quote check | Both must agree on "the same text" (hyphenation, quotes, spaces) | none needed |
| SQLite for everything (FTS5, sqlite-vec, terms) | One file, no server, explainable SQL, Windows wheels exist | numpy exact search behind the same interface |
| multilingual-e5-small via onnxruntime directly | ~40 readable lines; no framework; German and English queries | paraphrase-multilingual-MiniLM; fastembed as wrapper |
| Reciprocal Rank Fusion for hybrid search | No weights to tune, no score calibration | Weighted sum |
| Paragraph search, page reading ("small-to-big") | Paragraph hits often missed the sentence with the answer; dev split improved 0.75 to 0.83 | Paragraph context (measured, kept as option) |
| Manual agent loop, not the SDK tool runner | Every call goes through recording, budget and model checks; each line explainable | Tool runner (beta) |
| Deadlines in code, typed parameters | Dates must be reproducible and testable; the model never calculates them | none |
| Both Saturday variants when they differ | Whether Saturday is a working day is a legal question, not a coding one | A configurable default |
| No server-side model fallback | A fallback answer would come from another model and blur the measurement | Count refusals separately (done) |
| Neutral file names | The first names hinted at traps ("..._injection"); all runs were repeated | none |
| Recorded responses and vectors | Tests and the demo run without key, network or model download, and replay exactly | none |
| Photos become an image-only PDF at ingest; text comes at extract | Scans and photos share one transcription path and one review rule; ingest stays free and offline | Sending photos as image blocks (a second path to test) |
| Transcription in batches of four pages | One answer for a long photographed contract would hit `max_tokens`; up to four pages keep the old request, so recordings stay valid | A higher `max_tokens` with streaming |
| Keep transcripts when a file is unchanged (private mode) | Ingesting again should not mean paying for the same transcription twice | none |
