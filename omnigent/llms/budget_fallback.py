"""Model-budget fallback for an LLM policy client.

A budget failure is a property of the account, not of one call: the same spent
model fails every call that uses it. The tracker remembers spent models for a
cooldown window so later calls skip them without a round trip, and reports that
every model is spent once per window.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

import httpx

from omnigent.llms.errors import PermanentLLMError, RetryableLLMError

# The AI gateway denies a spent budget with HTTP 403 and this ``error_code``.
GATEWAY_PERMISSION_DENIED = "PERMISSION_DENIED"
_BUDGET_DENIAL_STATUS = 403
# The gateway reuses PERMISSION_DENIED for unrelated denials (IP access lists,
# missing grants) and carries no budget-specific code or field, so its message
# template is the only discriminator it exposes. Anchored at the start of the
# structured ``message`` field; never applied to free-form text.
_GATEWAY_BUDGET_DENIAL_MESSAGE = re.compile(
    r'^(?:Budget ".*?"(?: \([0-9a-fA-F-]+\))? has reached its limit\b'
    r"|rate limit is set to 0\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GatewayError:
    """A gateway/provider rejection read from its HTTP status and JSON error body.

    :param status_code: HTTP status of the rejection, e.g. ``403``.
    :param error_code: The body's ``error_code`` (or nested ``error.code``),
        e.g. ``"PERMISSION_DENIED"``.
    :param message: The body's structured ``message`` field.
    """

    status_code: int
    error_code: str | None
    message: str


def gateway_error_from_body(status_code: int, body: object) -> GatewayError | None:
    """Parse a rejection whose body is exactly one JSON error envelope.

    Accepts ``{"error_code": ..., "message": ...}`` and
    ``{"error": {"code": ..., "message": ...}}``. A body that is not a JSON
    object (plain prose, HTML) yields ``None``.

    :param status_code: The response's HTTP status.
    :param body: The decoded JSON body, or its raw text.
    """
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except (ValueError, RecursionError):
            return None
    if not isinstance(body, Mapping):
        return None
    envelope: Mapping[object, object] = body
    nested = body.get("error")
    if isinstance(nested, Mapping):
        envelope = nested
    code = envelope.get("error_code", envelope.get("code"))
    message = envelope.get("message")
    return GatewayError(
        status_code=status_code,
        error_code=code if isinstance(code, str) else None,
        message=message if isinstance(message, str) else "",
    )


def is_gateway_budget_denial(error: GatewayError) -> bool:
    """Return whether a parsed gateway rejection reports a spent model budget."""
    return (
        error.status_code == _BUDGET_DENIAL_STATUS
        and error.error_code == GATEWAY_PERMISSION_DENIED
        and _GATEWAY_BUDGET_DENIAL_MESSAGE.match(error.message.strip()) is not None
    )


def is_budget_exhausted_llm_error(exc: BaseException) -> bool:
    """Return whether *exc* is a provider HTTP 403 that reports a spent budget.

    Reads only structured fields: the status code and JSON body of an LLM error
    or an ``httpx.HTTPStatusError``. Any other exception is not inspected, so an
    unrelated message that happens to contain budget wording never switches models.
    """
    if isinstance(exc, (PermanentLLMError, RetryableLLMError)):
        detail = exc.detail
        if detail is None or detail.status_code is None or detail.response_body is None:
            return False
        error = gateway_error_from_body(detail.status_code, detail.response_body)
    elif isinstance(exc, httpx.HTTPStatusError):
        try:
            body = exc.response.text
        except httpx.ResponseNotRead:
            return False
        error = gateway_error_from_body(exc.response.status_code, body)
    else:
        return False
    return error is not None and is_gateway_budget_denial(error)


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
