"""An agent board's failure watch: dead, stalled and prompt-stuck workers never go silent.

The end-to-end test drives the real server app's Factory runtime and stores. Only the
turn delivery is a recorder, because these tests run no session runner to receive a
turn; what matters here is which session the watcher asks and what it says.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

import pytest

from omnigent.entities import Conversation
from omnigent.factory.assignees import identity_assignee, project_roles
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketEvent
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.failure_watch import (
    MARKER_KEY,
    MAX_RESTARTS,
    RESTART_COOLDOWN_S,
    STUCK_LABEL,
    FailureWatch,
    assess_worker,
    read_cycle,
)
from omnigent.planes.api import TurnDeliveryRequest
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _agent_project

NOW = 1_900_000_000.0
STALL = 60 * 60.0


def _session(**fields: Any) -> Conversation:
    base = Conversation(id="s1", created_at=0, updated_at=0, root_conversation_id="s1")
    return replace(base, **fields)


def test_assess_worker_sorts_each_failure() -> None:
    def assess(session: Conversation | None, progress: float = NOW) -> tuple[str, str]:
        found = assess_worker(session, now=NOW, last_progress=progress, stall_seconds=STALL)
        return found.health, found.reason

    assert assess(None) == ("dead", "it has no live session")
    assert assess(_session(archived=True))[0] == "dead"
    assert assess(_session(labels={LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})) == (
        "dead",
        "its session failed",
    )
    # Running, but its runner hasn't been seen: the turn died with it.
    assert assess(_session(live_status="running", runner_id=None))[0] == "dead"
    assert assess(_session(pending_elicitation_count=1))[0] == "prompt"
    assert assess(_session(live_status="idle")) == ("ok", "")
    assert assess(_session(live_status="idle"), NOW - STALL) == (
        "stalled",
        "it has made no progress for 60 min",
    )
    fresh = _session(live_status="running", runner_id="r", runner_last_seen=int(NOW))
    # A long turn is the stuck tool call check's to judge, not a stall.
    assert assess(fresh, NOW - 10 * STALL) == ("ok", "")


def _event(position: int, *, marker: dict[str, Any] | None = None, person: bool = False) -> Any:
    actor = (
        EventActor(user_id=ALICE)
        if person
        else EventActor(user_id=ALICE, agent_id="a" * 32, session_id=None)
    )
    payload = {MARKER_KEY: marker} if marker is not None else {}
    return TicketEvent(
        workspace_id=0,
        project_id="p",
        ticket_id="t",
        id=f"e{position}",
        position=position,
        kind="execution",
        actor=actor,
        payload=payload,
        created_at=position,
        notification_state=0,
    )


def test_read_cycle_counts_tries_since_the_last_recovery() -> None:
    events = [
        _event(1, marker={"kind": "restart", "cycle": "at1"}),
        _event(2, marker={"kind": "recovered", "cycle": "at1"}),
        _event(3, marker={"kind": "restart", "cycle": "at3"}),
        _event(4, marker={"kind": "restart", "cycle": "at3"}),
    ]
    cycle = read_cycle(events)
    assert (cycle.key, cycle.tries, cycle.last_try_at, cycle.last_try_position) == (
        "at3",
        2,
        4,
        4,
    )
    assert read_cycle([]).tries == 0
    # A new cycle never reuses an old one's key, even once that one is out of the window.
    assert read_cycle(events[:2]).key == "at3"
    assert read_cycle([_event(70, person=True)]).key == "at71"
    # A prompt line stays current until genuine work follows it.
    prompt = _event(5, marker={"kind": "prompt", "session_id": "w"})
    assert read_cycle([prompt]).prompt_session == "w"
    assert read_cycle([prompt, _event(6, person=True)]).prompt_session is None


class _RecordingDelivery:
    """Stands in for the session plane: no runner runs in these tests to take a turn."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, TurnDeliveryRequest]] = []

    async def deliver(self, session_id: str, request: TurnDeliveryRequest) -> bool:
        self.sent.append((session_id, request))
        return True


def _role_session(db_uri: str, project_id: str, role: str) -> str:
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        title="Role", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    conversations.set_labels(session.id, {PROJECT_IDENTITY_LABEL_KEY: role})
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(project_id, role, session.id)
    return session.id


