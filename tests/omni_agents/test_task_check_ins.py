"""A person's task gets a check-in that wakes its chat with what's new, and ends with the task."""

from __future__ import annotations

import contextlib
import re
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.factory.ticket_store import EventActor, TicketChange
from omnigent.omni_agents import task_check_ins
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.hand_offs import STUCK_VIA_LABEL
from omnigent.omni_agents.task_check_ins import (
    CHECK_IN_LABEL_KEY,
    CHECK_IN_RRULE,
    check_in_id,
    check_in_interval,
    ensure,
    fire,
)
from omnigent.omni_agents.task_outcomes import post_outcome
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.conftest import mock_llm, runtime_init  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.scheduled.test_claimed_fire import _claim, _deps, _runs, store  # noqa: F401
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_sessions import _agent_project, _register
from tests.server.test_omni_failure_watch import _at_limit
from tests.server.test_omni_progress_cards import _FINAL, _finish, _session, _sub_task

pytestmark = pytest.mark.asyncio


class _Delivery:
    """Records the wakes a check-in sends, in place of starting the chat's turn."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    async def deliver(self, session_id: str, request: Any) -> bool:
        self.sent.append((session_id, request))
        return True


class _Recorder:
    """Records how a fire ends: its status, the chat it reached and its error code."""

    def __init__(self) -> None:
        self.ended: list[tuple[str, str | None, str | None]] = []

    async def finish(
        self,
        status: str,
        *,
        conversation_id: str | None = None,
        error: str | None = None,
        error_code: str | None = None,
    ) -> None:
        self.ended.append((status, conversation_id, error_code))


@pytest.fixture()
async def harness(client_for: Any, db_uri: str) -> Any:  # noqa: F811
    client = client_for("factory", scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri))
    unregister = _register(client)
    yield client
    for stop in unregister:
        stop()


async def _recorded(
    client: Any,
    db_uri: str,
    title: str = "Export ramp",
    *,
    monkeypatch: pytest.MonkeyPatch | None = None,
    **extra: Any,
) -> Any:
    """A task recorded in a new person's chat, with its check-in made by the hand-off.

    With *monkeypatch*, the board is at its spend limit, so the task is recorded paused.
    """
    board = _agent_project(db_uri)
    chat = _agent_in(db_uri, board)
    activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    if monkeypatch is not None:
        await _at_limit(client, board, monkeypatch)
    failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title=title, **extra)
    assert not failed, receipt
    factory = client._transport.app.state.factory
    return SimpleNamespace(
        board=board,
        chat=chat,
        chat_id=chat[ORCHESTRATION_SOURCE_HEADER],
        task=receipt["id"],
        receipt=receipt,
        factory=factory,
        office=_session(db_uri, board, ALICE, role=True),
        app_state=SimpleNamespace(factory=factory, turn_delivery=_Delivery()),
    )


def _schedule(h: Any) -> Any:
    return h.factory.scheduled_task_store.get(check_in_id(h.board, h.task))


def _project(h: Any) -> Any:
    return h.factory.project(h.board, refresh_gate=False)


def _ticket(h: Any) -> Any:
    return h.factory.tickets.get_ticket(h.board, h.task)


def _copy_of(h: Any, schedule: Any, **changes: Any) -> Any:
    """*schedule* again, as the store makes it, with *changes* made to it."""
    fields = {
        "scheduled_task_id": schedule.id,
        "name": schedule.name,
        "prompt": schedule.prompt,
        "rrule": schedule.rrule,
        "user_id": schedule.user_id,
        "agent_id": schedule.agent_id,
        "timezone": schedule.timezone,
        "overlap_mode": schedule.overlap_mode,
        "session_mode": schedule.session_mode,
        "session_id": schedule.session_id,
        "host_id": schedule.host_id,
        **changes,
    }
    return h.factory.scheduled_task_store.create(**fields)


async def _something_new(harness: Any, h: Any) -> None:
    """Finish a sub-task, so the next fire has a finished step to post."""
    child = await _sub_task(harness, h.office, h.board, h.task, "Write the notes")
    await _finish(harness, h.office, child, _FINAL)


def test_the_interval_is_read_in_words_for_the_chip() -> None:
    assert check_in_interval(CHECK_IN_RRULE) == "every 15 minutes"
    assert check_in_interval("FREQ=HOURLY;INTERVAL=1") == "every hour"
    assert check_in_interval("FREQ=HOURLY;INTERVAL=2") == "every 2 hours"
    assert check_in_interval("FREQ=YEARLY") == "on its schedule"


async def test_a_person_task_gets_one_schedule_shaped_for_check_ins(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)
    task = _schedule(h)
    assert task is not None
    assert task.id == check_in_id(h.board, h.task)
    assert re.fullmatch(r"[0-9a-f]{32}", task.id)
    assert task.rrule == CHECK_IN_RRULE
    assert task.overlap_mode == "skip"
    assert task.session_mode == "continue"
    assert task.session_id == h.chat_id
    assert task.name.startswith('Check in on "Export ramp"')
    assert h.receipt["check_in"]["id"] == task.id
    assert {"key": CHECK_IN_LABEL_KEY, "value": task.id} in _ticket(h).labels

    # Making it again finds the schedule the task's id names: nothing new is made.
    chat = h.factory.conversation_store.get_conversation(h.chat_id)
    assert ensure(h.factory, _project(h), h.task, chat) == (task, False)
    assert _schedule(h).id == task.id


async def test_a_chat_without_an_agent_gets_no_check_in(harness: Any, db_uri: str) -> None:
    h = await _recorded(harness, db_uri)
    conversations = h.factory.conversation_store
    bare = conversations.create_conversation(title="Bare", agent_id=None, project_id=h.board)
    other = uuid.uuid4().hex
    assert ensure(h.factory, _project(h), other, bare) is None


async def test_a_task_waiting_for_the_go_gets_no_check_in(harness: Any, db_uri: str) -> None:
    h = await _recorded(harness, db_uri, title="Hold until Friday", wait_for_go=True)
    assert "check_in" not in h.receipt
    assert "won't start until you say go" in h.receipt["reply"]
    assert h.factory.scheduled_task_store.get(check_in_id(h.board, h.task)) is None


async def test_a_fire_without_a_check_in_marker_is_not_its_to_handle(harness: Any) -> None:
    recorder = _Recorder()
    other = SimpleNamespace(prompt="Send the weekly digest.")
    assert await fire(SimpleNamespace(), other, recorder) is False
    assert recorder.ended == []


async def test_a_fire_with_nothing_new_delivers_nothing_and_is_skipped(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)
    recorder = _Recorder()
    assert await fire(h.app_state, _schedule(h), recorder) is True
    assert h.app_state.turn_delivery.sent == []
    assert recorder.ended == [("skipped", None, "nothing_new")]


async def test_something_new_is_one_hidden_wake_and_the_next_quiet_fire_is_skipped(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)
    await _sub_task(harness, h.office, h.board, h.task, "Merge the ramp to 0%")
    notes = await _sub_task(harness, h.office, h.board, h.task, "Write the notes")
    await _finish(harness, h.office, notes, _FINAL)
    schedule = _schedule(h)

    first = _Recorder()
    assert await fire(h.app_state, schedule, first) is True
    [(chat_id, request)] = h.app_state.turn_delivery.sent
    assert chat_id == h.chat_id
    assert re.fullmatch(r"[0-9a-f]{32}", request.stable_id)
    assert "Finished: Write the notes" in request.text
    assert "Check-in on T-" in request.text
    assert first.ended == [("succeeded", h.chat_id, None)]

    second = _Recorder()
    assert await fire(h.app_state, schedule, second) is True
    assert len(h.app_state.turn_delivery.sent) == 1
    assert second.ended == [("skipped", None, "nothing_new")]


async def test_a_top_level_end_deletes_the_check_in_and_its_label(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)
    assert _schedule(h) is not None
    await _finish(harness, h.office, h.task, _FINAL)
    assert _schedule(h) is None
    assert all(label["key"] != CHECK_IN_LABEL_KEY for label in _ticket(h).labels)


async def test_a_stuck_top_level_task_deletes_its_check_in(harness: Any, db_uri: str) -> None:
    h = await _recorded(harness, db_uri)
    factory = h.factory

    def flag(_p: Any, locked: Any, _latest: Any) -> TicketChange:
        labels = [*locked.labels, {"key": STUCK_LABEL, "value": "the login expired"}]
        return TicketChange(labels=labels, payload={})

    factory.tickets.edit_ticket(h.board, h.task, actor=EventActor(), edit=flag)
    event = factory.tickets.list_events(h.board, h.task, newest_first=True, limit=1).items[0]
    post_outcome(factory, _project(h), event)
    assert _schedule(h) is None


async def test_a_sub_task_ending_leaves_the_check_in_running(harness: Any, db_uri: str) -> None:
    h = await _recorded(harness, db_uri)
    child = await _sub_task(harness, h.office, h.board, h.task, "Merge the ramp to 0%")
    await _finish(harness, h.office, child, _FINAL)
    assert _schedule(h) is not None


async def test_automations_off_for_the_owner_delivers_nothing(
    store: SqlAlchemyScheduledTaskStore,  # noqa: F811
) -> None:
    """The scheduler's automations gate runs before a check-in is read, so it stops the wake."""
    from omnigent.server.scheduled.fire import ClaimedRunExecutor

    prompt = task_check_ins._prompt(uuid.uuid4().hex, uuid.uuid4().hex)
    claimed = _claim(store, prompt=prompt)
    delivery = _Delivery()
    conversations = SimpleNamespace(get_conversation=lambda _id: None)
    executor = ClaimedRunExecutor(
        _deps(
            store,
            conversation_store=conversations,
            app_state=SimpleNamespace(automations=lambda: False, turn_delivery=delivery),
        ),
        fire_identity=_no_identity,
        launch_dispatch=_no_dispatch,
    )
    await executor.fire(claimed.task, claimed.lease)
    [run] = _runs(store, claimed.task)
    assert (run.status, run.error_code) == ("skipped", "automations_disabled")
    assert delivery.sent == []


