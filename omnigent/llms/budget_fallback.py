"""Model-budget fallback for an LLM policy client.

A budget failure is a property of the account, not of one call: the same spent
model fails every call that uses it. The tracker remembers spent models for a
cooldown window so later calls skip them without a round trip, and reports that
every model is spent once per window.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass

import httpx

from omnigent.llms.errors import PermanentLLMError, RetryableLLMError

_BUDGET_EXHAUSTED_FRAGMENTS = (
    "has reached its limit",
    "rate limit is set to 0",
)
# Claude Code's retry row can cut that message to the pane width, e.g.
# '403 Budget "example" (00000000-…', before any fragment above. A narrow pane
# cuts it to its 10-column minimum, leaving only '403 Budge…' or '403 Budget …'.
_CLAUDE_BUDGET_REJECTION = re.compile(r'\b403 (?:Budget "|Budge(?:t ?)?…)')


def is_budget_exhausted_error(message: str) -> bool:
    """Return whether a gateway error message says the model's budget is spent."""
    lowered = message.lower()
    return any(fragment in lowered for fragment in _BUDGET_EXHAUSTED_FRAGMENTS) or (
        _CLAUDE_BUDGET_REJECTION.search(message) is not None
    )


def is_budget_exhausted_llm_error(exc: BaseException) -> bool:
    """Return whether *exc* is a provider HTTP 403 that reports a spent budget.

    Reads only structured fields: the status code and body of an LLM error or an
    ``httpx.HTTPStatusError``. Any other exception is not inspected, so an
    unrelated message that happens to contain budget wording never switches models.
    """
    if isinstance(exc, (PermanentLLMError, RetryableLLMError)):
        detail = exc.detail
        if detail is None or detail.status_code != 403:
            return False
        return is_budget_exhausted_error(detail.response_body or str(exc))
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code != 403:
            return False
        try:
            body = exc.response.text
        except httpx.ResponseNotRead:
            return False
        return is_budget_exhausted_error(body)
    return False


@dataclass(frozen=True)
class ModelSwitch:
    """Continue the work on ``model``, which still has budget."""

    model: str


@dataclass(frozen=True)
class BudgetExhaustedNotice:
    """Every model in the chain is spent. Logged once per exhaustion window."""

    exhausted_models: tuple[str, ...]
    message: str


class ModelBudgetFallback:
    """Tracks which models in a chain (primary first, then fallbacks) are out of budget.

    A spent model is skipped until ``cooldown_seconds`` pass, so a recovered budget
    becomes usable again without a restart. The exhaustion notice is returned once
    while every model is spent, and again only after a model becomes usable.
    """

    def __init__(
        self,
        primary_model: str,
        fallback_models: tuple[str, ...] = (),
        *,
        cooldown_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not primary_model:
            raise ValueError("primary_model must be a non-empty model name")
        if cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be non-negative")
        # Dedupe while keeping order: a fallback that repeats the primary adds nothing.
        self._chain: tuple[str, ...] = tuple(dict.fromkeys((primary_model, *fallback_models)))
        self._cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._exhausted_at: dict[str, float] = {}
        self._notified = False

    @property
    def chain(self) -> tuple[str, ...]:
        return self._chain

    def mark_exhausted(self, model: str) -> None:
        """Record that ``model`` reported a spent budget just now."""
        if model not in self._chain:
            raise ValueError(f"{model!r} is not in this model chain")
        self._exhausted_at[model] = self._clock()

    def next_model(
        self, attempted: Collection[str] = ()
    ) -> ModelSwitch | BudgetExhaustedNotice | None:
        """Return where the work goes next, skipping spent models and ``attempted`` ones.

        Returns a ``ModelSwitch`` to the first chain entry that is neither spent nor
        in ``attempted``. When every chain entry is spent, returns a single
        ``BudgetExhaustedNotice``, then ``None`` until a model becomes usable again.
        ``None`` also means the remaining usable models were already attempted.
        """
        self._expire()
        if len(self._exhausted_at) < len(self._chain):
            # A usable model exists, so a later full exhaustion is a new notice.
            self._notified = False
            for model in self._chain:
                if model not in self._exhausted_at and model not in attempted:
                    return ModelSwitch(model=model)
            return None
        if self._notified:
            return None
        self._notified = True
        names = ", ".join(self._chain)
        return BudgetExhaustedNotice(
            exhausted_models=self._chain,
            message=(
                f"The model budget is used up for {names}, so this work has stopped. "
                "Switch models, or ask whoever manages the budget to raise it."
            ),
        )

    def _expire(self) -> None:
        now = self._clock()
        expired = [
            model
            for model, marked_at in self._exhausted_at.items()
            if now - marked_at >= self._cooldown_seconds
        ]
        for model in expired:
            del self._exhausted_at[model]
