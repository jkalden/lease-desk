# Limitations

The README has the short list; this file has the details.

## Corpus and goldset

- 12 invented documents, 21 pages, generated from specs by the same author who wrote the
  goldset. They contain deliberate traps (amendment chains, numbers in words, a scanned page,
  hidden text, a near-identical tenant name), but real contracts have more pages, annexes,
  handwriting, stamps and inconsistent scans.
- 40 questions, 28 in the test split. A share measured on 28 items has a 95 % margin of
  roughly ±18 points. Differences between configurations within that margin are not evidence.
- The agent answers all 40 questions correctly with both models, so the goldset can no longer
  rank agents.
- Field extraction has no held-out split. Prompt v2 was written after reading v1 errors on the
  same documents; one grader rule (filler words in names) was fixed at the same time.

## Verification

- A verbatim quote proves origin, not truth. The planted sentence in D11 passes the quote check
  and is caught by the instruction filter and the conflict rule; a forgery without trigger words
  and without a competing value would be accepted.
- The instruction filter is a word list (German and English phrases addressed to AI systems).
  It flags the sentence with the trigger and the rest of its paragraph. In D11 the signature
  date follows the planted paragraph without a break, so it lands in review too (a false
  alarm on the safe side).
- Omitted values cannot be detected by checking the values that were returned.
- Values derived from a quote (a sum of two areas, a deposit as a multiple of the rent) go to
  review even when they are right.
- Transcribed pages, from scans or photos, are checked against the model's own transcript, so
  their values always go to review.

## Search and answers

- The pipeline reads at most four pages. Questions about all contracts or with the answer on a
  page that does not name the object are often answered "not in the documents".
- The pipeline does not calculate deadlines by design; those questions count as missed.

## Deadlines

- Five rules. No notice by registered letter delays, no court holidays, no § 193 BGB shift for
  declarations, no assessment of whether a clause is valid.
- Public holidays are nationwide unless a federal state is given.

## Rent calendar

- The index check needs base month, threshold and mode from the extraction; if one is missing
  the calendar asks for a manual check instead of guessing.
- Comparator ("mehr als" vs. "mindestens"), unit (percent vs. points) and a minimum interval
  ("frühestens nach Ablauf eines Jahres") are read from the clause's wording with patterns;
  other formulations fall back to "at least" and an explicit assumption.
- Publication of an index value is assumed at the end of the following month.
- The calendar is not measured against a goldset; its rules are covered by unit tests on the
  invented corpus and series only.

## Private mode

- In private mode contract texts are sent to the Anthropic API after explicit consent. What
  happens to them there is governed by Anthropic's terms; this tool has no say in it.
- File names, and for photos the folder names, become document ids and appear in the console
  and the cost ledger. Name them without personal data if that matters.
- `review --quotes` and `ask` print quotes on screen by design; they are not written to files.
- Nothing is measured on real contracts. The published numbers come from the invented corpus.
- Photo input is tested with pages the tests draw themselves, not with real phone photos. The
  transcription error rate was measured on one scanned document only (Haiku 7.5 %, Opus
  0.0 %). Shadows, glare and curved pages are likely to cause more errors; every value from a
  photo goes to review either way.
- Page order comes from the file names. A photo named out of sequence becomes a page out of
  sequence, and page numbers in citations follow that order.
- Transcripts are kept only while a file is unchanged. Adding or removing one photo builds a
  new PDF, and all its pages are transcribed and paid for again.
- HEIC photos, the iPhone default, need the optional `pillow-heif` package.

## Measurement

- One run per configuration; run-to-run variance is not reported.
- Costs are for the recorded runs. Prices were checked on 2026-12-01.
