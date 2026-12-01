"""The model layer, with a fake transport. No network, no API key."""

import base64

import pytest
from pydantic import BaseModel

from lease_desk.llm import (
    LLM,
    Budget,
    BudgetExceeded,
    CostLedger,
    ModelMismatch,
    Refused,
    ReplayMissing,
    Request,
    SchemaViolation,
    Truncated,
)


class Answer(BaseModel):
    value: str


class FakeTransport:
    def __init__(self, text='{"value": "ok"}', model=None, stop_reason="end_turn"):
        self.text, self.model, self.stop_reason, self.calls = text, model, stop_reason, 0

    def send(self, request):
        self.calls += 1
        return {"model": self.model or request.model, "stop_reason": self.stop_reason,
                "text": self.text, "request_id": "req_test",
                "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read": 0,
                          "cache_write": 0}}


def request(**overrides):
    base = {"purpose": "extract", "model": "claude-haiku-5-5", "system": "sys",
            "content": [{"type": "text", "text": "hello"}], "label": "D01", "max_tokens": 1000}
    return Request(**{**base, **overrides})


def make(tmp_path, mode="record", transport=None, max_run=1.0, max_total=5.0):
    return LLM(mode=mode, recordings=tmp_path / "rec", ledger=CostLedger(tmp_path / "ledger.jsonl"),
               budget=Budget(max_run, max_total), transport=transport, run_id="t")


def test_record_then_replay_without_network(tmp_path):
    transport = FakeTransport()
    parsed, result = make(tmp_path, transport=transport).structured(request(), Answer)
    assert parsed.value == "ok" and not result.replayed and transport.calls == 1
    assert result.cost_usd == pytest.approx((1000 * 0.10 + 200 * 0.50) / 1_000_000)

    parsed, result = make(tmp_path, mode="replay").structured(request(), Answer)
    assert parsed.value == "ok" and result.replayed
    assert CostLedger(tmp_path / "ledger.jsonl").total() == pytest.approx(0.0002)


def test_record_reuses_an_existing_recording(tmp_path):
    first = FakeTransport(text='{"value": "first"}')
    make(tmp_path, transport=first).call(request())
    second = FakeTransport(text='{"value": "second"}')
    parsed, result = make(tmp_path, transport=second).structured(request(), Answer)
    assert parsed.value == "first" and result.replayed and second.calls == 0


def test_live_calls_every_time_and_saves_nothing(tmp_path):
    transport = FakeTransport()
    llm = make(tmp_path, mode="live", transport=transport)
    llm.call(request())
    llm.call(request())
    assert transport.calls == 2 and not (tmp_path / "rec").exists()


def test_any_change_to_the_request_misses_the_recording(tmp_path):
    make(tmp_path, transport=FakeTransport()).call(request())
    with pytest.raises(ReplayMissing):
        make(tmp_path, mode="replay").call(request(system="other system prompt"))


def test_fingerprint_hashes_document_bytes():
    def doc(data):
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                               "data": base64.b64encode(data).decode()}}

    a = request(content=[doc(b"%PDF one")]).fingerprint()
    b = request(content=[doc(b"%PDF two")]).fingerprint()
    assert a != b


def test_other_served_model_is_refused(tmp_path):
    llm = make(tmp_path, transport=FakeTransport(model="claude-sonnet-5-5"))
    with pytest.raises(ModelMismatch):
        llm.call(request())


@pytest.mark.parametrize(("stop", "error"), [("refusal", Refused), ("max_tokens", Truncated)])
def test_refusal_and_truncation_are_errors(tmp_path, stop, error):
    with pytest.raises(error):
        make(tmp_path, transport=FakeTransport(stop_reason=stop)).call(request())


def test_invalid_json_is_a_schema_error(tmp_path):
    with pytest.raises(SchemaViolation):
        make(tmp_path, transport=FakeTransport(text="not json")).structured(request(), Answer)


def test_budget_is_checked_before_sending(tmp_path):
    transport = FakeTransport()
    llm = make(tmp_path, transport=transport, max_run=0.0001)
    with pytest.raises(BudgetExceeded):
        llm.call(request(model="claude-opus-5-5", max_tokens=16000))
    assert transport.calls == 0


def test_total_budget_uses_the_ledger(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text('{"cost_usd": 4.99}\n', encoding="utf-8")
    llm = make(tmp_path, transport=FakeTransport(), max_run=10.0, max_total=5.0)
    with pytest.raises(BudgetExceeded, match="total"):
        llm.call(request(model="claude-opus-5-5", max_tokens=16000))


def test_replay_needs_no_transport_and_never_writes_the_ledger(tmp_path):
    make(tmp_path, transport=FakeTransport()).call(request())
    before = (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")
    make(tmp_path, mode="replay").call(request())
    assert (tmp_path / "ledger.jsonl").read_text(encoding="utf-8") == before
