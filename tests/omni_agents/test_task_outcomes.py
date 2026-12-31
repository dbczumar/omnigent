"""The chat that recorded a task hears how it ended: one line, once, sub-tasks only on failure."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.stages import CANCELLED
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from omnigent.factory.tickets import names_a_session
from omnigent.omni_agents import task_outcomes
from omnigent.omni_agents.hand_offs import ASKED_BY_LABEL, HAND_OFF_CHAT_LABEL
from omnigent.omni_agents.task_outcomes import (
    TASK_OUTCOME_EVENT_TYPE,
    outcome_line,
    paused_line,
    post_outcome,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

_OWNER = "owner@example.test"
_FINAL = "Fixed the export test and merged the change."


def _omni_project(db_uri: str) -> Any:
    return SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex,
        name=f"Omni {uuid.uuid4().hex[:8]}",
        user_id=_OWNER,
        config={
            "omni_agent": {"v": 1, "instructions": "Help.", "builtin": "omni"},
            "agent_id": uuid.uuid4().hex,
            "workspace": "/work/omni",
        },
    )


def _factory(db_uri: str) -> SimpleNamespace:
    return SimpleNamespace(
        tickets=SqlAlchemyProjectTicketStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        project_store=SqlAlchemyProjectStore(db_uri),
        ticket_activity_hinted=lambda *_args: None,
    )


def _chat(db_uri: str, project_id: str) -> str:
    return (
        SqlAlchemyConversationStore(db_uri)
        .create_conversation(title="Omni", agent_id=uuid.uuid4().hex, project_id=project_id)
        .id
    )


def _recorded_task(tickets: Any, project_id: str, chat_id: str, title: str = "Export") -> Any:
    return tickets.create_ticket(
        project_id,
        title=title,
        description="",
        stage_id="open",
        actor=EventActor(),
        labels=[{"key": HAND_OFF_CHAT_LABEL, "value": chat_id}],
    )


def _label_ticket(tickets: Any, project_id: str, ticket_id: str, key: str, value: str) -> None:
    tickets.edit_ticket(
        project_id,
        ticket_id,
        actor=EventActor(),
        edit=lambda _p, locked, _latest: TicketChange(
            labels=[*locked.labels, {"key": key, "value": value}]
        ),
    )


def _move(tickets: Any, project_id: str, ticket_id: str, stage_id: str, final: str = "") -> None:
    """Move a ticket the way the ticket update tool does: a ``changes`` record of the move."""
    tickets.edit_ticket(
        project_id,
        ticket_id,
        actor=EventActor(),
        edit=lambda _p, _locked, _latest: TicketChange(
            stage_id=stage_id,
            latest_update=final or None,
            payload={"changes": {"stage_id": stage_id}},
        ),
    )


def _last_event(tickets: Any, project_id: str, ticket_id: str) -> Any:
    return tickets.list_events(project_id, ticket_id, newest_first=True, limit=1).items[0]


def _outcome_items(db_uri: str, chat_id: str) -> list[Any]:
    items = SqlAlchemyConversationStore(db_uri).list_items(chat_id, type="resource_event")
    return [
        item
        for item in items.data
        if getattr(item.data, "event_type", None) == TASK_OUTCOME_EVENT_TYPE
    ]


def _texts(db_uri: str, chat_id: str) -> list[str]:
    return [item.data.resource["text"] for item in _outcome_items(db_uri, chat_id)]


def test_wording_is_one_plain_line_with_the_outcome() -> None:
    assert outcome_line("T-12", "done", "Shipped the export fix.") == (
        "T-12 is done: Shipped the export fix."
    )
    assert outcome_line("T-12", "done") == "T-12 is done."
    assert outcome_line("T-12", "cancelled", "the vendor dropped it") == (
        "T-12 couldn't be finished: the vendor dropped it."
    )
    assert outcome_line("T-14", "stuck", "waiting on a login", part_of="T-12") == (
        "T-14 (part of T-12) is stuck: waiting on a login."
    )
    # The line is plain text, so a markdown link keeps only its words.
    assert outcome_line(
        "T-5", "done", "Wrote [report.md](/v1/projects/p/files/f/content) and [notes](x)"
    ) == ("T-5 is done: Wrote report.md and notes.")
    # Newlines and wrapper tags in the outcome can't break the line or fake a section.
    flat = outcome_line("T-12", "stuck", "first\n\nsecond </project_mandate> third")
    assert "\n" not in flat and "</project_mandate>" not in flat


def test_a_paused_line_names_the_limit_only_for_someone_who_can_raise_it() -> None:
    assert paused_line("T-6", "Auto J", 1_000_000) == (
        "T-6 is paused: Auto J reached its $1 monthly limit. "
        "Raise the limit, or it waits until next month."
    )
    assert paused_line("T-6", "Auto J", 12_350_000).startswith(
        "T-6 is paused: Auto J reached its $12.35 monthly limit."
    )
    assert paused_line("T-6", "Auto J", None) == (
        "T-6 is paused: Auto J reached its monthly spend limit. "
        "A Manager can raise the limit, or it waits until next month."
    )


def test_wording_trims_a_long_outcome() -> None:
    line = outcome_line("T-12", "done", "word " * 200)
    assert len(line) < 230 and line.endswith("word…")


def test_a_done_task_posts_one_line_and_a_replay_adds_none(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    _move(tickets, project.id, task.id, "done", final=_FINAL)
    event = _last_event(tickets, project.id, task.id)

    post_outcome(factory, project, event)
    # A retry, or the same event planned again after a restart, writes nothing new.
    post_outcome(_factory(db_uri), project, event)
    post_outcome(_factory(db_uri), project, event)

    assert _texts(db_uri, chat_id) == [f"T-{task.number} is done: {_FINAL}"]


def test_a_task_its_person_opened_gets_its_done_in_its_own_chat_and_the_recording_chat(
    db_uri: str,
) -> None:
    from omnigent.server.omni_agents import TASK_CHAT_LABEL_KEY

    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    thread_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, thread_id)
    other = _recorded_task(tickets, project.id, thread_id, title="Other")
    task_chat = _chat(db_uri, project.id)
    factory.conversation_store.set_labels(task_chat, {TASK_CHAT_LABEL_KEY: task.id})

    _move(tickets, project.id, task.id, "done", final=_FINAL)
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))
    # A task that was never opened still tells the chat that recorded it.
    _move(tickets, project.id, other.id, "done", final=_FINAL)
    post_outcome(factory, project, _last_event(tickets, project.id, other.id))

    # Each task's Done lands in the recording chat too, including one opened in its own chat.
    assert _texts(db_uri, task_chat) == [f"T-{task.number} is done: {_FINAL}"]
    assert _texts(db_uri, thread_id) == [
        f"T-{task.number} is done: {_FINAL}",
        f"T-{other.number} is done: {_FINAL}",
    ]


def test_a_task_a_chat_filed_itself_gets_its_done_in_both_chats_once_opened(
    db_uri: str, monkeypatch: Any
) -> None:
    from omnigent.omni_agents import task_outcomes
    from omnigent.server.omni_agents import TASK_CHAT_LABEL_KEY

    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    thread_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = tickets.create_ticket(
        project.id, title="Export", description="", stage_id="open", actor=EventActor()
    )
    # Finding the filing chat reads the create event's session, which this store-only
    # factory can't resolve; the routing after it is what's under test.
    monkeypatch.setattr(task_outcomes, "creating_thread", lambda *_: thread_id)
    task_chat = _chat(db_uri, project.id)
    factory.conversation_store.set_labels(task_chat, {TASK_CHAT_LABEL_KEY: task.id})

    _move(tickets, project.id, task.id, "done", final=_FINAL)
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))

    assert _texts(db_uri, task_chat) == [f"T-{task.number} is done: {_FINAL}"]
    assert _texts(db_uri, thread_id) == [f"T-{task.number} is done: {_FINAL}"]


def test_a_stuck_task_posts_once_per_flag(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)

    def flag(_p: Any, locked: Any, _latest: Any) -> TicketChange:
        labels = [*locked.labels, {"key": STUCK_LABEL, "value": "no worker picked it up"}]
        return TicketChange(labels=labels, payload={})

    tickets.edit_ticket(project.id, task.id, actor=EventActor(), edit=flag)
    event = _last_event(tickets, project.id, task.id)
    post_outcome(factory, project, event)
    post_outcome(_factory(db_uri), project, event)

    assert _texts(db_uri, chat_id) == [f"T-{task.number} is stuck: no worker picked it up."]


def test_a_sub_task_that_is_done_posts_nothing_but_a_stuck_one_names_its_task(
    db_uri: str,
) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    parent = _recorded_task(tickets, project.id, chat_id, title="Big job")
    child = tickets.create_ticket(
        project.id, title="Part", description="", stage_id="open", actor=EventActor()
    )
    from omnigent.factory.ticket_store import TicketRef

    tickets.place_child(
        TicketRef(project.id, parent.id),
        TicketRef(project.id, child.id),
        position=None,
        actor=EventActor(),
    )

    _move(tickets, project.id, child.id, "done")
    post_outcome(factory, project, _last_event(tickets, project.id, child.id))
    assert _texts(db_uri, chat_id) == []

    def flag(_p: Any, locked: Any, _latest: Any) -> TicketChange:
        labels = [*locked.labels, {"key": STUCK_LABEL, "value": "the login expired"}]
        return TicketChange(labels=labels, payload={})

    tickets.edit_ticket(project.id, child.id, actor=EventActor(), edit=flag)
    post_outcome(factory, project, _last_event(tickets, project.id, child.id))
    assert _texts(db_uri, chat_id) == [
        f"T-{child.number} (part of T-{parent.number}) is stuck: the login expired."
    ]


def test_a_task_closed_by_its_sub_tasks_says_what_they_delivered(db_uri: str) -> None:
    """The close's count-only brief says nothing delivered, and "Done" isn't said twice."""
    from omnigent.factory.sub_tasks import done_brief
    from omnigent.factory.ticket_store import TicketRef

    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    parent = _recorded_task(tickets, project.id, chat_id, title="Big job")
    child = tickets.create_ticket(
        project.id, title="Part", description="", stage_id="open", actor=EventActor()
    )
    tickets.place_child(
        TicketRef(project.id, parent.id),
        TicketRef(project.id, child.id),
        position=None,
        actor=EventActor(),
    )
    _move(tickets, project.id, child.id, "done", final="Done: shipped the export fix.")
    _move(tickets, project.id, parent.id, "done", final=done_brief(1, 1))
    post_outcome(factory, project, _last_event(tickets, project.id, parent.id))

    assert _texts(db_uri, chat_id) == [f"T-{parent.number} is done: shipped the export fix."]


def test_a_part_finished_task_says_only_what_its_finished_sub_tasks_delivered(
    db_uri: str,
) -> None:
    """An open sub-task's progress note isn't something the task delivered."""
    from omnigent.factory.sub_tasks import done_brief
    from omnigent.factory.ticket_store import TicketRef

    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    parent = _recorded_task(tickets, project.id, chat_id, title="Big job")
    for title, stage_id, note in (
        ("Draft", "in_progress", "Drafting the migration"),
        ("Fix", "done", "Done: shipped the export fix."),
    ):
        child = tickets.create_ticket(
            project.id, title=title, description="", stage_id="open", actor=EventActor()
        )
        tickets.place_child(
            TicketRef(project.id, parent.id),
            TicketRef(project.id, child.id),
            position=None,
            actor=EventActor(),
        )
        _move(tickets, project.id, child.id, stage_id, final=note)
    _move(tickets, project.id, parent.id, "done", final=done_brief(1, 2))
    post_outcome(factory, project, _last_event(tickets, project.id, parent.id))

    assert _texts(db_uri, chat_id) == [f"T-{parent.number} is done: shipped the export fix."]


def test_a_cancelled_task_with_no_reason_borrows_none(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stages = {"dropped": SimpleNamespace(is_complete=True, outcome=CANCELLED)}
    monkeypatch.setattr(
        task_outcomes,
        "project_stages",
        lambda _settings: SimpleNamespace(get=stages.get),
    )
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id, title="Fix the flaky export test")
    _move(tickets, project.id, task.id, "dropped")
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))

    assert _texts(db_uri, chat_id) == [f"T-{task.number} couldn't be finished."]


def test_a_task_cancelled_with_its_sub_tasks_posts_one_line_counting_them(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.factory.sub_tasks import CANCELLED_WITH_LABEL
    from omnigent.factory.ticket_store import TicketRef

    stages = {"dropped": SimpleNamespace(is_complete=True, outcome=CANCELLED)}
    monkeypatch.setattr(
        task_outcomes,
        "project_stages",
        lambda _settings: SimpleNamespace(get=stages.get),
    )
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id, title="Pick a demo color")
    children = [
        tickets.create_ticket(
            project.id,
            title=title,
            description="",
            stage_id="open",
            actor=EventActor(),
            labels=[{"key": CANCELLED_WITH_LABEL, "value": task.id}],
        )
        for title in ("Step one", "Step two")
    ]
    # As the board does it: the task's move is written, its sub-tasks follow, then its line.
    _move(tickets, project.id, task.id, "dropped")
    task_event = _last_event(tickets, project.id, task.id)
    for child in children:
        tickets.place_child(
            TicketRef(project.id, task.id),
            TicketRef(project.id, child.id),
            position=None,
            actor=EventActor(),
        )
        _move(tickets, project.id, child.id, "dropped")
        post_outcome(factory, project, _last_event(tickets, project.id, child.id))
    post_outcome(factory, project, task_event)

    assert _texts(db_uri, chat_id) == [f"T-{task.number} couldn't be finished, with 2 sub-tasks."]


def test_a_done_sub_task_its_chat_recorded_still_gets_its_done_under_an_unrelated_parent(
    db_uri: str,
) -> None:
    """A ticket the chat labelled, later placed under a parent that no chat recorded, is still
    the chat's own task: its Done posts there, unlike a closing step under the same chat."""
    from omnigent.factory.ticket_store import TicketRef

    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id, title="Export")
    parent = tickets.create_ticket(
        project.id, title="Umbrella", description="", stage_id="open", actor=EventActor()
    )
    tickets.place_child(
        TicketRef(project.id, parent.id),
        TicketRef(project.id, task.id),
        position=None,
        actor=EventActor(),
    )
    _move(tickets, project.id, task.id, "done", final=_FINAL)

    post_outcome(factory, project, _last_event(tickets, project.id, task.id))

    assert _texts(db_uri, chat_id) == [f"T-{task.number} is done: {_FINAL}"]


