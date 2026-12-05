"""Configuration for one browser-agent task."""

import math
from dataclasses import dataclass
from pathlib import Path


class ConfigurationError(ValueError):
    pass


# adaptive: the representation layer. full: the same compact structure plus a screenshot every step.
# The rest are the fixed baselines of report section 4.1: screenshot only, accessibility tree only,
# raw DOM only, and combined (raw DOM, accessibility tree and screenshot every step).
OBSERVATION_MODES = ("adaptive", "full", "screenshot", "ax_tree", "dom", "combined")
REASONING_EFFORTS = ("low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class AgentConfig:
    """Edit these defaults to change the model and agent limits. Only OPENAI_API_KEY comes from the environment."""

    model: str = "gpt-6-astra"
    reasoning_effort: str = "medium"
    max_steps: int = 50
    max_seconds: float = 600
    # Runaway guard on dollar spend (src/agent/pricing.py); steps and time are the task budget.
    max_cost_usd: float = 5.0
    max_output_tokens: int = 4096
    api_timeout: float = 60
    trace_dir: Path = Path("runs")
    observation_mode: str = "adaptive"
    full_refresh_interval: int = 12
    # Live pages are 10k+ tokens each, and each compaction resends history uncached and resets the prompt cache.
    compact_after_tokens: int = 200_000
    # When set, ask_user is answered with this text and the task continues; evals have no one to ask.
    ask_user_reply: str | None = None

    def __post_init__(self):
        if type(self.compact_after_tokens) is not int or self.compact_after_tokens < 0:
            raise ConfigurationError("compact_after_tokens must be a nonnegative integer (0 disables compaction).")
        if self.reasoning_effort not in REASONING_EFFORTS:
            raise ConfigurationError(f"reasoning_effort must be one of {', '.join(REASONING_EFFORTS)}.")
        if self.observation_mode not in OBSERVATION_MODES:
            raise ConfigurationError(f"observation_mode must be one of {', '.join(OBSERVATION_MODES)}.")
        if type(self.full_refresh_interval) is not int or self.full_refresh_interval < 0:
            raise ConfigurationError("full_refresh_interval must be a nonnegative integer (0 disables refreshes).")
        if not self.model.strip():
            raise ConfigurationError("model must be a non-empty model ID (image input and function calling required).")
        for name in ("max_steps", "max_output_tokens"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ConfigurationError(f"{name} must be a positive integer.")
        for name in ("max_seconds", "api_timeout", "max_cost_usd"):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ConfigurationError(f"{name} must be positive and finite.")
