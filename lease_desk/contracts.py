"""Verified contract terms in the database, and the terms that apply on a date.

After extraction, every document's terms (value, status, page, one supporting quote)
go into the `terms` table, amendments and statements are linked to their lease, and
`state()` applies the amendments in date order (see amendments.contract_state).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import Any

from lease_desk.amendments import assemble, contract_state, link_documents
from lease_desk.extract import DocExtraction
from lease_desk.values import parse_date

# Which proposal fields a term is built from (for its supporting quote).
SOURCE_FIELDS = {
    "staffel_steps": ("staffel_step",),
    "index_clause": ("index_base_month", "index_threshold_percent", "index_mode", "index_name"),
    "changes": ("change",),
    "amends_doc": ("amends_reference",),
    "relates_to_doc": ("relates_reference",),
}


def _quote(outcome: DocExtraction, field: str) -> tuple[str, int]:
    for name in SOURCE_FIELDS.get(field, (field,)):
        for item in outcome.checked:
            if item.proposal.field == name and not item.proposal.not_found and item.proposal.quote:
                return item.proposal.quote, item.proposal.page
    return "", 0


def save_terms(con: sqlite3.Connection, outcomes: dict[str, DocExtraction]) -> None:
    assembled = {d: (o.doc_type, assemble(o.checked, o.doc_type)) for d, o in outcomes.items()}
    links = link_documents(assembled)
    with con:
        for doc_id, (doc_type, terms) in assembled.items():
            con.execute("DELETE FROM terms WHERE doc_id = ?", (doc_id,))
            if doc_id in links:
                key = "amends_doc" if doc_type == "amendment" else "relates_to_doc"
                terms = {**terms, key: links[doc_id]}
                con.execute("UPDATE documents SET parent_doc_id = ? WHERE doc_id = ?",
                            (links[doc_id].value, doc_id))
            clause_quotes = [
                {"page": c.proposal.page, "quote": c.proposal.quote}
                for c in outcomes[doc_id].checked
                if c.proposal.field in SOURCE_FIELDS["index_clause"] and c.proposal.quote
            ]
            if clause_quotes:  # all quotes of the clause; the calendar reads its wording
                con.execute("INSERT INTO terms VALUES (?, ?, ?, 0, 'info', '', '[]', '')",
                            (doc_id, "index_clause_quotes",
                             json.dumps(clause_quotes, ensure_ascii=False)))
            for field, term in terms.items():
                quote, page = _quote(outcomes[doc_id], field)
                con.execute(
                    "INSERT INTO terms VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (doc_id, field, json.dumps(term.value, ensure_ascii=False), int(term.not_found),
                     term.status, term.reason, json.dumps(list(term.pages) or ([page] if page
                                                                               else [])), quote),
                )
            for column in ("signed_on", "effective_from"):
                if column in terms and not terms[column].not_found:
                    con.execute(f"UPDATE documents SET {column} = ? WHERE doc_id = ?",
                                (terms[column].value, doc_id))


def terms_of(con: sqlite3.Connection, doc_id: str) -> dict[str, dict]:
    """The document's terms, with the owner's answers applied (see answers_of)."""
    rows = con.execute("SELECT field, value_json, not_found, status, reason, pages_json, quote "
                       "FROM terms WHERE doc_id = ?", (doc_id,))
    terms = {r[0]: {"value": json.loads(r[1]), "not_found": bool(r[2]), "status": r[3],
                    "reason": r[4], "pages": json.loads(r[5]), "quote": r[6]} for r in rows}
    for field, answer in answers_of(con, doc_id).items():
        term = terms.setdefault(field, {"value": None, "not_found": True, "status": "not_found",
                                        "reason": "", "pages": [], "quote": ""})
        if answer["kind"] in ("confirmed", "corrected"):
            term.update(value=answer["value"], not_found=False, status="accepted",
                        reason="owner")
        elif answer["kind"] == "absent":
            term.update(value=None, not_found=True, status="not_found", reason="owner")
        else:  # wrong: the owner rejected the value without giving another one
            term.update(status="review", reason="owner_says_wrong")
    return terms


def answers_of(con: sqlite3.Connection, doc_id: str) -> dict[str, dict]:
    """The owner's answers for the current version of the document. An answer given for
    another version (the file changed since) no longer applies."""
    try:
        rows = con.execute(
            "SELECT a.field, a.kind, a.value_json FROM answers a JOIN documents d "
            "ON d.doc_id = a.doc_id AND d.sha256 = a.sha256 WHERE a.doc_id = ?", (doc_id,))
        return {r[0]: {"kind": r[1], "value": json.loads(r[2]) if r[2] else None}
                for r in rows}
    except sqlite3.OperationalError:  # a database from before answers existed
        return {}


def save_answer(con: sqlite3.Connection, doc_id: str, field: str, kind: str,
                value: Any = None) -> None:
    from datetime import UTC, datetime

    sha = con.execute("SELECT sha256 FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()[0]
    with con:
        con.execute(
            "INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?, ?, ?)",
            (doc_id, field, sha, kind,
             None if value is None else json.dumps(value, ensure_ascii=False),
             datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")))


def _value(terms: dict[str, dict], name: str) -> Any:
    term = terms.get(name)
    return None if not term or term["not_found"] else term["value"]


def list_contracts(con: sqlite3.Connection) -> list[dict]:
    out = []
    for doc in con.execute("SELECT doc_id, filename, doc_type, parent_doc_id, signed_on, "
                           "effective_from FROM documents ORDER BY doc_id"):
        terms = terms_of(con, doc[0])

        def value(name: str, terms: dict = terms) -> Any:
            return _value(terms, name)

        out.append({
            "doc_id": doc[0], "file": doc[1], "doc_type": doc[2], "refers_to": doc[3],
            "signed_on": doc[4], "effective_from": doc[5], "landlord": value("landlord"),
            "tenant": value("tenant"), "object": value("object_address"),
            "unit": value("object_unit"), "usage": value("usage"),
        })
    return out


def state(con: sqlite3.Connection, lease_id: str, as_of: date | None = None) -> dict[str, dict]:
    """Lease terms after the amendments effective on `as_of` (all of them if None)."""
    lease_terms = terms_of(con, lease_id)
    lease = {f: t["value"] for f, t in lease_terms.items() if not t["not_found"]}
    amendments, amendment_terms = [], {}
    for (doc_id,) in con.execute("SELECT doc_id FROM documents WHERE parent_doc_id = ? "
                                 "AND doc_type = 'amendment' ORDER BY doc_id", (lease_id,)):
        terms = terms_of(con, doc_id)
        amendment_terms[doc_id] = terms
        effective = terms.get("effective_from", {})
        changes = terms.get("changes", {})
        if effective.get("not_found", True) or changes.get("not_found", True):
            continue
        if parse_date(effective["value"]) is None:
            continue
        amendments.append({"doc_id": doc_id, "effective_from": effective["value"],
                           "changes": changes["value"] or []})
    current = contract_state(lease_id, lease, amendments, as_of or date.max)
    result = {}
    for field, (value, source) in current.items():
        if source == lease_id:
            term = lease_terms.get(field, {})
        else:
            term = amendment_terms[source].get("changes", {})
        result[field] = {"value": value, "source_doc": source,
                         "status": term.get("status", ""), "reason": term.get("reason", ""),
                         "pages": term.get("pages", []), "quote": term.get("quote", "")}
    return result
