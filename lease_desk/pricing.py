"""Token prices in USD per million tokens, checked against
https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-01.

Costs are computed from the usage the API reports and the model that actually
answered. Haiku 5.5 prices apply to prompts up to 100,000 tokens; lease-desk
prompts stay far below that.
"""

from __future__ import annotations

from dataclasses import dataclass

CHECKED_ON = "2026-12-01"


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_write_5m: float
    cache_read: float


PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_write_5m=5.00, cache_read=0.20),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_write_5m=2.50, cache_read=0.10),
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_write_5m=0.125, cache_read=0.01),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int,
             cache_write: int = 0, cache_read: int = 0) -> float:
    price = PRICES[model]
    return (
        input_tokens * price.input
        + output_tokens * price.output
        + cache_write * price.cache_write_5m
        + cache_read * price.cache_read
    ) / 1_000_000
