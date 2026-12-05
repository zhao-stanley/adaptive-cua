"""Dollar cost of model usage, shared by the agent's spending cap and the eval metrics."""

# gpt-6-astra standard tier, USD per 1M tokens. Cached input is billed instead of, not on top of, input.
PRICES_PER_MILLION = {"input": 10.0, "cached_input": 1.0, "output": 50.0}


def token_cost(input_tokens: int, cached_tokens: int, output_tokens: int) -> float:
    """
    Price a token count at the standard rates.

    Params:
        input_tokens: All input tokens, including cached ones.
        cached_tokens: The part of input_tokens served from the prompt cache.
        output_tokens: Output tokens, including reasoning tokens.

    Returns:
        Cost in US dollars.
    """
    uncached = input_tokens - cached_tokens
    dollars = uncached * PRICES_PER_MILLION["input"]
    dollars += cached_tokens * PRICES_PER_MILLION["cached_input"]
    dollars += output_tokens * PRICES_PER_MILLION["output"]
    return dollars / 1_000_000


def usage_cost(usage: dict) -> float:
    """
    Price one Responses API usage report.

    Params:
        usage: The response's "usage" dict; missing fields count as zero.

    Returns:
        Cost in US dollars.
    """
    input_tokens = usage.get("input_tokens", 0)
    cached_tokens = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
    output_tokens = usage.get("output_tokens", 0)
    return token_cost(input_tokens, cached_tokens, output_tokens)
