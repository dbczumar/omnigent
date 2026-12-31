"""Each way an agent's task is filed records its source, and the Tasks API returns and
filters on it: a person's chat, another agent's request, an automation run's hand-off,
and New task on the Tasks page."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.omni_agents import tools as omni_tools
from omnigent.omni_agents.automations import AGENT_RUN_BRIEF_MARKER
from omnigent.omni_agents.guidance import TASK_TOOL_NAME
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import SCHEDULED_TASK_ORIGIN_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_task_categories import _tasks
from tests.server.test_omni_task_record_repeats import _deploys

pytestmark = pytest.mark.asyncio

_SLACK_TRIGGER_PROMPT = (
    '<!-- omnigent-trigger v1 {"source":"slack","event":"posted","scope":"#deploys"} -->\n'
    "This automation watches Slack and starts one Omnigent session per new item.\n"
    "Hand each request to the right agent."
)


def _said(db_uri: str, session: dict[str, str], text: str) -> None:
    """A message typed in the session, as a person's or an automation run's prompt is."""
    SqlAlchemyConversationStore(db_uri).append(
        session[ORCHESTRATION_SOURCE_HEADER],
        [
            NewConversationItem(
                type="message",
                response_id=f"turn-{uuid.uuid4().hex}",
                data=MessageData(
                    role="user",
                    content=[{"type": "input_text", "text": text}],
                    user_authored=True,
                ),
            )
        ],
    )


async def _record(client: Any, session: dict[str, str], **arguments: Any) -> dict[str, Any]:
    failed, receipt = await _call(client, session, TASK_TOOL_NAME, **arguments)
    assert not failed, receipt
    return receipt


async def test_a_persons_chat_files_its_task_with_who_asked_and_what_they_said(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        _said(db_uri, chat, "Please look into why sign-in is slow this morning.")
        asked = await _record(client, chat, title="Look into slow sign-in")
        # The agent names the watched item it acted on; those override what's derived.
        watched = await _record(
            client,
            chat,
            title="Answer the release question",
            source_url="https://chat.example.com/archives/C1/p9",
            source_author="Dana",
            source_quote="When does 2.1 ship?",
        )

        rows = {row["id"]: row for row in await _tasks(client, board)}
        source = rows[asked["id"]]["source"]
        assert source["kind"] == "chat" and source["name"] == "Chat"
        assert source["who"] == ALICE
        assert source["quote"] == "Please look into why sign-in is slow this morning."
        assert isinstance(source["when"], int) and source["when"] > 0
        assert source["url"] is None and source["automation"] is None
        named = rows[watched["id"]]["source"]
        assert (named["kind"], named["who"], named["url"], named["quote"]) == (
            "chat",
            "Dana",
            "https://chat.example.com/archives/C1/p9",
            "When does 2.1 ship?",
        )
    finally:
        for stop in unregister:
            stop()


async def test_another_agents_request_and_an_automations_hand_off_record_their_sources(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No runner takes a turn in the receiving agent's thread here; these stand in for one
    # that accepted the hand-off.
    async def sent(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(omni_tools.OmniTaskTools, "_send_hand_off", sent)
    monkeypatch.setattr(omni_tools, "hand_off_delivered", lambda *_args: True)
    schedules = SqlAlchemyScheduledTaskStore(db_uri)
    client = client_for("factory", scheduled_tasks=schedules)
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        deploys = await _deploys(client, chat)

        # The receiving agent files what the asking agent sent it.
        thread = _session(db_uri, deploys, ALICE)
        asked = await _record(
            client,
            thread,
            title="Roll back 2.1",
            asked_by_session=chat[ORCHESTRATION_SOURCE_HEADER],
        )
        received = {row["id"]: row for row in await _tasks(client, deploys)}[asked["id"]]
        board_name = received["source"]["name"]
        assert received["source"]["kind"] == "agent"
        assert board_name and board_name != "Another agent"
        assert received["source"]["who"] == board_name

        # An automation's run hands the item it found to that agent.
        task = schedules.create(
            uuid.uuid4().hex,
            "Deploy requests",
            _SLACK_TRIGGER_PROMPT,
            "FREQ=DAILY",
            ALICE,
            uuid.uuid4().hex,
            "UTC",
        )
        run = _session(db_uri, board, ALICE)
        SqlAlchemyConversationStore(db_uri).set_labels(
            run[ORCHESTRATION_SOURCE_HEADER], {SCHEDULED_TASK_ORIGIN_LABEL_KEY: task.id}
        )
        _said(db_uri, run, f"Check #deploys for new requests.\n\n{AGENT_RUN_BRIEF_MARKER}")
        handed = await _record(
            client,
            run,
            title="Ship the hotfix",
            handed_to=deploys,
            source_url="https://chat.example.com/archives/C7/p1",
            source_author="Sam",
            source_quote="Can we ship the hotfix today?",
        )
        rows = {row["id"]: row for row in await _tasks(client, board)}
        source = rows[handed["id"]]["source"]
        assert {key: source[key] for key in source if key != "when"} == {
            "kind": "slack",
            "name": "Slack",
            "where": "#deploys",
            "who": "Sam",
            "url": "https://chat.example.com/archives/C7/p1",
            "quote": "Can we ship the hotfix today?",
            "automation": {"id": task.id, "name": "Deploy requests"},
        }

        # A person's own turn in that session is a chat like any other.
        _said(db_uri, run, "Also track the docs update.")
        own = await _record(client, run, title="Update the docs")
        rows = {row["id"]: row for row in await _tasks(client, board)}
        assert rows[own["id"]]["source"]["kind"] == "chat"

        slack = await _tasks(client, board, source="slack")
        assert [row["id"] for row in slack] == [handed["id"]]
    finally:
        for stop in unregister:
            stop()


async def test_new_task_on_the_tasks_page_is_the_persons_own_and_the_filter_finds_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        filed = await client.post(
            f"/v1/omni-agents/{board}/tasks",
            headers=HEADERS,
            json={"title": "Summarize the release notes"},
        )
        assert filed.status_code == 200, filed.text
        task_id = filed.json()["id"]
        chat = _session(db_uri, board, ALICE)
        chatted = await _record(client, chat, title="Tidy the docs")
        # A task filed before sources were recorded has none.
        old = await client.post(
            f"/v1/projects/{board}/tickets", headers=HEADERS, json={"title": "Old task"}
        )
        assert old.status_code == 200, old.text

        rows = {row["id"]: row for row in await _tasks(client, board)}
        mine = rows[task_id]["source"]
        assert (mine["kind"], mine["name"], mine["who"]) == ("person", "You", ALICE)
        assert isinstance(mine["when"], int) and mine["when"] > 0
        assert rows[old.json()["id"]]["source"] is None

        assert [row["id"] for row in await _tasks(client, board, source="person")] == [task_id]
        assert [row["id"] for row in await _tasks(client, board, source="chat")] == [chatted["id"]]
        assert await _tasks(client, board, source="gmail") == []
    finally:
        for stop in unregister:
            stop()