def test_a_sub_task_cancelled_alone_after_its_task_reopened_still_tells_its_chat(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A label left from an earlier cancel of the task doesn't silence the sub-task's line."""
    from omnigent.factory.sub_tasks import CANCELLED_WITH_LABEL
    from omnigent.factory.ticket_store import TicketRef

    stages = {
        "open": SimpleNamespace(is_complete=False, outcome=None),
        "dropped": SimpleNamespace(is_complete=True, outcome=CANCELLED),
    }
    monkeypatch.setattr(
        task_outcomes,
        "project_stages",
        lambda _settings: SimpleNamespace(get=stages.get),
    )
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id, title="Pick a demo color")
    child = tickets.create_ticket(
        project.id,
        title="Step one",
        description="",
        stage_id="open",
        actor=EventActor(),
        labels=[{"key": CANCELLED_WITH_LABEL, "value": task.id}],
    )
    tickets.place_child(
        TicketRef(project.id, task.id),
        TicketRef(project.id, child.id),
        position=None,
        actor=EventActor(),
    )
    _move(tickets, project.id, child.id, "dropped")
    post_outcome(factory, project, _last_event(tickets, project.id, child.id))

    assert _texts(db_uri, chat_id) == [
        f"T-{child.number} (part of T-{task.number}) couldn't be finished."
    ]


def test_a_task_cancelled_from_the_board_doesnt_give_the_move_as_its_reason(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stages = {"dropped": SimpleNamespace(is_complete=True, outcome=CANCELLED)}
    monkeypatch.setattr(
        task_outcomes,
        "project_stages",
        lambda _settings: SimpleNamespace(get=stages.get),
    )
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    # A move with no comment: the board sums it up as the ticket's latest update.
    _move(tickets, project.id, task.id, "dropped", final="Moved to Canceled")
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))

    assert _texts(db_uri, chat_id) == [f"T-{task.number} couldn't be finished."]


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("Canceled by its requester.", ""),
        ("Canceled by its requester: the vendor dropped it", ": the vendor dropped it."),
    ],
)
def test_a_task_cancelled_by_its_requester_gives_only_their_reason(
    db_uri: str, monkeypatch: pytest.MonkeyPatch, note: str, expected: str
) -> None:
    stages = {"dropped": SimpleNamespace(is_complete=True, outcome=CANCELLED)}
    monkeypatch.setattr(
        task_outcomes,
        "project_stages",
        lambda _settings: SimpleNamespace(get=stages.get),
    )
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    # The board's Cancel writes this note; the line already says the task was cancelled.
    _move(tickets, project.id, task.id, "dropped", final=note)
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))

    expected_line = f"T-{task.number} couldn't be finished{expected or '.'}"
    assert _texts(db_uri, chat_id) == [expected_line]


def test_a_done_task_with_no_outcome_names_what_it_was(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id, title="Rotate the deploy key")
    _move(tickets, project.id, task.id, "done", final="Done.")
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))

    assert _texts(db_uri, chat_id) == [f"T-{task.number} is done: Rotate the deploy key."]


def test_a_dropped_task_says_it_couldnt_be_finished_with_its_reason(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The stage settings of a project only open from a sealed config; the outcome mapping
    # is what this checks, so the stage lookup is given the two end stages directly.
    stages = {
        "done": SimpleNamespace(is_complete=True, outcome="done"),
        "dropped": SimpleNamespace(is_complete=True, outcome=CANCELLED),
    }
    monkeypatch.setattr(
        task_outcomes,
        "project_stages",
        lambda _settings: SimpleNamespace(get=stages.get),
    )
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    _move(tickets, project.id, task.id, "dropped", final="The vendor withdrew the request.")
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))
    assert _texts(db_uri, chat_id) == [
        f"T-{task.number} couldn't be finished: The vendor withdrew the request."
    ]


def test_a_task_no_chat_recorded_posts_nothing(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = tickets.create_ticket(
        project.id, title="Unrecorded", description="", stage_id="open", actor=EventActor()
    )
    _move(tickets, project.id, task.id, "done")
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))
    assert _texts(db_uri, chat_id) == []


def test_a_chat_in_another_project_gets_no_line(db_uri: str) -> None:
    project = _omni_project(db_uri)
    other = _omni_project(db_uri)
    factory = _factory(db_uri)
    foreign_chat = _chat(db_uri, other.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, foreign_chat)
    _move(tickets, project.id, task.id, "done")
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))
    assert _texts(db_uri, foreign_chat) == []


@pytest.mark.parametrize("kept_stage", ["open", "done"])
def test_a_cancelled_repeat_of_the_chats_task_reads_as_a_duplicate(
    db_uri: str, kept_stage: str
) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    kept = _recorded_task(tickets, project.id, chat_id, title="Rotate the deploy key")
    if kept_stage == "done":
        # A finished twin is still the task the chat kept.
        _move(tickets, project.id, kept.id, "done")
    repeat = _recorded_task(tickets, project.id, chat_id, title=" rotate the DEPLOY key ")
    _move(tickets, project.id, repeat.id, "canceled", final="I closed only the duplicate.")
    post_outcome(factory, project, _last_event(tickets, project.id, repeat.id))

    assert _texts(db_uri, chat_id)[-1] == (
        f"T-{repeat.number} was closed as a duplicate of T-{kept.number}."
    )
    assert _outcome_items(db_uri, chat_id)[-1].data.resource["outcome"] == "cancelled"


def _handed(tickets: Any, project_id: str, chat_id: str, title: str, agent: str) -> Any:
    task = _recorded_task(tickets, project_id, chat_id, title=title)
    _label_ticket(tickets, project_id, task.id, HANDED_OFF_LABEL, agent)
    return task


@pytest.mark.parametrize("named", ["agent", "reference"])
def test_a_task_the_chat_re_routed_reads_as_moved_not_failed(db_uri: str, named: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    first = _handed(tickets, project.id, chat_id, "Write the note", "Helper A")
    moved_to = _handed(tickets, project.id, chat_id, "Write the note for B", "Helper B")
    reason = "Moved to Helper B." if named == "agent" else f"Moved to T-{moved_to.number}."
    # The chat says why in its closing comment, as its ticket update does.
    _comment(tickets, project.id, first.id, reason, by=chat_id)
    _move(tickets, project.id, first.id, "canceled")
    post_outcome(factory, project, _last_event(tickets, project.id, first.id))

    assert _texts(db_uri, chat_id) == [
        f"T-{first.number} moved to Helper B (T-{moved_to.number})."
    ]
    assert _outcome_items(db_uri, chat_id)[-1].data.resource["outcome"] == "rerouted"


def _agent_board(db_uri: str, name: str) -> Any:
    return SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex,
        name=name,
        user_id=_OWNER,
        config={"omni_agent": {"v": 1, "instructions": "Help."}, "agent_id": uuid.uuid4().hex},
    )


@pytest.mark.parametrize(
    ("said", "moved"),
    [
        ("Cancelled: the release note was moved to Docs Helper at the owner's request.", True),
        ("Docs Helper will write it instead.", True),
        # The agent it moves from may be named beside the one it moves to.
        (
            "Canceled: Docs Helper will write this note instead of Helper A, so it's tracked "
            "as a new task. I've told Helper A to stop.",
            True,
        ),
        # Naming an agent alone may say why the task ended, not where it went.
        ("Not needed: Docs Helper already covered it.", False),
        ("Moved off the plan.", False),
        ("Moved to Docs Helper or Ops Helper, whichever is free.", False),
        ("Moved back to Helper A.", False),
        ("Moved to Helper A.", False),
        ("Ops Helper says the API is gone; I'll answer from the docs instead.", False),
        ("Moving on: Ops Helper confirmed it isn't reproducible.", False),
        # Only the newest of the chat's comments says where the task went.
        ("Handing off to Docs Helper.\nCancelled: not needed any more.", False),
        ("Not needed yet.\nReassigned to Docs Helper.", True),
    ],
)
def test_a_task_closed_before_its_new_hand_off_reads_as_moved_by_its_words(
    db_uri: str, said: str, moved: bool
) -> None:
    project = _omni_project(db_uri)
    # "Helper" sits inside the others' names but is never named on its own.
    for name in ("Docs Helper", "Ops Helper", "Helper A", "Helper"):
        _agent_board(db_uri, name)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    first = _handed(tickets, project.id, chat_id, "Write the note", "Helper A")
    # Closed first, as the chat often does; the new hand-off is recorded after.
    for words in said.split("\n"):
        _comment(tickets, project.id, first.id, words, by=chat_id)
    _move(tickets, project.id, first.id, "canceled")
    post_outcome(factory, project, _last_event(tickets, project.id, first.id))

    line = _texts(db_uri, chat_id)[-1]
    if moved:
        assert line == f"T-{first.number} moved to Docs Helper."
        assert _outcome_items(db_uri, chat_id)[-1].data.resource["outcome"] == "rerouted"
    else:
        assert line.startswith(f"T-{first.number} couldn't be finished")


@pytest.mark.parametrize(
    "other",
    [
        "unnamed",
        "same agent",
        "another chat",
        "cancelled",
        "before it",
        "in a word",
        "said by its worker",
        "said before a reopen",
    ],
)
def test_a_cancel_that_names_no_replacement_keeps_the_usual_line(db_uri: str, other: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    agent = "Ops"
    if other == "before it":
        _handed(tickets, project.id, chat_id, "Older work", agent)
    first = _handed(tickets, project.id, chat_id, "Write the note", "Helper A")
    if other != "before it":
        later = _handed(
            tickets,
            project.id,
            _chat(db_uri, project.id) if other == "another chat" else chat_id,
            "Other work",
            "Helper A" if other == "same agent" else agent,
        )
        if other == "cancelled":
            _move(tickets, project.id, later.id, "canceled")
    reason = {
        "unnamed": "Not needed any more.",
        "same agent": "Moved to Helper A.",
        "in a word": "The vendor stops supporting it.",
        "said by its worker": "Blocked until Ops lands its part.",
    }.get(other, "Moved to Ops.")
    # The chat says why in its closing comment, as its ticket update does.
    _comment(
        tickets,
        project.id,
        first.id,
        reason,
        by=uuid.uuid4().hex if other == "said by its worker" else chat_id,
    )
    if other == "said before a reopen":
        _move(tickets, project.id, first.id, "canceled")
        # Reopened as the ticket tool records it, with both stages.
        tickets.edit_ticket(
            project.id,
            first.id,
            actor=EventActor(),
            edit=lambda _p, _locked, _latest: TicketChange(
                stage_id="open",
                payload={
                    "changes": {"stage_id": "open"},
                    "stage": {"id": "open", "is_complete": False},
                    "previous_stage": {"id": "canceled", "is_complete": True},
                },
            ),
        )
    _move(tickets, project.id, first.id, "canceled")
    post_outcome(factory, project, _last_event(tickets, project.id, first.id))

    assert _texts(db_uri, chat_id)[-1].startswith(f"T-{first.number} couldn't be finished")


@pytest.mark.parametrize(
    "other", ["another chat", "another title", "another asker", "cancelled", "long before"]
)
def test_a_cancelled_task_without_a_live_twin_keeps_the_usual_line(
    db_uri: str, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    from omnigent.factory import ticket_store

    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    title = "Rotate the deploy key"
    twin_chat = _chat(db_uri, project.id) if other == "another chat" else chat_id
    twin_title = "Rotate the API key" if other == "another title" else title
    if other == "long before":
        real_now = ticket_store.now_epoch
        monkeypatch.setattr(ticket_store, "now_epoch", lambda: real_now() - 6 * 60)
    twin = _recorded_task(tickets, project.id, twin_chat, title=twin_title)
    monkeypatch.undo()
    if other == "another asker":
        # Asked for by another agent's chat: that asker hears only from its own task.
        _label_ticket(tickets, project.id, twin.id, ASKED_BY_LABEL, uuid.uuid4().hex)
    if other == "cancelled":
        _move(tickets, project.id, twin.id, "canceled")
    task = _recorded_task(tickets, project.id, chat_id, title=title)
    _move(tickets, project.id, task.id, "canceled")
    post_outcome(factory, project, _last_event(tickets, project.id, task.id))

    assert _texts(db_uri, chat_id)[-1] == f"T-{task.number} couldn't be finished."


def test_a_repeat_is_found_on_a_busy_board_past_its_newest_tickets(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.factory import ticket_store

    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    kept = _recorded_task(tickets, project.id, chat_id, title="Rotate the deploy key")
    repeat = _recorded_task(tickets, project.id, chat_id, title="Rotate the deploy key")
    real_now = ticket_store.now_epoch
    monkeypatch.setattr(ticket_store, "now_epoch", lambda: real_now() + 30 * 60)
    for index in range(120):
        tickets.create_ticket(
            project.id, title=f"Later {index}", description="", stage_id="open", actor=EventActor()
        )
    monkeypatch.undo()
    _move(tickets, project.id, repeat.id, "canceled")
    post_outcome(factory, project, _last_event(tickets, project.id, repeat.id))

    assert _texts(db_uri, chat_id) == [
        f"T-{repeat.number} was closed as a duplicate of T-{kept.number}."
    ]


def _comment(
    tickets: Any, project_id: str, ticket_id: str, text: str, by: str | None = None, **extra: Any
) -> None:
    tickets.append_event(
        project_id,
        ticket_id,
        kind="comment",
        payload={"text": text, "audience": "agents", **extra},
        actor=EventActor(session_id=by),
    )


def _finals(tickets: Any, project_id: str, ticket_id: str) -> list[Any]:
    events = tickets.list_events(project_id, ticket_id, newest_first=True, limit=50).items
    return [e for e in events if e.kind == "comment" and e.payload.get("final") is True]


_REPORT = "## Result\n\n- Each writer gets **its own folder**.\n- " + "Uploads retry. " * 40


def test_a_done_task_with_no_final_update_gets_its_whole_result_as_one(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    _comment(tickets, project.id, task.id, _REPORT)
    _move(tickets, project.id, task.id, "done")
    event = _last_event(tickets, project.id, task.id)

    post_outcome(factory, project, event)
    post_outcome(_factory(db_uri), project, event)

    finals = _finals(tickets, project.id, task.id)
    assert [final.payload["text"] for final in finals] == [_REPORT.strip()]
    assert finals[0].payload["system_actor"] == task_outcomes.FINAL_UPDATE_ACTOR_NAME
    [line] = _outcome_items(db_uri, chat_id)
    assert line.data.resource["detail"] == _REPORT.strip()
    assert "**" not in line.data.resource["text"]


_OUTCOME = "Checked the note on the release task and accepted it: the changelog now lists the fix."
_RELAY_FAILURE = (
    "The send-back to session 2eb6e86c4f0a failed ('Conversation not found'). That session "
    "isn't one of mine, so I can't relay it either."
)


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("The send-back to session 2eb6e86c4f0a failed.", True),
        ("Session ID: 2eb6e86c4f0a didn't answer.", True),
        ("session: `3f9a2c1b` is gone", True),
        ("Reported to chat 123456789012 instead.", True),
        ("Processed sessions 100000 times over.", False),
        ("The conversation 500000 tokens long was trimmed.", False),
        ("Thread 2 now answers first, see commit 42fed44b5.", False),
        ("Sessions decided to keep the cafe menu.", False),
    ],
)
def test_a_session_is_named_only_by_an_id_shaped_reference(text: str, named: bool) -> None:
    assert names_a_session(text) is named


def test_a_task_whose_report_back_failed_still_leads_with_its_outcome(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    _comment(tickets, project.id, task.id, _OUTCOME)
    _comment(tickets, project.id, task.id, _RELAY_FAILURE)
    _move(tickets, project.id, task.id, "done")
    event = _last_event(tickets, project.id, task.id)

    post_outcome(factory, project, event)

    assert [final.payload["text"] for final in _finals(tickets, project.id, task.id)] == [_OUTCOME]
    [line] = _outcome_items(db_uri, chat_id)
    shown = " ".join(str(value) for value in line.data.resource.values())
    assert "Checked the note" in shown
    assert "2eb6e86c" not in shown and "Conversation not found" not in shown


def test_a_task_whose_only_note_is_about_delivery_shows_no_session_id(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    _comment(tickets, project.id, task.id, _RELAY_FAILURE)
    _move(tickets, project.id, task.id, "done")
    event = _last_event(tickets, project.id, task.id)

    post_outcome(factory, project, event)

    assert _finals(tickets, project.id, task.id) == []
    [line] = _outcome_items(db_uri, chat_id)
    assert "2eb6e86c" not in " ".join(str(value) for value in line.data.resource.values())


def test_a_workers_own_final_update_is_kept(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    _move(tickets, project.id, task.id, "done")
    event = _last_event(tickets, project.id, task.id)
    _comment(tickets, project.id, task.id, _FINAL, final=True)

    post_outcome(factory, project, event)

    assert [final.payload["text"] for final in _finals(tickets, project.id, task.id)] == [_FINAL]
    # A short result shows whole on the line, so the line carries no second copy.
    [line] = _outcome_items(db_uri, chat_id)
    assert "detail" not in line.data.resource


def test_a_task_reopened_before_its_done_is_handled_gets_no_final_update(db_uri: str) -> None:
    project = _omni_project(db_uri)
    factory = _factory(db_uri)
    chat_id = _chat(db_uri, project.id)
    tickets = factory.tickets
    task = _recorded_task(tickets, project.id, chat_id)
    _comment(tickets, project.id, task.id, _REPORT)
    _move(tickets, project.id, task.id, "done")
    event = _last_event(tickets, project.id, task.id)
    _move(tickets, project.id, task.id, "open")

    post_outcome(factory, project, event)

    assert _finals(tickets, project.id, task.id) == []
