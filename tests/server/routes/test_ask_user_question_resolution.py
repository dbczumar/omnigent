"""
Resolution events for AskUserQuestion prompts answered or cleared outside the web UI.

A prompt answered in the native terminal settles through its mirrored tool
result. Without a verdict the card reads "Resolved elsewhere", which hides
whether the question was answered. These tests pin the verdict the event
carries: a structured ``"answered"`` publishes ``action="accept"``, a
structured ``"declined"`` publishes ``action="decline"``, a result with no
structured resolution publishes a bare event (never a guessed verdict), and
a prompt the native index records as cleared unanswered publishes
``reason="unanswered"`` (rendered "Prompt expired").
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, Literal

import httpx
import pytest

from omnigent.entities.conversation import (
    ConversationItem,
    FunctionCallData,
    FunctionCallOutputData,
)
from omnigent.runtime import pending_elicitations, session_stream
from omnigent.server._elicitation_registry import _harness_parked_elicitations
from omnigent.server.routes import sessions as sessions_route
from omnigent.server.routes._sessions.orchestration import _remember_mirrored_tool_call
from omnigent.server.schemas import ElicitationRequestParams
from tests.server.helpers import create_session_for_agent, create_test_agent

SESSION = "conv_ask_resolution"
ASK_INPUT = {"questions": [{"question": "Which colour?", "options": [{"label": "Blue"}]}]}
ANSWERED_OUTPUT = (
    'User has answered your questions: "Which colour?"="Blue". '
    "You can now continue with the user's answers in mind."
)
DECLINED_OUTPUT = "The user doesn't want to proceed with this tool use."


@pytest.fixture(autouse=True)
def _clear_mirrored_tool_calls() -> Iterator[None]:
    """Drop cached mirrored calls so call ids never leak between tests."""
    sessions_route._recent_mirrored_tool_calls.clear()
    yield
    sessions_route._recent_mirrored_tool_calls.clear()


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Capture every event published to a session stream."""
    events: list[dict[str, Any]] = []

    def capture(session_id: str, event: dict[str, Any], **_kwargs: Any) -> None:
        events.append(event)

    monkeypatch.setattr(session_stream, "publish", capture)
    return events


class _NeverDisconnects:
    """Request stand-in whose client never hangs up, so only the verdict settles the wait."""

    def __init__(self) -> None:
        self.state = SimpleNamespace()

    async def receive(self) -> dict[str, Any]:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def _function_call(call_id: str, name: str, tool_input: dict[str, Any]) -> FunctionCallData:
    return FunctionCallData(
        agent="claude",
        name=name,
        arguments=json.dumps(tool_input, separators=(",", ":")),
        call_id=call_id,
    )


def _function_call_output(call_id: str, output: str) -> ConversationItem:
    return ConversationItem(
        id=f"item_{call_id}_fco",
        type="function_call_output",
        status="completed",
        response_id="resp_test",
        created_at=0,
        data=FunctionCallOutputData(call_id=call_id, output=output),
    )


async def _park_ask_user_question(
    elicitation_id: str, *, session_id: str = SESSION
) -> asyncio.Task[Any]:
    """Park an AskUserQuestion prompt the way the permission hook does, and return its wait."""
    params = ElicitationRequestParams(
        mode="form",
        message="Which colour?",
        requestedSchema=None,
        phase="tool_call_approval",
        policy_name="test_policy",
        content_preview="",
    )
    wait = asyncio.create_task(
        sessions_route._publish_and_wait_for_harness_elicitation(
            _NeverDisconnects(),  # type: ignore[arg-type]
            session_id=session_id,
            params=params,
            timeout_s=5.0,
            elicitation_id=elicitation_id,
            tool_name="AskUserQuestion",
            tool_input=ASK_INPUT,
        )
    )
    for _ in range(100):
        if elicitation_id in _harness_parked_elicitations:
            break
        await asyncio.sleep(0)
    assert elicitation_id in _harness_parked_elicitations
    return wait


def _resolved_events(published: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in published if e.get("type") == "response.elicitation_resolved"]


async def test_mirrored_answer_publishes_accept_verdict(published: list[dict[str, Any]]) -> None:
    """(a) A structured answer to AskUserQuestion publishes action="accept"."""
    _remember_mirrored_tool_call(
        SESSION, _function_call("toolu_ask", "AskUserQuestion", ASK_INPUT)
    )
    wait = await _park_ask_user_question("e_answered")

    sessions_route._drive_terminal_resolved_elicitation(
        SESSION, _function_call_output("toolu_ask", ANSWERED_OUTPUT), "answered"
    )
    assert await asyncio.wait_for(wait, timeout=5.0) is None

    assert _resolved_events(published) == [
        {
            "type": "response.elicitation_resolved",
            "elicitation_id": "e_answered",
            "action": "accept",
        }
    ]


