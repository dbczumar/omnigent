"""Decide whether a native harness's failed turn was a spent model budget.

Native CLIs report a gateway rejection two ways, and each is read once here:

* Typed failure evidence the runner attaches to the failed status edge
  (``http_status``, ``provider_error_code``, ``native_error_message``), see
  :mod:`omnigent.native.failure_telemetry`.
* The CLI's own rendering of the rejection: its HTTP status followed by the
  gateway's JSON body, e.g. Codex's ``unexpected status 403 Forbidden: {...}``
  or Claude Code's ``API Error: 403 {...}``. Only the status and the JSON body
  are read; surrounding prose is ignored.
* Claude Code's rendering without the JSON body (``API Error: 403 Budget ...``),
  read only for evidence the claude-native runner typed as a 403, because that
  CLI never forwards the gateway's ``error_code``.

The budget decision itself is :func:`omnigent.llms.budget_fallback.is_gateway_budget_denial`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

from omnigent.llms.budget_fallback import (
    GatewayError,
    gateway_error_from_body,
    is_gateway_budget_denial,
)
from omnigent.native.failure_telemetry import normalize_failure_context

# The status line a native CLI prints ahead of the gateway's JSON body.
_NATIVE_REJECTION_LINE = re.compile(
    r"^\s*(?:unexpected status|API Error:)\s+(?P<status>[1-5]\d\d)"
    r"(?:\s+[A-Za-z][A-Za-z ]*)?:?\s*(?=\{)"
)
# ``native_harness`` the claude-native runner and forwarder stamp on failure evidence.
_CLAUDE_NATIVE_HARNESS = "claude-native"
# Claude Code renders a gateway rejection as ``API Error: 403 <gateway message>``
# (StopFailure, program status; sometimes after "Please run /login · ") or, in its
# retry row, ``403 <gateway message>`` cut to the pane width with "…":
# '403 Budget "example" (00000000-…', or at the pane's 10-column minimum
# '403 Budge…' / '403 Budget…'.
_CLAUDE_RENDERED_403 = re.compile(r"^\s*(?:(?:Please run /login\s*·\s*)?API Error:\s*)?403 ")
_CLAUDE_BUDGET_MESSAGE = re.compile(r'^(?:Budget "|Budge(?:t ?)?…|rate limit is set to 0\b)')


def gateway_error_from_native_error_text(text: str) -> GatewayError | None:
    """Read the gateway rejection a native CLI rendered as a status and JSON body.

    :param text: The CLI's error text, e.g.
        ``'unexpected status 403 Forbidden: {"error_code": "PERMISSION_DENIED", ...}'``.
    :returns: The parsed rejection, or ``None`` when the text does not start
        with a status line followed by a JSON object.
    """
    line = _NATIVE_REJECTION_LINE.match(text)
    if line is None:
        return None
    try:
        body, _end = json.JSONDecoder().raw_decode(text, line.end())
    except (ValueError, RecursionError):
        return None
    return gateway_error_from_body(int(line.group("status")), body)


def _claude_rendered_403_is_budget_denial(context: Mapping[str, object]) -> bool:
    """Classify a 403 Claude Code reported only as rendered text.

    Claude Code drops the gateway's JSON body when it reports a rejection: its
    ``StopFailure`` hook, program status and retry row carry only
    ``API Error: 403 <gateway message>`` (the retry row also cut to the pane
    width), so the gateway's ``error_code`` never reaches Omnigent and the
    message prefix is the only evidence left. This is the single place that
    reads it, and only for evidence the claude-native runner typed as a 403.
    """
    if context.get("native_harness") != _CLAUDE_NATIVE_HARNESS:
        return False
    text = context.get("native_error_message")
    if context.get("http_status") != 403 or not isinstance(text, str):
        return False
    status = _CLAUDE_RENDERED_403.match(text)
    if status is None:
        return False
    shown = text[status.end() :]
    # When Claude Code does keep the body, the gateway's JSON envelope decides.
    body = gateway_error_from_body(403, shown) if shown.startswith("{") else None
    if body is not None:
        return is_gateway_budget_denial(body)
    return _CLAUDE_BUDGET_MESSAGE.match(shown) is not None


def native_turn_budget_exhausted(message: str, failure_context: object = None) -> bool:
    """Return whether a native turn failed because the model's budget is spent.

    :param message: The CLI's error text from the failed status edge.
    :param failure_context: The edge's untrusted ``failure_context``; normalized here.
    """
    context = normalize_failure_context(failure_context)
    if _claude_rendered_403_is_budget_denial(context):
        return True
    status = context.get("http_status")
    provider_code = context.get("provider_error_code")
    provider_message = context.get("native_error_message")
    if (
        type(status) is int
        and isinstance(provider_code, str)
        and isinstance(provider_message, str)
        and is_gateway_budget_denial(
            GatewayError(status_code=status, error_code=provider_code, message=provider_message)
        )
    ):
        return True
    rendered = gateway_error_from_native_error_text(message)
    return rendered is not None and is_gateway_budget_denial(rendered)
