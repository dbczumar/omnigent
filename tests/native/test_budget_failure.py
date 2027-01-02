"""Budget exhaustion is read from typed failure evidence and gateway JSON, not prose."""

from __future__ import annotations

import pytest

from omnigent.native.budget_failure import (
    gateway_error_from_native_error_text,
    native_turn_budget_exhausted,
)

_BUDGET_BODY = (
    '{"error_code":"PERMISSION_DENIED","message":"Budget \\"test-budget\\" '
    '(00000000-0000-0000-0000-000000000001) has reached its limit of $100."}'
)


@pytest.mark.parametrize(
    "text",
    [
        f"unexpected status 403 Forbidden: {_BUDGET_BODY}",
        # Older runners append a re-auth hint after the body.
        f"unexpected status 403 Forbidden: {_BUDGET_BODY}\n\nrunning `codex login` may help.",
        f"API Error: 403 {_BUDGET_BODY}",
    ],
)
def test_rendered_gateway_rejection_is_budget(text: str) -> None:
    assert native_turn_budget_exhausted(text)


def test_rendered_status_and_body_are_parsed() -> None:
    error = gateway_error_from_native_error_text(
        f"unexpected status 403 Forbidden: {_BUDGET_BODY}"
    )

    assert error is not None
    assert (error.status_code, error.error_code) == (403, "PERMISSION_DENIED")


@pytest.mark.parametrize(
    "text",
    [
        "Budget X has reached its limit of $0.",
        "The budget limit for this sprint was discussed; rate limit is set to 0 in staging.",
        f"Something failed earlier. unexpected status 403 Forbidden: {_BUDGET_BODY}",
        f"unexpected status 429 Too Many Requests: {_BUDGET_BODY}",
        "API Error: 403 Budge…",
    ],
)
def test_prose_or_other_statuses_are_not_budget(text: str) -> None:
    assert not native_turn_budget_exhausted(text)


def test_typed_failure_context_is_budget_without_rendered_text() -> None:
    context = {
        "http_status": 403,
        "provider_error_code": "PERMISSION_DENIED",
        "native_error_message": 'Budget "test-budget" has reached its limit of $100.',
    }

    assert native_turn_budget_exhausted("Claude Code ended the turn with an API error.", context)


def test_typed_failure_context_with_another_code_is_not_budget() -> None:
    context = {
        "http_status": 403,
        "provider_error_code": "PERMISSION_DENIED",
        "native_error_message": "Source IP is not on the workspace access list.",
    }

    assert not native_turn_budget_exhausted("API Error: 403", context)


@pytest.mark.parametrize(
    "row",
    [
        '403 Budget "example-budget" (00000000-0000-…',
        "403 Budge…",
        "403 Budget…",
        "403 Budget …",
        "403 rate limit is set to 0 for user test@example.com",
        f"403 {_BUDGET_BODY}",
    ],
)
def test_claude_pane_retry_row_is_budget(row: str) -> None:
    context = {
        "native_harness": "claude-native",
        "detail_source": "pane_retry_status",
        "http_status": 403,
        "native_error_message": row,
    }

    assert native_turn_budget_exhausted(f"API Error: {row}", context)


@pytest.mark.parametrize("detail_source", ["program_status_error", None])
def test_claude_rendered_budget_rejection_is_budget(detail_source: str | None) -> None:
    # Claude Code's StopFailure and program status carry the gateway message without its JSON.
    text = 'API Error: 403 Budget "example" has reached its limit of $1.'
    context = {
        "native_harness": "claude-native",
        "detail_source": detail_source,
        "http_status": 403,
        "native_error_message": text,
    }

    assert native_turn_budget_exhausted(text, context)


@pytest.mark.parametrize(
    "context",
    [
        # The same text without the claude-native harness provenance.
        {"http_status": 403, "native_error_message": "403 Budge…"},
        {
            "detail_source": "pane_retry_status",
            "http_status": 403,
            "native_error_message": "403 Budge…",
        },
        # Another status.
        {
            "native_harness": "claude-native",
            "detail_source": "pane_retry_status",
            "http_status": 401,
            "native_error_message": "401 Budge…",
        },
        # A 403 whose message only mentions a budget.
        {
            "native_harness": "claude-native",
            "detail_source": "pane_retry_status",
            "http_status": 403,
            "native_error_message": "403 Forbidden: budget review pending",
        },
        {
            "native_harness": "claude-native",
            "http_status": 403,
            "native_error_message": "API Error: 403 the budget limit review is pending",
        },
        # Another harness rendering the same words.
        {
            "native_harness": "codex-native",
            "http_status": 403,
            "native_error_message": 'API Error: 403 Budget "x" has reached its limit',
        },
    ],
)
def test_rendered_text_without_typed_provenance_is_not_budget(context: dict[str, object]) -> None:
    assert not native_turn_budget_exhausted("API Error: 403 Budge…", context)