async def test_mirrored_declined_ask_publishes_decline_verdict(
    published: list[dict[str, Any]],
) -> None:
    """(a') A structured decline to AskUserQuestion publishes action="decline"."""
    _remember_mirrored_tool_call(
        SESSION, _function_call("toolu_ask", "AskUserQuestion", ASK_INPUT)
    )
    wait = await _park_ask_user_question("e_declined")

    sessions_route._drive_terminal_resolved_elicitation(
        SESSION, _function_call_output("toolu_ask", DECLINED_OUTPUT), "declined"
    )
    assert await asyncio.wait_for(wait, timeout=5.0) is None

    assert _resolved_events(published) == [
        {
            "type": "response.elicitation_resolved",
            "elicitation_id": "e_declined",
            "action": "decline",
        }
    ]


async def test_mirrored_ask_without_structured_resolution_keeps_bare_event(
    published: list[dict[str, Any]],
) -> None:
    """(a'') No structured resolution publishes a bare event, never a guessed verdict."""
    _remember_mirrored_tool_call(
        SESSION, _function_call("toolu_ask", "AskUserQuestion", ASK_INPUT)
    )
    wait = await _park_ask_user_question("e_none")

    sessions_route._drive_terminal_resolved_elicitation(
        SESSION, _function_call_output("toolu_ask", "some output"), None
    )
    assert await asyncio.wait_for(wait, timeout=5.0) is None

    assert _resolved_events(published) == [
        {"type": "response.elicitation_resolved", "elicitation_id": "e_none"}
    ]


async def test_mirrored_result_for_other_tools_keeps_bare_event(
    published: list[dict[str, Any]],
) -> None:
    """Non-AskUserQuestion results still publish the verdict-less event they always did."""
    bash_input = {"command": "ls"}
    _remember_mirrored_tool_call(SESSION, _function_call("toolu_bash", "Bash", bash_input))
    params = ElicitationRequestParams(
        mode="form",
        message="Run ls?",
        requestedSchema=None,
        phase="tool_call_approval",
        policy_name="test_policy",
        content_preview="",
    )
    wait = asyncio.create_task(
        sessions_route._publish_and_wait_for_harness_elicitation(
            _NeverDisconnects(),  # type: ignore[arg-type]
            session_id=SESSION,
            params=params,
            timeout_s=5.0,
            elicitation_id="e_bash",
            tool_name="Bash",
            tool_input=bash_input,
        )
    )
    for _ in range(100):
        if "e_bash" in _harness_parked_elicitations:
            break
        await asyncio.sleep(0)
    assert "e_bash" in _harness_parked_elicitations

    sessions_route._drive_terminal_resolved_elicitation(
        SESSION, _function_call_output("toolu_bash", "file.txt"), None
    )
    assert await asyncio.wait_for(wait, timeout=5.0) is None

    assert _resolved_events(published) == [
        {"type": "response.elicitation_resolved", "elicitation_id": "e_bash"}
    ]


@pytest.mark.parametrize(
    ("resolution", "expected_action", "output_text"),
    [
        ("answered", "accept", ANSWERED_OUTPUT),
        ("declined", "decline", DECLINED_OUTPUT),
    ],
)
async def test_route_external_conversation_item_resolves_parked_ask_with_verdict(
    client: httpx.AsyncClient,
    published: list[dict[str, Any]],
    resolution: Literal["answered", "declined"],
    expected_action: str,
    output_text: str,
) -> None:
    """Route-level external_conversation_item settles a parked AskUserQuestion with its verdict."""
    agent = await create_test_agent(client, f"test-ask-route-{resolution}")
    session_id = await create_session_for_agent(client, agent["id"])
    elicitation_id = f"e_route_{resolution}"
    call_id = f"toolu_route_{resolution}"

    wait = await _park_ask_user_question(elicitation_id, session_id=session_id)

    fc_resp = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={
            "type": "external_conversation_item",
            "data": {
                "source_id": f"src_fc_{resolution}",
                "response_id": "resp_route",
                "item_type": "function_call",
                "item_data": {
                    "agent": "claude",
                    "name": "AskUserQuestion",
                    "arguments": json.dumps(ASK_INPUT, separators=(",", ":")),
                    "call_id": call_id,
                },
            },
        },
    )
    assert fc_resp.status_code == 202, fc_resp.text

    fco_resp = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={
            "type": "external_conversation_item",
            "data": {
                "source_id": f"src_fco_{resolution}",
                "response_id": "resp_route",
                "item_type": "function_call_output",
                "item_data": {"call_id": call_id, "output": output_text},
                "elicitation_resolution": resolution,
            },
        },
    )
    assert fco_resp.status_code == 202, fco_resp.text
    assert await asyncio.wait_for(wait, timeout=5.0) is None

    resolved = [
        e for e in _resolved_events(published) if e.get("elicitation_id") == elicitation_id
    ]
    assert resolved == [
        {
            "type": "response.elicitation_resolved",
            "elicitation_id": elicitation_id,
            "action": expected_action,
        }
    ]

    # Resolution stays transient and is not persisted on FunctionCallOutputData.
    items_resp = await client.get(f"/v1/sessions/{session_id}/items")
    assert items_resp.status_code == 200, items_resp.text
    fco_items = [
        item for item in items_resp.json()["data"] if item.get("type") == "function_call_output"
    ]
    assert len(fco_items) == 1
    assert "elicitation_resolution" not in fco_items[0]