def _ticket_worker(db_uri: str, project_id: str, ticket_id: str, role: str) -> str:
    """The ticket's own worker session, labelled and linked as the per-ticket start does."""
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        title="Worker", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    conversations.set_labels(
        session.id, {PROJECT_IDENTITY_LABEL_KEY: role, TICKET_WORKER_LABEL_KEY: ticket_id}
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    permissions.grant(ALICE, session.id, LEVEL_OWNER)
    assert SqlAlchemyProjectTicketStore(db_uri).link_session(project_id, ticket_id, session.id)
    return session.id


def _watch_events(tickets: SqlAlchemyProjectTicketStore, project_id: str, ticket_id: str) -> list:
    events = tickets.list_events(project_id, ticket_id, limit=100).items
    return [event for event in events if MARKER_KEY in event.payload]


@pytest.mark.asyncio
async def test_a_killed_worker_is_restarted_and_a_repeatedly_killed_one_shows_stuck_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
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
    building = project_stages(factory_settings(project.config)).stages[1]
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Renew the staging certificate",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)

    clock = [time.time()]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])

    # A healthy worker: nothing to say.
    await watch.check_once()
    assert delivery.sent == [] and _watch_events(tickets, project_id, ticket.id) == []

    # Kill it mid-ticket: the Lead is asked to restart it, with one line on the ticket.
    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    await watch.check_once()
    assert [target for target, _ in delivery.sent] == [lead_session]
    request = delivery.sent[0][1]
    assert worker in request.text and "identity_session" in request.text
    lines = _watch_events(tickets, project_id, ticket.id)
    assert [event.payload["text"] for event in lines] == [
        f"Restarting the worker because its session failed. Try 1 of {MAX_RESTARTS}."
    ]
    # Within the cooldown, another pass doesn't pile on.
    await watch.check_once()
    assert len(delivery.sent) == 1 and len(_watch_events(tickets, project_id, ticket.id)) == 1

    # The Lead restarts it and it gets back to work: the ticket records that it's back up.
    assert conversations.replace_label_if(
        worker, LATEST_ACTIVITY_ERROR_LABEL_KEY, expected="error", value=None
    )
    await watch.check_once()
    assert len(_watch_events(tickets, project_id, ticket.id)) == 1
    tickets.append_event(
        project_id,
        ticket.id,
        kind="comment",
        payload={"text": "Picked it back up."},
        actor=EventActor(user_id=ALICE, agent_id=builder.id, session_id=worker),
    )
    await watch.check_once()
    lines = _watch_events(tickets, project_id, ticket.id)
    assert lines[-1].payload["text"] == "The worker is back up after 1 restart."

    # Kill it again and again: every try is one line, then Stuck shows once.
    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    for _ in range(MAX_RESTARTS + 3):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    assert len(delivery.sent) == 1 + MAX_RESTARTS
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    keys = [label["key"] for label in stored.labels]
    assert keys.count(STUCK_LABEL) == 1 and keys.count("needs-human") == 1
    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(tickets, project_id, ticket.id)
    ]
    assert kinds == ["restart", "recovered", *["restart"] * MAX_RESTARTS, "stuck"]
    stuck = _watch_events(tickets, project_id, ticket.id)[-1]
    assert stuck.payload["text"] == (
        f"Flagged Stuck: {MAX_RESTARTS} restarts didn't help: its session failed."
    )


@pytest.mark.asyncio
async def test_a_permission_prompt_is_surfaced_once_and_a_missing_worker_is_started(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    builder = identities.create_identity(
        project_id, actor_user_id=ALICE, name="Builder", agent_id=IDENTITY_AGENT_ID
    )
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    roles = project_roles(factory.identities, project)
    assert roles.router is not None
    _role_session(db_uri, project_id, roles.router)
    building = project_stages(factory_settings(project.config)).stages[1]
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Rotate the keys",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)
    started: list[tuple[str, str]] = []

    async def reconcile(project_id: str, ticket_id: str) -> None:
        started.append((project_id, ticket_id))

    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, reconcile=reconcile)

    conversations.set_pending_elicitation_count(worker, 1)
    for _ in range(3):
        await watch.check_once()
    lines = _watch_events(tickets, project_id, ticket.id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["prompt"]
    assert delivery.sent == [] and started == []

    # With its session archived, the worker is started through the per-ticket path.
    assert conversations.archive_conversation_if_project(worker, expected_project_id=project_id)
    await watch.check_once()
    assert started == [(project_id, ticket.id)]
    assert delivery.sent == []


@pytest.mark.asyncio
async def test_a_stalled_worker_that_only_runs_again_still_reaches_stuck(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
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
    building = project_stages(factory_settings(project.config)).stages[1]
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Write the runbook",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)
    # Two stall thresholds with nothing done on the ticket.
    clock = [time.time() + 2 * 30 * 60 + 1]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])
    await watch.check_once()
    lines = _watch_events(tickets, project_id, ticket.id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["restart"]
    assert "no progress" in lines[0].payload["text"]
    assert conversations.set_runner_id(worker, "runner-1")
    for _ in range(MAX_RESTARTS + 2):
        # Each restart runs a turn that does nothing for the ticket, then goes idle.
        conversations.set_session_live_status(worker, "running")
        conversations.touch_runner_liveness(["runner-1"], int(clock[0]))
        await watch.check_once()
        conversations.set_session_live_status(worker, "idle")
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(tickets, project_id, ticket.id)
    ]
    assert kinds == [*["restart"] * MAX_RESTARTS, "stuck"]
