"""Interrupt cancels the prompts the stopped turn left open, so the composer unlocks."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from omnigent.native.permission_denials import STOPPED_PERMISSION_REQUEST_REASON
from omnigent.runtime import pending_elicitations, session_stream
from omnigent.server.routes import sessions as sessions_route
from omnigent.server.routes._sessions.common import (
    _pending_policy_ask_writes,
    _PendingPolicyAskWrites,
)
from tests.budgets import budget
from tests.server.helpers import create_test_agent
from tests.server.integration.test_sessions_elicitation_resolve_url import (
    _create_session,
    _drain_until_elicitation_resolved,
    _park_permission_hook,
)
from tests.server.integration.test_sessions_permission_request_hook import (
    _REATTACH_ELICITATION_ID,
    _claude_permission_payload,
    held_repark_grace,  # noqa: F401 -- fixture
)

pytestmark = pytest.mark.asyncio

_STOPPED_DECISION = {
    "behavior": "deny",
    "message": STOPPED_PERMISSION_REQUEST_REASON,
    "interrupt": True,
}


async def _interrupt_and_wait_resolved(
    client: httpx.AsyncClient, session_id: str, elicitation_id: str
) -> dict:
    subscribed = asyncio.Event()
    resolved_task = asyncio.create_task(
        _drain_until_elicitation_resolved(session_id, elicitation_id, subscribed=subscribed)
    )
    await subscribed.wait()
    resp = await client.post(f"/v1/sessions/{session_id}/events", json={"type": "interrupt"})
    assert resp.status_code == 202, resp.text
    return await resolved_task


async def test_interrupt_cancels_a_parked_permission_prompt(client: httpx.AsyncClient) -> None:
    agent = await create_test_agent(client, "test-interrupt-cancels-hook")
    session_id = await _create_session(client, agent["id"])
    hook_task, elicitation_id = await _park_permission_hook(client, session_id)
    try:
        resolved = await _interrupt_and_wait_resolved(client, session_id, elicitation_id)

        # The card flips to "Cancelled" and stops locking the composer.
        assert resolved["action"] == "cancel"
        assert pending_elicitations.count_for(session_id) == 0
        card = await client.get(f"/v1/sessions/{session_id}/elicitations/{elicitation_id}")
        assert card.json()["status"] == "resolved"

        # The waiting tool call is denied, not left hanging, and the turn ends
        # with a reason that doesn't claim the user rejected the call.
        async with asyncio.timeout(5):
            hook = await hook_task
        assert hook.json()["hookSpecificOutput"]["decision"] == _STOPPED_DECISION
    finally:
        if not hook_task.done():
            hook_task.cancel()
            await asyncio.gather(hook_task, return_exceptions=True)
        pending_elicitations.reset_for_tests()


async def test_a_waiting_hook_gets_the_stopped_reason_before_stop_reaches_the_runner(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop's Escape on Claude Code's own prompt records the call as rejected by the user,
    so the waiting hook must already have handed Claude the stopped reason."""
    from omnigent.server.routes.sessions import routes_events

    agent = await create_test_agent(client, "test-interrupt-hook-before-escape")
    session_id = await _create_session(client, agent["id"])
    hook_task, elicitation_id = await _park_permission_hook(client, session_id)
    hook_answered_at_forward: list[bool] = []

    class _RunnerClient:
        async def post(self, _url: str, **kwargs: Any) -> httpx.Response:
            if (kwargs.get("json") or {}).get("type") == "interrupt":
                hook_answered_at_forward.append(hook_task.done())
            return httpx.Response(204)

    async def runner_client(*_args: Any, **_kwargs: Any) -> _RunnerClient:
        return _RunnerClient()

    monkeypatch.setattr(routes_events, "_get_runner_client", runner_client)
    monkeypatch.setattr(sessions_route, "_get_runner_client", runner_client, raising=False)
    try:
        resolved = await _interrupt_and_wait_resolved(client, session_id, elicitation_id)

        assert resolved["action"] == "cancel"
        assert hook_answered_at_forward == [True]
        assert hook_task.result().json()["hookSpecificOutput"]["decision"] == _STOPPED_DECISION
    finally:
        if not hook_task.done():
            hook_task.cancel()
            await asyncio.gather(hook_task, return_exceptions=True)
        pending_elicitations.reset_for_tests()


