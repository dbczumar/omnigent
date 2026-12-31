"""A chat shows a line the moment its agent starts recording a task, since the agent's own
reply waits for the whole record call, and marks the line settled once the call ends."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents import tools as omni_tools
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME
from omnigent.omni_agents.notice import (
    RECORDING_NOTICE_EVENT_TYPE,
    RECORDING_SETTLED_EVENT_TYPE,
    recording_line,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_task_sources import _said

pytestmark = pytest.mark.asyncio

_EVENTS = (RECORDING_NOTICE_EVENT_TYPE, RECORDING_SETTLED_EVENT_TYPE)


def _recording_items(db_uri: str, chat: str) -> list[tuple[str, str, dict[str, Any]]]:
    items = SqlAlchemyConversationStore(db_uri).list_items(chat, limit=200, type="resource_event")
    return [
        (item.data.event_type, item.data.resource_id, item.data.resource or {})
        for item in items.data
        if item.data.event_type in _EVENTS
    ]


async def test_the_line_names_the_task_and_who_its_handed_to() -> None:
    assert recording_line("Look into slow sign-in") == (
        "On it: recording \u201cLook into slow sign-in\u201d\u2026"
    )
    assert recording_line("Ship 2.1", "Release desk") == (
        "Handing \u201cShip 2.1\u201d to Release desk\u2026"
    )


async def test_the_line_shows_before_filing_and_settles_with_the_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_file_task = omni_tools.OmniTaskTools._file_task
    seen_before_filing: list[list[tuple[str, str, dict[str, Any]]]] = []

    async def filing(self: Any, conversation: Any, *args: Any, **kwargs: Any) -> Any:
        seen_before_filing.append(_recording_items(db_uri, conversation.id))
        return await real_file_task(self, conversation, *args, **kwargs)

    monkeypatch.setattr(omni_tools.OmniTaskTools, "_file_task", filing)
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        _said(db_uri, chat, "Please look into why sign-in is slow this morning.")
        failed, receipt = await _call(
            client, chat, omni_tools.TASK_TOOL_NAME, title="Look into slow sign-in"
        )
        assert not failed, receipt
    finally:
        for stop in unregister:
            stop()

    [(event, line_id, line)] = seen_before_filing[0]
    assert event == RECORDING_NOTICE_EVENT_TYPE
    assert line == {"text": "On it: recording \u201cLook into slow sign-in\u201d\u2026"}
    assert _recording_items(db_uri, chat[ORCHESTRATION_SOURCE_HEADER])[1:] == [
        (RECORDING_SETTLED_EVENT_TYPE, line_id, {"ticket_id": receipt["id"]})
    ]


async def test_a_hand_off_line_is_marked_so_its_card_shows_below_the_reply(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def sent(*_args: Any) -> None:
        return None

    monkeypatch.setattr(omni_tools.OmniTaskTools, "_send_hand_off", sent)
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
            client, chat, omni_tools.TASK_TOOL_NAME, title="Ship 2.1", handed_to=deploys["id"]
        )
        assert not failed, receipt
    finally:
        for stop in unregister:
            stop()

    (event, _, line), *_ = _recording_items(db_uri, chat[ORCHESTRATION_SOURCE_HEADER])
    assert event == RECORDING_NOTICE_EVENT_TYPE
    assert line == {"text": "Handing \u201cShip 2.1\u201d to Deploys\u2026", "hand_off": True}


async def test_a_record_that_files_nothing_settles_its_line_without_a_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refused(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        # Stands in for a board that refuses the ticket, which this setup can't make happen.
        return {"result": {"output": "Couldn't file it"}, "isError": True}

    monkeypatch.setattr(omni_tools.OmniTaskTools, "_file_task", refused)
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        failed, _ = await _call(client, chat, omni_tools.TASK_TOOL_NAME, title="Look into it")
        assert failed
    finally:
        for stop in unregister:
            stop()

    (_, line_id, _), settled = _recording_items(db_uri, chat[ORCHESTRATION_SOURCE_HEADER])
    assert settled == (RECORDING_SETTLED_EVENT_TYPE, line_id, {"ticket_id": None})


async def test_a_record_that_breaks_before_filing_still_settles_its_line(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the source lookup broke")

    monkeypatch.setattr(omni_tools.OmniTaskTools, "_task_source", broken)
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        try:
            failed, _ = await _call(client, chat, omni_tools.TASK_TOOL_NAME, title="Look into it")
        except RuntimeError:
            failed = True
        assert failed
    finally:
        for stop in unregister:
            stop()

    (_, line_id, _), settled = _recording_items(db_uri, chat[ORCHESTRATION_SOURCE_HEADER])
    assert settled == (RECORDING_SETTLED_EVENT_TYPE, line_id, {"ticket_id": None})
