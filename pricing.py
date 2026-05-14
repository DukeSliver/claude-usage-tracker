from __future__ import annotations

PRICING: dict[str, dict[str, float]] = {
    "claude-haiku-4-5": {"input": 1.00, "output": 5.00},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00},
    "claude-opus-4-7": {"input": 5.00, "output": 25.00},
    "default": {"input": 3.00, "output": 15.00},
}

CACHE_READ_MULT = 0.10
CACHE_WRITE_MULT = 1.25


def model_key(raw: str | None) -> str:
    if not raw:
        return "default"
    r = raw.lower()
    for key in PRICING:
        if key == "default":
            continue
        if key in r:
            return key
    # partial matches: haiku, sonnet, opus
    if "haiku" in r:
        return "claude-haiku-4-5"
    if "sonnet" in r:
        return "claude-sonnet-4-6"
    if "opus" in r:
        return "claude-opus-4-7"
    return "default"


def cost_for_tokens(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_creation_tokens: int = 0,
    cache_read_tokens: int = 0,
) -> float:
    rates = PRICING.get(model_key(model), PRICING["default"])
    input_rate = rates["input"] / 1_000_000
    output_rate = rates["output"] / 1_000_000
    cache_write_rate = input_rate * CACHE_WRITE_MULT
    cache_read_rate = input_rate * CACHE_READ_MULT

    return (
        input_tokens * input_rate
        + output_tokens * output_rate
        + cache_creation_tokens * cache_write_rate
        + cache_read_tokens * cache_read_rate
    )
