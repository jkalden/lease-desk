"""The only module that talks to the Anthropic API.

Every call goes through LLM.call(), which
  - checks the budget before sending (worst case: the full max_tokens is used),
  - in "replay" mode reads a recorded response instead of calling the API,
  - in "record" mode calls the API and saves the response,
  - refuses results from a model other than the one requested,
  - treats refusals and truncated output as errors, never as answers,
  - writes the cost of every live call to the cost ledger.

Requests are identified by a hash over everything that influences the answer
(model, prompt, document bytes, schema, effort, max_tokens). Change any of it and
a recorded answer no longer matches, so a replay never pretends to be a new result.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from lease_desk.pricing import PRICES, cost_usd

DEFAULT_MAX_TOKENS = 16000
TOKENS_PER_PDF_PAGE = 1600  # rough upper estimate for budget checks only


class LLMError(RuntimeError):
    kind = "llm_error"


class Refused(LLMError):
    kind = "refusal"


class Truncated(LLMError):
    kind = "truncated"


class ModelMismatch(LLMError):
    kind = "served_model_mismatch"


class BudgetExceeded(LLMError):
    kind = "budget"


class ReplayMissing(LLMError):
    kind = "replay_missing"


class SchemaViolation(LLMError):
    kind = "schema"


@dataclass(frozen=True)
class Request:
    purpose: str  # extract | ocr | ask | agent
    model: str
    system: str
    content: list[dict]  # user content blocks: text and document blocks
    schema: dict | None = None  # JSON schema for structured output
    max_tokens: int = DEFAULT_MAX_TOKENS
    effort: str = "medium"
    label: str = ""  # e.g. the document id; not sent, only for logs and the ledger
    # Multi-turn (agent): full message list instead of `content`, plus tool definitions.
    messages: list[dict] | None = None
    tools: list[dict] | None = None
    cache: bool = False  # automatic prompt caching of the growing conversation prefix

    def api_messages(self) -> list[dict]:
        if self.messages is not None:
            return self.messages
        content = [{k: v for k, v in b.items() if not k.startswith("_")} for b in self.content]
        return [{"role": "user", "content": content}]

    def fingerprint(self) -> str:
        def stable(block: dict) -> dict:
            source = block.get("source") or {}
            if source.get("type") == "base64":
                digest = hashlib.sha256(base64.b64decode(source["data"])).hexdigest()
                return {**block, "source": {**source, "data": f"sha256:{digest}"}}
            return block

        payload = {
            "model": self.model, "system": self.system, "schema": self.schema,
            "content": [stable(b) for b in self.content], "max_tokens": self.max_tokens,
            "effort": self.effort,
        }
        # Only present when used, so fingerprints of earlier single-turn recordings stay valid.
        for key in ("messages", "tools"):
            if getattr(self, key) is not None:
                payload[key] = getattr(self, key)
        if self.cache:
            payload["cache"] = True
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def estimated_input_tokens(self) -> int:
        chars = len(self.system) + len(json.dumps(self.schema or {}))
        chars += len(json.dumps(self.messages or [], ensure_ascii=False))
        chars += len(json.dumps(self.tools or []))
        pages = 0
        for block in self.content:
            if block.get("type") == "text":
                chars += len(block["text"])
            elif block.get("type") == "document":
                pages += block.get("_pages", 1)
        return chars // 3 + pages * TOKENS_PER_PDF_PAGE


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0


@dataclass
class Result:
    purpose: str
    label: str
    model_requested: str
    model_served: str
    stop_reason: str
    text: str
    usage: Usage
    cost_usd: float
    latency_ms: int
    fingerprint: str
    replayed: bool
    request_id: str = ""
    content: list[dict] = field(default_factory=list)  # all blocks, to send back unchanged

    def tool_uses(self) -> list[dict]:
        return [b for b in self.content if b.get("type") == "tool_use"]


class Transport(Protocol):
    def send(self, request: Request) -> dict: ...


class AnthropicTransport:
    """Messages API with structured output. Thinking is left at the model default."""

    def __init__(self, api_key: str | None = None, timeout: float = 600.0,
                 max_retries: int = 2) -> None:
        import anthropic

        from lease_desk.secrets import require_secret

        self.client = anthropic.Anthropic(
            api_key=api_key or require_secret("ANTHROPIC_API_KEY"),
            timeout=timeout, max_retries=max_retries,
        )

    def send(self, request: Request) -> dict:
        output_config: dict[str, Any] = {"effort": request.effort}
        if request.schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.schema}
        extra: dict[str, Any] = {}
        if request.tools:
            extra["tools"] = request.tools
        if request.cache:
            extra["cache_control"] = {"type": "ephemeral"}
        response = self.client.messages.create(
            model=request.model,
            max_tokens=request.max_tokens,
            system=request.system,
            messages=request.api_messages(),
            output_config=output_config,
            **extra,
        )
        usage = response.usage
        return {
            "model": response.model,
            "stop_reason": response.stop_reason,
            "text": "".join(b.text for b in response.content if b.type == "text"),
            # Every block, thinking included, goes back unchanged in the next turn.
            "content": [b.model_dump(exclude_none=True) for b in response.content],
            "usage": {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_read": usage.cache_read_input_tokens or 0,
                "cache_write": usage.cache_creation_input_tokens or 0,
            },
            "request_id": getattr(response, "_request_id", "") or "",
        }


class CostLedger:
    """Append-only JSONL file with the cost of every live call."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def total(self) -> float:
        if not self.path.exists():
            return 0.0
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return sum(json.loads(line)["cost_usd"] for line in lines if line.strip())

    def add(self, run_id: str, result: Result) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "run_id": run_id,
            "purpose": result.purpose, "label": result.label, "model": result.model_served,
            **asdict(result.usage), "cost_usd": round(result.cost_usd, 6),
        }
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


