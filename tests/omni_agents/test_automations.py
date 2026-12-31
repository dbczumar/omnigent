"""Automations aimed at an Omni Agent: outcome lines, run labels and filed tasks."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import omnigent.omni_agents.automations as automations
from omnigent.entities import MessageData, NewConversationItem, ScheduledTask, ScheduledTaskRun
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.native.unprompted_tools import UNPROMPTED_OMNIGENT_TOOLS
from omnigent.omni_agents.automations import (
    AGENT_RUN_BRIEF_MARKER,
    AGENT_RUN_MATCH,
    MATCH_TRIGGER_PREFIX,
    RESOLVING_CLAIM_STALE_S,
    TURN_FAILED_ERROR_CODE,
    TURN_FAILED_REASON,
    AgentOutcome,
    OutcomeSweep,
    agent_run_brief,
    earlier_handled_items,
    event_thread,
    finding_outcome,
    has_outcome_line,
    install_match_run_requester,
    item_link,
    match_label_key,
    match_source,
    match_trigger_key,
    outcome_label_keys,
    parse_handled,
    parse_matches,
    parse_outcome,
    parse_thread,
    previous_run_note,
    resolve_run_outcome,
    run_outcome_fields,
    source_label,
    sweep_unrecorded_outcomes,
    task_agent_fields,
    turn_ended_hook,
)
from omnigent.omni_agents.notice import BUDGET_STOP_NOTICE_EVENT_TYPE
from omnigent.omni_agents.task_source import task_source
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.omni_agents import THREAD_LABEL_KEY, OmniAgent
from omnigent.server.routes.scheduled_tasks import UpdateScheduledTaskRequest
from omnigent.server.scheduled.schedule import event_trigger_key
from omnigent.server.scheduled.session_triggers import (
    SESSION_EVENT_TYPES,
    SESSION_TRIGGER_PROVIDER,
    TICKET_EVENT_TYPES,
    SessionEvent,
)
from omnigent.stores.conversation_store import (
    SCHEDULED_TASK_COST_BUDGET_DENIED_LABEL_KEY,
    SCHEDULED_TASK_RUN_LABEL_KEY,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.test_factory_beta import ALICE, beta_app

AGENT_CONFIG = {
    "omni_agent": {"v": 1, "description": "Triage", "instructions": "", "builtin": None}
}
TRIGGER_PROMPT = (
    '<!-- omnigent-trigger v1 {"service":"pagerduty"} -->\n'
    "This automation watches PagerDuty and starts one Omnigent session per new item.\n"
    "Handle it."
)


def _task(**overrides: Any) -> ScheduledTask:
    fields: dict[str, Any] = {
        "id": "a" * 32,
        "name": "Triage incidents",
        "prompt": "Check the queue.",
        "rrule": "FREQ=DAILY",
        "user_id": ALICE,
        "agent_id": "agent",
        "timezone": "UTC",
        "created_at": 0,
    }
    fields.update(overrides)
    return ScheduledTask(**fields)


def _run(
    conversation_id: str | None, *, run_id: str = "b" * 32, trigger_key: str | None = None
) -> ScheduledTaskRun:
    return ScheduledTaskRun(
        id=run_id,
        scheduled_task_id="a" * 32,
        status="succeeded",
        scheduled_at=0,
        conversation_id=conversation_id,
        trigger_key=trigger_key,
    )


def test_quick_outcome_line_gets_no_task_suffix() -> None:
    outcome = parse_outcome("Working on it.\nOUTCOME: Closed the stale alert")
    assert outcome.line == "Closed the stale alert. No task"
    assert outcome.task_title is None


def test_task_line_with_description_files_a_task() -> None:
    outcome = parse_outcome("TASK: Rotate the leaked key\nIt is still live in staging.\nOwner TBD")
    assert outcome.line == "Made a task: Rotate the leaked key"
    assert outcome.task_title == "Rotate the leaked key"
    assert outcome.task_description == "It is still live in staging.\nOwner TBD"


@pytest.mark.parametrize(
    ("reply", "priority", "description"),
    [
        ("TASK: Fix prod\nPRIORITY: Urgent\nIt is down", 1, "It is down"),
        ("TASK: Fix prod\npriority: low.\nIt is slow", 4, "It is slow"),
        ("TASK: Fix prod\nPRIORITY: soon\nIt is down", 0, "PRIORITY: soon\nIt is down"),
        ("TASK: Fix prod\nIt is down\nPRIORITY: high", 0, "It is down\nPRIORITY: high"),
    ],
)
def test_a_priority_line_right_after_the_task_sets_its_priority(
    reply: str, priority: int, description: str
) -> None:
    """Only a known level, on the line after TASK, is read as the task's priority."""
    outcome = parse_outcome(reply)
    assert outcome.task_title == "Fix prod"
    assert outcome.task_priority == priority
    assert outcome.task_description == description


def test_last_marker_wins() -> None:
    quick_last = parse_outcome("TASK: First guess\nDetails\nOUTCOME: Actually fine")
    assert quick_last.line == "Actually fine. No task"
    task_last = parse_outcome("OUTCOME: Looked\nTASK: Follow up\nDo it")
    assert task_last.task_title == "Follow up"


def test_reply_without_marker_uses_its_first_line() -> None:
    assert parse_outcome("\n  Checked the dashboard  \n\nNothing else").line == (
        "Checked the dashboard. No task"
    )
    assert parse_outcome(None).line == "Finished. No task"


def test_source_label_names_the_trigger_service() -> None:
    task = _task(prompt=TRIGGER_PROMPT)
    assert source_label(task) == "via PagerDuty · Triage incidents"


def test_source_label_for_event_trigger_is_omnigent() -> None:
    task = _task(trigger_config={"type": "session_event"})
    assert source_label(task) == "via Omnigent · Triage incidents"


def test_source_label_for_plain_schedule_is_schedule() -> None:
    assert source_label(_task()) == "via Schedule · Triage incidents"


@pytest.fixture()
def factory_app(db_uri: str, tmp_path: Path) -> Iterator[Any]:
    app = beta_app(db_uri, tmp_path, "factory")
    yield app
    app.state.factory.close()


@pytest.fixture()
def agent_project(db_uri: str, factory_app: Any) -> Any:
    return SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex, "Triage agent", ALICE, config=AGENT_CONFIG
    )


def _conversation_with_reply(
    db_uri: str, text: str | None, *, project_id: str | None = None
) -> str:
    store = SqlAlchemyConversationStore(db_uri)
    conversation = store.create_conversation(title="automation run", project_id=project_id)
    if text is not None:
        store.append(
            conversation.id,
            [
                NewConversationItem(
                    type="message",
                    response_id="turn",
                    data=MessageData(
                        role="assistant",
                        agent="triage",
                        content=[{"type": "output_text", "text": text}],
                    ),
                )
            ],
        )
    return conversation.id


def test_quick_outcome_is_recorded_without_a_ticket(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "OUTCOME: Answered the question")
    store = SqlAlchemyConversationStore(db_uri)
    recorded = resolve_run_outcome(
        task=_task(user_id=ALICE),
        run=_run(conversation_id),
        conversation_store=store,
        factory=factory_app.state.factory,
        project=agent_project,
    )
    assert recorded is True
    fields = run_outcome_fields(
        store, factory_app.state.factory, _run(conversation_id), agent_project.id
    )
    assert fields == {
        "agent_outcome": "Answered the question. No task",
        "agent_ticket": None,
    }


def test_task_outcome_files_a_ticket_on_the_agent_board(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(
        db_uri, "TASK: Rotate the leaked key\nStill live in staging."
    )
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    run = _run(conversation_id)
    task = _task(user_id=ALICE)

    assert resolve_run_outcome(
        task=task, run=run, conversation_store=store, factory=factory, project=agent_project
    )
    fields = run_outcome_fields(store, factory, run, agent_project.id)
    ticket_ref = fields["agent_ticket"]
    assert fields["agent_outcome"] == "Made a task: Rotate the leaked key"
    assert ticket_ref["project_id"] == agent_project.id
    assert ticket_ref["title"] == "Rotate the leaked key"
    assert ticket_ref["number"] is not None

    ticket = factory.tickets.get_ticket(agent_project.id, ticket_ref["id"])
    assert ticket is not None
    assert ticket.requested_by == ALICE
    assert ticket.description == "Still live in staging."
    assert {"key": "source", "value": "via Schedule · Triage incidents"} in ticket.labels
    # Like any ticket on the agent's board, it goes to the Lead and escalates to the owner.
    assert {"key": "assignee", "value": f"identity:{LEAD_IDENTITY_UUID}"} in ticket.labels
    assert {"key": "escalates-to", "value": agent_project.user_id} in ticket.labels


def test_recording_an_outcome_twice_files_one_ticket(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "TASK: Only once")
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    kwargs = {
        "task": _task(user_id=ALICE),
        "run": _run(conversation_id),
        "conversation_store": store,
        "factory": factory,
        "project": agent_project,
    }
    assert resolve_run_outcome(**kwargs) is True
    assert resolve_run_outcome(**kwargs) is False
    tickets = factory.tickets.list_tickets(agent_project.id).items
    assert [ticket.title for ticket in tickets] == ["Only once"]


def test_run_without_a_reply_has_no_outcome_fields(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, None)
    store = SqlAlchemyConversationStore(db_uri)
    assert run_outcome_fields(
        store, factory_app.state.factory, _run(conversation_id), agent_project.id
    ) == {
        "agent_outcome": None,
        "agent_ticket": None,
    }


def test_reply_without_marker_is_not_final() -> None:
    assert not has_outcome_line("Looking into it now.")
    assert has_outcome_line("Done.\nOUTCOME: Answered the question")
    assert has_outcome_line("TASK: Fix the alert")


def test_update_ignores_a_null_agent_id() -> None:
    body = UpdateScheduledTaskRequest(omni_agent_id=None, name="x")
    assert "project_id" not in body.model_fields_set
    body = UpdateScheduledTaskRequest(omni_agent_id="agent-1")
    assert body.project_id == "agent-1"


def test_viewer_without_access_sees_no_agent(factory_app: Any, agent_project: Any) -> None:
    factory = factory_app.state.factory
    hidden = task_agent_fields(factory, agent_project, "someone-else")
    assert hidden == {"omni_agent_id": None, "omni_agent": None}
    shown = task_agent_fields(factory, agent_project, ALICE)
    assert shown["omni_agent"]["can_manage"] is True
    # The sidebar's avatar for the same agent, so an edited automation draws it too.
    agent = OmniAgent.from_project(agent_project)
    assert agent is not None
    assert shown["omni_agent"]["icon"] == agent.icon


def _claim_left_at(db_uri: str, conversation_id: str, run_id: str, claimed_at: float) -> None:
    """A resolving claim as a call that died at *claimed_at* left it."""
    SqlAlchemyConversationStore(db_uri).set_labels(
        conversation_id, {outcome_label_keys(run_id)[2]: str(int(claimed_at))}
    )


@pytest.mark.parametrize(
    ("claim_age", "recorded"),
    [(RESOLVING_CLAIM_STALE_S + 60, True), (5, False)],
    ids=["stale-claim-taken-over", "live-claim-respected"],
)
def test_a_claim_left_by_a_dead_call_is_taken_over(
    db_uri: str, factory_app: Any, agent_project: Any, claim_age: int, recorded: bool
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "TASK: Rotate the leaked key")
    run = _run(conversation_id)
    _claim_left_at(db_uri, conversation_id, run.id, time.time() - claim_age)
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory

    assert (
        resolve_run_outcome(
            task=_task(user_id=ALICE),
            run=run,
            conversation_store=store,
            factory=factory,
            project=agent_project,
        )
        is recorded
    )
    fields = run_outcome_fields(store, factory, run, agent_project.id)
    tickets = factory.tickets.list_tickets(agent_project.id).items
    if recorded:
        assert fields["agent_outcome"] == "Made a task: Rotate the leaked key"
        assert [ticket.title for ticket in tickets] == ["Rotate the leaked key"]
    else:
        assert fields == {"agent_outcome": None, "agent_ticket": None}
        assert tickets == []


def test_startup_sweep_records_outcomes_a_restart_left_unrecorded(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    task = tasks.create(
        uuid.uuid4().hex,
        "Triage incidents",
        "Check the queue.",
        "FREQ=DAILY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
        project_id=agent_project.id,
    )
    now = time.time()

    def finished_run(reply: str, *, finished_at: float) -> tuple[str, str]:
        conversation_id = _conversation_with_reply(db_uri, reply)
        run_id = uuid.uuid4().hex
        tasks.create_run(
            run_id,
            task.id,
            "succeeded",
            scheduled_at=int(finished_at) - 60,
            conversation_id=conversation_id,
            finished_at=int(finished_at),
        )
        return conversation_id, run_id

    # Stopped midway: its claim outlived the server that took it.
    stuck = finished_run("TASK: Rotate the leaked key", finished_at=now - 900)
    _claim_left_at(db_uri, *stuck, now - RESOLVING_CLAIM_STALE_S - 60)
    # Stopped before recording began: no claim at all.
    unstarted = finished_run("OUTCOME: Answered the question", finished_at=now - 600)
    # Being recorded right now, by another replica.
    live = finished_run("OUTCOME: Still being recorded", finished_at=now - 30)
    _claim_left_at(db_uri, *live, now - 5)
    # Older than the sweep looks.
    old = finished_run("OUTCOME: Long ago", finished_at=now - 3 * 24 * 3600)
    # An earlier run of the session `unstarted` continued: the reply there isn't its own.
    earlier_id = uuid.uuid4().hex
    tasks.create_run(
        earlier_id,
        task.id,
        "succeeded",
        scheduled_at=int(now) - 7200,
        conversation_id=unstarted[0],
        finished_at=int(now) - 7000,
    )

    factory = factory_app.state.factory
    sweep = {"task_store": tasks, "conversation_store": SqlAlchemyConversationStore(db_uri)}
    assert sweep_unrecorded_outcomes(**sweep, factory=factory, now=now) == 2

    store = SqlAlchemyConversationStore(db_uri)

    def outcome(conversation_id: str, run_id: str) -> str | None:
        key = outcome_label_keys(run_id)[0]
        return store.get_labels(conversation_id, (key,)).get(key)

    assert outcome(*stuck) == "Made a task: Rotate the leaked key"
    assert outcome(*unstarted) == "Answered the question. No task"
    assert outcome(*live) is None
    assert outcome(*old) is None
    assert outcome(unstarted[0], earlier_id) is None
    tickets = factory.tickets.list_tickets(agent_project.id).items
    assert [ticket.title for ticket in tickets] == ["Rotate the leaked key"]
    # A second sweep finds nothing left to record.
    assert sweep_unrecorded_outcomes(**sweep, factory=factory, now=now) == 0


def test_a_run_waiting_for_its_reply_records_nothing_yet(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, None)
    store = SqlAlchemyConversationStore(db_uri)
    run = _run(conversation_id)
    kwargs = {
        "task": _task(user_id=ALICE),
        "run": run,
        "conversation_store": store,
        "factory": factory_app.state.factory,
        "project": agent_project,
        "require_reply": True,
    }
    assert resolve_run_outcome(**kwargs) is False
    # Released, so the turn's end can record it.
    assert store.get_labels(conversation_id, outcome_label_keys(run.id)) == {}


def test_a_continued_session_records_its_run_when_the_turn_ends(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "TASK: Fix the flaky deploy")
    store = SqlAlchemyConversationStore(db_uri)
    run = _run(conversation_id)
    task = _task(user_id=ALICE, project_id=agent_project.id)
    # The fire names the session's newest run; that run succeeded at delivery.
    store.set_labels(conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run.id})
    factory = factory_app.state.factory
    hook = turn_ended_hook(
        get_task=lambda task_id: task if task_id == task.id else None,
        get_run=lambda run_id: run if run_id == run.id else None,
        conversation_store=store,
        factory_getter=lambda: factory,
    )

    hook(conversation_id)
    for thread in threading.enumerate():
        if thread.name == f"omni-agent-outcome-{run.id}":
            thread.join(timeout=30)

    fields = run_outcome_fields(store, factory, run, agent_project.id)
    assert fields["agent_outcome"] == "Made a task: Fix the flaky deploy"
    assert fields["agent_ticket"]["title"] == "Fix the flaky deploy"
    # A later turn's end leaves the recorded run alone.
    hook(conversation_id)
    assert [t.title for t in factory.tickets.list_tickets(agent_project.id).items] == [
        "Fix the flaky deploy"
    ]


BUDGET_LINE = "This model's budget is used up."


class _BudgetTaskStore:
    """Records each run a budget refusal flips."""

    def __init__(self) -> None:
        self.updates: list[tuple[str, str, str | None, str]] = []

    def update_run(
        self,
        run_id: str,
        *,
        status: str,
        finished_at: int,
        error: str | None = None,
        error_code: str | None = None,
        from_status: str = "running",
    ) -> object | None:
        self.updates.append((run_id, status, error_code, from_status))
        # The real store returns the flipped run; the flip's callers only test for one.
        return object()


def _say(db_uri: str, conversation_id: str, role: str, text: str) -> None:
    SqlAlchemyConversationStore(db_uri).append(
        conversation_id,
        [
            NewConversationItem(
                type="message",
                response_id=uuid.uuid4().hex,
                data=MessageData(
                    role=role,
                    agent="triage" if role == "assistant" else None,
                    content=[{"type": "text", "text": text}],
                ),
            )
        ],
    )


def _automation_session(db_uri: str, *, model: str | None = None) -> str:
    """A session whose automation run's prompt was delivered, and nothing after it yet."""
    store = SqlAlchemyConversationStore(db_uri)
    conversation = store.create_conversation(title="automation run", model_override=model)
    _say(db_uri, conversation.id, "user", f"Check the queue.\n\n{AGENT_RUN_BRIEF_MARKER}")
    return conversation.id


def _owner_thread(db_uri: str, agent_project: Any) -> str:
    """The agent owner's chat with the agent, which holds the notices."""
    store = SqlAlchemyConversationStore(db_uri)
    thread = store.create_conversation(title="chat with the agent", project_id=agent_project.id)
    store.set_labels(thread.id, {THREAD_LABEL_KEY: agent_project.id})
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, thread.id, LEVEL_OWNER)
    return thread.id


