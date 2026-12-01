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

    report = sub.add_parser("report", help="write report.html for a run in eval/results")
    report.add_argument("run_dir", type=Path)
    report.set_defaults(func=cmd_report)

    demo = sub.add_parser("demo", help="offline demo: no API key, no network, no model download")
    demo.set_defaults(func=cmd_demo)
    return parser


def cmd_extract(args: argparse.Namespace) -> int:
    """Transcribe pages without text, extract and verify every document, link amendments."""
    from lease_desk import contracts, extract, ocr, store
    from lease_desk.llm import LLM, AnthropicTransport, Budget, CostLedger, LLMError

    con = store.connect(args.db)
    llm = LLM(mode=args.llm, recordings=args.recordings, ledger=CostLedger(args.ledger),
              budget=Budget(args.max_usd, args.max_usd + CostLedger(args.ledger).total()),
              transport=None if args.llm == "replay" else AnthropicTransport(), run_id="cli")
    embedder = _embedder(args.embed)
    outcomes, failed = {}, 0
    try:
        docs = con.execute("SELECT doc_id, filename FROM documents ORDER BY doc_id").fetchall()
        folder = Path(args.pdf_folder)
        for doc_id, filename in docs:
            try:
                ocr.transcribe_missing(con, doc_id, folder / filename, llm, args.model, embedder)
                outcomes[doc_id] = extract.extract_document(con, doc_id, llm, args.model)
            except LLMError as exc:
                failed += 1
                print(f"{doc_id}: not extracted ({exc.kind})")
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
    return 0 if not failed else 2


def cmd_calendar(args: argparse.Namespace) -> int:
    from datetime import date

    from lease_desk import ics, rent_schedule, store

    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    series = rent_schedule.IndexSeries.from_csv(args.index) if args.index else None
    con = store.connect(args.db, read_only=True)
    try:
        events = rent_schedule.calendar(con, series, as_of, args.horizon)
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
