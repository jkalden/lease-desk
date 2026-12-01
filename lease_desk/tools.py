"""The agent's tools. All five only read.

The database connection the agent gets is opened read-only (SQLite mode=ro), so even
a bug here cannot change data. Tool results contain document text: the agent is told
to treat it as data, and code checks its final answer anyway (see agent.py).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date

from pydantic import ValidationError

from lease_desk import contracts, deadlines, retrieve
from lease_desk.embed import Embedder
from lease_desk.values import parse_date
from lease_desk.vector_index import VectorIndex

LEASE_FIELDS = [
    "landlord", "tenant", "object_address", "object_unit", "usage", "area_sqm",
    "rent_net_monthly", "service_charge_advance", "vat_applies", "rent_adjustment_type",
    "staffel_steps", "index_clause", "term_start", "term_end", "renewal_period",
    "notice_period_months", "notice_to", "notice_statutory", "notice_waiver_months",
    "option_count", "option_years", "option_exercise_months", "deposit_amount", "deposit_form",
    "signed_on", "effective_from", "changes", "amends_doc", "relates_to_doc", "period_from",
    "period_to", "total_costs", "tenant_share", "advance_payments", "balance", "balance_type",
]
_DEADLINE_PARAMS = ["term_end", "months_before", "end", "months", "receipt", "notice_to",
                    "renewal_years", "not_before", "party", "handover", "state"]


def _nullable(kind: str, description: str, enum: list[str] | None = None) -> dict:
    if enum:  # strict schemas: an enum must match a single type, so null is its own branch
        return {"anyOf": [{"type": kind, "enum": enum}, {"type": "null"}],
                "description": description}
    return {"type": [kind, "null"], "description": description}


def _tool(name: str, description: str, properties: dict) -> dict:
    return {"name": name, "description": description, "strict": True,
            "input_schema": {"type": "object", "properties": properties,
                             "required": list(properties), "additionalProperties": False}}


TOOLS = [
    _tool("list_contracts",
          "List all documents with type, parties, object, signing date and which lease an "
          "amendment or cost statement refers to. Call this first when a question names a "
          "tenant, an address or 'all contracts'.", {}),
    _tool("search_documents",
          "Search all documents and return the best matching paragraphs with document id and "
          "page. Call this to find where something is written; then read_page for the full page.",
          {"query": {"type": "string", "description": "Words to look for, in German."},
           "mode": {"type": "string", "enum": ["vector", "fts"],
                    "description": "vector finds similar meaning, fts exact words."}}),
    _tool("read_page",
          "Return the full text of one page. Call this before citing a page.",
          {"doc_id": {"type": "string"}, "page": {"type": "integer"}}),
    _tool("get_field",
          "Return a verified contract term with its status, page and supporting quote. For a "
          "lease, amendments are applied: as_of gives the date (YYYY-MM-DD); null applies all "
          "amendments. Status 'accepted' means code verified the quote; 'review' means it "
          "could not; 'not_found' means the document has no such term.",
          {"doc_id": {"type": "string"},
           "field": {"type": "string", "enum": LEASE_FIELDS},
           "as_of": _nullable("string", "Date YYYY-MM-DD, or null for the latest state.")}),
    _tool("calc_deadline",
          "Compute a deadline in code. Always use this for dates derived from notice or option "
          "periods; never calculate them yourself. Rules: option_exercise(term_end, "
          "months_before); notice_latest(end, months); contract_notice(receipt, months, "
          "notice_to, term_end?, renewal_years?, not_before?); bgb_580a_2(receipt, state?) for "
          "commercial premises with statutory notice; bgb_573c_1(receipt, party?, handover?, "
          "not_before?, state?) for residential premises. Set unused parameters to null.",
          {"rule": {"type": "string", "enum": list(deadlines.RULES)},
           "term_end": _nullable("string", "YYYY-MM-DD"),
           "months_before": _nullable("integer", "months"),
           "end": _nullable("string", "YYYY-MM-DD"),
           "months": _nullable("integer", "notice period in months"),
           "receipt": _nullable("string", "date the notice is received, YYYY-MM-DD"),
           "notice_to": _nullable("string", "", ["month_end", "quarter_end", "year_end",
                                                 "term_end"]),
           "renewal_years": _nullable("integer", "automatic renewal in years"),
           "not_before": _nullable("string", "earliest allowed end, e.g. end of a waiver"),
           "party": _nullable("string", "", ["tenant", "landlord"]),
           "handover": _nullable("string", "start of the tenancy, YYYY-MM-DD"),
           "state": _nullable("string", "federal state code, e.g. BY, NW")}),
]

TOOL_NAMES = [t["name"] for t in TOOLS]
SEARCH_RESULTS = 6


@dataclass
class ToolContext:
    con: sqlite3.Connection  # read-only
    embedder: Embedder | None = None
    index: VectorIndex | None = None


class ToolError(ValueError):
    pass


def _search(ctx: ToolContext, query: str, mode: str) -> list[dict]:
    if mode == "vector" and ctx.embedder is None:
        mode = "fts"
    hits = retrieve.search(ctx.con, query, mode=mode, limit=SEARCH_RESULTS,
                           embedder=ctx.embedder, index=ctx.index)
    sections = {r[0]: r[1] for r in ctx.con.execute("SELECT chunk_id, section_label FROM chunks")}
    return [{"doc_id": h.doc_id, "page": h.page_no, "section": sections.get(h.chunk_id, ""),
             "text": h.text} for h in hits]


def _read_page(ctx: ToolContext, doc_id: str, page: int) -> dict:
    row = ctx.con.execute("SELECT text_raw, source FROM pages WHERE doc_id = ? AND page_no = ?",
                          (doc_id, page)).fetchone()
    if row is None:
        raise ToolError(f"no page {page} in document {doc_id}")
    return {"doc_id": doc_id, "page": page, "text_source": row[1], "text": row[0]}


def _get_field(ctx: ToolContext, doc_id: str, field: str, as_of: str | None) -> dict:
    doc = ctx.con.execute("SELECT doc_type FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    if doc is None:
        raise ToolError(f"unknown document {doc_id}")
    if doc[0] == "lease":
        when = None
        if as_of:
            when = parse_date(as_of)
            if when is None:
                raise ToolError(f"as_of must be YYYY-MM-DD, got {as_of!r}")
        current = contracts.state(ctx.con, doc_id, when)
        if field in current:
            return {"doc_id": doc_id, "field": field, "as_of": as_of or "latest",
                    **current[field]}
    term = contracts.terms_of(ctx.con, doc_id).get(field)
    if term is None or term["not_found"]:
        return {"doc_id": doc_id, "field": field, "status": "not_found",
                "value": None, "note": "The document has no such term."}
    return {"doc_id": doc_id, "field": field, **term}


def _calc(params: dict) -> dict:
    rule = params.pop("rule")
    used = {k: v for k, v in params.items() if v is not None}
    try:
        return deadlines.calculate(rule, used).as_dict()
    except ValidationError as exc:
        raise ToolError(f"invalid parameters for {rule}: "
                        + "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
                                    for e in exc.errors())) from exc


def execute(ctx: ToolContext, name: str, tool_input: dict) -> tuple[str, bool]:
    """Run one tool. Returns (JSON text, is_error)."""
    try:
        if name == "list_contracts":
            result = contracts.list_contracts(ctx.con)
        elif name == "search_documents":
            result = _search(ctx, str(tool_input["query"]), str(tool_input.get("mode") or "vector"))
        elif name == "read_page":
            result = _read_page(ctx, str(tool_input["doc_id"]), int(tool_input["page"]))
        elif name == "get_field":
            result = _get_field(ctx, str(tool_input["doc_id"]), str(tool_input["field"]),
                                tool_input.get("as_of"))
        elif name == "calc_deadline":
            result = _calc(dict(tool_input))
        else:
            raise ToolError(f"unknown tool {name!r}")
    except (ToolError, ValueError, KeyError, TypeError) as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False), True
    return json.dumps(result, ensure_ascii=False, default=_default), False


def _default(value):
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"not serializable: {type(value).__name__}")