@contextlib.asynccontextmanager
async def _no_identity(_task: Any) -> Any:
    yield


async def _no_dispatch(*_args: Any, **_kwargs: Any) -> None:
    return None


async def test_a_schedule_with_the_check_in_prompt_but_another_id_is_not_a_check_in(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)
    await _something_new(harness, h)
    stranger = _copy_of(h, _schedule(h), scheduled_task_id=uuid.uuid4().hex)
    recorder = _Recorder()
    assert await fire(h.app_state, stranger, recorder) is False
    assert h.app_state.turn_delivery.sent == []
    assert recorder.ended == []


async def test_a_check_in_id_owned_by_another_user_is_not_a_check_in(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)
    await _something_new(harness, h)
    original = _schedule(h)
    h.factory.scheduled_task_store.delete(original.id)
    other_user = _copy_of(h, original, user_id=uuid.uuid4().hex)
    recorder = _Recorder()
    assert await fire(h.app_state, other_user, recorder) is False
    assert h.app_state.turn_delivery.sent == []
    assert recorder.ended == []


async def test_a_check_in_id_for_another_chat_is_not_a_check_in(harness: Any, db_uri: str) -> None:
    h = await _recorded(harness, db_uri)
    await _something_new(harness, h)
    original = _schedule(h)
    h.factory.scheduled_task_store.delete(original.id)
    other_chat = _copy_of(h, original, session_id=uuid.uuid4().hex)
    recorder = _Recorder()
    assert await fire(h.app_state, other_chat, recorder) is False
    assert h.app_state.turn_delivery.sent == []
    assert recorder.ended == []