async def test_route_store_fallback_preserves_transient_verdict_after_cache_miss(
    client: httpx.AsyncClient,
    published: list[dict[str, Any]],
) -> None:
    """On a process call-cache miss, the store fallback still applies the transient verdict."""
    agent = await create_test_agent(client, "test-ask-store-fallback")
    session_id = await create_session_for_agent(client, agent["id"])
    elicitation_id = "e_store_fallback"
    call_id = "toolu_store_fallback"

    fc_resp = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={
            "type": "external_conversation_item",
            "data": {
                "source_id": "src_fc_fallback",
                "response_id": "resp_fallback",
                "item_type": "function_call",
                "item_data": {
                    "agent": "claude",
                    "name": "AskUserQuestion",
                    "arguments": json.dumps(ASK_INPUT, separators=(",", ":")),
                    "call_id": call_id,
                },
            },
        },
    )
    assert fc_resp.status_code == 202, fc_resp.text

    # Simulate the result arriving on a replica that never cached the function_call.
    sessions_route._recent_mirrored_tool_calls.clear()
    wait = await _park_ask_user_question(elicitation_id, session_id=session_id)

    fco_resp = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={
            "type": "external_conversation_item",
            "data": {
                "source_id": "src_fco_fallback",
                "response_id": "resp_fallback",
                "item_type": "function_call_output",
                "item_data": {"call_id": call_id, "output": ANSWERED_OUTPUT},
                "elicitation_resolution": "answered",
            },
        },
    )
    assert fco_resp.status_code == 202, fco_resp.text
    assert await asyncio.wait_for(wait, timeout=5.0) is None

    resolved = [
        e for e in _resolved_events(published) if e.get("elicitation_id") == elicitation_id
    ]
    assert resolved == [
        {
            "type": "response.elicitation_resolved",
            "elicitation_id": elicitation_id,
            "action": "accept",
        }
    ]


async def test_external_elicitation_resolved_unanswered_publishes_reason(
    client: httpx.AsyncClient,
    published: list[dict[str, Any]],
) -> None:
    """(b) external_elicitation_resolved for an unanswered prompt publishes reason="unanswered"."""
    agent = await create_test_agent(client, "test-ask-resolution")
    session_id = await create_session_for_agent(client, agent["id"])
    elicitation_id = "e_external_unanswered"
    # Drive the real pending_elicitations state machine: a native-delivered prompt
    # cleared with reason="unanswered" is indexed as unanswered for this session.
    pending_elicitations.record_publish(
        session_id,
        {
            "type": "response.elicitation_request",
            "elicitation_id": elicitation_id,
            "params": {
                "mode": "form",
                "message": "Which colour?",
                "native_delivery": {"harness": "claude_native"},
            },
        },
    )
    pending_elicitations.record_publish(
        session_id,
        {
            "type": "response.elicitation_resolved",
            "elicitation_id": elicitation_id,
            "reason": "unanswered",
        },
    )
    try:
        response = await client.post(
            f"/v1/sessions/{session_id}/events",
            json={
                "type": "external_elicitation_resolved",
                "data": {"elicitation_id": elicitation_id},
            },
        )
        assert response.status_code == 202, response.text

        resolved = [e for e in published if e.get("elicitation_id") == elicitation_id]
        assert resolved == [
            {
                "type": "response.elicitation_resolved",
                "elicitation_id": elicitation_id,
                "reason": "unanswered",
            }
        ]
    finally:
        pending_elicitations.reset_for_tests()