def _budget_notices(db_uri: str, thread_id: str) -> list[str]:
    page = SqlAlchemyConversationStore(db_uri).list_items(thread_id, limit=100, order="asc")
    return [
        item.data.resource["text"]
        for item in page.data
        if getattr(item.data, "event_type", None) == BUDGET_STOP_NOTICE_EVENT_TYPE
    ]


def _join_outcomes(run_id: str) -> None:
    for thread in threading.enumerate():
        if thread.name == f"omni-agent-outcome-{run_id}":
            thread.join(timeout=30)


def _outcome(store: SqlAlchemyConversationStore, conversation_id: str, run_id: str) -> dict:
    return store.get_labels(conversation_id, (outcome_label_keys(run_id)[0],))


def test_a_continued_run_whose_turn_the_budget_refused_fails_and_its_owner_hears_once(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    thread_id = _owner_thread(db_uri, agent_project)
    task = _task(user_id=ALICE, project_id=agent_project.id, name="Check PagerDuty")
    runs: dict[str, ScheduledTaskRun] = {}
    hook = turn_ended_hook(
        get_task=lambda task_id: task if task_id == task.id else None,
        get_run=runs.get,
        conversation_store=store,
        factory_getter=lambda: factory_app.state.factory,
        task_store=tasks,
    )
    for run_id in ("b" * 32, "c" * 32):
        conversation_id = _automation_session(db_uri, model="catalog.schema.gpt-6-2-astra")
        _say(db_uri, conversation_id, "assistant", BUDGET_LINE)
        runs[run_id] = _run(conversation_id, run_id=run_id)
        store.set_labels(conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run_id})
        # The run succeeded at delivery; its turn then ended on the budget line.
        hook(conversation_id)
        _join_outcomes(run_id)
        assert _outcome(store, conversation_id, run_id) == {
            outcome_label_keys(run_id)[0]: "Stopped: this model's budget is used up."
        }
    assert tasks.updates == [
        ("b" * 32, "failed", "budget_exhausted", "succeeded"),
        ("c" * 32, "failed", "budget_exhausted", "succeeded"),
    ]
    # One notice per automation and model, however many runs hit the budget.
    assert _budget_notices(db_uri, thread_id) == [
        "Check PagerDuty stopped: the model's budget (gpt-6-2-astra) is used up. "
        "Pick another model for it to keep going."
    ]


def test_a_budget_refused_turn_that_fails_ends_the_continued_run_too(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    conversation_id = _automation_session(db_uri)
    run = _run(conversation_id)
    store.set_labels(conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run.id})
    hook = turn_ended_hook(
        get_task=lambda _: _task(user_id=ALICE, project_id=agent_project.id),
        get_run=lambda _: run,
        conversation_store=store,
        factory_getter=lambda: factory_app.state.factory,
        task_store=tasks,
    )

    hook(conversation_id, "failed", "budget_exhausted")
    _join_outcomes(run.id)

    assert tasks.updates == [(run.id, "failed", "budget_exhausted", "succeeded")]
    assert _outcome(store, conversation_id, run.id) == {
        outcome_label_keys(run.id)[0]: "Stopped: this model's budget is used up."
    }


def test_a_person_turn_that_runs_out_of_budget_leaves_the_run_alone(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    conversation_id = _automation_session(db_uri)
    _say(db_uri, conversation_id, "assistant", "Checked the queue; all quiet.")
    _say(db_uri, conversation_id, "user", "Can you also look at billing?")
    _say(db_uri, conversation_id, "assistant", BUDGET_LINE)
    run = _run(conversation_id)
    store.set_labels(conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run.id})
    hook = turn_ended_hook(
        get_task=lambda _: _task(user_id=ALICE, project_id=agent_project.id),
        get_run=lambda _: run,
        conversation_store=store,
        factory_getter=lambda: factory_app.state.factory,
        task_store=tasks,
    )

    hook(conversation_id, "failed", "budget_exhausted")
    _join_outcomes(run.id)

    assert tasks.updates == []
    assert _outcome(store, conversation_id, run.id) == {}


def _failed_turn_hook(
    store: SqlAlchemyConversationStore,
    tasks: _BudgetTaskStore,
    factory_app: Any,
    agent_project: Any,
    run: ScheduledTaskRun,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    # A failed turn waits for a reply that may still be on its way; these sessions have
    # theirs already, so the wait is cut short.
    monkeypatch.setattr(automations, "_TRANSCRIPT_WAIT_S", 0.2)
    assert run.conversation_id is not None
    store.set_labels(run.conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run.id})
    return turn_ended_hook(
        get_task=lambda _: _task(user_id=ALICE, project_id=agent_project.id),
        get_run=lambda _: run,
        conversation_store=store,
        factory_getter=lambda: factory_app.state.factory,
        task_store=tasks,
    )


def test_a_continued_run_whose_turn_failed_fails_with_a_plain_reason(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Marked succeeded when its prompt was delivered, a run whose turn then failed never
    answered, so it fails saying so rather than staying succeeded with no outcome."""
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    thread_id = _owner_thread(db_uri, agent_project)
    conversation_id = _automation_session(db_uri)
    run = _run(conversation_id)
    hook = _failed_turn_hook(store, tasks, factory_app, agent_project, run, monkeypatch)

    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)

    assert tasks.updates == [(run.id, "failed", TURN_FAILED_ERROR_CODE, "succeeded")]
    assert _outcome(store, conversation_id, run.id) == {
        outcome_label_keys(run.id)[0]: TURN_FAILED_REASON
    }
    assert len(_budget_notices(db_uri, thread_id)) == 1
    # A second failed edge for the same run changes nothing.
    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)
    assert len(tasks.updates) == 1


def test_a_failed_turn_that_answered_records_its_outcome(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    conversation_id = _automation_session(db_uri)
    _say(db_uri, conversation_id, "assistant", "Checked the queue.\n\nOUTCOME: Nothing new.")
    run = _run(conversation_id)
    hook = _failed_turn_hook(store, tasks, factory_app, agent_project, run, monkeypatch)

    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)

    assert tasks.updates == []
    assert _outcome(store, conversation_id, run.id) == {
        outcome_label_keys(run.id)[0]: "Nothing new. No task"
    }


def test_a_failed_turn_its_cost_budget_stopped_fails_at_its_cap(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deny names the run, so a turn that errored after its cost budget denied a call
    is recorded at the cap, not as one that checked nothing."""
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    conversation_id = _automation_session(db_uri)
    _say(db_uri, conversation_id, "assistant", "I can't spend more on this run.")
    run = _run(conversation_id)
    store.set_labels(conversation_id, {SCHEDULED_TASK_COST_BUDGET_DENIED_LABEL_KEY: run.id})
    monkeypatch.setattr(automations, "_TRANSCRIPT_WAIT_S", 0.2)
    store.set_labels(conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run.id})
    hook = turn_ended_hook(
        get_task=lambda _: _task(user_id=ALICE, project_id=agent_project.id, max_cost_usd=2.0),
        get_run=lambda _: run,
        conversation_store=store,
        factory_getter=lambda: factory_app.state.factory,
        task_store=tasks,
    )

    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)

    assert [code for _, _, code, _ in tasks.updates] == [automations.COST_CAP_ERROR_CODE]
    outcome = _outcome(store, conversation_id, run.id)[outcome_label_keys(run.id)[0]]
    assert outcome.startswith("Stopped at its $2.00 cost budget.")


def test_a_failed_turn_whose_model_budget_ran_out_stops_for_the_budget(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    conversation_id = _automation_session(db_uri)
    _say(db_uri, conversation_id, "assistant", BUDGET_LINE)
    run = _run(conversation_id)
    hook = _failed_turn_hook(store, tasks, factory_app, agent_project, run, monkeypatch)

    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)

    assert tasks.updates == [(run.id, "failed", "budget_exhausted", "succeeded")]


def test_a_failed_edge_while_the_session_still_runs_leaves_the_run_alone(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    conversation_id = _automation_session(db_uri)
    store.set_session_live_status(conversation_id, "running")
    run = _run(conversation_id)
    hook = _failed_turn_hook(store, tasks, factory_app, agent_project, run, monkeypatch)

    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)

    assert tasks.updates == []
    assert _outcome(store, conversation_id, run.id) == {}
    # Its claim is released, so the turn's own end can still record it.
    assert store.get_labels(conversation_id, (outcome_label_keys(run.id)[2],)) == {}


