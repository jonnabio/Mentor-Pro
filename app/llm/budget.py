"""Per-set limits and shared, pre-send reservations in the usage ledger (ADR-012)."""

from __future__ import annotations

import threading
from typing import Any, Protocol

from app.llm.settings import LlmSettings


class UsageView(Protocol):
    def reserve(self, record: dict[str, Any], settings: LlmSettings, grant: Any = None) -> str | None: ...


class BudgetGate:
    def __init__(self, store: UsageView, settings: LlmSettings, max_calls: int | None = None):
        self.store, self.settings, self.max_calls = store, settings, max_calls
        self._lock = threading.Lock()
        self.sent = 0                 # calls reserved through this gate (the per-set count)
        self.refusal: str | None = None
        # T067: when set, a generation attempt starts only if the per-set cap still covers this many calls, so a
        # question is never generated and then left unchecked (solve or review blocked by the cap).
        self.attempt_calls = 0
        self._short = False

    def acquire(self, record: dict[str, Any], grant: Any = None) -> bool:
        """The ledger commits before HTTP. Ambiguous calls consume one request for the UTC day."""
        with self._lock:
            if self.max_calls is not None and self.sent >= self.max_calls:
                return self._refuse("set call limit reached")
            reason = self.store.reserve(record, self.settings, grant)
            if reason:
                return self._refuse(reason)
            self.sent += 1
            return True

    def covers_attempt(self) -> bool:
        """T067: False (set limit reached) when `attempt_calls` is set and the per-set cap cannot cover it."""
        with self._lock:
            if (self.attempt_calls and self.max_calls is not None
                    and self.max_calls - self.sent < self.attempt_calls):
                self._short = True
                self.refusal = "set call limit reached"
                return False
            return True

    @property
    def set_limit_hit(self) -> bool:
        return self._short or (self.max_calls is not None and self.sent >= self.max_calls)

    def _refuse(self, reason: str) -> bool:
        self.refusal = reason
        return False
