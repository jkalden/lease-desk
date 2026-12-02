# Architecture

## Data flow

1. **Ingest** (`store.py`, `pdf_text.py`, `chunking.py`). pypdf extracts text per page. A page
   with fewer than 20 characters counts as having no text layer; ingest marks it and sends
   nothing to the model. Each page is split into paragraph chunks (a line starting with `§ n`
   opens a section, `(n)` a paragraph). A chunk never crosses a page, so every hit maps to one
   citable page. Lines repeated on every page (footers) are dropped. One SQLite file holds
   documents, pages, chunks, two FTS5 indexes (unicode61 and trigram) and, optionally, vectors.
2. **Photos** (`photos.py`, private mode). Each subfolder of `photos/` is one document and its
   images are the pages, sorted by file name with numbers compared as numbers. Ingest writes
   them as an image-only PDF: turned upright from the EXIF orientation, grayscale, at most
   2000 px on the long side. EXIF data, including location, is not copied. From here on a
   photographed document is a PDF whose pages have no text. Pillow reads JPEG, PNG and WebP;
   HEIC needs pillow-heif.
3. **Transcription** (`ocr.py`), the first step of `extract`. Pages without text go to Claude as
   a PDF document block. Up to four missing pages go out in one request with the whole PDF.
   Larger sets are sent four at a time, each batch as a PDF of only those pages, so the answer
   fits `max_tokens`. Every batch is stored with `source = ocr_llm` as soon as it arrives and is
   indexed like any page; a later run continues with the pages still missing. A batch that is
   cut off anyway is sent again one page at a time. Private mode sends two pages per batch
   with a higher limit, because its transcripts carry marks (item 13).
4. **Vectors** (`embed.py`, `vector_index.py`). multilingual-e5-small runs in onnxruntime:
   tokenize, run, mean-pool over real tokens, normalize. Vectors are stored as float32 BLOBs
   and in a sqlite-vec `vec0` table; an exact numpy index sits behind the same interface.
5. **Extraction** (`extract.py`, `schemas.py`). One request per document, structured output: a
   flat list of proposals `{field, value, quote, page, not_found}`. Document text is wrapped in
   `<page>` elements; instructions live only in the system prompt.
6. **Verification** (`verify.py`). Code decides each proposal: the quote must be on the cited page
   (shared normalization with the index), the value must follow from the quote (amounts incl.
   German number words, dates in several formats, keywords for enums), the page must not be a
   transcript, the quote must not sit inside an instruction aimed at AI systems, and no other
   accepted value may conflict. In private mode a field the model calls unclear goes to review
   as well. Outcome: `accepted`, `review` (with reason) or `not_found`.
7. **Contract state** (`amendments.py`, `contracts.py`). Proposals are assembled into terms,
   amendments and statements are linked to their lease by the contract date in their reference,
   and staffel steps and amendments are applied in date order.
8. **Questions** (`ask.py`). Search finds paragraphs; the model reads up to four whole pages as
   numbered sources and must quote them. Code checks every quote; an answer without one becomes
   "not in the documents". Deadline questions are not calculated here.
9. **Agent** (`agent.py`, `tools.py`). A manual tool loop (at most 8 rounds) over five read-only
   tools on a read-only connection. Every response block goes back unchanged; the conversation
   prefix is cached. The final answer passes the same quote rule, and a date in it must appear in
   a tool result.
10. **Deadlines** (`deadlines.py`). Typed parameters, results with steps, assumptions and legal
   basis; holidays from the `holidays` package.
11. **Rent calendar** (`rent_schedule.py`, `ics.py`). From each lease's terms after all
   amendments: future staffel steps; the index clause against a CSV series (comparator and unit
   read from the clause's wording, minimum interval and a cut-off day for requests ("Zugang
   bis zum 20. des Monats") from its page, effective date by clause
   mode, automatic clauses chained step by step); option deadlines; term ends and, for
   renewing terms, the next open notice deadline. A lease without a date in the horizon is
   listed with the reason, so none drops out silently. Output as a list and as an RFC 5545
   calendar file written by hand.
12. **Private mode** (`private.py`, `lease-desk private ...`). A data folder outside every git
   repository holds PDFs, photos, database, index series, outputs and the cost ledger; the
   location is checked before anything is created and on every command. Model calls run in
   `live` mode, so nothing is recorded. The console shows ids, counts, dates and amounts, never
   page text. API calls are refused unless the folder records the owner's consent
   (`--allow-api`). When ingest reads a file whose SHA-256 has not changed, pages the model has
   already transcribed keep their text, and the next `extract` does not pay for them again. A
   photo folder with a new or removed photo gets a new PDF, and its pages are transcribed again.
13. **Questions to the owner** (`clarify.py`, private mode). Transcription and extraction run
   with a stricter prompt here. The transcript marks each doubt as `[?best reading?]` or
   `[unleserlich]`; `extract` skips a document while such marks remain. Extraction also returns
   a list of unclear fields with a question each; verify.py sends those fields to review (rule
   6). `lease-desk private clarify` asks, in this order: the marked readings (the answer
   replaces the mark in the page text), every value on the review list and every unclear
   field, the index clause wording the calendar's patterns cannot settle (comparator,
   unit, minimum interval), the base month of a clause that names none, and the renewal
   period of a fixed term that has ended. Answers are stored in `answers` with the document's SHA-256.
   `contracts.terms_of` applies them, so the calendar, the agent and the review list all see
   the owner's value as accepted. An answer for an older version of a file is ignored.
   `lease-desk private viewer` (`viewer.py`) asks the same questions on a local web page: the
   page image on the left, the read text on the right with an arrow at the doubtful spot. It
   listens on 127.0.0.1 only, refuses requests addressed to any other host, and accepts
   answers only with a token embedded in the page.

## The model layer (`llm.py`)

This is the only module that talks to the API. Each request has a fingerprint over everything
that can change the answer. `replay` reads recorded responses, `record` reuses a recording or
calls the API and saves the response, and `live` always calls. Before a call, a budget check
assumes the worst case (all `max_tokens` used). A response from another model, a refusal or a
truncated output is treated as an error and never used as an answer. Every live call is
appended to the cost ledger.

## Measurement (`eval/`)

`check_goldset.py` validates and locks the goldset. `graders.py` compares typed values,
`metrics.py` computes recall@k, MRR, accuracy, abstention and citation rates from rows.
`run.py` runs the suites `retrieval`, `extraction`, `answers` and `agent` and writes
`results.jsonl`, `errors.jsonl` and `summary.json` with the commit, goldset version and corpus
hash. `readme_table.py` writes the README tables from the published runs.