def test_a_failed_turn_leaves_a_run_another_recorder_has_claimed(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    conversation_id = _automation_session(db_uri)
    run = _run(conversation_id)
    resolving_key = outcome_label_keys(run.id)[2]
    store.set_labels(conversation_id, {resolving_key: str(int(time.time()))})
    hook = _failed_turn_hook(store, tasks, factory_app, agent_project, run, monkeypatch)

    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)

    assert tasks.updates == []
    assert _outcome(store, conversation_id, run.id) == {}


def test_a_failed_turn_whose_run_isnt_flipped_records_no_outcome(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that something else already ended keeps its own status and no false outcome."""

    class _AlreadyEnded(_BudgetTaskStore):
        def update_run(self, run_id: str, **kwargs: Any) -> object | None:
            super().update_run(run_id, **kwargs)
            return None

        def get_run(self, run_id: str) -> ScheduledTaskRun | None:
            return None

    store = SqlAlchemyConversationStore(db_uri)
    tasks = _AlreadyEnded()
    conversation_id = _automation_session(db_uri)
    run = _run(conversation_id)
    hook = _failed_turn_hook(store, tasks, factory_app, agent_project, run, monkeypatch)

    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)

    assert _outcome(store, conversation_id, run.id) == {}
    assert store.get_labels(conversation_id, (outcome_label_keys(run.id)[2],)) == {}


def test_a_persons_own_failed_turn_leaves_a_continued_run_unrecorded(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    conversation_id = _automation_session(db_uri)
    _say(db_uri, conversation_id, "user", "What did you find?")
    run = _run(conversation_id)
    hook = _failed_turn_hook(store, tasks, factory_app, agent_project, run, monkeypatch)

    hook(conversation_id, "failed", "runner_disconnected")
    _join_outcomes(run.id)

    assert tasks.updates == []
    assert _outcome(store, conversation_id, run.id) == {}


def _unchecked_hook(
    store: SqlAlchemyConversationStore,
    tasks: _BudgetTaskStore,
    factory_app: Any,
    task: ScheduledTask,
    runs: dict[str, ScheduledTaskRun],
) -> Any:
    return turn_ended_hook(
        get_task=lambda task_id: task if task_id == task.id else None,
        get_run=runs.get,
        conversation_store=store,
        factory_getter=lambda: factory_app.state.factory,
        task_store=tasks,
    )


def test_a_run_that_couldnt_reach_its_source_fails_and_its_owner_hears_once(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    thread_id = _owner_thread(db_uri, agent_project)
    task = _task(user_id=ALICE, project_id=agent_project.id, name="Check PagerDuty")
    runs: dict[str, ScheduledTaskRun] = {}
    hook = _unchecked_hook(store, tasks, factory_app, task, runs)
    for run_id in ("d" * 32, "e" * 32):
        conversation_id = _automation_session(db_uri)
        _say(
            db_uri,
            conversation_id,
            "assistant",
            "PagerDuty's tool server never connected.\n"
            "NOT CHECKED: PagerDuty, its tool server timed out",
        )
        runs[run_id] = _run(conversation_id, run_id=run_id)
        store.set_labels(conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run_id})
        hook(conversation_id)
        _join_outcomes(run_id)
        assert _outcome(store, conversation_id, run_id) == {
            outcome_label_keys(run_id)[0]: "Couldn't check: PagerDuty, its tool server timed out"
        }
        # No task is made for a check that didn't happen.
        assert store.get_labels(conversation_id, (outcome_label_keys(run_id)[1],)) == {}
    assert tasks.updates == [
        ("d" * 32, "failed", "source_unreachable", "succeeded"),
        ("e" * 32, "failed", "source_unreachable", "succeeded"),
    ]
    assert _budget_notices(db_uri, thread_id) == [
        "Check PagerDuty couldn't do its check: PagerDuty, its tool server timed out. "
        "Its run is marked failed; it tries again at its next run."
    ]


class _AlreadyEndedTaskStore(_BudgetTaskStore):
    """A store whose runs had already left ``succeeded``, so no flip applies."""

    def __init__(self, run: ScheduledTaskRun) -> None:
        super().__init__()
        self.run = run

    def update_run(self, run_id: str, **fields: Any) -> object | None:
        super().update_run(run_id, **fields)
        return None

    def get_run(self, run_id: str) -> ScheduledTaskRun | None:
        return self.run if run_id == self.run.id else None


_PAGERDUTY_NOTICE = (
    "Check PagerDuty couldn't do its check: PagerDuty timed out. "
    "Its run is marked failed; it tries again at its next run."
)


@pytest.mark.parametrize(
    ("ended_code", "recorded", "notices"),
    [
        ("runner_disconnected", False, []),
        ("agent_reported_blocked", True, [_PAGERDUTY_NOTICE]),
    ],
)
# A new session's turn ends as failed once its run is; a continued one's turn succeeded.
@pytest.mark.parametrize("turn_status", ["failed", "succeeded"])
def test_a_run_that_already_ended_is_noticed_only_when_its_agent_reported_it(
    db_uri: str,
    factory_app: Any,
    agent_project: Any,
    ended_code: str,
    recorded: bool,
    notices: list[str],
    turn_status: str,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    thread_id = _owner_thread(db_uri, agent_project)
    task = _task(user_id=ALICE, project_id=agent_project.id, name="Check PagerDuty")
    conversation_id = _automation_session(db_uri)
    _say(db_uri, conversation_id, "assistant", "NOT CHECKED: PagerDuty timed out")
    run = _run(conversation_id)
    store.set_labels(conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run.id})
    # The turn ends with the run already failed, as the store reads it then.
    ended = replace(run, status="failed", error_code=ended_code)
    hook = _unchecked_hook(
        store, _AlreadyEndedTaskStore(ended), factory_app, task, {run.id: ended}
    )

    hook(conversation_id, turn_status, None)
    _join_outcomes(run.id)

    expected = {outcome_label_keys(run.id)[0]: "Couldn't check: PagerDuty timed out"}
    assert _outcome(store, conversation_id, run.id) == (expected if recorded else {})
    assert _budget_notices(db_uri, thread_id) == notices


def test_the_sweep_records_a_run_its_agent_reported_it_couldnt_do_and_tells_the_owner(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    """A run its agent reported never succeeds, so only the sweep can still record it."""
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    thread_id = _owner_thread(db_uri, agent_project)
    task = tasks.create(
        uuid.uuid4().hex,
        "Check PagerDuty",
        "Check the queue.",
        "FREQ=DAILY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
        project_id=agent_project.id,
    )
    now = int(time.time())

    def failed_run(error_code: str) -> tuple[str, str]:
        conversation_id = _conversation_with_reply(db_uri, "NOT CHECKED: PagerDuty timed out")
        run_id = uuid.uuid4().hex
        tasks.create_run(
            run_id,
            task.id,
            "failed",
            scheduled_at=now - 120,
            conversation_id=conversation_id,
            finished_at=now - 60,
            error_code=error_code,
        )
        return conversation_id, run_id

    reported = failed_run("agent_reported_blocked")
    disconnected = failed_run("runner_disconnected")
    store = SqlAlchemyConversationStore(db_uri)
    sweep = {"task_store": tasks, "conversation_store": store}

    assert sweep_unrecorded_outcomes(**sweep, factory=factory_app.state.factory, now=now) == 1

    assert _outcome(store, *reported) == {
        outcome_label_keys(reported[1])[0]: "Couldn't check: PagerDuty timed out"
    }
    assert _outcome(store, *disconnected) == {}
    assert _budget_notices(db_uri, thread_id) == [_PAGERDUTY_NOTICE]


def test_a_run_whose_journal_ended_a_step_failed_fails_even_when_its_reply_reads_done(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    from omnigent.server.session_journal import open_store

    store = SqlAlchemyConversationStore(db_uri)
    tasks = _BudgetTaskStore()
    task = _task(user_id=ALICE, project_id=agent_project.id)
    runs: dict[str, ScheduledTaskRun] = {}
    hook = _unchecked_hook(store, tasks, factory_app, task, runs)
    journal = open_store(store)
    assert journal is not None
    results = {"f" * 32: "failed", "a" * 32: "done"}
    for run_id, step_status in results.items():
        conversation_id = _automation_session(db_uri)
        journal.append(
            conversation_id,
            "plan",
            {"name": "Watch", "steps": [{"id": "check", "name": "Check for new incidents"}]},
            idempotency_key=f"plan:{run_id}",
            scheduled_task_run_id=run_id,
        )
        journal.append(
            conversation_id,
            "status",
            {"status": step_status, "text": "PagerDuty: connection timeout"},
            idempotency_key=f"status:{run_id}",
            step="check",
            scheduled_task_run_id=run_id,
        )
        _say(db_uri, conversation_id, "assistant", "OUTCOME: Skipped this check")
        runs[run_id] = _run(conversation_id, run_id=run_id)
        store.set_labels(conversation_id, {SCHEDULED_TASK_RUN_LABEL_KEY: run_id})
        hook(conversation_id)
        _join_outcomes(run_id)
        assert _outcome(store, conversation_id, run_id) == {
            outcome_label_keys(run_id)[0]: "Skipped this check. No task"
        }

    # Only the run whose step failed is flipped; a done step leaves its run succeeded.
    assert tasks.updates == [("f" * 32, "failed", "check_step_failed", "succeeded")]


def test_the_not_checked_line_is_an_outcome_and_the_brief_asks_for_it() -> None:
    assert has_outcome_line("NOT CHECKED: PagerDuty didn't connect")
    outcome = parse_outcome("Tried twice.\nnot checked: PagerDuty didn't connect")
    assert outcome.unchecked == "PagerDuty didn't connect"
    assert outcome.task_title is None
    assert outcome.line == "Couldn't check: PagerDuty didn't connect"
    # A later TASK line wins, as the last outcome line always does.
    later = parse_outcome("NOT CHECKED: PagerDuty\nTASK: Reconnect PagerDuty")
    assert later.unchecked is None and later.task_title == "Reconnect PagerDuty"
    assert "NOT CHECKED: <" in agent_run_brief(_task())


def test_a_trigger_check_may_list_its_items_and_each_item_run_handles_only_its_own() -> None:
    trigger = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id="s")
    check_brief = agent_run_brief(trigger)
    assert "MATCH: <" in check_brief
    # One item is listed too, so it takes the same per-item path as several.
    assert "finds one or more separate items" in check_brief
    assert "MATCH" not in agent_run_brief(_task())
    item_brief = agent_run_brief(trigger, match="INC-7 checkout is down")
    assert "only this one:\n  INC-7 checkout is down" in item_brief
    assert "MATCH: <" not in item_brief
    assert "OUTCOME: <" in item_brief


def test_match_lines_are_read_once_each_in_order() -> None:
    reply = "Found these.\nMATCH: INC-1 db slow\nmatch: INC-2 cert expiring\nMATCH: INC-1 db slow"
    assert parse_matches(reply) == ["INC-1 db slow", "INC-2 cert expiring"]
    assert has_outcome_line("MATCH: INC-1 db slow")
    assert match_source("manual:" + "x" * 32) is None
    assert match_source("manual:omni_agent_match:conv:run:x") is None


def _append_reply(db_uri: str, conversation_id: str, text: str) -> None:
    SqlAlchemyConversationStore(db_uri).append(
        conversation_id,
        [
            NewConversationItem(
                type="message",
                response_id=uuid.uuid4().hex,
                data=MessageData(
                    role="assistant",
                    agent="triage",
                    content=[{"type": "output_text", "text": text}],
                ),
            )
        ],
    )


def test_a_check_that_finds_several_items_runs_each_on_its_own_one_after_another(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(
        db_uri, "Two new incidents.\nMATCH: INC-1 db slow\nMATCH: INC-2 cert expiring"
    )
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id=conversation_id)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        check = _run(conversation_id)
        assert resolve_run_outcome(
            task=task, run=check, conversation_store=store, factory=factory, project=agent_project
        )
        # The check records no task of its own; only the first item's run is asked for.
        assert run_outcome_fields(store, factory, check, agent_project.id) == {
            "agent_outcome": "Found 2 items; each runs on its own.",
            "agent_ticket": None,
        }
        assert len(requested) == 1
        first = match_source(requested[0])
        assert first is not None and first.conversation_id == conversation_id
        assert store.get_labels(conversation_id, (first.label_key,)) == {
            first.label_key: "INC-1 db slow"
        }

        # The first item's run records its own outcome, then asks for the second's run.
        _append_reply(db_uri, conversation_id, "OUTCOME: Restarted the db replica")
        first_run = ScheduledTaskRun(
            id="c" * 32,
            scheduled_task_id=task.id,
            status="succeeded",
            scheduled_at=0,
            conversation_id=conversation_id,
            trigger_key=requested[0],
        )
        assert resolve_run_outcome(
            task=task,
            run=first_run,
            conversation_store=store,
            factory=factory,
            project=agent_project,
        )
        # A quick answer to an item still leaves its task row, titled by the item.
        assert run_outcome_fields(store, factory, first_run, agent_project.id)[
            "agent_outcome"
        ] == ("Made a task: INC-1 db slow")
        assert len(requested) == 2
        second = match_source(requested[1])
        assert second is not None
        assert store.get_labels(conversation_id, (second.label_key,)) == {
            second.label_key: "INC-2 cert expiring"
        }

        # The second item's run files its task; a MATCH line it writes starts nothing more.
        _append_reply(
            db_uri, conversation_id, "MATCH: INC-3 noise\nTASK: Renew the cert\nExpires Friday."
        )
        second_run = ScheduledTaskRun(
            id="d" * 32,
            scheduled_task_id=task.id,
            status="succeeded",
            scheduled_at=0,
            conversation_id=conversation_id,
            trigger_key=requested[1],
        )
        assert resolve_run_outcome(
            task=task,
            run=second_run,
            conversation_store=store,
            factory=factory,
            project=agent_project,
        )
        fields = run_outcome_fields(store, factory, second_run, agent_project.id)
        # The task takes the item's title; the run's own task title leads its description.
        assert fields["agent_outcome"] == "Made a task: INC-2 cert expiring"
        assert fields["agent_ticket"] is not None
        ticket = factory.tickets.get_ticket(agent_project.id, fields["agent_ticket"]["id"])
        assert ticket is not None
        assert ticket.stage_id == _initial_stage_id(agent_project)
        assert ticket.description.startswith("Renew the cert\n\nExpires Friday.")
        assert len(requested) == 2
    finally:
        install_match_run_requester(None)


def test_a_quick_answer_to_a_listed_item_files_a_task_linked_to_the_item(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "OUTCOME: Replied to the question.")
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    check_run_id = "e" * 32
    item = "Question from a teammate https://chat.example.com/archives/C1/p2 about the rollout."
    store.set_labels(conversation_id, {match_label_key(check_run_id, 0): item})
    run = _run(
        conversation_id,
        trigger_key=match_trigger_key(conversation_id, check_run_id, 0),
    )
    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id=conversation_id)

    assert resolve_run_outcome(
        task=task, run=run, conversation_store=store, factory=factory, project=agent_project
    )
    fields = run_outcome_fields(store, factory, run, agent_project.id)
    assert fields["agent_outcome"] == "Made a task: Question from a teammate about the rollout"
    ticket = factory.tickets.get_ticket(agent_project.id, fields["agent_ticket"]["id"])
    assert ticket is not None
    assert ticket.description == item
    # The item was finished in one line, so its task is already Done.
    assert ticket.stage_id in _done_stage_ids(agent_project)
    assert {"key": "source_link", "value": "https://chat.example.com/archives/C1/p2"} in (
        ticket.labels
    )
    assert {"key": "source", "value": "via PagerDuty · Triage incidents"} in ticket.labels


def test_an_automations_task_records_its_service_item_and_automation_as_its_source(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "OUTCOME: Paged the database owner.")
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    check_run_id = "e" * 32
    item = "https://pd.example.com/incidents/7 — Database replica lag over 5 minutes"
    store.set_labels(conversation_id, {match_label_key(check_run_id, 0): item})
    run = replace(
        _run(conversation_id, trigger_key=match_trigger_key(conversation_id, check_run_id, 0)),
        fired_at=1_767_000_000,
    )
    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id=conversation_id)

    assert resolve_run_outcome(
        task=task, run=run, conversation_store=store, factory=factory, project=agent_project
    )
    ticket_id = run_outcome_fields(store, factory, run, agent_project.id)["agent_ticket"]["id"]
    ticket = factory.tickets.get_ticket(agent_project.id, ticket_id)
    assert ticket is not None
    assert task_source(ticket.labels) == {
        "kind": "pagerduty",
        "name": "PagerDuty",
        "where": None,
        "who": None,
        "when": 1_767_000_000,
        "url": "https://pd.example.com/incidents/7",
        "quote": "Database replica lag over 5 minutes",
        "automation": {"id": task.id, "name": "Triage incidents"},
    }


def test_a_scheduled_automations_task_has_the_schedule_as_its_source(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "TASK: Rotate the leaked key")
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    run = _run(conversation_id)
    assert resolve_run_outcome(
        task=_task(), run=run, conversation_store=store, factory=factory, project=agent_project
    )
    ticket_id = run_outcome_fields(store, factory, run, agent_project.id)["agent_ticket"]["id"]
    ticket = factory.tickets.get_ticket(agent_project.id, ticket_id)
    assert ticket is not None
    source = task_source(ticket.labels)
    assert source is not None
    assert (source["kind"], source["name"], source["url"], source["quote"]) == (
        "schedule",
        "Schedule",
        None,
        None,
    )
    assert source["automation"] == {"id": "a" * 32, "name": "Triage incidents"}
    assert isinstance(source["when"], int) and source["when"] > 0


def test_a_quick_answer_to_an_omnigent_event_stays_in_its_run_history(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "OUTCOME: Closed the stale thread.")
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    run = _run(
        conversation_id,
        trigger_key=SessionEvent(SESSION_EVENT_TYPES[0], "s" * 32, "occ1").trigger_key,
    )

    assert resolve_run_outcome(
        task=_task(user_id=ALICE),
        run=run,
        conversation_store=store,
        factory=factory,
        project=agent_project,
    )
    assert run_outcome_fields(store, factory, run, agent_project.id) == {
        "agent_outcome": "Closed the stale thread. No task",
        "agent_ticket": None,
    }


def test_a_repeat_of_a_listed_item_without_a_thread_adds_to_its_task(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "OUTCOME: Replied once.")
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    item = "Review request https://github.example.com/o/r/pull/9 for the cache change."
    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id=conversation_id)
    first_run_id, second_run_id = "e" * 32, "f" * 32
    for run_id, index in ((first_run_id, 0), (second_run_id, 1)):
        store.set_labels(conversation_id, {match_label_key(run_id, index): item})
        run = _run(
            conversation_id,
            run_id=run_id,
            trigger_key=match_trigger_key(conversation_id, run_id, index),
        )
        assert resolve_run_outcome(
            task=task, run=run, conversation_store=store, factory=factory, project=agent_project
        )
    tickets = factory.tickets.list_tickets(agent_project.id).items
    assert [ticket.title for ticket in tickets] == ["Review request for the cache change"]
    second = run_outcome_fields(
        store, factory, _run(conversation_id, run_id=second_run_id), agent_project.id
    )
    # The first run's task is Done already, and the repeat still joins it.
    assert second["agent_outcome"] == "Added to Review request for the cache change"
    assert second["agent_ticket"]["id"] == tickets[0].id


@pytest.mark.parametrize(
    ("text", "link"),
    [
        ("Question https://example.com/a/1 about it.", "https://example.com/a/1"),
        ("PR (https://github.com/o/r/pull/9).", "https://github.com/o/r/pull/9"),
        (
            "<https://x.example.com/archives/C1/p2|the thread>",
            "https://x.example.com/archives/C1/p2",
        ),
        ("**https://a.example.com/c**", "https://a.example.com/c"),
        ("No link in this item", None),
        (None, None),
    ],
)
def test_an_item_links_to_its_first_web_link(text: str | None, link: str | None) -> None:
    assert item_link(text) == link


def _item_run(
    db_uri: str,
    factory_app: Any,
    project: Any,
    reply: str,
    *,
    item: str,
    run_id: str,
    check_run_id: str = "e" * 32,
) -> dict[str, Any]:
    """Record the run that handles *item*, which a check *check_run_id* listed; returns its
    outcome fields."""
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    conversation_id = _conversation_with_reply(db_uri, reply, project_id=project.id)
    store.set_labels(conversation_id, {match_label_key(check_run_id, 0): item})
    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id=conversation_id)
    run = _run(
        conversation_id,
        run_id=run_id,
        trigger_key=match_trigger_key(conversation_id, check_run_id, 0),
    )
    assert resolve_run_outcome(
        task=task, run=run, conversation_store=store, factory=factory, project=project
    )
    return run_outcome_fields(store, factory, run, project.id)


def test_an_item_its_run_finished_in_one_line_files_a_task_that_starts_done(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    fields = _item_run(
        db_uri,
        factory_app,
        agent_project,
        "OUTCOME: Summarised the pull request; nothing needs follow-up.",
        item="Add cache warmup https://github.com/o/r/pull/1065",
        run_id="c" * 32,
    )
    factory = factory_app.state.factory
    ticket = factory.tickets.get_ticket(agent_project.id, fields["agent_ticket"]["id"])
    assert ticket is not None
    assert ticket.stage_id in _done_stage_ids(agent_project)
    assert (
        factory.tickets.list_tickets(
            agent_project.id, stage_id=_initial_stage_id(agent_project)
        ).items
        == []
    )
    # The run's line is the task's result, posted once on the ticket.
    assert _comments(factory, agent_project.id, ticket.id) == [
        "Summarised the pull request; nothing needs follow-up."
    ]


def test_an_item_task_is_titled_by_the_item_not_by_the_runs_sentence(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    fields = _item_run(
        db_uri,
        factory_app,
        agent_project,
        "OUTCOME: Summarised the merged pull request (#1065); nothing needs follow-up.",
        item="Add cache warmup https://github.com/o/r/pull/1065",
        run_id="c" * 32,
    )
    assert fields["agent_outcome"] == "Made a task: Add cache warmup"
    ticket = factory_app.state.factory.tickets.get_ticket(
        agent_project.id, fields["agent_ticket"]["id"]
    )
    assert ticket is not None
    assert ticket.title == "Add cache warmup"
    assert "merged" not in ticket.title


def test_repeat_runs_of_one_item_join_its_one_task_whatever_thread_line_they_name(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    item = "Add cache warmup https://github.com/o/r/pull/1065"
    first = _item_run(
        db_uri,
        factory_app,
        agent_project,
        "THREAD: https://github.com/o/r/pull/1065\nOUTCOME: Summarised it.",
        item=item,
        run_id="c" * 32,
        check_run_id="e" * 32,
    )
    ticket_id = first["agent_ticket"]["id"]
    # The automation fired again and the repeat's reply names the same PR another way.
    repeat = _item_run(
        db_uri,
        factory_app,
        agent_project,
        "THREAD: o/r#1065\nOUTCOME: Still open.",
        item=item,
        run_id="d" * 32,
        check_run_id="f" * 32,
    )
    assert repeat["agent_outcome"] == "Added to Add cache warmup"
    assert repeat["agent_ticket"]["id"] == ticket_id
    assert [
        t.id for t in factory_app.state.factory.tickets.list_tickets(agent_project.id).items
    ] == [ticket_id]


def test_a_repeat_that_cannot_join_its_items_task_is_not_filed_again(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.factory import tickets as factory_tickets

    item = "Add cache warmup https://github.com/o/r/pull/1065"
    _item_run(
        db_uri,
        factory_app,
        agent_project,
        "OUTCOME: Summarised it.",
        item=item,
        run_id="c" * 32,
    )

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("comment refused")

    monkeypatch.setattr(factory_tickets, "comment_on_ticket", refused)
    repeat = _item_run(
        db_uri,
        factory_app,
        agent_project,
        "OUTCOME: Still open.",
        item=item,
        run_id="d" * 32,
        check_run_id="f" * 32,
    )
    assert repeat["agent_outcome"] == ("Couldn't add to Add cache warmup; it has a task already.")
    assert repeat["agent_ticket"] is None
    assert len(factory_app.state.factory.tickets.list_tickets(agent_project.id).items) == 1


@pytest.mark.parametrize(
    ("listed", "outcome", "requesting"),
    [
        (
            "MATCH: INC-1 db slow",
            "Found 1 item; it runs on its own.",
            True,
        ),
        (
            "MATCH: INC-1 db slow\nMATCH: INC-2 cert expiring",
            "Found 2 items; each runs on its own.",
            True,
        ),
        (
            "MATCH: INC-1 db slow",
            "Found 1 item; it couldn't run on its own.",
            False,
        ),
        (
            "MATCH: INC-1 db slow\nMATCH: INC-2 cert expiring",
            "Found 2 items; they couldn't run on their own.",
            False,
        ),
    ],
)
def test_a_check_that_lists_items_says_how_many_and_whether_they_run(
    db_uri: str,
    factory_app: Any,
    agent_project: Any,
    listed: str,
    outcome: str,
    requesting: bool,
) -> None:
    requested: list[str] = []
    # Without a requester this server can't start the items' runs, which the line says.
    install_match_run_requester((lambda _task, key: requested.append(key)) if requesting else None)
    try:
        fields = _resolve(
            db_uri,
            factory_app,
            agent_project,
            listed,
            task=_task(prompt=TRIGGER_PROMPT, session_mode="continue"),
        )
    finally:
        install_match_run_requester(None)
    assert fields["agent_outcome"] == outcome
    assert fields["agent_ticket"] is None
    assert bool(requested) == requesting


def test_a_finding_titles_an_item_task_by_the_item_and_keeps_the_run_s_own_task_text() -> None:
    task_outcome = AgentOutcome(
        line="Made a task: Renew", task_title="Renew", task_priority=2, task_description="x"
    )
    assert finding_outcome(task_outcome, "Renew the cert https://example.com/1") == AgentOutcome(
        line="Made a task: Renew the cert",
        task_title="Renew the cert",
        task_description="Renew\n\nx",
        task_priority=2,
    )


def test_a_finding_titles_a_quick_one_by_the_item_and_keeps_the_line_as_its_result() -> None:
    quick = finding_outcome(
        AgentOutcome(line="Replied once. No task"),
        "Review request https://example.com/9 for the cache change.",
    )
    assert quick == AgentOutcome(
        line="Made a task: Review request for the cache change",
        task_title="Review request for the cache change",
        task_description="Review request https://example.com/9 for the cache change.",
        finished="Replied once.",
    )
    # An item with no words of its own is titled by its link.
    bare = finding_outcome(AgentOutcome(line="Replied once. No task"), "https://example.com/9")
    assert bare.task_title == "https://example.com/9"


@pytest.mark.parametrize(
    ("item", "title"),
    [
        ("INC-1 db slow https://pd.example.com/incidents/1", "INC-1 db slow"),
        ("<https://x.example.com/archives/C1/p2|the rollout thread>", "the rollout thread"),
        ("PR (https://github.com/o/r/pull/9).", "PR"),
        ("No link in this item", "No link in this item"),
        (
            'https://github.com/o/r/pull/9 "Journey: keep only the limits the person gave", '
            "opened Dec 31 at 6:40 AM UTC on the branch o/journey",
            "Journey: keep only the limits the person gave",
        ),
        ("https://github.com/o/r/pull/9 “Fix the retry” by someone", "Fix the retry"),
        ('PR 9 fixes "flaky" tests https://github.com/o/r/pull/9', 'PR 9 fixes "flaky" tests'),
        ('https://x.example.com/p “Fix the "retry" path” opened today', 'Fix the "retry" path'),
        (
            'https://x.example.com/p "Retry" button is broken on main',
            '"Retry" button is broken on main',
        ),
        (
            '"we should ship" said someone, please follow up',
            '"we should ship" said someone, please follow up',
        ),
    ],
)
def test_an_item_title_is_its_own_words_without_the_link(item: str, title: str) -> None:
    assert automations.item_title(item) == title


@pytest.mark.parametrize(
    ("item", "title"),
    [
        (
            'your review is requested on "Fix the retry backoff" https://github.com/o/r/pull/1',
            'Your review is requested on "Fix the retry backoff"',
        ),
        (
            '"Fix the retry" needs your review https://github.com/o/r/pull/2',
            '"Fix the retry" needs your review',
        ),
        (
            "review requested: “Add metrics” — https://github.com/o/r/pull/3",
            "Review requested: “Add metrics”",
        ),
        ('He said "hi" and "bye" https://x.example.com/1', 'He said "hi" and "bye"'),
        (
            '"Fix the retry" needs review from "Sam" https://x.example.com/3',
            '"Fix the retry" needs review from "Sam"',
        ),
        (
            "review requested: Fix the retry (backoff) https://github.com/o/r/pull/4",
            "Review requested: Fix the retry (backoff)",
        ),
        ("(draft) Fix the retry https://github.com/o/r/pull/5", "(draft) Fix the retry"),
        # Cut short, the title drops the quote it can't close.
        (
            'Respond to "' + "word " * 60 + 'end" https://x.example.com/2',
            "Respond to " + " ".join(["word"] * 29),
        ),
    ],
)
def test_a_sweep_title_keeps_its_quotes_and_brackets_paired(item: str, title: str) -> None:
    assert automations.sweep_item_title(item) == title


PR_LINK = "https://github.com/o/r/pull/9"
PR_TITLE = "Use only a leading quoted title as an item's title"


@pytest.mark.parametrize(
    ("item", "pull_request_title", "title"),
    [
        # The pull request's own title, whatever the agent wrote.
        (f"{PR_LINK} makes item_title use only a leading quote", PR_TITLE, PR_TITLE),
        (f'{PR_LINK} "Some other quoted title", opened today', PR_TITLE, PR_TITLE),
        # Otherwise the item's words, as a sentence, the rest left as written.
        (f"{PR_LINK} makes item_title use only a leading quote", None, None),
        ("the rollout thread stalled on iOS https://x.example.com/1", None, None),
        ("<https://x.example.com/archives/C1/p2|the rollout thread>", None, "The rollout thread"),
        ("Already a Sentence https://x.example.com/1", None, "Already a Sentence"),
        ('"retry" button is broken https://x.example.com/1', None, None),
        ("3 alerts fired https://x.example.com/1", None, "3 alerts fired"),
        # A bare link isn't a sentence.
        ("https://x.example.com/9", None, "https://x.example.com/9"),
        ("", None, None),
    ],
)
def test_an_item_task_title_is_its_pr_s_own_title_else_its_words_as_a_sentence(
    item: str, pull_request_title: str | None, title: str | None
) -> None:
    expected = title
    if expected is None and item:
        words = automations.item_title(item)
        assert words is not None
        expected = words[0].upper() + words[1:] if words[0].isalpha() else words
    assert automations.item_task_title(item, pull_request_title) == expected


def test_a_finding_on_a_pr_is_titled_by_the_pr_s_own_title() -> None:
    item = f"{PR_LINK} makes item_title use only a leading quoted title"
    quick = finding_outcome(
        AgentOutcome(line="Reviewed it. No task"), item, pull_request_title=PR_TITLE
    )
    assert quick.task_title == PR_TITLE and quick.line == f"Made a task: {PR_TITLE}"
    # Without the pull request's title, the item's words name it, opening with a capital.
    fallback = finding_outcome(AgentOutcome(line="Reviewed it. No task"), item)
    assert fallback.task_title == "Makes item_title use only a leading quoted title"


def test_a_sweep_task_filed_with_a_lowercase_title_is_still_retitled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task filed before sweep titles opened with a capital is still the sweep's own."""
    from dataclasses import dataclass
    from types import SimpleNamespace

    import omnigent.factory.access as access
    import omnigent.factory.tickets as tickets

    @dataclass(frozen=True)
    class Filed:
        id: str
        title: str

    item = f"{PR_LINK} review requested: Fix the retry"
    updated: list[str] = []
    monkeypatch.setattr(access, "agent_caller", lambda *a, **k: object())
    monkeypatch.setattr(
        tickets, "update_ticket", lambda _f, _c, _id, *, title: updated.append(title)
    )
    project: Any = SimpleNamespace(user_id=ALICE)

    def retitle(ticket: Filed) -> Any:
        return automations._retitle_item_task(
            object(), project, ticket, item, PR_TITLE, "c" * 32, _task()
        )

    assert retitle(Filed("t1", "review requested: Fix the retry")).title == PR_TITLE
    assert updated == [PR_TITLE]
    # A title someone chose stays.
    renamed = Filed("t1", "Retry review")
    assert retitle(renamed) is renamed and updated == [PR_TITLE]


def _title_reader(titles: dict[str, str]) -> tuple[list[tuple[list[str], str | None]], Any]:
    calls: list[tuple[list[str], str | None]] = []

    def read(links: list[str], owner: str | None) -> dict[str, str]:
        calls.append((list(links), owner))
        return {link: titles[link] for link in links if link in titles}

    return calls, read


def _broken_reader(links: list[str], owner: str | None) -> dict[str, str]:
    raise RuntimeError("GitHub is unreachable")


@pytest.mark.parametrize("reader_works", [True, False])
def test_a_listed_pr_item_s_run_files_its_task_by_the_pr_s_title(
    db_uri: str, factory_app: Any, agent_project: Any, reader_works: bool
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "OUTCOME: Reviewed it.")
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    item = f"{PR_LINK} makes item_title use only a leading quoted title"
    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id=conversation_id)
    run_id = "e" * 32
    store.set_labels(conversation_id, {match_label_key(run_id, 0): item})
    run = _run(
        conversation_id, run_id=run_id, trigger_key=match_trigger_key(conversation_id, run_id, 0)
    )
    calls, reader = _title_reader({PR_LINK: PR_TITLE})
    automations.install_pull_request_title_reader(reader if reader_works else _broken_reader)
    try:
        assert resolve_run_outcome(
            task=task, run=run, conversation_store=store, factory=factory, project=agent_project
        )
    finally:
        automations.install_pull_request_title_reader(None)
    title = PR_TITLE if reader_works else "Makes item_title use only a leading quoted title"
    tickets = factory.tickets.list_tickets(agent_project.id).items
    assert [ticket.title for ticket in tickets] == [title]
    if reader_works:
        # Read as the agent's owner, whose connected account may see a private repository.
        assert calls == [([PR_LINK], agent_project.user_id)]