@dataclass
class Budget:
    max_run_usd: float
    max_total_usd: float
    spent_run: float = field(default=0.0)

    def projected(self, request: Request) -> float:
        if request.model not in PRICES:
            raise BudgetExceeded(f"no price known for {request.model}")
        return cost_usd(request.model, request.estimated_input_tokens(), request.max_tokens)

    def check(self, request: Request, ledger: CostLedger) -> None:
        worst = self.projected(request)
        if self.spent_run + worst > self.max_run_usd:
            raise BudgetExceeded(
                f"run budget {self.max_run_usd:.2f} USD would be exceeded "
                f"(spent {self.spent_run:.4f}, next call up to {worst:.4f})")
        total = ledger.total()
        if total + worst > self.max_total_usd:
            raise BudgetExceeded(
                f"total budget {self.max_total_usd:.2f} USD would be exceeded "
                f"(ledger {total:.4f}, next call up to {worst:.4f})")


class LLM:
    def __init__(self, *, mode: str, recordings: Path, ledger: CostLedger, budget: Budget,
                 transport: Transport | None = None, run_id: str = "") -> None:
        if mode not in {"live", "record", "replay"}:
            raise ValueError(f"unknown mode {mode!r}")
        if mode != "replay" and transport is None:
            raise ValueError(f"mode {mode!r} needs a transport")
        self.mode, self.recordings, self.ledger = mode, Path(recordings), ledger
        self.budget, self.transport, self.run_id = budget, transport, run_id
        self.results: list[Result] = []

    def _path(self, request: Request, fingerprint: str) -> Path:
        return self.recordings / request.purpose / f"{fingerprint}.json"

    def call(self, request: Request) -> Result:
        """replay: recordings only. record: a recording if one exists, else call the API and
        save the answer, so every suite sees the same answer to the same request (one
        transcription of a scanned page, not one per suite). live: always call, save nothing."""
        fingerprint = request.fingerprint()
        path = self._path(request, fingerprint)
        if self.mode == "replay" or (self.mode == "record" and path.exists()):
            if not path.exists():
                raise ReplayMissing(f"no recording for {request.purpose} {request.label}")
            raw = json.loads(path.read_text(encoding="utf-8"))["response"]
            latency, replayed = raw.get("latency_ms", 0), True
        else:
            self.budget.check(request, self.ledger)
            started = time.perf_counter()
            raw = self.transport.send(request)
            latency, replayed = int((time.perf_counter() - started) * 1000), False
            raw["latency_ms"] = latency

        usage = Usage(**raw["usage"])
        result = Result(
            purpose=request.purpose, label=request.label, model_requested=request.model,
            model_served=raw["model"], stop_reason=raw["stop_reason"], text=raw["text"],
            usage=usage, latency_ms=latency, fingerprint=fingerprint, replayed=replayed,
            cost_usd=cost_usd(raw["model"], usage.input_tokens, usage.output_tokens,
                              usage.cache_write, usage.cache_read)
            if raw["model"] in PRICES else 0.0,
            request_id=raw.get("request_id", ""),
            content=raw.get("content") or [{"type": "text", "text": raw["text"]}],
        )
        if not replayed:
            self.budget.spent_run += result.cost_usd
            self.ledger.add(self.run_id, result)
            if self.mode == "record":
                path.parent.mkdir(parents=True, exist_ok=True)
                record = {"purpose": request.purpose, "label": request.label,
                          "model": request.model, "fingerprint": fingerprint, "response": raw}
                path.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n",
                                encoding="utf-8", newline="\n")
        self.results.append(result)

        if result.model_served != request.model:
            raise ModelMismatch(f"asked for {request.model}, answered by {result.model_served}")
        if result.stop_reason == "refusal":
            raise Refused(f"{request.purpose} {request.label}: the model declined")
        if result.stop_reason == "max_tokens":
            raise Truncated(f"{request.purpose} {request.label}: output hit max_tokens")
        return result

    def structured(self, request: Request, model: type[BaseModel]) -> tuple[Any, Result]:
        result = self.call(request)
        try:
            return model.model_validate_json(result.text), result
        except ValidationError as exc:
            raise SchemaViolation(f"{request.purpose} {request.label}: {exc.error_count()} "
                                  "schema errors") from exc
