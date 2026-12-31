"""A hand-off's record returns without waiting on a slow delivery to the agent's thread."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.omni_agents import tools as omni_tools
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, TASK_TOOL_NAME
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    client_for,
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register


@pytest.mark.asyncio
async def test_a_slow_hand_off_delivery_does_not_hold_the_record(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = asyncio.Event()
    delivered: list[str] = []

    async def slow_send(_self: Any, *args: Any) -> None:
        # Bounded so the test can't hang on the old, blocking code: it then returns
        # with the release still unset, which the assertion below reports.
        await asyncio.wait_for(release.wait(), timeout=5)
        delivered.append("sent")

    monkeypatch.setattr(omni_tools, "HAND_OFF_REPLY_WAIT_S", 0.05, raising=False)
    monkeypatch.setattr(omni_tools.OmniTaskTools, "_send_hand_off", slow_send)
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        failed, deploys = await _call(
            client, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
        )
        assert not failed, deploys
        failed, receipt = await _call(
            client,
            chat,
            TASK_TOOL_NAME,
            title="Ship 2.1",
            handed_to=deploys["id"],
        )
        assert not failed, receipt
        # The record returned while the send was still waiting on its thread.
        assert not release.is_set()
        assert "delivered" not in receipt, receipt
        assert receipt["reply"], receipt
        release.set()
        for _ in range(100):
            if delivered:
                break
            await asyncio.sleep(0.01)
        assert delivered == ["sent"]
    finally:
        release.set()
        for stop in unregister:
            stop()