@pytest.mark.parametrize("reader_works", [True, False])
def test_a_sweep_files_a_pr_item_s_task_by_the_pr_s_title_and_its_run_agrees(
    db_uri: str,
    factory_app: Any,
    agent_project: Any,
    reader_works: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME

    item = f"{PR_LINK} makes item_title use only a leading quoted title"
    invite = "uploader design review invite, waiting on a reply"
    conversation_id = _conversation_with_reply(
        db_uri, f"Two new items.\nMATCH: {item}\nMATCH: {invite}"
    )
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    sweep = _task(name=SWEEP_AUTOMATION_NAME, prompt="Sweep my Slack for new work.")
    calls, reader = _title_reader({PR_LINK: PR_TITLE})
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    automations.install_pull_request_title_reader(reader if reader_works else _broken_reader)
    try:
        check = _run(conversation_id)
        assert resolve_run_outcome(
            task=sweep, run=check, conversation_store=store, factory=factory, project=agent_project
        )
        pr_title = PR_TITLE if reader_works else "Makes item_title use only a leading quoted title"
        titles = sorted(t.title for t in factory.tickets.list_tickets(agent_project.id).items)
        assert titles == sorted([pr_title, "Uploader design review invite, waiting on a reply"])
        if reader_works:
            # Both items' links in one read, before any is filed.
            assert calls == [([PR_LINK], agent_project.user_id)]
        # The item's own run names the same title as the task the sweep filed for it.
        first = match_source(requested[0])
        assert first is not None and first.index == 0
        item_run = _run(
            _conversation_with_reply(db_uri, "OUTCOME: Reviewed it."),
            run_id="c" * 32,
            trigger_key=match_trigger_key(conversation_id, check.id, 0),
        )
        found: list[AgentOutcome] = []

        def recorded_finding(*args: Any, **kwargs: Any) -> AgentOutcome:
            found.append(real_finding(*args, **kwargs))
            return found[-1]

        real_finding = automations.finding_outcome
        monkeypatch.setattr(automations, "finding_outcome", recorded_finding)
        assert resolve_run_outcome(
            task=sweep,
            run=item_run,
            conversation_store=store,
            factory=factory,
            project=agent_project,
        )
        assert [outcome.task_title for outcome in found] == [pr_title]
        assert run_outcome_fields(store, factory, item_run, agent_project.id)[
            "agent_outcome"
        ] == automations.added_line(pr_title)
    finally:
        install_match_run_requester(None)
        automations.install_pull_request_title_reader(None)


class _RequestStore:
    """Only the reads and the write the match-run requester makes; a real store is SQL."""

    def __init__(self, task: ScheduledTask) -> None:
        self.task = task
        self.requested: list[str] = []

    def get(self, task_id: str) -> ScheduledTask | None:
        return self.task if task_id == self.task.id else None

    def request_manual_run(
        self, task: ScheduledTask, *, now: int, trigger_key: str, host_id: str | None
    ) -> None:
        self.requested.append(trigger_key)


@pytest.mark.parametrize(("state", "runs"), [("active", 1), ("paused", 0)])
def test_a_paused_automation_runs_none_of_its_remaining_items(state: str, runs: int) -> None:
    from omnigent.server.app import _match_run_requester

    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id="s")
    store = _RequestStore(replace(task, state=state))
    woken: list[bool] = []
    request = _match_run_requester(store, lambda: woken.append(True))  # type: ignore[arg-type]
    request(task, "manual:omni_agent_match:s:" + "b" * 32 + ":1")
    assert len(store.requested) == runs
    assert len(woken) == runs


