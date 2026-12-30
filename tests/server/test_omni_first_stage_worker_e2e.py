"""An agent's task is worked in its first stage, so a worker that dies there is caught.

Runs through the real server app: its Factory runtime and stores, and the failure watch's
pass. Only turn delivery is a recorder, since no session runner runs here. An agent's task
stays in To do while its worker runs, so the watch must restart that worker, and ask a
person at once when the work is Urgent, as it does past the first stage. A first-stage
task nobody started has no worker to keep up, and the watch leaves it alone.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.factory.assignees import identity_assignee, project_roles
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.priority import PRIORITY_NONE, PRIORITY_URGENT
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import _ENDED, _MOVED, _REPLACED
from omnigent.omni_agents.failure_watch import (
    MAX_RESTARTS,
    STUCK_LABEL,
    URGENT_ASK_LABEL,
    URGENT_MAX_RESTARTS,
    FailureWatch,
)
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _agent_project
from tests.server.test_omni_failure_watch import (
    _RecordingDelivery,
    _role_session,
    _ticket_worker,
    _watch_events,
)

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("priority", [PRIORITY_URGENT, PRIORITY_NONE])
async def test_a_worker_that_dies_while_its_task_is_in_to_do_is_restarted(
    client_for: Any,  # noqa: F811
    db_uri: str,
    priority: int,
) -> None:
    urgent = priority == PRIORITY_URGENT
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    builder = SqlAlchemyProjectIdentityStore(db_uri).create_identity(
        project_id, actor_user_id=ALICE, name="Builder", agent_id=IDENTITY_AGENT_ID
    )
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    roles = project_roles(factory.identities, project)
    assert roles.router is not None
    lead_session = _role_session(db_uri, project_id, roles.router)
    to_do = project_stages(factory_settings(project.config)).initial
    tickets = SqlAlchemyProjectTicketStore(db_uri)

    def filed(title: str) -> str:
        return tickets.create_ticket(
            project_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=to_do.id,
            labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
            priority=priority,
        ).id

    worked = filed("Rotate the signing key")
    worker = _ticket_worker(db_uri, project_id, worked, builder.id)
    # Filed and assigned, but no worker was ever started on it.
    waiting = filed("Rotate the backup key")

    clock = [time.time()]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])

    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    await watch.check_once()

    # The dead worker is restarted though its task never left To do.
    assert [target for target, _ in delivery.sent] == [lead_session]
    limit = URGENT_MAX_RESTARTS if urgent else MAX_RESTARTS
    assert f"try 1 of {limit};" in delivery.sent[0][1].text
    lines = [event.payload["text"] for event in _watch_events(tickets, project_id, worked)]
    restart = f"Restarting the worker because its session failed. Try 1 of {limit}."
    if urgent:
        # Urgent work asks a person on its first failure, as it does past To do.
        assert lines == [
            "Flagged Stuck: urgent, and its session failed.",
            restart + " It's Urgent, so a person has been asked too.",
        ]
        stored = tickets.get_ticket(project_id, worked)
        assert stored is not None
        keys = {label["key"] for label in stored.labels}
        assert {STUCK_LABEL, URGENT_ASK_LABEL, "needs-human"} <= keys
    else:
        assert lines == [restart]

    # The task nobody started is left alone.
    assert _watch_events(tickets, project_id, waiting) == []
    untouched = tickets.get_ticket(project_id, waiting)
    assert untouched is not None
    assert not {STUCK_LABEL, URGENT_ASK_LABEL} & {label["key"] for label in untouched.labels}


@pytest.mark.parametrize(
    ("involvement", "restarted"), [(_MOVED, True), (_REPLACED, True), (_ENDED, False)]
)
async def test_a_to_do_task_whose_replacement_failed_to_start_is_started_again(
    client_for: Any,  # noqa: F811
    db_uri: str,
    involvement: str,
    restarted: bool,
) -> None:
    """A worker archived to be moved or replaced is still the task's, since the new one never
    started; one that ended with its ticket isn't."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    builder = SqlAlchemyProjectIdentityStore(db_uri).create_identity(
        project_id, actor_user_id=ALICE, name="Builder", agent_id=IDENTITY_AGENT_ID
    )
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    roles = project_roles(factory.identities, project)
    assert roles.router is not None
    _role_session(db_uri, project_id, roles.router)
    to_do = project_stages(factory_settings(project.config)).initial
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Rotate the signing key",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=to_do.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
        priority=PRIORITY_URGENT,
    ).id
    worker = _ticket_worker(db_uri, project_id, ticket, builder.id)
    tickets.link_session(project_id, ticket, worker, involvement=involvement)
    assert conversations.archive_conversation_if_project(worker, expected_project_id=project_id)
    started: list[tuple[str, str]] = []

    async def reconcile(project_id: str, ticket_id: str) -> None:
        started.append((project_id, ticket_id))

    watch = FailureWatch(factory, conversations, _RecordingDelivery(), reconcile=reconcile)
    await watch.check_once()

    assert started == ([(project_id, ticket)] if restarted else [])
    assert bool(_watch_events(tickets, project_id, ticket)) is restarted
