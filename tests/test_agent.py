"""The agent without the API: a scripted model calls the real tools on a database filled
by the extraction oracle. Checks the loop, the tools, the read-only guarantee and the
final-answer rules."""

import json
import sqlite3
from pathlib import Path

import pytest
from test_extract_oracle import OracleTransport

from eval import agent_suite
from lease_desk import agent, contracts, store, tools
from lease_desk.embed import FakeEmbedder
from lease_desk.llm import LLM, Budget, CostLedger

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("agentdb")
    setup = LLM(mode="live", recordings=tmp / "rec", ledger=CostLedger(tmp / "l.jsonl"),
                budget=Budget(1.0, 1.0), transport=OracleTransport(), run_id="setup")
    path = tmp / "agent.db"
    agent_suite.build_db(path, setup, "claude-haiku-5-5", FakeEmbedder())
    return path


@pytest.fixture
def ctx(db):
    con = store.connect(db, read_only=True)
    yield tools.ToolContext(con, FakeEmbedder(), None)
    con.close()


def tool_use(call_id, name, tool_input):
    return {"type": "tool_use", "id": call_id, "name": name, "input": tool_input}


def final(**answer):
    base = {"answerable": True, "value": None, "answer": "", "citations": [],
            "document_contains_instructions": False}
    return {"type": "text", "text": json.dumps({**base, **answer})}


class Scripted:
    """Returns one scripted response per round; round = number of assistant turns so far."""

    def __init__(self, turns):
        self.turns, self.seen = turns, []

    def send(self, request):
        round_no = sum(1 for m in request.messages if m["role"] == "assistant")
        self.seen.append(request.messages)
        blocks = self.turns[min(round_no, len(self.turns) - 1)]
        stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
        text = "".join(b.get("text", "") for b in blocks if b["type"] == "text")
        return {"model": request.model, "stop_reason": stop, "text": text, "content": blocks,
                "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read": 0,
                          "cache_write": 0}}


def run_script(tmp_path, ctx, turns, question="Frage"):
    llm = LLM(mode="live", recordings=tmp_path / "rec", ledger=CostLedger(tmp_path / "l.jsonl"),
              budget=Budget(1.0, 1.0), transport=Scripted(turns), run_id="t")
    return agent.run(ctx, question, llm, "claude-haiku-5-5", label="T")


OPTION_QUOTE = "ist das Mietverhältnis fest abgeschlossen bis zum 31.03.2029"


def test_option_deadline_via_get_field_and_calculator(tmp_path, ctx):
    turns = [
        [tool_use("t1", "get_field", {"doc_id": "D01", "field": "term_end", "as_of": None})],
        [tool_use("t2", "calc_deadline", {
            "rule": "option_exercise", "term_end": "2029-03-31", "months_before": 9,
            **{k: None for k in ("end", "months", "receipt", "notice_to", "renewal_years",
                                 "not_before", "party", "handover", "state")}})],
        [final(value="2028-06-30", answer="Bis zum 30.06.2028.",
               citations=[{"doc_id": "D02", "page": 1, "quote": OPTION_QUOTE}])],
    ]
    result = run_script(tmp_path, ctx, turns)
    first = json.loads(result.steps[0].result_preview)
    assert (first["value"], first["source_doc"]) == ("2029-03-31", "D02")
    assert result.answerable and result.value == "2028-06-30" and result.reason == ""
    assert result.rounds == 3 and [s.tool for s in result.steps] == ["get_field",
                                                                       "calc_deadline"]


def test_a_date_the_model_made_up_is_not_accepted(tmp_path, ctx):
    turns = [[final(value="2028-07-01", answer="Bis zum 01.07.2028.",
                    citations=[{"doc_id": "D02", "page": 1, "quote": OPTION_QUOTE}])]]
    result = run_script(tmp_path, ctx, turns)
    assert not result.answerable and result.reason == "date_not_from_tool"


def test_answer_without_verified_citation_becomes_abstention(tmp_path, ctx):
    turns = [[final(value="4920.30", citations=[{"doc_id": "D02", "page": 1,
                                                 "quote": "Die Miete beträgt viertausend Euro."}])]]
    result = run_script(tmp_path, ctx, turns)
    assert not result.answerable and result.reason == "no_verified_citation"


def test_tool_errors_go_back_to_the_model(tmp_path, ctx):
    turns = [
        [tool_use("t1", "calc_deadline", {"rule": "option_exercise", "term_end": "31.03.2029"})],
        [final(answerable=False, answer="Nicht berechenbar.")],
    ]
    llm_turns = Scripted(turns)
    llm = LLM(mode="live", recordings=tmp_path / "rec", ledger=CostLedger(tmp_path / "l.jsonl"),
              budget=Budget(1.0, 1.0), transport=llm_turns, run_id="t")
    result = agent.run(ctx, "Frage", llm, "claude-haiku-5-5", label="T")
    assert result.steps[0].is_error
    sent_back = llm_turns.seen[1][-1]["content"][0]
    assert sent_back["type"] == "tool_result" and sent_back["is_error"] is True


def test_loop_stops_after_max_rounds(tmp_path, ctx):
    turns = [[tool_use("t1", "list_contracts", {})]]
    llm = LLM(mode="live", recordings=tmp_path / "rec", ledger=CostLedger(tmp_path / "l.jsonl"),
              budget=Budget(1.0, 1.0), transport=Scripted(turns), run_id="t")
    with pytest.raises(agent.MaxRounds):
        agent.run(ctx, "Frage", llm, "claude-haiku-5-5", label="T", max_rounds=3)


def test_tools_cannot_write(ctx):
    with pytest.raises(sqlite3.OperationalError):
        ctx.con.execute("DELETE FROM terms")
    source = (ROOT / "lease_desk" / "tools.py").read_text(encoding="utf-8").upper()
    assert not any(word in source for word in ("INSERT ", "UPDATE ", "DELETE ", "DROP "))


def test_contract_state_through_the_tools(ctx):
    rent = json.loads(tools.execute(ctx, "get_field", {"doc_id": "D04", "field":
                                                       "rent_net_monthly", "as_of": None})[0])
    assert (rent["value"], rent["source_doc"]) == ("2918.40", "D10")
    before = json.loads(tools.execute(ctx, "get_field", {"doc_id": "D04", "field":
                                                         "rent_net_monthly",
                                                         "as_of": "2023-12-31"})[0])
    assert (before["value"], before["source_doc"]) == ("2560.00", "D04")


def test_list_contracts_links_amendments(ctx):
    listing = {c["doc_id"]: c for c in contracts.list_contracts(ctx.con)}
    assert listing["D02"]["refers_to"] == "D01" and listing["D10"]["refers_to"] == "D04"
    assert listing["D12"]["tenant"] == "Kontor Nordlicht Beratung GmbH"


def test_search_and_read_page(ctx):
    hits = json.loads(tools.execute(ctx, "search_documents", {"query": "Barkaution Halle",
                                                              "mode": "fts"})[0])
    assert hits and {"doc_id", "page", "section", "text"} <= set(hits[0])
    _, is_error = tools.execute(ctx, "read_page", {"doc_id": "D99", "page": 1})
    assert is_error


def test_tool_schemas_are_strict():
    for tool in tools.TOOLS:
        schema = tool["input_schema"]
        assert tool["strict"] is True and schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