async def test_a_deleted_ticket_still_deletes_its_check_in(
    harness: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = await _recorded(harness, db_uri)
    monkeypatch.setattr(h.factory.tickets, "get_ticket", lambda *_a, **_k: None)
    recorder = _Recorder()
    assert await fire(h.app_state, _schedule(h), recorder) is True
    assert _schedule(h) is None
    assert recorder.ended == [("skipped", None, "task_ended")]


async def test_a_stuck_task_ends_its_check_in_when_the_fire_sees_the_flag(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)

    def flag(_p: Any, locked: Any, _latest: Any) -> TicketChange:
        labels = [*locked.labels, {"key": STUCK_LABEL, "value": "the login expired"}]
        return TicketChange(labels=labels, payload={})

    h.factory.tickets.edit_ticket(h.board, h.task, actor=EventActor(), edit=flag)
    recorder = _Recorder()
    assert await fire(h.app_state, _schedule(h), recorder) is True
    assert _schedule(h) is None
    assert recorder.ended == [("skipped", None, "task_ended")]


async def test_a_sub_task_stuck_flag_on_its_parent_ends_the_parents_check_in(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)
    child = await _sub_task(harness, h.office, h.board, h.task, "Merge the ramp to 0%")

    def roll_up(_p: Any, locked: Any, _latest: Any) -> TicketChange:
        labels = [
            *locked.labels,
            {"key": STUCK_LABEL, "value": "the login expired"},
            {"key": STUCK_VIA_LABEL, "value": f"{h.board}:{child}"},
        ]
        return TicketChange(labels=labels, payload={})

    h.factory.tickets.edit_ticket(h.board, h.task, actor=EventActor(), edit=roll_up)
    event = h.factory.tickets.list_events(h.board, h.task, newest_first=True, limit=1).items[0]
    post_outcome(h.factory, _project(h), event)
    assert _schedule(h) is None
    assert all(label["key"] != CHECK_IN_LABEL_KEY for label in _ticket(h).labels)


async def test_label_writes_keep_labels_added_since_the_ticket_was_read(
    harness: Any, db_uri: str
) -> None:
    h = await _recorded(harness, db_uri)
    stale = _ticket(h)
    h.factory.tickets.update_ticket(
        h.board,
        h.task,
        actor=EventActor(),
        labels=[*stale.labels, {"key": "owner-note", "value": "Hold the rollout"}],
    )
    task_check_ins.stop(h.factory, _project(h), stale)
    labels = _ticket(h).labels
    assert {"key": "owner-note", "value": "Hold the rollout"} in labels
    assert all(label["key"] != CHECK_IN_LABEL_KEY for label in labels)


async def test_a_check_in_that_cannot_be_planned_fails_its_run(
    harness: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = await _recorded(harness, db_uri)

    def broken(*_args: Any) -> None:
        raise RuntimeError("the board is unreadable")

    monkeypatch.setattr(task_check_ins, "_plan", broken)
    recorder = _Recorder()
    assert await fire(h.app_state, _schedule(h), recorder) is True
    assert h.app_state.turn_delivery.sent == []
    assert recorder.ended == [("failed", None, "check_in_error")]


async def test_a_check_in_whose_state_cannot_be_saved_fails_after_its_wake(
    harness: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = await _recorded(harness, db_uri)
    await _something_new(harness, h)

    def broken(*_args: Any) -> None:
        raise RuntimeError("the write failed")

    monkeypatch.setattr(task_check_ins, "_save_state", broken)
    recorder = _Recorder()
    assert await fire(h.app_state, _schedule(h), recorder) is True
    assert len(h.app_state.turn_delivery.sent) == 1
    assert recorder.ended == [("failed", h.chat_id, "check_in_error")]


async def test_a_task_that_ends_while_its_wake_is_planned_is_not_delivered(
    harness: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = await _recorded(harness, db_uri)
    await _something_new(harness, h)
    planned = task_check_ins._plan

    def plan_then_end(factory: Any, task: Any, marker: Any) -> Any:
        result = planned(factory, task, marker)
        factory.scheduled_task_store.delete(task.id)
        return result

    monkeypatch.setattr(task_check_ins, "_plan", plan_then_end)
    recorder = _Recorder()
    assert await fire(h.app_state, _schedule(h), recorder) is True
    assert h.app_state.turn_delivery.sent == []
    assert recorder.ended == [("skipped", None, "task_ended")]


async def test_a_task_paused_for_budget_keeps_its_check_in_and_says_nothing_of_it(
    harness: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The paused reply stands alone; the check-in stays quiet until work starts."""
    h = await _recorded(harness, db_uri, title="Open a PR", monkeypatch=monkeypatch)
    assert h.receipt["reply"] == (
        "I've added \"Open a PR\" to your tasks. It's paused for budget, so no work starts yet."
    )
    assert h.receipt["check_in"]["id"] == _schedule(h).id
    recorder = _Recorder()
    assert await fire(h.app_state, _schedule(h), recorder) is True
    assert h.app_state.turn_delivery.sent == []
    assert recorder.ended == [("skipped", None, "nothing_new")]


async def test_a_task_handed_to_another_agent_gets_no_check_in(harness: Any, db_uri: str) -> None:
    omni_id = await _omni_with_team(harness, db_uri)
    chat = _session(db_uri, omni_id, ALICE)
    failed, made = await _call(
        harness, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
    )
    assert not failed, made
    failed, handed = await _call(
        harness, chat, TASK_TOOL_NAME, title="Ship 2.1", handed_to=made["id"]
    )
    assert not failed, handed
    assert "check_in" not in handed
    assert "I'll check in" not in handed["reply"]
    factory = harness._transport.app.state.factory
    assert factory.scheduled_task_store.get(check_in_id(omni_id, handed["id"])) is None


async def test_a_task_another_agent_asked_for_gets_no_check_in(harness: Any, db_uri: str) -> None:
    omni_id = await _omni_with_team(harness, db_uri)
    chat = _session(db_uri, omni_id, ALICE)
    failed, made = await _call(
        harness, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
    )
    assert not failed, made
    thread = _session(db_uri, made["id"], ALICE)
    failed, asked = await _call(
        harness,
        thread,
        TASK_TOOL_NAME,
        title="Ship 2.1",
        asked_by_session=chat[ORCHESTRATION_SOURCE_HEADER],
    )
    assert not failed, asked
    assert "check_in" not in asked
    factory = harness._transport.app.state.factory
    assert factory.scheduled_task_store.get(check_in_id(made["id"], asked["id"])) is None
