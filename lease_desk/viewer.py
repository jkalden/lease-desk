"""A local review page for private mode (`lease-desk private viewer`).

Left: the page as photographed or scanned. Right: the text the model read, with an
arrow at every uncertain reading and, after extraction, at the passage behind every
value that needs an answer. Answers go through clarify.py, so the page and the terminal
dialogue store exactly the same thing.

The server listens on 127.0.0.1 only and answers only requests addressed to that host
(no DNS rebinding). Writes need a token that is embedded in the page, which other web
sites cannot read, so they cannot post answers either. Nothing leaves the machine.
"""

from __future__ import annotations

import io
import json
import secrets
import sqlite3
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from pypdf import PdfReader

from lease_desk import clarify, ocr, store
from lease_desk.embed import Embedder
from lease_desk.schemas import ENUM_VALUES, FIELD_KINDS
from lease_desk.viewer_page import PAGE


class Review:
    """Everything the page needs, read from and written to one data folder."""

    def __init__(self, db: Path, pdf_folders: list[Path], embedder: Embedder | None = None):
        self.db, self.pdf_folders, self.embedder = Path(db), pdf_folders, embedder

    def _con(self) -> sqlite3.Connection:
        return store.connect(self.db)

    def pdf_path(self, doc_id: str) -> Path | None:
        con = self._con()
        try:
            row = con.execute("SELECT filename FROM documents WHERE doc_id = ?",
                              (doc_id,)).fetchone()
        finally:
            con.close()
        if row is None:
            return None
        return next((f / row[0] for f in self.pdf_folders if (f / row[0]).exists()), None)

    def documents(self) -> list[dict]:
        con = self._con()
        try:
            spots = clarify.spots_by_doc(con)
            questions = clarify.open_questions(con)
            rows = con.execute("SELECT doc_id, page_count, doc_type FROM documents "
                               "ORDER BY doc_id").fetchall()
        finally:
            con.close()
        return [{"doc_id": d, "pages": n, "extracted": t is not None,
                 "readings": spots.get(d, 0),
                 "values": sum(q.doc_id == d for q in questions)} for d, n, t in rows]

    def document(self, doc_id: str) -> dict:
        con = self._con()
        try:
            pages = store.pages_of(con, doc_id)
            questions = [q for q in clarify.open_questions(con) if q.doc_id == doc_id]
            doc = con.execute("SELECT doc_type FROM documents WHERE doc_id = ?",
                              (doc_id,)).fetchone()
        finally:
            con.close()
        if doc is None:
            raise KeyError(doc_id)
        return {
            "doc_id": doc_id, "extracted": doc[0] is not None,
            "pages": [{"page": p["page_no"], "text": p["text_raw"], "source": p["source"],
                       "spots": [{"start": s.start(), "mark": s.group(0),
                                  "reading": s.group(1)}
                                 for s in ocr.uncertain_spots(p["text_raw"])]}
                      for p in pages],
            "questions": [self._question(q) for q in questions],
        }

    @staticmethod
    def _question(q: clarify.Question) -> dict:
        if q.field in clarify.WORDING_CHOICES:
            choices = [label for _, label in clarify.WORDING_CHOICES[q.field]]
        elif FIELD_KINDS.get(q.field) == "enum":
            choices = [clarify.ENUM_LABELS.get(v, v) for v in ENUM_VALUES[q.field]]
        else:
            choices = []
        return {**{k: v for k, v in asdict(q).items() if k != "value"},
                "label": clarify.LABELS.get(q.field, q.field),
                "reason_text": clarify.REASONS.get(q.reason, q.reason),
                "proposal": clarify.show(q.field, q.value, q.not_found)
                if q.has_proposal else None,
                "scalar": q.scalar, "can_confirm": q.has_proposal and (
                    q.not_found or q.value is not None),
                "choices": choices}

    def page_image(self, doc_id: str, page_no: int) -> tuple[bytes, str] | None:
        """The page's photo or scan as stored in the PDF, or None (a PDF with text)."""
        path = self.pdf_path(doc_id)
        if path is None:
            return None
        reader = PdfReader(io.BytesIO(path.read_bytes()))
        if not 1 <= page_no <= len(reader.pages):
            return None
        images = reader.pages[page_no - 1].images
        if len(images) != 1:
            return None
        image = images[0]
        suffix = Path(image.name).suffix.lower()
        kind = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(suffix)
        if kind is None:  # anything else: let Pillow-free browsers have a PNG via pypdf
            out = io.BytesIO()
            image.image.save(out, format="PNG")
            return out.getvalue(), "image/png"
        return image.data, kind

    def answer_reading(self, data: dict) -> dict:
        action, text = data.get("action"), str(data.get("text") or "").strip()
        reading = data.get("reading")
        if action == "confirm":
            if not reading:
                raise ValueError("Hier gibt es keine Lesung zum Bestätigen.")
            new = reading
        elif action == "text":
            if not text:
                raise ValueError("Bitte eingeben, was dort steht.")
            new = text
        elif action == "unreadable":
            new = clarify.NOT_IN_ORIGINAL
        else:
            raise ValueError("Unbekannte Aktion.")
        con = self._con()
        try:
            clarify.apply_reading(con, data["doc"], int(data["page"]), int(data["start"]),
                                  str(data["mark"]), new, self.embedder)
        finally:
            con.close()
        return self.document(data["doc"])

    def answer_value(self, data: dict) -> dict:
        con = self._con()
        try:
            q = clarify.find_question(con, data["doc"], data["field"])
            clarify.answer(con, q, str(data.get("action")), str(data.get("text") or ""))
        finally:
            con.close()
        return self.document(data["doc"])