@pytest.mark.parametrize(
    ("reply", "thread"),
    [
        ("THREAD: INC-7\nOUTCOME: Still firing", "INC-7"),
        ("THREAD: <https://example.com/pull/4/>\nTASK: Review it", "https://example.com/pull/4"),
        ("THREAD: `C01/1700.1`.\nTHREAD: INC-9\nOUTCOME: Done", "INC-9"),
        ("OUTCOME: Nothing to track", None),
        ('THREAD: ""\nOUTCOME: Blank', None),
    ],
)
def test_a_reply_names_its_thread_on_its_last_thread_line(reply: str, thread: str | None) -> None:
    assert parse_thread(reply) == thread


def test_a_thread_line_stays_out_of_the_task_and_counts_as_no_outcome() -> None:
    outcome = parse_outcome("TASK: Fix login\nTHREAD: INC-7\nUsers can't sign in.")
    assert outcome.task_title == "Fix login"
    assert outcome.task_description == "Users can't sign in."
    assert not has_outcome_line("THREAD: INC-7")
    assert "THREAD:" in agent_run_brief(_task())


def test_an_omnigent_event_belongs_to_its_session_or_ticket() -> None:
    session_type = SESSION_EVENT_TYPES[0]
    ticket_type = TICKET_EVENT_TYPES[0]
    session_key = SessionEvent(session_type, "sess1", "occ1").trigger_key
    ticket_key = event_trigger_key(SESSION_TRIGGER_PROVIDER, f"ticket:proj1:tk1:4:{ticket_type}")
    assert event_thread(session_key) == "session:sess1"
    assert event_thread(ticket_key) == "ticket:tk1"
    assert event_thread("manual:run-now") is None
    assert event_thread(None) is None


