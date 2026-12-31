"""The failure watch flags an agent's own chat or standing job that keeps failing, once.

The real server app's Factory runtime and stores; only turn delivery is a recorder, since
no runner runs here. The owner's chat with the agent and its automations fail outside any
task, so the watch files one flagged task for each, which the owner's Tasks list shows
under Needs you, and closes it once a turn or run succeeds.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.entities import ErrorData, MessageData, NewConversationItem
from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from omnigent.factory.ticket_store import (
    NOTIFICATION_SKIPPED,
    EventActor,
    SqlAlchemyProjectTicketStore,
)
from omnigent.factory.ticket_workers import TicketWorkers
from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from omnigent.omni_agents.failure_watch import MARKER_KEY, STUCK_LABEL, FailureWatch
from omnigent.omni_agents.own_failures import OWN_FAILURE_LABEL
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_budget import _router, _Sent
from tests.server.test_omni_agent_sessions import _agent_project
from tests.server.test_omni_failure_watch import _RecordingDelivery

_BUDGET_REPLY = "This model's budget is used up. Pick another model to keep going."
#: What the runner leaves on a session whose turn the gateway refused for budget, after the
#: turn's items: a later append clears the activity error, as a new turn does.
_BUDGET_FAILED = {
    LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
    "omnigent.last_task_error_code": "native_turn_error",
    "omnigent.last_task_error_message": _BUDGET_REPLY,
}
_CLEARED = dict.fromkeys(_BUDGET_FAILED, "")
#: What the runner leaves on a session whose turn its runner was cut from.
_INTERRUPTED = {
    LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
    "omnigent.last_task_error_code": "runner_interrupted",
    "omnigent.last_task_error_message": "The runner stopped before the turn finished.",
}
_CHAT_FLAG = "Omni's chat has stopped: its model's budget is used up"


def _message(role: str, text: str) -> NewConversationItem:
    if role == "user":
        data = MessageData(role="user", content=[{"type": "input_text", "text": text}])
    else:
        data = MessageData(
            role="assistant", agent="omni", content=[{"type": "output_text", "text": text}]
        )
    return NewConversationItem(response_id=uuid.uuid4().hex, type="message", data=data)


async def _agent(client_for: Any, db_uri: str, **watch_args: Any) -> Any:  # noqa: F811
    client = client_for("factory", scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri))
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    stages = project_stages(factory_settings(project.config))
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    # An agent with past work on its board, as the watch's rotation reads boards with tasks.
    tickets.create_ticket(
        project_id,
        title="Earlier work",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=stages.end_stages[0].id,
    )
    conversations = SqlAlchemyConversationStore(db_uri)
    watch = FailureWatch(factory, conversations, _RecordingDelivery(), **watch_args)
    watch.client = client
    return factory, project_id, stages, tickets, conversations, watch


def _thread(db_uri: str, conversations: SqlAlchemyConversationStore, project_id: str) -> str:
    """The owner's own chat with the agent, labelled as claiming it does."""
    chat = conversations.create_conversation(
        title="Omni",
        agent_id=IDENTITY_AGENT_ID,
        project_id=project_id,
        labels={THREAD_LABEL_KEY: project_id},
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    permissions.grant(ALICE, chat.id, LEVEL_OWNER)
    return chat.id


def _flags(tickets: SqlAlchemyProjectTicketStore, project_id: str) -> list[Any]:
    return [
        ticket
        for ticket in tickets.list_tickets(project_id, limit=100).items
        if any(label["key"] == OWN_FAILURE_LABEL for label in ticket.labels)
    ]


def _label(ticket: Any, key: str) -> str | None:
    return next((label["value"] for label in ticket.labels if label["key"] == key), None)


def _needs_you(factory: Any, project_id: str) -> list[str]:
    return [
        row["title"]
        for row in list_tasks(factory, ALICE, project_id=project_id)["data"]
        if row.get("needs_you")
    ]


@pytest.mark.asyncio
async def test_a_chat_failing_on_budget_is_flagged_once_and_closed_once_it_answers(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    factory, project_id, stages, tickets, conversations, watch = await _agent(client_for, db_uri)
    chat = _thread(db_uri, conversations, project_id)
    conversations.append(chat, [_message("user", "Morning"), _message("assistant", "Morning!")])
    # One refused turn is a blip, not a stop: nothing is flagged yet.
    conversations.append(
        chat, [_message("user", "What's due?"), _message("assistant", _BUDGET_REPLY)]
    )
    conversations.set_labels(chat, _BUDGET_FAILED)
    await watch.check_once()
    assert _flags(tickets, project_id) == []

    # A second refused turn in a row: one flag, naming the budget, under Needs you.
    conversations.append(chat, [_message("user", "Hello?"), _message("assistant", _BUDGET_REPLY)])
    conversations.set_labels(chat, _BUDGET_FAILED)
    await watch.check_once()
    (flag,) = _flags(tickets, project_id)
    assert _label(flag, STUCK_LABEL) == _CHAT_FLAG
    assert (_label(flag, NEEDS_HUMAN_LABEL) or "").startswith(f"{_CHAT_FLAG}. Raise that budget")
    assert flag.title == _CHAT_FLAG
    assert _needs_you(factory, project_id) == [_CHAT_FLAG]

    # Later passes, and a further refused turn, add nothing.
    conversations.append(chat, [_message("user", "Still?"), _message("assistant", _BUDGET_REPLY)])
    conversations.set_labels(chat, _BUDGET_FAILED)
    for _ in range(2):
        await watch.check_once()
    (again,) = _flags(tickets, project_id)
    assert again.id == flag.id
    events = tickets.list_events(project_id, flag.id, limit=100).items
    assert [e.payload[MARKER_KEY]["kind"] for e in events if MARKER_KEY in e.payload] == ["stuck"]

    # The chat answers again: the flag closes as done with one line, and isn't raised again.
    conversations.append(chat, [_message("user", "Now?"), _message("assistant", "Here now.")])
    conversations.set_labels(chat, _CLEARED)
    for _ in range(2):
        await watch.check_once()
    (closed,) = _flags(tickets, project_id)
    assert closed.id == flag.id
    assert closed.stage_id in {stage.id for stage in stages.end_stages}
    assert _label(closed, STUCK_LABEL) is None and _label(closed, NEEDS_HUMAN_LABEL) is None
    lines = [
        e.payload["text"]
        for e in tickets.list_events(project_id, flag.id, limit=100).items
        if MARKER_KEY in e.payload
    ]
    assert lines == [f"Flagged Stuck: {_CHAT_FLAG}.", "Omni's chat is answering again."]
    assert _needs_you(factory, project_id) == []


@pytest.mark.asyncio
async def test_a_chat_failing_with_different_errors_is_not_flagged(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    _, project_id, _, tickets, conversations, watch = await _agent(client_for, db_uri)
    chat = _thread(db_uri, conversations, project_id)
    error = ErrorData(source="llm", code="context_length_exceeded", message="Too long")
    conversations.append(
        chat,
        [
            _message("user", "One"),
            NewConversationItem(response_id="t1", type="error", data=error),
            _message("user", "Two"),
            _message("assistant", _BUDGET_REPLY),
        ],
    )
    conversations.set_labels(chat, _BUDGET_FAILED)
    await watch.check_once()
    assert _flags(tickets, project_id) == []


def _sweep(db_uri: str, project_id: str) -> tuple[SqlAlchemyScheduledTaskStore, str]:
    store = SqlAlchemyScheduledTaskStore(db_uri)
    task_id = uuid.uuid4().hex
    store.create(
        task_id,
        SWEEP_AUTOMATION_NAME,
        "Check every source.",
        "FREQ=YEARLY",
        ALICE,
        IDENTITY_AGENT_ID,
        "UTC",
        project_id=project_id,
    )
    return store, task_id


def _run(store: SqlAlchemyScheduledTaskStore, task_id: str, at: int, status: str) -> None:
    store.create_run(
        uuid.uuid4().hex,
        task_id,
        status,
        at,
        fired_at=at,
        finished_at=at + 180,
        error="No output" if status == "failed" else None,
        error_code="no_first_output" if status == "failed" else None,
    )


@pytest.mark.asyncio
async def test_a_sweep_failing_three_runs_in_a_row_is_flagged_once_and_closed_after_a_success(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    factory, project_id, stages, tickets, _, watch = await _agent(client_for, db_uri)
    store, task_id = _sweep(db_uri, project_id)
    start = int(time.time()) - 6 * 3600
    _run(store, task_id, start, "succeeded")
    _run(store, task_id, start + 3600, "failed")
    _run(store, task_id, start + 7200, "failed")
    # Two failed runs aren't enough.
    await watch.check_once()
    assert _flags(tickets, project_id) == []

    _run(store, task_id, start + 3 * 3600, "failed")
    for _ in range(2):
        await watch.check_once()
    (flag,) = _flags(tickets, project_id)
    sentence = "Omni's scheduled sweep has failed 3 runs in a row (no output)"
    assert _label(flag, STUCK_LABEL) == sentence
    assert _needs_you(factory, project_id) == [sentence]

    # A fourth failure is still the same flag.
    _run(store, task_id, start + 4 * 3600, "failed")
    await watch.check_once()
    assert [t.id for t in _flags(tickets, project_id)] == [flag.id]

    _run(store, task_id, start + 5 * 3600, "succeeded")
    for _ in range(2):
        await watch.check_once()
    (closed,) = _flags(tickets, project_id)
    assert closed.stage_id in {stage.id for stage in stages.end_stages}
    assert _label(closed, STUCK_LABEL) is None
    assert _needs_you(factory, project_id) == []


@pytest.mark.asyncio
async def test_interrupted_turns_are_not_a_stopped_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    _, project_id, _, tickets, conversations, watch = await _agent(client_for, db_uri)
    chat = _thread(db_uri, conversations, project_id)
    cut = ErrorData(source="harness", code="runner_interrupted", message="Runner stopped")
    for text in ("One", "Two", "Three"):
        conversations.append(
            chat,
            [
                _message("user", text),
                NewConversationItem(response_id=uuid.uuid4().hex, type="error", data=cut),
            ],
        )
        conversations.set_labels(chat, _INTERRUPTED)
    # The newest turn wrote nothing at all, and the runner's record says it was cut too.
    conversations.append(chat, [_message("user", "Four")])
    conversations.set_labels(chat, _INTERRUPTED)
    for _ in range(2):
        await watch.check_once()
    assert _flags(tickets, project_id) == []


@pytest.mark.asyncio
async def test_a_budget_failure_after_silent_turns_is_not_counted_with_them(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    _, project_id, _, tickets, conversations, watch = await _agent(client_for, db_uri)
    chat = _thread(db_uri, conversations, project_id)
    # A turn that wrote nothing is not "the same error" as the refusal after it.
    conversations.append(
        chat,
        [
            _message("user", "One"),
            _message("user", "Two"),
            _message("assistant", _BUDGET_REPLY),
        ],
    )
    conversations.set_labels(chat, _BUDGET_FAILED)
    await watch.check_once()
    assert _flags(tickets, project_id) == []


@pytest.mark.asyncio
async def test_the_flag_wakes_and_starts_no_coordinator(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[str] = []

    async def start_role(_project: Any, identity_id: str, **_kwargs: Any) -> str | None:
        started.append(identity_id)
        return None

    factory, project_id, stages, tickets, conversations, watch = await _agent(
        client_for, db_uri, start_role=start_role
    )
    app = watch.client._transport.app
    factory.start_beta_hooks()
    workers = TicketWorkers(app, factory)
    scheduled: list[str | None] = []
    monkeypatch.setattr(
        workers,
        "_schedule_coordinator",
        lambda _project, ticket_id=None: scheduled.append(ticket_id),
    )
    workers.start()
    agent = SimpleNamespace(factory=factory, id=project_id, db_uri=db_uri, app=app)

    async def settle() -> None:
        for _ in range(20):
            await asyncio.sleep(0.02)
        await asyncio.gather(*list(workers._tasks), return_exceptions=True)
        await app.state.factory_push.run_pass()

    chat = _thread(db_uri, conversations, project_id)
    for text in ("One", "Two"):
        conversations.append(chat, [_message("user", text), _message("assistant", _BUDGET_REPLY)])
        conversations.set_labels(chat, _BUDGET_FAILED)
    # No coordinator runs yet: the open flag alone must not bring one up.
    for _ in range(2):
        await watch.check_once()
    (flag,) = _flags(tickets, project_id)
    assert _label(flag, STUCK_LABEL) == _CHAT_FLAG
    assert started == []

    router = _router(agent)
    with _Sent(agent) as sent:
        await settle()
        # A person's reply on the flag just stays there.
        replied = await watch.client.post(
            f"/v1/projects/{project_id}/tickets/{flag.id}/comments",
            json={"text": "I'll raise it tomorrow."},
            headers=HEADERS,
        )
        assert replied.status_code == 200, replied.text
        await settle()
        conversations.append(chat, [_message("user", "Now?"), _message("assistant", "Here.")])
        conversations.set_labels(chat, _CLEARED)
        await watch.check_once()
        await settle()

    closed = tickets.get_ticket(project_id, flag.id)
    assert closed is not None and closed.stage_id in {stage.id for stage in stages.end_stages}
    events = tickets.list_events(project_id, flag.id, limit=100).items
    assert {event.notification_state for event in events} == {NOTIFICATION_SKIPPED}
    assert [session for session, _ in sent.turns if session == router] == []
    assert scheduled == []

    # The same hooks do reach the coordinator for a task of the board's own.
    filed = await watch.client.post(
        f"/v1/projects/{project_id}/tickets", json={"title": "Real work"}, headers=HEADERS
    )
    assert filed.status_code in (200, 201), filed.text
    await settle()
    assert scheduled, "the coordinator hook never ran, so the check above proves nothing"
    await workers.stop()


@pytest.mark.asyncio
async def test_a_flag_whose_chat_was_archived_closes_as_no_longer_watched(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    _, project_id, _, tickets, conversations, watch = await _agent(client_for, db_uri)
    chat = _thread(db_uri, conversations, project_id)
    for text in ("One", "Two"):
        conversations.append(chat, [_message("user", text), _message("assistant", _BUDGET_REPLY)])
        conversations.set_labels(chat, _BUDGET_FAILED)
    await watch.check_once()
    (flag,) = _flags(tickets, project_id)
    conversations.update_conversation(chat, archived=True)
    await watch.check_once()
    lines = [
        e.payload["text"]
        for e in tickets.list_events(project_id, flag.id, limit=100).items
        if MARKER_KEY in e.payload
    ]
    assert lines[-1] == "Omni's chat is no longer watched: it was archived or deleted."


@pytest.mark.asyncio
async def test_a_filed_flag_that_never_landed_is_flagged_on_the_next_pass(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, project_id, _, tickets, conversations, watch = await _agent(client_for, db_uri)
    chat = _thread(db_uri, conversations, project_id)
    for text in ("One", "Two"):
        conversations.append(chat, [_message("user", text), _message("assistant", _BUDGET_REPLY)])
        conversations.set_labels(chat, _BUDGET_FAILED)
    own = watch._own_failures
    real = own._flag

    async def lost(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("write lost")

    own._flag = lost
    await watch.check_once()
    (filed,) = _flags(tickets, project_id)
    assert _label(filed, STUCK_LABEL) is None

    own._flag = real
    await watch.check_once()
    (flag,) = _flags(tickets, project_id)
    assert flag.id == filed.id
    assert _label(flag, STUCK_LABEL) == _CHAT_FLAG
    assert _needs_you(factory, project_id) == [_CHAT_FLAG]

    # A person who clears it is left alone.
    labels = [
        label for label in flag.labels if label["key"] not in (STUCK_LABEL, NEEDS_HUMAN_LABEL)
    ]
    cleared = await watch.client.patch(
        f"/v1/projects/{project_id}/tickets/{flag.id}",
        json={"remove_labels": [STUCK_LABEL, NEEDS_HUMAN_LABEL]},
        headers=HEADERS,
    )
    assert cleared.status_code == 200, cleared.text
    await watch.check_once()
    after = tickets.get_ticket(project_id, flag.id)
    assert after is not None and after.labels == labels
