"""Each way an agent's task is filed records its source, and the Tasks API returns and
filters on it: a person's chat, another agent's request, an automation run's hand-off,
and New task on the Tasks page."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.harnesses.claude_native.bridge import read_transcript_items_since
from omnigent.harnesses.claude_native.forwarder import _external_conversation_item_event
from omnigent.omni_agents import tools as omni_tools
from omnigent.omni_agents.automations import AGENT_RUN_BRIEF_MARKER
from omnigent.omni_agents.guidance import TASK_TOOL_NAME
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runtime import pending_inputs
from omnigent.server.routes._sessions.orchestration import _persist_external_conversation_item
from omnigent.server.schemas import SessionEventInput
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


async def _mirrored(
    db_uri: str, session: dict[str, str], text: str, tmp_path: Path, *, person: bool = True
) -> None:
    """A message sent to a native chat, by the person from the web unless *person* is false,
    as its transcript mirror stores it."""
    conversation_id = session[ORCHESTRATION_SOURCE_HEADER]
    store = SqlAlchemyConversationStore(db_uri)
    conv = store.get_conversation(conversation_id)
    assert conv is not None
    content = [{"type": "input_text", "text": text}]
    pending_inputs.record(conversation_id, content, created_by=ALICE, user_authored=person)
    transcript = tmp_path / f"{uuid.uuid4().hex}.jsonl"
    record = {
        "uuid": uuid.uuid4().hex,
        "type": "user",
        "message": {"role": "user", "content": text},
    }
    transcript.write_text(json.dumps(record) + "\n", encoding="utf-8")
    [parsed] = read_transcript_items_since(transcript, 0, agent_name="Claude")[2]
    body = SessionEventInput.model_validate(_external_conversation_item_event(parsed))
    await _persist_external_conversation_item(conversation_id, conv, body, store, created_by=ALICE)


async def test_two_tasks_from_one_chat_each_quote_their_own_message(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        _said(db_uri, chat, "Please file a note on how JSON escapes quotes.")
        first = await _record(client, chat, title="Write the JSON escaping note")
        # Later sends to a native chat are stored by its transcript mirror.
        await _mirrored(db_uri, chat, "Now file one on YAML anchors.", tmp_path)
        second = await _record(client, chat, title="Write the YAML anchors note")
        await _mirrored(db_uri, chat, "And a TOML one, please.", tmp_path)
        third = await _record(client, chat, title="Write the TOML note")
        # Another agent's message has a sender too, but no person typed it.
        await _mirrored(
            db_uri,
            chat,
            "[Message from session abc] Also add an INI note.",
            tmp_path,
            person=False,
        )
        fourth = await _record(client, chat, title="Add a TOML example")

        rows = {row["id"]: row for row in await _tasks(client, board)}
        sources = [rows[task["id"]]["source"] for task in (first, second, third, fourth)]
        assert [source["quote"] for source in sources] == [
            "Please file a note on how JSON escapes quotes.",
            "Now file one on YAML anchors.",
            "And a TOML one, please.",
            "And a TOML one, please.",
        ]
        assert sources[0]["when"] <= sources[1]["when"] <= sources[2]["when"]
        # The mirror's items are the running turn's input echoes, so they never say
        # user_authored, which would end that turn's recovery record.
        mirrored = [
            (item.data.sent_by_person, item.data.user_authored)
            for item in SqlAlchemyConversationStore(db_uri)
            .list_items(chat[ORCHESTRATION_SOURCE_HEADER], limit=20, type="message")
            .data
            if isinstance(item.data, MessageData) and item.data.role == "user"
        ][1:]
        assert mirrored == [(True, False), (True, False), (False, False)]
    finally:
        for stop in unregister:
            stop()
        pending_inputs.reset_for_tests()


def _woke(db_uri: str, session: dict[str, str], text: str, *, is_meta: bool = False) -> None:
    """A wake no person sent, as a timer's (hidden) or a native chat's own one is stored."""
    SqlAlchemyConversationStore(db_uri).append(
        session[ORCHESTRATION_SOURCE_HEADER],
        [
            NewConversationItem(
                type="message",
                response_id=f"turn-{uuid.uuid4().hex}",
                data=MessageData(
                    role="user", content=[{"type": "input_text", "text": text}], is_meta=is_meta
                ),
            )
        ],
    )


async def test_a_task_filed_in_a_turn_no_person_started_never_quotes_their_earlier_message(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    schedules = SqlAlchemyScheduledTaskStore(db_uri)
    client = client_for("factory", scheduled_tasks=schedules)
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        elsewhere = _session(db_uri, board, ALICE)
        earlier = "Another small one: the task card's Next line repeats its title."
        _said(db_uri, chat, earlier)

        def timer(session: dict[str, str], note: str) -> str:
            return schedules.create(
                uuid.uuid4().hex,
                f"Timer: {note}",
                "[System: timer fired]",
                "FREQ=DAILY",
                ALICE,
                uuid.uuid4().hex,
                "UTC",
                session_mode="continue",
                session_id=session[ORCHESTRATION_SOURCE_HEADER],
                kind="timer",
                first_run_at=int(time.time()) + 3600,
            ).id

        morning = timer(chat, "morning brief")
        _woke(
            db_uri, chat, f"[System: timer {morning} fired]\nnote: 'morning brief'", is_meta=True
        )
        timed = await _record(client, chat, title="Prep for today's meetings")
        # The agent names the item it found; that is the source's item.
        found = await _record(
            client,
            chat,
            title="Draft reviews for the waiting PRs",
            source_url="https://code.example.com/org/repo/pull/7",
            source_quote="Review requested",
        )
        # Another chat's timer id doesn't name that timer here.
        other = timer(elsewhere, "someone else's")
        _woke(db_uri, chat, f"[System: timer {other} fired]", is_meta=True)
        foreign = await _record(client, chat, title="Check the queue")
        # A native chat's own scheduled wake.
        _woke(db_uri, chat, "[System: scheduled prompt fired]")
        native = await _record(client, chat, title="Tidy the inbox")
        # A watched event started the turn: no one asked, so no source is guessed.
        _woke(db_uri, chat, "[System: watch w1 fired] new mail", is_meta=True)
        watched = await _record(client, chat, title="Reply to the new mail")
        # The mail it found is still that task's source.
        mailed = await _record(
            client,
            chat,
            title="Answer the invoice question",
            source_url="https://mail.example.com/m/42",
            source_author="Dana",
            source_quote="Can you check the invoice?",
        )
        # A person's own words that look like a wake are still the person's.
        _said(db_uri, chat, "[System: watch w2 fired] is what it printed; file a task for it")
        echoed = await _record(client, chat, title="Look at the printed wake")
        # The person's next message starts a chat turn again.
        _said(db_uri, chat, "Please also book the room.")
        booked = await _record(client, chat, title="Book the room")

        rows = {row["id"]: row for row in await _tasks(client, board)}
        sources = {
            name: rows[task["id"]]["source"]
            for name, task in {
                "timed": timed,
                "found": found,
                "foreign": foreign,
                "native": native,
                "watched": watched,
                "mailed": mailed,
                "echoed": echoed,
                "booked": booked,
            }.items()
        }
        for name in ("timed", "found", "foreign", "native"):
            assert sources[name]["kind"] == "schedule", (name, sources[name])
            assert sources[name]["quote"] != earlier and sources[name]["who"] != ALICE, name
        assert sources["timed"]["automation"] == {"id": morning, "name": "Timer: morning brief"}
        assert sources["timed"]["quote"] is None
        assert (sources["found"]["url"], sources["found"]["quote"]) == (
            "https://code.example.com/org/repo/pull/7",
            "Review requested",
        )
        assert sources["foreign"]["automation"] is None
        assert sources["native"]["automation"] is None and sources["native"]["quote"] is None
        assert sources["watched"] is None
        mailed_source = sources["mailed"]
        assert (mailed_source["url"], mailed_source["who"], mailed_source["quote"]) == (
            "https://mail.example.com/m/42",
            "Dana",
            "Can you check the invoice?",
        )
        assert sources["echoed"]["kind"] == "chat", sources["echoed"]
        assert sources["echoed"]["quote"].startswith("[System: watch w2 fired]")
        assert (sources["booked"]["kind"], sources["booked"]["quote"]) == (
            "chat",
            "Please also book the room.",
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
