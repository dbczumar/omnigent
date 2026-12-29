"""Automations aimed at an Omni Agent: outcome lines, run labels and filed tasks."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnigent.entities import MessageData, NewConversationItem, ScheduledTask, ScheduledTaskRun
from omnigent.omni_agents.automations import (
    has_outcome_line,
    parse_outcome,
    resolve_run_outcome,
    run_outcome_fields,
    source_label,
    task_agent_fields,
)
from omnigent.server.routes.scheduled_tasks import UpdateScheduledTaskRequest
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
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


def _run(conversation_id: str | None) -> ScheduledTaskRun:
    return ScheduledTaskRun(
        id="b" * 32,
        scheduled_task_id="a" * 32,
        status="succeeded",
        scheduled_at=0,
        conversation_id=conversation_id,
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


def _conversation_with_reply(db_uri: str, text: str | None) -> str:
    store = SqlAlchemyConversationStore(db_uri)
    conversation = store.create_conversation(title="automation run")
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
