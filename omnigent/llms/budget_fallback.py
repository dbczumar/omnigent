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
from typing import Any

import httpx

from omnigent.llms.errors import PermanentLLMError, RetryableLLMError

# Structured gateway/provider error codes that unambiguously denote budget exhaustion.
_STRUCTURED_BUDGET_ERROR_CODES = frozenset(
    {
        "budget_exhausted",
        "spend_limit_exceeded",
    }
)
# Gateway codes that require checking the structured JSON error object's detail field
# alongside an HTTP 403 status because the same code is reused for non-budget denials.
_PERMISSION_DENIED_CODES = frozenset({"permission_denied", "forbidden"})
_HTTP_STATUS_PATTERN = re.compile(
    r"(?:unexpected\s+status|http|api\s+error:?|status)\s+(\d{3})\b",
    re.IGNORECASE,
)


def _extract_json_objects(text: str) -> list[dict[str, Any]]:
    """Parse any JSON object payloads embedded in an HTTP/gateway error string."""
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    idx = 0
    length = len(text)
    while idx < length:
        brace = text.find("{", idx)
        if brace == -1:
            break
        try:
            parsed, end = decoder.raw_decode(text, brace)
        except json.JSONDecodeError:
            idx = brace + 1
            continue
        if isinstance(parsed, dict):
            objects.append(parsed)
        idx = max(end, brace + 1)
    return objects


def _extract_error_code(obj: Mapping[str, Any]) -> str | None:
    """Return the normalized structured error code from a JSON gateway/provider object."""
    for key in ("error_code", "code", "type"):
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    nested = obj.get("error")
    if isinstance(nested, Mapping):
        for key in ("error_code", "code", "type"):
            value = nested.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().lower()
    return None


def _extract_error_message(obj: Mapping[str, Any]) -> str:
    for key in ("message", "detail", "error_message"):
        value = obj.get(key)
        if isinstance(value, str):
            return value
    nested = obj.get("error")
    if isinstance(nested, Mapping):
        for key in ("message", "detail", "error_message"):
            value = nested.get(key)
            if isinstance(value, str):
                return value
    return ""


def _is_permission_denied_budget_payload(obj: Mapping[str, Any]) -> bool:
    """Classify a structured PERMISSION_DENIED gateway JSON object as budget exhaustion."""
    # Explicit structured boolean/reason fields take precedence when present.
    if obj.get("budget_exhausted") is True:
        return True
    reason = obj.get("reason")
    if isinstance(reason, str) and reason.strip().lower() in _STRUCTURED_BUDGET_ERROR_CODES:
        return True
    detail = _extract_error_message(obj).lower()
    return ("budget" in detail and "limit" in detail) or "rate limit is set to 0" in detail


def is_budget_exhausted_gateway_error(
    payload: str | Mapping[str, Any],
    *,
    status_code: int | None = None,
) -> bool:
    """Return whether a structured gateway/provider error payload reports budget exhaustion.

    Inspects structured JSON error codes (``error_code`` / ``code`` / ``type``) and HTTP
    status codes rather than matching arbitrary free-text error prose.
    """
    if isinstance(payload, Mapping):
        objects: list[Mapping[str, Any]] = [payload]
        detected_status = status_code
    else:
        objects = list(_extract_json_objects(payload))
        status_match = _HTTP_STATUS_PATTERN.search(payload)
        detected_status = (
            status_code
            if status_code is not None
            else (int(status_match.group(1)) if status_match else None)
        )

    for obj in objects:
        code = _extract_error_code(obj)
        if code in _STRUCTURED_BUDGET_ERROR_CODES:
            return True
        if code in _PERMISSION_DENIED_CODES and detected_status in (None, 403):
            if _is_permission_denied_budget_payload(obj):
                return True
    return False


def is_budget_exhausted_error(message: str) -> bool:
    """Return whether a structured gateway error payload says the model's budget is spent."""
    return is_budget_exhausted_gateway_error(message)


def is_budget_exhausted_llm_error(exc: BaseException) -> bool:
    """Return whether *exc* is a structured provider error that reports a spent budget.

    Reads only structured fields: the error code, HTTP status code, and JSON body of an
    LLM error or an ``httpx.HTTPStatusError``. Unrelated exceptions or plain prose never
    trigger model fallback or budget-pause transitions.
    """
    if isinstance(exc, (PermanentLLMError, RetryableLLMError)):
        if (
            isinstance(exc.code, str)
            and exc.code.strip().lower() in _STRUCTURED_BUDGET_ERROR_CODES
        ):
            return True
        detail = exc.detail
        if detail is None:
            return False
        if detail.status_code not in (403, 429):
            return False
        return is_budget_exhausted_gateway_error(
            detail.response_body or "",
            status_code=detail.status_code,
        )
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status not in (403, 429):
            return False
        try:
            body = exc.response.text
        except httpx.ResponseNotRead:
            return False
        return is_budget_exhausted_gateway_error(body, status_code=status)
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