def _resolve(
    db_uri: str,
    factory_app: Any,
    project: Any,
    reply: str,
    *,
    task: ScheduledTask | None = None,
    trigger_key: str | None = None,
) -> dict[str, Any]:
    """Record one run of *task* whose reply is *reply*; returns its outcome fields."""
    store = SqlAlchemyConversationStore(db_uri)
    run = _run(
        _conversation_with_reply(db_uri, reply, project_id=project.id),
        run_id=uuid.uuid4().hex,
        trigger_key=trigger_key,
    )
    assert resolve_run_outcome(
        task=task or _task(user_id=ALICE),
        run=run,
        conversation_store=store,
        factory=factory_app.state.factory,
        project=project,
    )
    return run_outcome_fields(store, factory_app.state.factory, run, project.id)


def _comments(factory: Any, project_id: str, ticket_id: str) -> list[str]:
    events = factory.tickets.list_events_of_kind(project_id, ticket_id, "comment").items
    return [event.payload["text"] for event in reversed(events)]


def _done_stage_ids(project: Any) -> set[str]:
    from omnigent.factory.stages import DONE, project_stages
    from omnigent.planes.project_records import factory_settings

    stages = project_stages(factory_settings(project.config))
    return {stage.id for stage in stages.end_stages if stage.outcome == DONE}


def _initial_stage_id(project: Any) -> str:
    from omnigent.factory.stages import project_stages
    from omnigent.planes.project_records import factory_settings

    return project_stages(factory_settings(project.config)).initial.id


