"""A title with no words is refused, and a chat's quick repeat gets its first task back."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.omni_agents import tools as omni_tools
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.hand_offs import DUPLICATE_TASK_SECONDS
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register


def _titles(client: Any, board: str) -> list[str]:
    factory = client._transport.app.state.factory
    return [ticket.title for ticket in factory.tickets.list_tickets(board, limit=100).items]


@pytest.mark.asyncio
@pytest.mark.parametrize("title", [".", "-", "…", "?!", " . "])
async def test_a_title_with_no_words_is_refused_and_files_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
    title: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        failed, output = await _call(client, chat, TASK_TOOL_NAME, parse_json=False, title=title)
        assert failed, output
        assert "must name the result in words" in output
        assert _titles(client, board) == []
        # Letters in any script are words.
        failed, filed = await _call(client, chat, TASK_TOOL_NAME, title="Перевести доку")
        assert not failed, filed
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_the_chat_recording_a_task_again_gets_the_first_one_back(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        failed, first = await _call(client, chat, TASK_TOOL_NAME, title="Ship 2.1")
        assert not failed, first
        assert "existing" not in first
        failed, again = await _call(
            client, chat, TASK_TOOL_NAME, title="  ship 2.1 ", details="As above."
        )
        assert not failed, again
        assert again["existing"] is True
        assert {key: again[key] for key in ("id", "number", "title", "reference", "reply")} == {
            key: first[key] for key in ("id", "number", "title", "reference", "reply")
        }
        assert _titles(client, board) == ["Ship 2.1"]
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["another chat", "later", "cancelled"])
async def test_the_same_title_files_a_new_task_when_it_isnt_a_repeat(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        failed, first = await _call(client, chat, TASK_TOOL_NAME, title="Ship 2.1")
        assert not failed, first
        second_chat = chat
        if other == "another chat":
            second_chat = _session(db_uri, board, ALICE)
        elif other == "later":
            real_now = omni_tools.now_epoch
            monkeypatch.setattr(
                omni_tools, "now_epoch", lambda: real_now() + DUPLICATE_TASK_SECONDS + 1
            )
        else:
            failed, moved = await _call(
                client, chat, "ticket_update", ticket_id=first["id"], stage_id="canceled"
            )
            assert not failed, moved
        failed, second = await _call(client, second_chat, TASK_TOOL_NAME, title="Ship 2.1")
        assert not failed, second
        assert "existing" not in second
        assert second["id"] != first["id"]
        assert _titles(client, board) == ["Ship 2.1", "Ship 2.1"]
    finally:
        for stop in unregister:
            stop()


async def _deploys(client: Any, chat: dict[str, str]) -> str:
    failed, made = await _call(
        client, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
    )
    assert not failed, made
    return made["id"]


@pytest.mark.asyncio
async def test_a_repeat_must_go_to_the_same_agent_and_a_hand_off_repeat_names_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # This server has no runner to take a turn in the agent's thread; these stand in for
    # one that accepted the request, so the first hand-off counts as delivered.
    async def sent(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(omni_tools.OmniTaskTools, "_send_hand_off", sent)
    monkeypatch.setattr(omni_tools, "hand_off_delivered", lambda *_args: True)
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        deploys = await _deploys(client, chat)
        failed, own = await _call(client, chat, TASK_TOOL_NAME, title="Ship 2.1")
        assert not failed, own
        failed, handed = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", handed_to=deploys
        )
        assert not failed, handed
        assert "existing" not in handed and handed["id"] != own["id"]
        assert handed["delivered"] is True, handed
        failed, again = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", handed_to=deploys
        )
        assert not failed, again
        assert again["existing"] is True and again["id"] == handed["id"]
        assert again["handed_to"] == handed["handed_to"]
        assert again["reply"] == handed["reply"]
        assert _titles(client, board) == ["Ship 2.1", "Ship 2.1"]
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_hand_off_that_never_reached_its_agent_is_handed_again(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        deploys = await _deploys(client, chat)
        # This test server can't start a turn in the agent's thread, so delivery fails.
        failed, first = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", handed_to=deploys
        )
        assert not failed, first
        assert first["delivered"] is False
        failed, again = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", handed_to=deploys
        )
        assert not failed, again
        assert "existing" not in again and again["id"] != first["id"]
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_repeat_must_come_from_the_same_asker(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        deploys = await _deploys(client, chat)
        thread = _session(db_uri, deploys, ALICE)
        askers = [
            _session(db_uri, board, ALICE)[ORCHESTRATION_SOURCE_HEADER],
            _session(db_uri, board, ALICE)[ORCHESTRATION_SOURCE_HEADER],
        ]
        recorded = []
        for asker in [*askers, askers[0]]:
            failed, receipt = await _call(
                client, thread, TASK_TOOL_NAME, title="Rotate the key", asked_by_session=asker
            )
            assert not failed, receipt
            recorded.append(receipt)
        first, second, repeat = recorded
        assert "existing" not in second and second["id"] != first["id"]
        assert repeat["existing"] is True and repeat["id"] == first["id"]
        # A malformed asker is still refused, not matched.
        failed, refused = await _call(
            client, thread, TASK_TOOL_NAME, title="Rotate the key", asked_by_session="nope"
        )
        assert failed and "Invalid" in str(refused), refused
        assert len(_titles(client, deploys)) == 2
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["done", "stuck"])
async def test_asking_again_after_a_task_finished_or_stuck_files_a_new_one(
    client_for: Any,  # noqa: F811
    db_uri: str,
    state: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        failed, first = await _call(client, chat, TASK_TOOL_NAME, title="Run the smoke tests")
        assert not failed, first
        change: dict[str, Any] = (
            {"stage_id": "done"}
            if state == "done"
            else {"add_labels": [{"key": STUCK_LABEL, "value": "no host"}]}
        )
        failed, moved = await _call(client, chat, "ticket_update", ticket_id=first["id"], **change)
        assert not failed, moved
        failed, again = await _call(client, chat, TASK_TOOL_NAME, title="Run the smoke tests")
        assert not failed, again
        assert "existing" not in again and again["id"] != first["id"]
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_two_records_at_once_file_one_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        results = await asyncio.gather(
            *(_call(client, chat, TASK_TOOL_NAME, title="Ship 2.1") for _ in range(3))
        )
        assert all(not failed for failed, _ in results), results
        assert len({receipt["id"] for _, receipt in results}) == 1
        assert _titles(client, board) == ["Ship 2.1"]
    finally:
        for stop in unregister:
            stop()
