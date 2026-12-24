"""OpenRouter settings from the environment or the git-ignored `.env` (ADR-009).

The API key is server-side only: never logged, never returned by any endpoint,
and excluded from `repr`.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from pathlib import Path

from app.llm import paid_policy

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class LlmConfigurationError(RuntimeError):
    """Raised when required LLM configuration is missing or invalid."""


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip()
    return values


def _bool(value: str) -> bool:
    if value.lower() in ("1", "true", "yes", "on"):
        return True
    if value.lower() in ("", "0", "false", "no", "off"):
        return False
    raise LlmConfigurationError(f"not a boolean: {value!r}")


# Generation output limit (T011, restored to 4000 in T012: 6000 gave no measured gain, more latency).
GENERATION_MAX_TOKENS_DEFAULT = 4000
GENERATION_MAX_TOKENS_MIN = 1000
GENERATION_MAX_TOKENS_MAX = 16000
# T012: models never used for question generation (still used for blind solve and review).
GENERATION_EXCLUDED_DEFAULT = "nvidia/nemotron-3.5-super-vl:free"
# OpenRouter unified `reasoning.effort` values accepted for generation; "" sends nothing.
REASONING_EFFORTS = ("", "minimal", "low", "medium", "high")


@dataclass(frozen=True)
class LlmSettings:
    api_key: str = field(repr=False)
    base_url: str = DEFAULT_BASE_URL
    free_models: tuple[str, ...] = ()       # ordered preference; empty = auto-select discovered free models
    paid_model: str | None = None
    allow_paid: bool = False
    timeout_s: float = 60.0
    max_retries: int = 2                    # retries per model on 429 / 5xx / timeout
    max_tokens: int = 1024
    generation_max_tokens: int = GENERATION_MAX_TOKENS_DEFAULT  # question generation only (ADR-010)
    generation_excluded_models: tuple[str, ...] = (GENERATION_EXCLUDED_DEFAULT,)
    generation_reasoning_effort: str = ""   # optional; sent only to models that support `reasoning`
    # T031 (ADR-029): writing reviews only, ordered primary then qualified fallbacks; empty = free_models.
    writing_review_models: tuple[str, ...] = ()
    # T053: question generation only, ordered primary then fallbacks; empty = free_models (earlier behavior).
    question_generation_models: tuple[str, ...] = ()
    max_requests_per_day: int = 50
    # T064: seconds a free model is skipped after it stays rate limited (or longer, when Retry-After says so).
    rate_limit_cooldown_s: float = 300.0
    max_usd_per_day: float = 0.0
    # T055: ceiling an adult may approve for one paid operation; 0 = paid approval impossible (default).
    paid_max_usd_per_operation: float = 0.0
    # T055: optional administrator management key, read-only use for GET /credits; never logged or returned.
    management_key: str = field(default="", repr=False)
    app_title: str = "Mentor Pro"
    # Local qualification only. No environment default or global reasoning switch.
    question_reasoning_off: tuple[str, ...] = ()

    paid_policy: dict | None = field(default=None, repr=False)

    @property
    def paid_anchor(self) -> str | None:
        if self.paid_policy:
            return next((e["model"] for e in self.paid_policy["generation"] if e.get("qualification")), None)
        return self.paid_model

    @classmethod
    def load(cls, env_file: Path = REPO_ROOT / ".env") -> "LlmSettings":
        """Environment variables override `.env`; missing key -> LlmConfigurationError."""
        file_values = read_env_file(env_file)

        def get(name: str, default: str = "") -> str:
            return os.environ.get(name, file_values.get(name, default)).strip()

        api_key = get("OPENROUTER_API_KEY")
        if not api_key:
            raise LlmConfigurationError("OPENROUTER_API_KEY is not set (run scripts/dev/setup_secrets.py)")
        try:
            settings = cls(
                api_key=api_key,
                base_url=get("OPENROUTER_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
                free_models=tuple(m.strip() for m in get("OPENROUTER_FREE_MODELS").split(",") if m.strip()),
                paid_policy=paid_policy.parse(get("OPENROUTER_PAID_POLICY")),
                paid_model=get("OPENROUTER_PAID_MODEL") or None,
                allow_paid=_bool(get("OPENROUTER_ALLOW_PAID", "false")),
                timeout_s=float(get("OPENROUTER_TIMEOUT_S", "60")),
                max_retries=int(get("OPENROUTER_MAX_RETRIES", "2")),
                max_tokens=int(get("OPENROUTER_MAX_TOKENS", "1024")),
                generation_max_tokens=int(get("OPENROUTER_GENERATION_MAX_TOKENS", str(GENERATION_MAX_TOKENS_DEFAULT))),
                generation_excluded_models=tuple(
                    m.strip() for m in get("OPENROUTER_GENERATION_EXCLUDED_MODELS", GENERATION_EXCLUDED_DEFAULT)
                    .split(",") if m.strip()),
                generation_reasoning_effort=get("OPENROUTER_GENERATION_REASONING_EFFORT").lower(),
                writing_review_models=tuple(
                    m.strip() for m in get("OPENROUTER_WRITING_REVIEW_MODELS").split(",") if m.strip()),
                question_generation_models=tuple(
                    m.strip() for m in get("OPENROUTER_QUESTION_GENERATION_MODELS").split(",") if m.strip()),
                max_requests_per_day=int(get("OPENROUTER_MAX_REQUESTS_PER_DAY", "50")),
                rate_limit_cooldown_s=float(get("OPENROUTER_RATE_LIMIT_COOLDOWN_S", "300")),
                max_usd_per_day=float(get("OPENROUTER_MAX_USD_PER_DAY", "0")),
                paid_max_usd_per_operation=float(get("OPENROUTER_PAID_MAX_USD_PER_OPERATION", "0")),
                management_key=get("OPENROUTER_MANAGEMENT_KEY"),
            )
        except ValueError as exc:
            raise LlmConfigurationError(f"invalid OpenRouter setting: {exc}") from exc
        settings.validate()
        return settings

    def validate(self) -> None:
        if not self.base_url.startswith("https://"):
            raise LlmConfigurationError("OPENROUTER_BASE_URL must use https")
        if not 0 <= self.max_retries <= 5:
            raise LlmConfigurationError("OPENROUTER_MAX_RETRIES must be 0..5")
        if not all(map(math.isfinite, (self.max_usd_per_day, self.paid_max_usd_per_operation))):
            raise LlmConfigurationError("budget limits must be finite")
        if (self.timeout_s <= 0 or self.max_tokens <= 0 or self.max_requests_per_day < 0 or self.max_usd_per_day < 0
                or self.paid_max_usd_per_operation < 0 or not 0 <= self.rate_limit_cooldown_s <= 3600):
            raise LlmConfigurationError("timeouts, token and budget limits must be positive")
        if not GENERATION_MAX_TOKENS_MIN <= self.generation_max_tokens <= GENERATION_MAX_TOKENS_MAX:
            raise LlmConfigurationError(f"OPENROUTER_GENERATION_MAX_TOKENS must be "
                                        f"{GENERATION_MAX_TOKENS_MIN}..{GENERATION_MAX_TOKENS_MAX}")
        if self.generation_reasoning_effort not in REASONING_EFFORTS:
            raise LlmConfigurationError("OPENROUTER_GENERATION_REASONING_EFFORT must be empty, minimal, low, "
                                        "medium or high")
        if len(set(self.writing_review_models)) != len(self.writing_review_models):
            raise LlmConfigurationError("OPENROUTER_WRITING_REVIEW_MODELS lists a model twice")
        if len(set(self.question_generation_models)) != len(self.question_generation_models):
            raise LlmConfigurationError("OPENROUTER_QUESTION_GENERATION_MODELS lists a model twice")
        if set(self.question_generation_models) & set(self.generation_excluded_models):
            raise LlmConfigurationError("OPENROUTER_QUESTION_GENERATION_MODELS lists a model excluded from generation")
        if not set(self.question_reasoning_off).issubset(self.question_generation_models):
            raise LlmConfigurationError("reasoning overrides require explicit question generation models")
        if self.paid_policy is not None:
            try:
                paid_policy.validate(self.paid_policy)
            except ValueError as exc:
                raise LlmConfigurationError(str(exc)) from exc
        if self.allow_paid and not self.paid_anchor:
            raise LlmConfigurationError("OPENROUTER_ALLOW_PAID=true requires OPENROUTER_PAID_MODEL")
        if self.management_key and self.management_key == self.api_key:
            raise LlmConfigurationError("OPENROUTER_MANAGEMENT_KEY must be a separate key")
