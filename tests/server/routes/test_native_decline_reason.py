"""The denial a native hook returns for a person's Reject names their decision.

Claude Code and Codex show a hook's deny reason to the model as a block, so a
Reject must not read as a settings or hook change. The app-server approval
path has no reason field, so its decline is covered by the turn interrupt.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from omnigent.errors import ElicitationDeclinedError
from omnigent.policies.types import PolicyAction, PolicyResult
from omnigent.server.routes._sessions.helpers import (
    USER_DECLINED_TOOL_CALL_MESSAGE,
    user_declined_reason,
)
from omnigent.server.routes.sessions.routes_hooks import _native_ask_verdict_response
from omnigent.spec.types import Phase

POLICY_ASK_TEXT = "Approve running Bash to write a file?"


def _ask_result() -> PolicyResult:
    return PolicyResult(action=PolicyAction.ASK, reason=POLICY_ASK_TEXT)


def _engine() -> SimpleNamespace:
    # Only the Pi guard lookup runs on a TOOL_CALL ASK, and no Pi policy is set here.
    return SimpleNamespace(spec_for=lambda _name: None)


def test_plain_reject_reason_names_the_person_decision() -> None:
    reason = user_declined_reason(None)

    assert reason == USER_DECLINED_TOOL_CALL_MESSAGE
    assert reason.startswith("The user declined this tool call.")
    assert "This was their decision, not a settings or hook block." in reason
    assert "suggest a workaround" in reason
    assert POLICY_ASK_TEXT not in reason


def test_typed_note_is_kept_inside_the_users_decision() -> None:
    reason = user_declined_reason({"feedback": "  use the other folder  "})

    assert reason == f"{USER_DECLINED_TOOL_CALL_MESSAGE} The user's note: use the other folder"


def test_blank_note_is_treated_as_no_note() -> None:
    assert user_declined_reason({"feedback": "   "}) == USER_DECLINED_TOOL_CALL_MESSAGE


def test_native_hook_decline_returns_the_user_decision_text() -> None:
    response = _native_ask_verdict_response(
        Phase.TOOL_CALL,
        _ask_result(),
        _engine(),  # type: ignore[arg-type]
        approved=False,
        decline_reason=user_declined_reason(None),
    )

    body = _body(response)
    assert body == {"result": "POLICY_ACTION_DENY", "reason": USER_DECLINED_TOOL_CALL_MESSAGE}


def test_native_hook_decline_without_text_falls_back_to_the_user_decision_text() -> None:
    response = _native_ask_verdict_response(
        Phase.TOOL_CALL,
        _ask_result(),
        _engine(),  # type: ignore[arg-type]
        approved=False,
        decline_reason="",
    )

    assert _body(response)["reason"] == USER_DECLINED_TOOL_CALL_MESSAGE


@pytest.mark.parametrize("phase", [Phase.REQUEST, Phase.LLM_REQUEST])
def test_declined_prompt_gate_keeps_the_policy_reason(phase: Phase) -> None:
    # A prompt-submit Reject is shown to the person, not read as a tool block, so it
    # keeps the policy's own reason.
    response = _native_ask_verdict_response(
        phase,
        _ask_result(),
        _engine(),  # type: ignore[arg-type]
        approved=False,
        decline_reason=user_declined_reason(None),
    )

    assert _body(response) == {"result": "POLICY_ACTION_DENY", "reason": POLICY_ASK_TEXT}


@pytest.mark.parametrize("phase", [Phase.REQUEST, Phase.LLM_REQUEST])
def test_declined_prompt_gate_without_a_reason_keeps_the_old_default(phase: Phase) -> None:
    response = _native_ask_verdict_response(
        phase,
        PolicyResult(action=PolicyAction.ASK, reason=None),
        _engine(),  # type: ignore[arg-type]
        approved=False,
        decline_reason=user_declined_reason(None),
    )

    assert _body(response) == {"result": "POLICY_ACTION_DENY", "reason": "Approval was declined."}


def test_ask_that_is_not_declined_keeps_the_policy_reason() -> None:
    # Nearby case: a plain deny with no decline still carries the policy's own reason.
    response = _native_ask_verdict_response(
        Phase.TOOL_CALL,
        _ask_result(),
        _engine(),  # type: ignore[arg-type]
        approved=False,
        decline_reason=None,
    )

    assert _body(response) == {"result": "POLICY_ACTION_DENY", "reason": POLICY_ASK_TEXT}


def test_declined_gate_error_hands_its_note_to_the_hook_reason() -> None:
    # The policy reason stays the error's message, which other callers still show.
    error = ElicitationDeclinedError(POLICY_ASK_TEXT, content={"feedback": "use the other folder"})

    assert error.args[0] == POLICY_ASK_TEXT
    assert user_declined_reason(error.content) == (
        f"{USER_DECLINED_TOOL_CALL_MESSAGE} The user's note: use the other folder"
    )


def _body(response: object) -> dict[str, object]:
    return json.loads(response.body)  # type: ignore[attr-defined]