def make_handler(review: Review, port: int):
    token = secrets.token_urlsafe(24)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    page = PAGE.replace("__TOKEN__", token).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:  # no paths or ids in the console
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, status: int = 200) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            if self.headers.get("Host") in hosts:
                return True
            self._send(HTTPStatus.FORBIDDEN, b"forbidden", "text/plain")
            return False

        def do_GET(self) -> None:
            if not self._host_ok():
                return
            parts = [unquote(p) for p in urlparse(self.path).path.split("/") if p]
            try:
                if not parts:
                    self._send(200, page, "text/html; charset=utf-8")
                elif parts == ["api", "documents"]:
                    self._json(review.documents())
                elif len(parts) == 3 and parts[:2] == ["api", "document"]:
                    self._json(review.document(parts[2]))
                elif len(parts) == 3 and parts[0] == "image":
                    found = review.page_image(parts[1], int(parts[2]))
                    if found is None:
                        self._send(404, b"no image", "text/plain")
                    else:
                        self._send(200, *found)
                elif len(parts) == 2 and parts[0] == "pdf":
                    path = review.pdf_path(parts[1])
                    if path is None:
                        self._send(404, b"no pdf", "text/plain")
                    else:
                        self._send(200, path.read_bytes(), "application/pdf")
                else:
                    self._send(404, b"not found", "text/plain")
            except (KeyError, ValueError):
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            if not self._host_ok():
                return
            if self.headers.get("X-Token") != token:
                self._send(HTTPStatus.FORBIDDEN, b"forbidden", "text/plain")
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
                path = urlparse(self.path).path
                if path == "/api/reading":
                    self._json(review.answer_reading(data))
                elif path == "/api/value":
                    self._json(review.answer_value(data))
                else:
                    self._send(404, b"not found", "text/plain")
            except (ValueError, KeyError, TypeError) as exc:
                self._json({"error": str(exc)}, status=400)

    return Handler


def serve(review: Review, port: int = 8765) -> HTTPServer:
    return HTTPServer(("127.0.0.1", port), make_handler(review, port))