def test_a_repeat_of_a_thread_adds_to_its_open_task_until_the_task_closes(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    factory = factory_app.state.factory
    first = _resolve(
        db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Fix login\nUsers can't sign in."
    )
    ticket_id = first["agent_ticket"]["id"]
    assert first["agent_outcome"] == "Made a task: Fix login"
    assert first["agent_ticket"]["added"] is False
    ticket = factory.tickets.get_ticket(agent_project.id, ticket_id)
    assert {"key": "thread", "value": "INC-7"} in ticket.labels

    # The same incident again, matched whatever its case, adds to the task and files nothing.
    quick = _resolve(db_uri, factory_app, agent_project, "THREAD: inc-7\nOUTCOME: Still firing")
    tracked = _resolve(
        db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Login down again\nWorse now."
    )
    for repeat in (quick, tracked):
        assert repeat["agent_outcome"] == "Added to Fix login", repeat
        assert repeat["agent_ticket"]["id"] == ticket_id
        assert repeat["agent_ticket"]["added"] is True
    assert [t.id for t in factory.tickets.list_tickets(agent_project.id).items] == [ticket_id]
    assert _comments(factory, agent_project.id, ticket_id) == [
        "It came up again: Still firing.",
        "It came up again: Login down again\n\nWorse now.",
    ]

    # Once the task is in an end stage, the next repeat makes a new one.
    from omnigent.factory.stages import project_stages
    from omnigent.planes.project_records import EventActor, factory_settings

    done = project_stages(factory_settings(agent_project.config)).end_stages[0].id
    factory.tickets.update_ticket(
        agent_project.id, ticket_id, actor=EventActor(user_id=ALICE), stage_id=done
    )
    again = _resolve(db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Login down, again")
    assert again["agent_outcome"] == "Made a task: Login down, again"
    assert again["agent_ticket"]["id"] != ticket_id
    assert again["agent_ticket"]["added"] is False


def test_a_repeat_adds_only_to_its_own_automations_task(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    """Another automation's task on the same thread, or an unthreaded one, isn't joined."""
    _resolve(db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Fix login")
    other = _resolve(
        db_uri,
        factory_app,
        agent_project,
        "THREAD: INC-7\nTASK: Page the on-call",
        task=_task(user_id=ALICE, id="c" * 32, name="Page people"),
    )
    unthreaded = _resolve(db_uri, factory_app, agent_project, "TASK: Fix login")
    assert other["agent_outcome"] == "Made a task: Page the on-call"
    assert unthreaded["agent_outcome"] == "Made a task: Fix login"
    assert len(factory_app.state.factory.tickets.list_tickets(agent_project.id).items) == 3


def test_a_failed_lookup_for_the_open_task_files_a_new_one(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resolve(db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Fix login")

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("database is down")

    monkeypatch.setattr(factory_app.state.factory.tickets, "list_tickets", broken)
    repeat = _resolve(db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Fix login")
    assert repeat["agent_outcome"] == "Made a task: Fix login"
    assert repeat["agent_ticket"]["added"] is False


def test_a_repeat_that_cant_be_added_to_its_task_files_a_new_one(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.factory import tickets as factory_tickets

    _resolve(db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Fix login")

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("comment refused")

    monkeypatch.setattr(factory_tickets, "comment_on_ticket", refused)
    repeat = _resolve(db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Fix login")
    assert repeat["agent_outcome"] == "Made a task: Fix login"
    assert repeat["agent_ticket"]["added"] is False


def test_a_retry_after_the_comment_posted_doesnt_comment_again(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    factory = factory_app.state.factory
    store = SqlAlchemyConversationStore(db_uri)
    first = _resolve(db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Fix login")
    ticket_id = first["agent_ticket"]["id"]
    conversation_id = _conversation_with_reply(
        db_uri, "THREAD: INC-7\nOUTCOME: Still firing", project_id=agent_project.id
    )
    run = _run(conversation_id, run_id=uuid.uuid4().hex)
    kwargs = {
        "task": _task(user_id=ALICE),
        "run": run,
        "conversation_store": store,
        "factory": factory,
        "project": agent_project,
    }
    assert resolve_run_outcome(**kwargs)
    # As if recording the outcome had failed after the comment posted.
    outcome_key, _, resolving_key = outcome_label_keys(run.id)
    store.delete_label(conversation_id, outcome_key)
    store.delete_label(conversation_id, resolving_key)
    assert resolve_run_outcome(**kwargs)
    assert run_outcome_fields(store, factory, run, agent_project.id)["agent_outcome"] == (
        "Added to Fix login"
    )
    assert _comments(factory, agent_project.id, ticket_id) == ["It came up again: Still firing."]


def test_an_automation_on_a_server_without_sign_in_adds_to_its_open_task(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    """Without sign-in, an automation has no owner and its tasks no requester."""
    ownerless = _task(user_id=None)
    first = _resolve(
        db_uri, factory_app, agent_project, "THREAD: INC-7\nTASK: Fix login", task=ownerless
    )
    repeat = _resolve(
        db_uri, factory_app, agent_project, "THREAD: INC-7\nOUTCOME: Again", task=ownerless
    )
    assert repeat["agent_outcome"] == "Added to Fix login", repeat
    assert repeat["agent_ticket"]["id"] == first["agent_ticket"]["id"]


def test_a_run_reads_only_and_checks_for_late_mcp_tools_before_giving_up() -> None:
    brief = " ".join(agent_run_brief(_task()).split())
    assert (
        "Investigating is read-only: post to an outside service as the owner (a note, comment, "
        "reply, message, issue or pull request) only if the person asked for that post."
    ) in brief
    assert "ask the owner one plain question in your reply." in brief
    # A server still connecting must not read as a missing tool.
    assert "search for them with tool search if your harness has it." in brief
    assert (
        "If its MCP server is still connecting, wait and check again, for up to two minutes"
        in brief
    )
    assert brief.index("Investigating is read-only") < brief.index("Finish your final reply")


def test_a_run_that_could_not_do_its_job_is_told_to_report_it_as_failed() -> None:
    """Without a report, a run whose folder or service was missing was saved as succeeded."""
    brief = " ".join(agent_run_brief(_task()).split())
    assert "first report the run with sys_scheduled_run_report, blocked or failed" in brief
    assert "then end with an OUTCOME line saying what stopped you." in brief
    assert brief.index("sys_scheduled_run_report") < brief.index("Finish your final reply")
    # Native runs get the tool without the brief having to load it.
    assert "sys_scheduled_run_report" in UNPROMPTED_OMNIGENT_TOOLS


def test_a_task_without_a_thread_adds_to_the_open_task_with_its_title(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    """A run that keeps hitting the same problem, with no thread to name, files it once."""
    factory = factory_app.state.factory
    first = _resolve(
        db_uri, factory_app, agent_project, "TASK: Restore PagerDuty access\nNo tools here."
    )
    ticket_id = first["agent_ticket"]["id"]
    assert first["agent_ticket"]["added"] is False

    again = _resolve(
        db_uri, factory_app, agent_project, "TASK: restore  pagerduty access.\nStill none."
    )
    assert again["agent_outcome"] == "Added to Restore PagerDuty access", again
    assert again["agent_ticket"] == {**again["agent_ticket"], "id": ticket_id, "added": True}
    assert _comments(factory, agent_project.id, ticket_id) == [
        "It came up again: restore  pagerduty access.\n\nStill none."
    ]

    # Another title, or the same title from another automation, is its own task.
    other = _resolve(db_uri, factory_app, agent_project, "TASK: Rotate the PagerDuty key")
    elsewhere = _resolve(
        db_uri,
        factory_app,
        agent_project,
        "TASK: Restore PagerDuty access",
        task=_task(user_id=ALICE, id="c" * 32, name="Page people"),
    )
    assert other["agent_ticket"]["added"] is False
    assert elsewhere["agent_ticket"]["added"] is False
    assert len(factory.tickets.list_tickets(agent_project.id).items) == 3


def test_each_item_a_check_listed_keeps_its_own_task_whatever_its_title(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    for index in range(2):
        item = _resolve(
            db_uri,
            factory_app,
            agent_project,
            "TASK: Investigate the new incident",
            trigger_key=f"{MATCH_TRIGGER_PREFIX}{'c' * 32}:{'d' * 32}:{index}",
        )
        assert item["agent_ticket"]["added"] is False
    assert len(factory_app.state.factory.tickets.list_tickets(agent_project.id).items) == 2


def test_a_check_that_finds_one_item_runs_it_and_files_one_linked_row(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(
        db_uri, "One new incident.\nMATCH: INC-1 db slow https://pd.example.com/incidents/1"
    )
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id=conversation_id)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        check = _run(conversation_id)
        assert resolve_run_outcome(
            task=task, run=check, conversation_store=store, factory=factory, project=agent_project
        )
        assert len(requested) == 1
        assert run_outcome_fields(store, factory, check, agent_project.id)["agent_ticket"] is None

        _append_reply(db_uri, conversation_id, "OUTCOME: Restarted the db replica")
        item_run = ScheduledTaskRun(
            id="c" * 32,
            scheduled_task_id=task.id,
            status="succeeded",
            scheduled_at=0,
            conversation_id=conversation_id,
            trigger_key=requested[0],
        )
        assert resolve_run_outcome(
            task=task,
            run=item_run,
            conversation_store=store,
            factory=factory,
            project=agent_project,
        )
        fields = run_outcome_fields(store, factory, item_run, agent_project.id)
        assert fields["agent_outcome"] == "Made a task: INC-1 db slow"
        ticket = factory.tickets.get_ticket(agent_project.id, fields["agent_ticket"]["id"])
        assert ticket is not None
        assert ticket.title == "INC-1 db slow"
        assert {"key": "source_link", "value": "https://pd.example.com/incidents/1"} in (
            ticket.labels
        )
        assert {"key": "source", "value": "via PagerDuty · Triage incidents"} in ticket.labels
        assert len(factory.tickets.list_tickets(agent_project.id).items) == 1
        # Nothing further is asked for once the only item has its run.
        assert len(requested) == 1
    finally:
        install_match_run_requester(None)


def test_a_check_that_finds_nothing_files_no_row(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    conversation_id = _conversation_with_reply(db_uri, "OUTCOME: Nothing new to handle.")
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    task = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id=conversation_id)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        check = _run(conversation_id)
        assert resolve_run_outcome(
            task=task, run=check, conversation_store=store, factory=factory, project=agent_project
        )
        assert requested == []
        assert run_outcome_fields(store, factory, check, agent_project.id) == {
            "agent_outcome": "Nothing new to handle. No task",
            "agent_ticket": None,
        }
        assert factory.tickets.list_tickets(agent_project.id).items == []
    finally:
        install_match_run_requester(None)


def test_a_check_that_finds_many_items_starts_only_a_few_on_their_own() -> None:
    from types import SimpleNamespace

    from omnigent.omni_agents.automations import _start_match_runs, match_label_key

    class _Labels:
        def __init__(self) -> None:
            self.labels: dict[str, str] = {}

        def set_labels(self, conversation_id: str, labels: dict[str, str]) -> None:
            self.labels.update(labels)

    store = _Labels()
    requested: list[str] = []
    run = SimpleNamespace(id="run", conversation_id="check")
    task = SimpleNamespace(id="task", name="Triage incidents")
    _start_match_runs(
        task,  # type: ignore[arg-type]
        run,  # type: ignore[arg-type]
        store,  # type: ignore[arg-type]
        [f"PR {number}" for number in range(400, 413)],
        lambda _task, key: requested.append(key),
        "outcome",
    )
    assert store.labels["outcome"] == "Found 13 items; the first 3 run on their own."
    assert [key for key in store.labels if key.startswith(match_label_key("run", 0)[:-1])] == [
        match_label_key("run", index) for index in range(3)
    ]
    assert len(requested) == 1


def test_a_failed_recording_is_retried_by_the_repeat_sweep_once_its_reply_ends(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recording that raised leaves no outcome; the timer's next sweep records it once.

    While the server runs, the sweep only takes replies ending in the brief's line, so a
    turn still writing its intermediate messages isn't closed early.
    """
    from omnigent.omni_agents import automations

    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    task = tasks.create(
        uuid.uuid4().hex,
        "Watch the queue",
        "Check the queue.",
        "FREQ=DAILY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
        project_id=agent_project.id,
    )
    now = time.time()
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory

    def run_with_reply(reply: str, *, then_person: str | None = None) -> ScheduledTaskRun:
        conversation_id = store.create_conversation(title="automation run").id
        _say(db_uri, conversation_id, "user", f"Check the queue.\n\n{AGENT_RUN_BRIEF_MARKER}")
        _say(db_uri, conversation_id, "assistant", reply)
        if then_person is not None:
            _say(db_uri, conversation_id, "user", then_person)
            _say(db_uri, conversation_id, "assistant", "Done.\nTASK: Rename the queue")
        run_id = uuid.uuid4().hex
        tasks.create_run(
            run_id,
            task.id,
            "succeeded",
            scheduled_at=int(now) - 120,
            conversation_id=conversation_id,
            finished_at=int(now) - 60,
        )
        run = tasks.get_run(run_id)
        assert run is not None
        return run

    failed = run_with_reply("I couldn't reach the queue.\nTASK: Connect the incident queue")
    still_writing = run_with_reply("Reading the queue now.")
    chatted_after = run_with_reply("Reading the queue now.", then_person="Rename it, please.")

    real_file_task = automations._file_task
    calls: list[str] = []

    def file_task_once_broken(*args: Any, **kwargs: Any) -> str:
        calls.append("file")
        if len(calls) == 1:
            raise RuntimeError("the tickets database was busy")
        return real_file_task(*args, **kwargs)

    monkeypatch.setattr(automations, "_file_task", file_task_once_broken)
    assert not resolve_run_outcome(
        task=task, run=failed, conversation_store=store, factory=factory, project=agent_project
    )
    assert run_outcome_fields(store, factory, failed, agent_project.id)["agent_outcome"] is None

    sweep = {"task_store": tasks, "conversation_store": store, "factory": factory, "now": now}
    assert sweep_unrecorded_outcomes(**sweep, require_outcome_line=True) == 1
    fields = run_outcome_fields(store, factory, failed, agent_project.id)
    assert fields["agent_outcome"] == "Made a task: Connect the incident queue"
    assert [ticket.title for ticket in factory.tickets.list_tickets(agent_project.id).items] == [
        "Connect the incident queue"
    ]
    key = outcome_label_keys(still_writing.id)[0]
    assert still_writing.conversation_id is not None
    assert store.get_labels(still_writing.conversation_id, (key,)) == {}
    # The owner's own turn isn't the run's outcome, even when it ends in a task line.
    key = outcome_label_keys(chatted_after.id)[0]
    assert chatted_after.conversation_id is not None
    assert store.get_labels(chatted_after.conversation_id, (key,)) == {}
    # Nothing left that ended the way the brief asks.
    assert sweep_unrecorded_outcomes(**sweep, require_outcome_line=True) == 0


def test_a_retry_after_the_task_was_filed_neither_files_nor_comments_again(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recording that fails after filing its task keeps the task it filed on retry."""
    from omnigent.omni_agents import automations

    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    task = tasks.create(
        uuid.uuid4().hex,
        "Watch the queue",
        "Check the queue.",
        "FREQ=DAILY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
        project_id=agent_project.id,
    )
    now = time.time()
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    conversation_id = store.create_conversation(title="automation run").id
    _say(db_uri, conversation_id, "user", f"Check the queue.\n\n{AGENT_RUN_BRIEF_MARKER}")
    _say(db_uri, conversation_id, "assistant", "No queue yet.\nTASK: Connect the incident queue")
    run_id = uuid.uuid4().hex
    tasks.create_run(
        run_id,
        task.id,
        "succeeded",
        scheduled_at=int(now) - 120,
        conversation_id=conversation_id,
        finished_at=int(now) - 60,
    )
    run = tasks.get_run(run_id)
    assert run is not None
    outcome_key = outcome_label_keys(run.id)[0]

    real_set_labels = store.set_labels
    broke: list[bool] = []

    def outcome_write_once_broken(cid: str, labels: dict[str, str], *a: Any, **k: Any) -> Any:
        if outcome_key in labels and not broke:
            broke.append(True)
            raise RuntimeError("the sessions database was busy")
        return real_set_labels(cid, labels, *a, **k)

    monkeypatch.setattr(store, "set_labels", outcome_write_once_broken)
    comments: list[str] = []
    monkeypatch.setattr(automations, "_add_to_task", lambda *a, **k: comments.append("comment"))
    assert not resolve_run_outcome(
        task=task, run=run, conversation_store=store, factory=factory, project=agent_project
    )
    assert broke == [True]
    filed = factory.tickets.list_tickets(agent_project.id).items
    assert [ticket.title for ticket in filed] == ["Connect the incident queue"]

    assert resolve_run_outcome(
        task=task,
        run=run,
        conversation_store=store,
        factory=factory,
        project=agent_project,
        require_reply=True,
        require_outcome_line=True,
    )
    fields = run_outcome_fields(store, factory, run, agent_project.id)
    assert fields["agent_outcome"] is not None
    assert [ticket.id for ticket in factory.tickets.list_tickets(agent_project.id).items] == [
        filed[0].id
    ]
    assert comments == []


def test_the_outcome_sweep_runs_after_startup_then_on_its_timer_until_cancelled() -> None:
    sweeps: list[bool] = []
    third = threading.Event()

    def sweep(require_outcome_line: bool) -> None:
        sweeps.append(require_outcome_line)
        if len(sweeps) == 3:
            third.set()

    outcome_sweep = OutcomeSweep(sweep, first_s=0.01, every_s=0.01)
    outcome_sweep.start()
    assert third.wait(5)
    outcome_sweep.cancel()
    # The startup sweep takes any reply; the repeats wait for a finished one.
    assert sweeps[:3] == [False, True, True]
    count = len(sweeps)
    # custom-lint: disable-next=sleep-then-assert -- window for extra sweeps after cancel
    time.sleep(0.1)
    assert len(sweeps) <= count + 1


def test_a_fresh_session_run_is_told_its_previous_runs_report(db_uri: str) -> None:
    """A run in a new session has no history, so it hears what the previous run found."""
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    task = tasks.create(
        uuid.uuid4().hex,
        "Chat watch",
        "Watch the chat.",
        "FREQ=HOURLY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
    )
    current = uuid.uuid4().hex
    tasks.create_run(current, task.id, "running", scheduled_at=1798671600)
    # No earlier run has finished yet: it's the first run.
    note = previous_run_note(tasks, conversations, task, current)
    assert note == "This is this automation's first run: no earlier run of it has finished.\n"

    reply = "Two items still need you:\n\n- the review on #12\nOUTCOME: Listed 2 asks"
    tasks.create_run(
        uuid.uuid4().hex,
        task.id,
        "succeeded",
        scheduled_at=1798669800,
        fired_at=1798669810,
        finished_at=1798670000,
        conversation_id=_conversation_with_reply(db_uri, reply),
    )
    # A later run that failed may not have checked, so it isn't the baseline either.
    tasks.create_run(
        uuid.uuid4().hex,
        task.id,
        "failed",
        scheduled_at=1798670400,
        fired_at=1798670410,
        finished_at=1798670500,
        conversation_id=_conversation_with_reply(db_uri, "NOT CHECKED: the chat service"),
    )
    # A later run whose session never started doesn't count as the previous one.
    tasks.create_run(
        uuid.uuid4().hex, task.id, "failed", scheduled_at=1798670700, finished_at=1798670701
    )
    note = previous_run_note(tasks, conversations, task, current)
    assert note is not None
    assert note.startswith(
        "This automation's previous run started 2026-12-30 22:30 UTC and finished "
        '2026-12-30 22:33 UTC, so "since the previous run" means since 2026-12-30 22:30 UTC.'
    )
    assert "  > - the review on #12\n" in note and "  > \n" in note
    assert "don't report it again as new" in note
    brief = agent_run_brief(task, previous=note)
    assert note in brief


def test_a_run_that_cant_read_its_earlier_runs_says_so_instead_of_starting_over() -> None:
    class _Broken:
        def list_runs(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("database down")

    note = previous_run_note(_Broken(), None, _task(), None)  # type: ignore[arg-type]
    assert note is not None and "couldn't be read for this run. Say so in your reply" in note


def test_a_run_handling_one_listed_item_isnt_told_of_the_previous_run() -> None:
    token = AGENT_RUN_MATCH.set("INC-7 checkout is down")
    try:
        assert previous_run_note(object(), Any, _task(), None) is None  # type: ignore[arg-type]
    finally:
        AGENT_RUN_MATCH.reset(token)


def test_a_run_after_only_failed_runs_treats_everything_as_unreported(db_uri: str) -> None:
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    task = tasks.create(
        uuid.uuid4().hex,
        "Chat watch",
        "Watch the chat.",
        "FREQ=HOURLY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
    )
    tasks.create_run(
        uuid.uuid4().hex,
        task.id,
        "failed",
        scheduled_at=1798669800,
        finished_at=1798670000,
        conversation_id=_conversation_with_reply(db_uri, "NOT CHECKED: the chat service"),
    )
    note = previous_run_note(tasks, SqlAlchemyConversationStore(db_uri), task, None)
    assert note is not None and "treat everything you find as not yet reported" in note


def _sweep_after_outage(
    db_uri: str, *, succeeded_at: int | None, outage_from: int, failed_runs: int
) -> tuple[SqlAlchemyScheduledTaskStore, ScheduledTask, str]:
    """A sweep that succeeded at *succeeded_at*, then failed *failed_runs* times, each
    occurrence and its startup retry, from *outage_from*, then fires a new run."""
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    task = tasks.create(
        uuid.uuid4().hex,
        "Find work from connected sources",
        "Sweep the sources.",
        "FREQ=MINUTELY;INTERVAL=15",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
    )
    if succeeded_at is not None:
        tasks.create_run(
            uuid.uuid4().hex,
            task.id,
            "succeeded",
            scheduled_at=succeeded_at,
            fired_at=succeeded_at,
            finished_at=succeeded_at + 120,
            conversation_id=_conversation_with_reply(db_uri, "OUTCOME: Nothing new."),
        )
    for index in range(failed_runs):
        at = outage_from + index * 450
        tasks.create_run(
            uuid.uuid4().hex,
            task.id,
            "failed",
            scheduled_at=at,
            fired_at=at,
            finished_at=at + 180,
            error_code="no_first_output" if index % 2 else "startup_expired",
            conversation_id=_conversation_with_reply(db_uri, None) if index % 2 else None,
        )
    current = uuid.uuid4().hex
    tasks.create_run(
        current, task.id, "running", scheduled_at=outage_from + failed_runs * 450 + 900
    )
    return tasks, task, current


def test_a_run_after_an_outage_covers_everything_since_the_last_successful_run(
    db_uri: str,
) -> None:
    """Failed runs checked nothing, so however many there were, the window starts at the
    last success, not at the previous fire."""
    # 2026-12-30 14:45 UTC, then failures from 15:00 to past 17:30.
    tasks, task, current = _sweep_after_outage(
        db_uri, succeeded_at=1798641900, outage_from=1798642800, failed_runs=24
    )
    note = previous_run_note(tasks, SqlAlchemyConversationStore(db_uri), task, current)
    assert note is not None
    assert note.startswith(
        "This automation's previous run started 2026-12-30 14:45 UTC and finished "
        '2026-12-30 14:47 UTC, so "since the previous run" means since 2026-12-30 14:45 UTC.'
    ), note


def test_a_run_whose_last_success_is_over_a_day_old_looks_back_only_a_day(
    db_uri: str,
) -> None:
    # Succeeded at 2026-12-29 08:00 UTC; the new run is scheduled at 2026-12-30 18:15 UTC.
    tasks, task, current = _sweep_after_outage(
        db_uri, succeeded_at=1798531200, outage_from=1798642800, failed_runs=24
    )
    note = previous_run_note(tasks, SqlAlchemyConversationStore(db_uri), task, current)
    assert note is not None
    assert "2026-12-29 08:00 UTC" not in note
    assert "in the last 24 hours" in note and "back to 2026-12-29 18:15 UTC" in note, note
    assert "treat everything you find as not yet reported" in note


def test_a_run_with_no_successful_run_keeps_the_no_baseline_note(db_uri: str) -> None:
    tasks, task, current = _sweep_after_outage(
        db_uri, succeeded_at=None, outage_from=1798642800, failed_runs=24
    )
    note = previous_run_note(tasks, SqlAlchemyConversationStore(db_uri), task, current)
    assert note == automations._NO_SUCCEEDED_RUN_NOTE


@pytest.mark.parametrize(
    ("rrule", "gap_s", "started"),
    [
        # A weekly task whose runs all succeed: last week's run is the baseline.
        ("FREQ=WEEKLY", 7 * 24 * 60 * 60, "2026-12-23 18:15 UTC"),
        # A daily task across a clock change, 25 hours after yesterday's run.
        ("FREQ=DAILY", 25 * 60 * 60, "2026-12-29 17:15 UTC"),
    ],
)
def test_a_healthy_success_over_a_day_old_is_still_the_baseline(
    db_uri: str, rrule: str, gap_s: int, started: str
) -> None:
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    task = tasks.create(
        uuid.uuid4().hex, "Chat watch", "Watch the chat.", rrule, ALICE, uuid.uuid4().hex, "UTC"
    )
    now = 1798654500  # 2026-12-30 18:15 UTC
    for back in (2, 1):
        at = now - back * gap_s
        tasks.create_run(
            uuid.uuid4().hex,
            task.id,
            "succeeded",
            scheduled_at=at,
            fired_at=at,
            finished_at=at + 120,
            conversation_id=_conversation_with_reply(db_uri, "MATCH: the review on #12"),
        )
    current = uuid.uuid4().hex
    tasks.create_run(current, task.id, "running", scheduled_at=now)
    note = previous_run_note(tasks, SqlAlchemyConversationStore(db_uri), task, current)
    assert note is not None
    assert note.startswith(f"This automation's previous run started {started} and"), note
    assert "  > MATCH: the review on #12\n" in note


def test_a_sweep_in_its_own_session_lists_each_source_item_to_run_on_its_own(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    """A sweep starts a new session each run; each item it lists still gets its own task."""
    from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME, SWEEP_LINE

    conversation_id = _conversation_with_reply(
        db_uri,
        "Two new items.\n"
        "MATCH: https://github.com/example-org/widgets/pull/4417 review requested\n"
        "MATCH: Uploader design review invite, waiting on a reply",
    )
    store = SqlAlchemyConversationStore(db_uri)
    sweep = _task(name=SWEEP_AUTOMATION_NAME, prompt="Sweep my Slack for new work.")
    brief = agent_run_brief(sweep)
    assert SWEEP_LINE in brief and "MATCH: <" in brief
    # Any other plain automation still reports one outcome.
    assert SWEEP_LINE not in agent_run_brief(_task()) and "MATCH: <" not in agent_run_brief(
        _task()
    )
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        check = _run(conversation_id)
        assert resolve_run_outcome(
            task=sweep,
            run=check,
            conversation_store=store,
            factory=factory_app.state.factory,
            project=agent_project,
        )
        assert (
            run_outcome_fields(store, factory_app.state.factory, check, agent_project.id)[
                "agent_outcome"
            ]
            == "Found 2 items and filed a task for each; each runs on its own."
        )
        first = match_source(requested[0])
        assert first is not None and first.conversation_id == conversation_id
        assert store.get_labels(conversation_id, (first.label_key,))[first.label_key].startswith(
            "https://github.com/example-org/widgets/pull/4417"
        )
    finally:
        install_match_run_requester(None)


def test_a_sweep_starts_more_of_its_items_on_their_own_than_a_check() -> None:
    from types import SimpleNamespace

    from omnigent.omni_agents.automations import (
        MAX_SWEEP_MATCH_RUNS,
        SWEEP_AUTOMATION_NAME,
        _start_match_runs,
    )

    labels: dict[str, str] = {}
    store = SimpleNamespace(set_labels=lambda _id, new: labels.update(new))
    _start_match_runs(
        SimpleNamespace(id="task", name=SWEEP_AUTOMATION_NAME),  # type: ignore[arg-type]
        SimpleNamespace(id="run", conversation_id="check"),  # type: ignore[arg-type]
        store,  # type: ignore[arg-type]
        [f"PR {number}" for number in range(400, 413)],
        lambda _task, _key: None,
        "outcome",
    )
    assert labels["outcome"] == (
        f"Found 13 items; the first {MAX_SWEEP_MATCH_RUNS} run on their own."
    )


def test_a_sweeps_previous_run_is_its_last_check_not_an_item_run_after_it(db_uri: str) -> None:
    """Item runs finish after the check that listed them; the check's list is the baseline."""
    from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME, match_trigger_key

    check_conversation = _conversation_with_reply(
        db_uri, "MATCH: review requested on widgets#4417\nMATCH: design review invite"
    )
    check = ScheduledTaskRun(
        id="c" * 32,
        scheduled_task_id="a" * 32,
        status="succeeded",
        scheduled_at=1798669800,
        fired_at=1798669810,
        finished_at=1798669900,
        conversation_id=check_conversation,
    )
    item = ScheduledTaskRun(
        id="d" * 32,
        scheduled_task_id="a" * 32,
        status="succeeded",
        scheduled_at=1798669950,
        fired_at=1798669960,
        finished_at=1798670100,
        conversation_id=_conversation_with_reply(db_uri, "TASK: Reply to the design review"),
        trigger_key=match_trigger_key(check_conversation, check.id, 1),
    )

    class _Runs:
        def list_runs(self, *_args: Any, **_kwargs: Any) -> tuple[list[ScheduledTaskRun], None]:
            # Newest first, as the store lists them.
            return [item, check], None

    note = previous_run_note(
        _Runs(),
        SqlAlchemyConversationStore(db_uri),
        _task(name=SWEEP_AUTOMATION_NAME),
        "e" * 32,
    )
    assert note is not None
    assert "review requested on widgets#4417" in note and "design review invite" in note
    assert "Reply to the design review" not in note


def _record_run(
    tasks: SqlAlchemyScheduledTaskStore,
    store: SqlAlchemyConversationStore,
    factory: Any,
    project: Any,
    task: ScheduledTask,
    run_id: str,
    conversation_id: str,
    *,
    trigger_key: str | None = None,
) -> ScheduledTaskRun:
    """Store a finished run and record its outcome, as the server does when a run ends."""
    tasks.create_run(
        run_id,
        task.id,
        "succeeded",
        scheduled_at=1798669800,
        fired_at=1798669810,
        finished_at=1798670000,
        conversation_id=conversation_id,
    )
    run = _run(conversation_id, run_id=run_id, trigger_key=trigger_key)
    assert resolve_run_outcome(
        task=task,
        run=run,
        conversation_store=store,
        factory=factory,
        project=project,
        task_store=tasks,
    )
    return run


def test_a_fresh_run_is_told_the_items_earlier_runs_finished(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    """A closed pull request an earlier run finished isn't new, so the next run skips it."""
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    task = tasks.create(
        uuid.uuid4().hex,
        "Review new PRs",
        "Read the PRs.",
        "FREQ=HOURLY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
    )
    reply = (
        "Checked the pull requests.\n"
        "HANDLED: https://github.com/example/repo/pull/5\n"
        "HANDLED: https://github.com/example/repo/pull/6\n"
        "OUTCOME: Checked 2 pull requests"
    )
    _record_run(
        tasks,
        conversations,
        factory_app.state.factory,
        agent_project,
        task,
        "e" * 32,
        _conversation_with_reply(db_uri, reply),
    )
    current = uuid.uuid4().hex
    tasks.create_run(current, task.id, "running", scheduled_at=1798671600)
    note = previous_run_note(tasks, conversations, task, current)
    assert note is not None
    assert (
        "Items its earlier runs finished, which are not new: skip them, closed or answered ones "
        "included, and don't list them again:\n"
        "  - https://github.com/example/repo/pull/5\n"
        "  - https://github.com/example/repo/pull/6\n"
    ) in note
    assert note in agent_run_brief(task, previous=note)


def test_a_check_that_lists_an_item_an_earlier_run_finished_starts_only_the_new_one(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    stored = tasks.create(
        uuid.uuid4().hex,
        "Review new PRs",
        TRIGGER_PROMPT,
        "FREQ=HOURLY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
    )
    task = replace(_task(prompt=TRIGGER_PROMPT, session_mode="continue"), id=stored.id)
    _record_run(
        tasks,
        store,
        factory,
        agent_project,
        task,
        "e" * 32,
        _conversation_with_reply(
            db_uri, "HANDLED: https://github.com/example/repo/pull/5\nOUTCOME: Checked 1 PR"
        ),
    )
    conversation_id = _conversation_with_reply(
        db_uri,
        "Two items.\n"
        "MATCH: https://github.com/example/repo/pull/5 closed, merged last week\n"
        "MATCH: https://github.com/example/repo/pull/7 waiting on review",
    )
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        check = _run(conversation_id, run_id="c" * 32)
        assert resolve_run_outcome(
            task=task,
            run=check,
            conversation_store=store,
            factory=factory,
            project=agent_project,
            task_store=tasks,
        )
        assert run_outcome_fields(store, factory, check, agent_project.id) == {
            "agent_outcome": "Found 1 item; it runs on its own.",
            "agent_ticket": None,
        }
        assert len(requested) == 1
        only = match_source(requested[0])
        assert only is not None
        assert store.get_labels(conversation_id, (only.label_key,)) == {
            only.label_key: "https://github.com/example/repo/pull/7 waiting on review"
        }
    finally:
        install_match_run_requester(None)


def test_an_item_run_that_finished_without_a_handled_line_is_not_started_again(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    """The item a match run finished is recorded even when its reply never names it."""
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    stored = tasks.create(
        uuid.uuid4().hex,
        "Review new PRs",
        TRIGGER_PROMPT,
        "FREQ=HOURLY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
    )
    task = replace(_task(prompt=TRIGGER_PROMPT, session_mode="continue"), id=stored.id)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        check_conversation = _conversation_with_reply(
            db_uri, "One item.\nMATCH: https://github.com/example/repo/pull/5 closed"
        )
        _record_run(
            tasks,
            store,
            factory,
            agent_project,
            task,
            "c" * 32,
            check_conversation,
        )
        assert len(requested) == 1
        _record_run(
            tasks,
            store,
            factory,
            agent_project,
            task,
            "9" * 32,
            _conversation_with_reply(db_uri, "Closed and merged; nothing to do."),
            trigger_key=requested[0],
        )
        recheck = _record_run(
            tasks,
            store,
            factory,
            agent_project,
            task,
            "d" * 32,
            _conversation_with_reply(
                db_uri, "MATCH: https://github.com/example/repo/pull/5 closed, merged"
            ),
        )
        assert (
            run_outcome_fields(store, factory, recheck, agent_project.id)["agent_outcome"]
            == "Found 1 item; all were finished before."
        )
        assert len(requested) == 1
    finally:
        install_match_run_requester(None)


def test_runs_sharing_one_conversation_each_keep_the_items_they_finished(
    db_uri: str, factory_app: Any, agent_project: Any
) -> None:
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    store = SqlAlchemyConversationStore(db_uri)
    factory = factory_app.state.factory
    task = tasks.create(
        uuid.uuid4().hex,
        "Review new PRs",
        "Read the PRs.",
        "FREQ=HOURLY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
    )
    conversation_id = _conversation_with_reply(
        db_uri, "HANDLED: https://github.com/example/repo/pull/5\nOUTCOME: Checked 1 PR"
    )
    _record_run(tasks, store, factory, agent_project, task, "a" * 32, conversation_id)
    _append_reply(
        db_uri,
        conversation_id,
        "HANDLED: https://github.com/example/repo/pull/6\nOUTCOME: Checked 1 PR",
    )
    _record_run(tasks, store, factory, agent_project, task, "b" * 32, conversation_id)
    handled = earlier_handled_items(tasks, store, task, "c" * 32)
    assert sorted(handled) == [
        "https://github.com/example/repo/pull/5",
        "https://github.com/example/repo/pull/6",
    ]


def test_an_unreadable_history_does_not_drop_a_new_item(
    db_uri: str, factory_app: Any, agent_project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    store = SqlAlchemyConversationStore(db_uri)
    stored = tasks.create(
        uuid.uuid4().hex,
        "Review new PRs",
        TRIGGER_PROMPT,
        "FREQ=HOURLY",
        ALICE,
        uuid.uuid4().hex,
        "UTC",
    )
    task = replace(_task(prompt=TRIGGER_PROMPT, session_mode="continue"), id=stored.id)

    def unreadable(*_args: Any, **_kwargs: Any) -> list[str]:
        raise RuntimeError("the run history is unavailable")

    monkeypatch.setattr(automations, "earlier_handled_items", unreadable)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        check = _record_run(
            tasks,
            store,
            factory_app.state.factory,
            agent_project,
            task,
            "c" * 32,
            _conversation_with_reply(
                db_uri, "MATCH: https://github.com/example/repo/pull/5 closed"
            ),
        )
        assert check.conversation_id is not None
        assert len(requested) == 1
    finally:
        install_match_run_requester(None)


def test_a_handled_line_names_finished_items_and_is_not_the_outcome() -> None:
    text = "Checked.\nHANDLED: https://github.com/example/repo/pull/5\nOUTCOME: Checked 1 PR"
    assert parse_handled(text) == ["https://github.com/example/repo/pull/5"]
    assert parse_handled("HANDLED: INC-7\nOUTCOME: Done") == []
    assert parse_outcome(text).line == "Checked 1 PR. No task"