async def test_a_turn_started_while_the_hook_verdict_lands_is_not_stopped(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook ended the stopped turn; Stop's Escape must not reach the one after it."""
    from omnigent.server.routes.sessions import routes_events

    agent = await create_test_agent(client, "test-interrupt-spares-newer-turn")
    session_id = await _create_session(client, agent["id"])
    hook_task, elicitation_id = await _park_permission_hook(client, session_id)
    forwarded: list[dict] = []

    class _RunnerClient:
        async def post(self, _url: str, **kwargs: Any) -> httpx.Response:
            if (kwargs.get("json") or {}).get("type") == "interrupt":
                forwarded.append(kwargs["json"])
            return httpx.Response(204)

    async def runner_client(*_args: Any, **_kwargs: Any) -> _RunnerClient:
        return _RunnerClient()

    async def newer_turn_starts(sid: str, _stopped_turn_id: str | None) -> None:
        routes_events._session_active_response_cache[sid] = "resp_newer"

    monkeypatch.setattr(routes_events, "_get_runner_client", runner_client)
    monkeypatch.setattr(sessions_route, "_get_runner_client", runner_client, raising=False)
    monkeypatch.setattr(routes_events, "_let_hook_verdicts_land", newer_turn_starts)
    routes_events._session_active_response_cache[session_id] = "resp_stopped"
    try:
        resolved = await _interrupt_and_wait_resolved(client, session_id, elicitation_id)

        assert resolved["action"] == "cancel"
        assert forwarded == []
    finally:
        routes_events._session_active_response_cache.pop(session_id, None)
        if not hook_task.done():
            hook_task.cancel()
            await asyncio.gather(hook_task, return_exceptions=True)
        pending_elicitations.reset_for_tests()


async def test_interrupt_cancels_a_prompt_whose_hook_poll_was_severed(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    held_repark_grace: asyncio.Event,  # noqa: F811 -- the imported fixture
) -> None:
    """A proxy cut the hook's long-poll, so nothing is parked until it retries; Stop still
    settles the card, and the retry gets the denial instead of re-asking."""

    async def sever_every_poll(_request: Any) -> None:
        return

    monkeypatch.setattr(sessions_route, "_poll_request_disconnect", sever_every_poll)
    agent = await create_test_agent(client, "test-interrupt-cancels-severed-hook")
    session_id = await _create_session(client, agent["id"])
    payload = {
        **(await _claude_permission_payload("Write")),
        "_omnigent_elicitation_id": _REATTACH_ELICITATION_ID,
    }
    try:
        first = await client.post(
            f"/v1/sessions/{session_id}/hooks/permission-request", json=payload
        )
        assert first.status_code == 200, first.text
        await asyncio.wait_for(held_repark_grace.wait(), timeout=budget(5.0))
        assert pending_elicitations.count_for(session_id) == 1

        resolved = await _interrupt_and_wait_resolved(client, session_id, _REATTACH_ELICITATION_ID)

        assert resolved["action"] == "cancel"
        assert pending_elicitations.count_for(session_id) == 0
        async with asyncio.timeout(budget(5.0)):
            retry = await client.post(
                f"/v1/sessions/{session_id}/hooks/permission-request", json=payload
            )
        assert retry.json()["hookSpecificOutput"]["decision"] == _STOPPED_DECISION
    finally:
        pending_elicitations.reset_for_tests()


async def test_interrupt_cancels_an_mcp_gate_approval(client: httpx.AsyncClient) -> None:
    """An MCP-gate ASK has no waiter once its call returned "pending"; Stop must settle it."""
    agent = await create_test_agent(client, "test-interrupt-cancels-mcp-gate")
    session_id = await _create_session(client, agent["id"])
    elicitation_id = "elicit_mcp_gate"
    session_stream.publish(
        session_id,
        {
            "type": "response.elicitation_request",
            "elicitation_id": elicitation_id,
            "params": {"message": "Run deploy?", "policy_name": "ask_deploy"},
        },
    )
    _pending_policy_ask_writes[elicitation_id] = _PendingPolicyAskWrites(
        state_updates=None, set_labels=None, from_mcp=True
    )
    try:
        assert pending_elicitations.count_for(session_id) == 1

        resolved = await _interrupt_and_wait_resolved(client, session_id, elicitation_id)

        assert resolved["action"] == "cancel"
        assert pending_elicitations.count_for(session_id) == 0
        # A later MCP retry must not find the stale ASK and run the tool.
        assert elicitation_id not in _pending_policy_ask_writes
    finally:
        _pending_policy_ask_writes.pop(elicitation_id, None)
        pending_elicitations.reset_for_tests()


@pytest.mark.parametrize(
    "params",
    [
        # A child's prompt shown in the parent belongs to the child's turn.
        {"message": "Child wants to run tests", "target_session_id": "conv_some_child"},
        # A runner-held prompt, e.g. a workflow question meant to stay open after a Stop.
        {"message": "Which release should I cut?"},
        # A terminal answers this one natively and confirms it itself.
        {"message": "Allow edit?", "native_delivery": {"state": "pending"}},
    ],
)
async def test_interrupt_leaves_prompts_the_turn_does_not_own(
    client: httpx.AsyncClient, params: dict
) -> None:
    agent = await create_test_agent(client, "test-interrupt-skips-unowned")
    session_id = await _create_session(client, agent["id"])
    session_stream.publish(
        session_id,
        {
            "type": "response.elicitation_request",
            "elicitation_id": "elicit_not_this_turns",
            "params": {"policy_name": "ask_something", **params},
        },
    )
    try:
        resp = await client.post(f"/v1/sessions/{session_id}/events", json={"type": "interrupt"})
        assert resp.status_code == 202, resp.text
        assert pending_elicitations.count_for(session_id) == 1
    finally:
        pending_elicitations.reset_for_tests()
