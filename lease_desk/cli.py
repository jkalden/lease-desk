"""Command line entry point. Subcommands are added milestone by milestone."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from lease_desk import __version__

DEFAULT_DB = Path("build") / "lease-desk.db"


def _utf8_console() -> None:
    # Windows consoles default to cp1252; German text and the euro sign need UTF-8.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _embedder(name: str | None):
    if name is None:
        return None
    from lease_desk.embed import FakeEmbedder, OnnxE5Embedder

    return OnnxE5Embedder() if name == "onnx" else FakeEmbedder()


def cmd_ingest(args: argparse.Namespace) -> int:
    from lease_desk import store

    con = store.connect(args.db)
    embedder = _embedder(args.embed)
    try:
        paths = sorted(args.path.glob("*.pdf")) if args.path.is_dir() else [args.path]
        for path in paths:
            report = store.ingest_pdf(con, path, embedder)
            note = f", {report['pages_without_text']} without text" if report[
                "pages_without_text"] else ""
            print(f"{report['doc_id']}: {report['pages']} pages, {report['chunks']} chunks{note}")
    finally:
        con.close()
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    from lease_desk import retrieve, store

    embedder = _embedder(args.embed) if args.mode in {"vector", "hybrid"} else None
    con = store.connect(args.db, read_only=True)
    try:
        hits = retrieve.search(con, args.query, mode=args.mode, limit=args.k, embedder=embedder)
    finally:
        con.close()
    for rank, hit in enumerate(hits, start=1):
        snippet = " ".join(hit.text.split())[:110]
        print(f"{rank:2}. {hit.doc_id} p.{hit.page_no}  {snippet}")
    if not hits:
        print("no hits")
    return 0


def cmd_deadline(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from lease_desk.deadlines import calculate

    params = {}
    for item in args.params:
        key, sep, value = item.partition("=")
        if not sep:
            print(f"expected key=value, got {item!r}", file=sys.stderr)
            return 2
        params[key] = value
    try:
        result = calculate(args.rule, params)
    except (ValueError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if result.result:
        print(f"Ergebnis: {result.result.strftime('%d.%m.%Y')}")
    for name, day in result.variants.items():
        print(f"Ergebnis ({name.replace('_', ' ')}): {day.strftime('%d.%m.%Y')}")
    if not result.result and not result.variants:
        print("Ergebnis: kein Termin")
    print("Schritte:")
    for step in result.steps:
        print(f"  - {step}")
    for assumption in result.assumptions:
        print(f"Annahme: {assumption}")
    if result.legal_basis:
        print(f"Grundlage: {result.legal_basis}")
    print(result.disclaimer)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lease-desk",
        description="Read lease PDFs, extract verified terms, answer questions with citations.",
    )
    parser.add_argument("--version", action="version", version=f"lease-desk {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    ingest = sub.add_parser("ingest", help="read PDFs into the database")
    ingest.add_argument("path", type=Path, help="a PDF file or a folder of PDFs")
    ingest.add_argument("--db", type=Path, default=DEFAULT_DB)
    ingest.add_argument("--embed", choices=["onnx", "fake"], default=None,
                        help="also store chunk vectors (onnx needs the model in models/)")
    ingest.set_defaults(func=cmd_ingest)

    search = sub.add_parser("search", help="search the ingested documents")
    search.add_argument("query")
    search.add_argument("--db", type=Path, default=DEFAULT_DB)
    search.add_argument("--mode", choices=["fts", "trigram", "vector", "hybrid"], default="fts")
    search.add_argument("--embed", choices=["onnx", "fake"], default="onnx",
                        help="query embedder for vector and hybrid search")
    search.add_argument("-k", type=int, default=5)
    search.set_defaults(func=cmd_search)

    deadline = sub.add_parser(
        "deadline", help="compute a deadline, e.g. deadline bgb_580a_2 receipt=2026-02-10")
    deadline.add_argument("rule", help="option_exercise, notice_latest, contract_notice, "
                                       "bgb_580a_2, bgb_573c_1")
    deadline.add_argument("params", nargs="*", help="key=value, dates as YYYY-MM-DD")
    deadline.set_defaults(func=cmd_deadline)

    ext = sub.add_parser("extract", help="extract and verify the terms of all ingested documents")
    ext.add_argument("--db", type=Path, default=DEFAULT_DB)
    ext.add_argument("--pdf-folder", type=Path, default=Path("corpus") / "pdf",
                     help="folder with the PDFs (needed for pages without text)")
    ext.add_argument("--model", default="claude-haiku-5-5")
    ext.add_argument("--llm", choices=["live", "record", "replay"], default="live",
                     help="live calls the API and saves nothing")
    ext.add_argument("--recordings", type=Path, default=Path("recordings"))
    ext.add_argument("--ledger", type=Path, default=Path("build") / "cost_ledger.jsonl")
    ext.add_argument("--max-usd", type=float, default=1.0, help="budget for this command")
    ext.add_argument("--embed", choices=["onnx", "fake"], default=None,
                     help="embedder for transcribed pages (use the one used at ingest)")
    ext.set_defaults(func=cmd_extract)

    cal = sub.add_parser("calendar", help="rent adjustments, options and deadlines as dates")
    cal.add_argument("--db", type=Path, default=DEFAULT_DB)
    cal.add_argument("--index", type=Path, help="CSV with month,value (e.g. consumer prices)")
    cal.add_argument("--as-of", help="YYYY-MM-DD, default today")
    cal.add_argument("--horizon", type=int, default=36, help="months ahead")
    cal.add_argument("--ics", type=Path, help="also write a calendar file")
    cal.set_defaults(func=cmd_calendar)

    priv = sub.add_parser("private", help="your own contracts in a data folder outside any repo")
    psub = priv.add_subparsers(dest="private_command", metavar="<step>", required=True)

    p = psub.add_parser("init", help="create the data folder")
    p.add_argument("path", type=Path)
    p.add_argument("--allow-api", action="store_true",
                   help="record that contract texts may be sent to the Anthropic API")
    p.set_defaults(func=cmd_private_init)

    def with_dir(parser):
        parser.add_argument("--dir", type=Path, help="data folder (or LEASE_DESK_PRIVATE_DIR)")
        return parser

    p = with_dir(psub.add_parser(
        "ingest", help="read the PDFs from <dir>/pdf and the photos from <dir>/photos"))
    p.add_argument("--embed", choices=["onnx"], default=None)
    p.set_defaults(func=cmd_private_ingest)

    p = with_dir(psub.add_parser("extract", help="extract and verify terms (calls the API)"))
    p.add_argument("--model", default="claude-haiku-5-5")
    p.add_argument("--max-usd", type=float, default=1.0)
    p.add_argument("--embed", choices=["onnx"], default=None)
    p.set_defaults(func=cmd_private_extract)

    p = with_dir(psub.add_parser("review", help="list values that code could not confirm"))
    p.add_argument("--quotes", action="store_true", help="also show the quotes (on screen)")
    p.set_defaults(func=cmd_private_review)

    p = with_dir(psub.add_parser(
        "clarify", help="answer the open questions: uncertain readings and unclear values"))
    p.set_defaults(func=cmd_private_clarify)

    p = with_dir(psub.add_parser(
        "viewer", help="answer the open questions in the browser, page image beside the text"))
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--open", action="store_true", help="open the page in the default browser")
    p.set_defaults(func=cmd_private_viewer)

    p = with_dir(psub.add_parser("ask", help="ask the agent (calls the API)"))
    p.add_argument("question")
    p.add_argument("--model", default="claude-haiku-5-5")
    p.add_argument("--max-usd", type=float, default=0.5)
    p.add_argument("--vectors", action="store_true", help="use vector search (needs the model)")
    p.set_defaults(func=cmd_private_ask)

    p = with_dir(psub.add_parser("calendar", help="rent adjustments and deadlines"))
    p.add_argument("--index", type=Path, help="CSV, default: the first file in <dir>/index")
    p.add_argument("--as-of", help="YYYY-MM-DD, default today")
    p.add_argument("--horizon", type=int, default=36)
    p.add_argument("--ics", type=Path, help="default: <dir>/output/termine.ics")
    p.set_defaults(func=cmd_private_calendar)

    report = sub.add_parser("report", help="write report.html for a run in eval/results")
    report.add_argument("run_dir", type=Path)
    report.set_defaults(func=cmd_report)

    demo = sub.add_parser("demo", help="offline demo: no API key, no network, no model download")
    demo.set_defaults(func=cmd_demo)
    return parser


def extract_all(db: Path, pdf_folder: Path | list[Path], llm, model: str, embedder=None, *,
                careful: bool = False) -> int:
    """Transcribe pages without text, extract and verify every document, link amendments.
    Prints ids and counts only, never document text. `pdf_folder` may be a list of
    folders; each PDF is looked up in them in order.

    careful (private mode): transcriptions mark their doubts and the model lists unclear
    fields. A document whose transcript still has uncertain readings is not extracted
    until the owner has answered them (private clarify)."""
    from lease_desk import contracts, extract, ocr, store
    from lease_desk.llm import LLMError

    folders = [Path(f) for f in pdf_folder] if isinstance(pdf_folder, list) else [Path(pdf_folder)]

    def pdf_path(filename: str) -> Path:
        return next((f / filename for f in folders if (f / filename).exists()),
                    folders[0] / filename)

    con = store.connect(db)
    outcomes, failed, waiting = {}, 0, []
    try:
        docs = con.execute("SELECT doc_id, filename FROM documents ORDER BY doc_id").fetchall()
        for doc_id, filename in docs:
            step = "transcription"
            try:
                ocr.transcribe_missing(con, doc_id, pdf_path(filename), llm, model, embedder,
                                       careful=careful)
                step = "extraction"
                spots = sum(len(ocr.uncertain_spots(p["text_raw"]))
                            for p in store.pages_of(con, doc_id) if p["source"] == "ocr_llm")
                if careful and spots:
                    with con:  # no values from a guessed reading, not even old ones
                        con.execute("DELETE FROM terms WHERE doc_id = ?", (doc_id,))
                        con.execute("DELETE FROM unclear WHERE doc_id = ?", (doc_id,))
                        con.execute("UPDATE documents SET doc_type = NULL WHERE doc_id = ?",
                                    (doc_id,))
                    waiting.append(doc_id)
                    print(f"{doc_id}: transcribed, {spots} uncertain readings; "
                          "not extracted until you answer them (private clarify)")
                    continue
                outcomes[doc_id] = extract.extract_document(con, doc_id, llm, model,
                                                            careful=careful)
            except LLMError as exc:
                failed += 1
                print(f"{doc_id}: not extracted ({exc.kind} during {step})")
                continue
            counts = {s: sum(c.status == s for c in outcomes[doc_id].checked)
                      for s in ("accepted", "review", "not_found")}
            print(f"{doc_id}: {outcomes[doc_id].doc_type}, {counts['accepted']} accepted, "
                  f"{counts['review']} to review, {counts['not_found']} not in the document")
        contracts.save_terms(con, outcomes)
    finally:
        con.close()
    cost = sum(r.cost_usd for r in llm.results if not r.replayed)
    print(f"{len(outcomes)} documents extracted, {failed} failed, cost {cost:.4f} USD")
    if waiting:
        print(f"waiting for your answers: {', '.join(waiting)}. Run `private clarify`, "
              "then `private extract` again (transcripts are kept, not paid twice).")
    return 0 if not failed else 2


def cmd_extract(args: argparse.Namespace) -> int:
    from lease_desk.llm import LLM, AnthropicTransport, Budget, CostLedger

    llm = LLM(mode=args.llm, recordings=args.recordings, ledger=CostLedger(args.ledger),
              budget=Budget(args.max_usd, args.max_usd + CostLedger(args.ledger).total()),
              transport=None if args.llm == "replay" else AnthropicTransport(), run_id="cli")
    return extract_all(args.db, args.pdf_folder, llm, args.model, _embedder(args.embed))


# --------------------------------------------------------------------------- private mode


def _private(args: argparse.Namespace):
    from lease_desk import private

    try:
        return private.open_workspace(args.dir)
    except private.PrivateModeError as exc:
        raise SystemExit(f"error: {exc}") from exc


def cmd_private_init(args: argparse.Namespace) -> int:
    from lease_desk import private

    try:
        ws = private.init(args.path, args.allow_api)
    except private.PrivateModeError as exc:
        raise SystemExit(f"error: {exc}") from exc
    print(f"data folder ready: {ws.root}")
    print(f"  put the contracts (PDF) into {ws.pdf}")
    print(f"  or photos into {ws.photos}, one subfolder per document")
    print(f"  API calls: {'allowed' if ws.api_allowed else 'NOT allowed (use --allow-api)'}")
    print(f"  tip: set {private.ENV_DIR}={ws.root} to skip --dir")
    return 0


def cmd_private_ingest(args: argparse.Namespace) -> int:
    """PDFs from <dir>/pdf and photo documents from <dir>/photos. Photos become image-only
    PDFs in <dir>/photos-pdf; their text is transcribed later, by extract."""
    from lease_desk import photos, store

    ws = _private(args)
    pdfs = sorted(ws.pdf.glob("*.pdf"))
    try:
        converted = photos.convert_folder(ws.photos, ws.photos_pdf)
    except photos.PhotoError as exc:
        raise SystemExit(f"error: {exc}") from exc
    taken = {store.doc_id_for(p).lower() for p in pdfs}
    clash = sorted(doc.name for doc, _, _ in converted
                   if store.doc_id_for(Path(f"{doc.name}.pdf")).lower() in taken)
    if clash:
        raise SystemExit(f"error: a PDF and a photo document share a name: {', '.join(clash)}. "
                         "Rename one of them.")
    from_photos = {pdf: (doc, written) for doc, pdf, written in converted}

    embedder = _embedder(args.embed)
    con = store.connect(ws.db)
    try:
        for path in [*pdfs, *from_photos]:
            report = store.ingest_pdf(con, path, embedder, keep_transcripts=True)
            notes = []
            if path in from_photos:
                doc, written = from_photos[path]
                notes.append(f"from {len(doc.pages)} photos"
                             + ("" if written else ", photos unchanged"))
            if report["transcripts_kept"]:
                notes.append(f"{report['transcripts_kept']} transcribed pages kept")
            if report["pages_without_text"]:
                notes.append(f"{report['pages_without_text']} without text "
                             "(extract will transcribe)")
            note = "".join(f", {n}" for n in notes)
            print(f"{report['doc_id']}: {report['pages']} pages, {report['chunks']} chunks{note}")
    finally:
        con.close()
    return 0


def cmd_private_extract(args: argparse.Namespace) -> int:
    from lease_desk import private

    ws = _private(args)
    try:
        llm = private.make_llm(ws, args.max_usd)
    except private.PrivateModeError as exc:
        raise SystemExit(f"error: {exc}") from exc
    return extract_all(ws.db, [ws.pdf, ws.photos_pdf], llm, args.model, _embedder(args.embed),
                       careful=True)


def cmd_private_review(args: argparse.Namespace) -> int:
    """Open questions as ids, fields and reasons. Quotes and the model's questions contain
    contract text, so they only appear with --quotes."""
    from lease_desk import clarify, store

    ws = _private(args)
    con = store.connect(ws.db)
    try:
        spots = clarify.spots_by_doc(con)
        questions = clarify.open_questions(con)
    finally:
        con.close()
    for doc_id, n in spots.items():
        print(f"{doc_id}  {n} uncertain readings in the transcript (not extracted yet)")
    for q in questions:
        print(f"{q.doc_id}  {q.field:24} {q.reason:20} pages {q.pages}")
        if args.quotes:
            for text in q.asked:
                print(f"    ? {text}")
            if q.quote:
                print(f"    \"{q.quote}\"")
    print(f"{sum(spots.values())} uncertain readings, {len(questions)} values to clarify. "
          "Answer them with `private clarify`.")
    return 0


def cmd_private_clarify(args: argparse.Namespace) -> int:
    """Ask the owner what the documents really say. Interactive; shows contract text on
    screen and writes nothing but the answers into the database."""
    from lease_desk import clarify, store

    ws = _private(args)
    con = store.connect(ws.db)
    try:
        has_vectors = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'embed_meta'"
                                  ).fetchone() is not None
        embedder = _embedder("onnx") if has_vectors else None
        print("Fragen zu Ihren Verträgen. Antworten werden sofort gespeichert; "
              "q beendet, s stellt eine Frage zurück.")
        result = clarify.run(con, embedder=embedder)
        waiting = con.execute("SELECT doc_id FROM documents WHERE doc_type IS NULL "
                              "ORDER BY doc_id").fetchall()
    finally:
        con.close()
    print(f"\n{result['readings']} Stellen in Abschriften und {result['values']} Werte "
          f"beantwortet.")
    if result["spots_left"] or result["questions_left"]:
        print(f"Noch offen: {sum(result['spots_left'].values())} Stellen, "
              f"{result['questions_left']} Werte.")
    ready = [d for (d,) in waiting if d not in result["spots_left"]]
    if ready:
        print(f"Jetzt `private extract` ausführen, damit {', '.join(ready)} ausgelesen wird.")
    return 0


def cmd_private_viewer(args: argparse.Namespace) -> int:
    """A local page (127.0.0.1 only) with the page image on the left and the read text on
    the right; answers are stored like those given in `private clarify`."""
    from lease_desk import store, viewer

    ws = _private(args)
    con = store.connect(ws.db)
    try:
        has_vectors = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'embed_meta'"
                                  ).fetchone() is not None
    finally:
        con.close()
    review = viewer.Review(ws.db, [ws.pdf, ws.photos_pdf],
                           _embedder("onnx") if has_vectors else None)
    server = viewer.serve(review, args.port)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Prüfseite: {url}  (nur auf diesem Rechner; Strg+C beendet)", flush=True)
    if args.open:
        import webbrowser

        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def cmd_private_ask(args: argparse.Namespace) -> int:
    from lease_desk import agent, private, store, tools, vector_index

    ws = _private(args)
    try:
        llm = private.make_llm(ws, args.max_usd)
    except private.PrivateModeError as exc:
        raise SystemExit(f"error: {exc}") from exc
    con = store.connect(ws.db, read_only=True)
    try:
        has_vectors = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'embed_meta'"
                                  ).fetchone() is not None
        embedder = _embedder("onnx") if has_vectors and args.vectors else None
        index = vector_index.open_index(con) if embedder else None
        result = agent.run(tools.ToolContext(con, embedder, index), args.question, llm,
                           args.model, label="private")
    finally:
        con.close()
    if result.answerable:
        print(f"{result.value}\n{result.text}")
    else:
        why = f" ({result.reason})" if result.reason else ""
        print(f"Nicht in den Unterlagen{why}: {result.text}")
    for c in result.citations:
        print(f"  [{c['doc']} S. {c['page']}, {'geprüft' if c['verified'] else 'NICHT geprüft'}]"
              f" \"{c['quote']}\"")
    cost = sum(r.cost_usd for r in llm.results)
    print(f"({len(result.steps)} tool calls, {cost:.4f} USD)")
    return 0


def cmd_private_calendar(args: argparse.Namespace) -> int:
    ws = _private(args)
    args.db = ws.db
    if args.ics is None:
        args.ics = ws.output / "termine.ics"
    if args.index is None:
        candidates = sorted(ws.index.glob("*.csv"))
        args.index = candidates[0] if candidates else None
    return cmd_calendar(args)


def cmd_calendar(args: argparse.Namespace) -> int:
    from datetime import date

    from lease_desk import ics, rent_schedule, store

    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    series = rent_schedule.IndexSeries.from_csv(args.index) if args.index else None
    con = store.connect(args.db, read_only=True)
    try:
        events, notes = rent_schedule.calendar_with_notes(con, series, as_of, args.horizon)
    finally:
        con.close()
    print(f"Termine ab {as_of:%d.%m.%Y} für {args.horizon} Monate "
          f"({'Index: ' + series.name if series else 'ohne Indexreihe'})")
    for event in events:
        mark = "" if event.verified else "  [ungeprüft]"
        print(f"\n{event.when:%d.%m.%Y}  {event.doc_id}  {event.title}{mark}")
        for line in event.details:
            print(f"    {line}")
        print(f"    Quelle: {', '.join(event.sources)}")
    if notes:
        print("\nOhne Termin oder nicht geprüft:")
        for doc_id, lines in notes.items():
            print(f"\n{doc_id}")
            for line in lines:
                print(f"    {line}")
    print(f"\n{rent_schedule.DISCLAIMER}")
    if args.ics:
        Path(args.ics).parent.mkdir(parents=True, exist_ok=True)
        Path(args.ics).write_text(ics.to_ics(events), encoding="utf-8", newline="")
        print(f"wrote {args.ics} ({len(events)} events)")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from lease_desk import report

    print(f"wrote {report.write(args.run_dir)}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from lease_desk import demo

    return demo.run()


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return args.func(args)
