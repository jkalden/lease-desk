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

    report = sub.add_parser("report", help="write report.html for a run in eval/results")
    report.add_argument("run_dir", type=Path)
    report.set_defaults(func=cmd_report)

    demo = sub.add_parser("demo", help="offline demo: no API key, no network, no model download")
    demo.set_defaults(func=cmd_demo)
    return parser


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
