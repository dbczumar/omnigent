"""An agent board's failure watch: dead, stalled and prompt-stuck workers never go silent.

The end-to-end test drives the real server app's Factory runtime and stores. Only the
turn delivery is a recorder, because these tests run no session runner to receive a
turn; what matters here is which session the watcher asks and what it says.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from omnigent.db.db_models import current_workspace_id
from omnigent.entities import Conversation, FunctionCallData, MessageData, NewConversationItem
from omnigent.factory import identity_sessions
from omnigent.factory.agent_worker_harness import WORKER_HARNESS_KEY
from omnigent.factory.asks import ASK_REWORDED_PAYLOAD_KEY
from omnigent.factory.assignees import ASSIGNEE_LABEL, Roles, identity_assignee, project_roles
from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    SqlAlchemyProjectIdentityStore,
)
from omnigent.factory.priority import PRIORITY_NONE, PRIORITY_URGENT
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.runtime import IDENTITY_START_TIMEOUT_SECONDS
from omnigent.factory.stages import project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL, NEEDS_HUMAN_LABEL, WAITING_LABEL
from omnigent.factory.ticket_store import (
    EventActor,
    SqlAlchemyProjectTicketStore,
    TicketChange,
    TicketEvent,
    TicketRef,
)
from omnigent.factory.ticket_workers import (
    STRANDED_AFTER_SECONDS,
    TICKET_WORKER_LABEL_KEY,
    NoConnectedHostForRole,
    TicketWorkers,
)
from omnigent.factory.tickets import event_view
from omnigent.factory.worker_repos import NO_REPOSITORY_ASK
from omnigent.harness_plugins import CODEX_NATIVE_CODING_AGENT
from omnigent.host.frames import HostHelloFrame
from omnigent.omni_agents.failure_watch import (
    BOARD_BUSY_WITHIN_S,
    BOARD_CUT_AFTER_S,
    BOARD_REVIVES_PER_WINDOW,
    FAILURE_WATCH_AGENT_ID,
    HAND_OFF_RETRY_SECONDS,
    LEAD_BACKLOG_S,
    LEAD_REWAKE_S,
    LEAD_WAKE_GRACE_S,
    MARKER_KEY,
    MAX_RESTARTS,
    PROMPT_ASK_LABEL,
    RESTART_COOLDOWN_S,
    REVIVED_BRIEF,
    STUCK_LABEL,
    URGENT_ASK_LABEL,
    URGENT_MAX_RESTARTS,
    FailureWatch,
    assess_worker,
    label_value,
    lasting_failure,
    read_cycle,
)
from omnigent.omni_agents.guidance import BUDGET_PAUSED_NOTE, BUDGET_PAUSED_RULE, TASK_TOOL_NAME
from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL
from omnigent.omni_agents.hand_offs import (
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_DECLINED_SECONDS,
    HAND_OFF_REF_LABEL,
    HAND_OFF_STALL_SECONDS,
    HAND_OFF_THREAD_LABEL,
    STUCK_VIA_LABEL,
    TAKEN_OVER_AT_LABEL,
    _their_number,
    hand_off_item_id,
    own_work_quiet_reason,
)
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.omni_agents.task_outcomes import (
    TASK_OUTCOME_EVENT_TYPE,
    outcome_line,
    post_outcome,
)
from omnigent.omni_agents.watch_flags import WATCH_FLAG_LABEL
from omnigent.planes.api import TurnDeliveryRequest
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runner.session_message import execute_message_tool
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store import (
    PENDING_INPUT_RESPONSE_ID,
    PROJECT_IDENTITY_LABEL_KEY,
    RUNNER_LIVENESS_TTL_S,
    STARTUP_LABEL,
)
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session as _chat_headers
from tests.server.test_omni_agent_sessions import _agent_project, _register

NOW = 1_900_000_000.0
#: How long a started worker may write nothing before its task is flagged.
OWN_WORK_QUIET_SECONDS = 600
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


def test_lasting_failure_is_named_only_for_a_session_that_failed() -> None:
    budget = {
        "omnigent.last_task_error_code": "native_turn_error",
        "omnigent.last_task_error_message": 'API Error: 403 Budget "shared" has reached its limit',
    }
    failed = {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error", **budget}
    assert lasting_failure(_session(labels=failed), now=NOW) == "model error (budget)"
    # Archived or idle, it keeps its last turn's error, but a fresh worker may not hit it.
    assert lasting_failure(_session(labels=failed, archived=True), now=NOW) is None
    assert lasting_failure(_session(labels=budget, live_status="idle"), now=NOW) is None
    # A failure a restart can get past isn't one.
    transient = {**failed, "omnigent.last_task_error_message": "Connection reset by peer"}
    assert lasting_failure(_session(labels=transient), now=NOW) is None
    assert lasting_failure(None, now=NOW) is None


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


#: The host a role's session runs on in these tests.
ROLE_HOST = uuid.uuid4().hex


def _role_session(db_uri: str, project_id: str, role: str, *, placed: bool = False) -> str:
    """A role's session made its active one; *placed* puts it on a host, as a start does."""
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        title="Role", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    conversations.set_labels(session.id, {PROJECT_IDENTITY_LABEL_KEY: role})
    if placed:
        conversations.set_host_id(session.id, ROLE_HOST, workspace="/work/role")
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
    # The restarts, then one notice that hands the task to the coordinator.
    assert len(delivery.sent) == 1 + MAX_RESTARTS + 1
    assert delivery.sent[-1][0] == lead_session
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    keys = [label["key"] for label in stored.labels]
    assert keys.count(STUCK_LABEL) == 1 and keys.count("needs-human") == 0
    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(tickets, project_id, ticket.id)
    ]
    assert kinds == [
        "restart",
        "recovered",
        *["restart"] * MAX_RESTARTS,
        "stuck",
        "still_down_told",
    ]
    stuck = _watch_events(tickets, project_id, ticket.id)[-2]
    assert stuck.payload["text"] == (
        f"Flagged Stuck: {MAX_RESTARTS} restarts didn't help: its session failed."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("own_question", [False, True])
async def test_a_restart_limit_flag_and_its_question_lift_once_the_worker_is_back(
    client_for: Any,  # noqa: F811
    db_uri: str,
    own_question: bool,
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

    def new_ticket(title: str) -> tuple[str, str]:
        ticket = tickets.create_ticket(
            project_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=building.id,
            labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
        )
        return ticket.id, _ticket_worker(db_uri, project_id, ticket.id, builder.id)

    ticket_id, worker = new_ticket("Renew the staging certificate")
    other_id, other_worker = new_ticket("Move the bucket")

    clock = [time.time()]
    watch = FailureWatch(factory, conversations, _RecordingDelivery(), clock=lambda: clock[0])

    def labels_of(ticket_id: str) -> list[dict[str, Any]]:
        stored = tickets.get_ticket(project_id, ticket_id)
        assert stored is not None
        return stored.labels

    def set_labels(ticket_id: str, replaced: dict[str, str]) -> None:
        kept = [label for label in labels_of(ticket_id) if label["key"] not in replaced]
        tickets.update_ticket(
            project_id,
            ticket_id,
            actor=EventActor(user_id=ALICE),
            labels=[*kept, *({"key": k, "value": v} for k, v in replaced.items())],
        )

    def say(ticket_id: str, text: str, session_id: str | None = None) -> None:
        tickets.append_event(
            project_id,
            ticket_id,
            kind="comment",
            payload={"text": text},
            actor=EventActor(
                user_id=ALICE,
                agent_id=builder.id if session_id else None,
                session_id=session_id,
            ),
        )

    for session_id in (worker, other_worker):
        conversations.set_labels(session_id, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    for _ in range(MAX_RESTARTS + 1):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    for flagged in (ticket_id, other_id):
        stuck = [label["value"] for label in labels_of(flagged) if label["key"] == STUCK_LABEL]
        assert stuck == [f"{MAX_RESTARTS} restarts didn't help: its session failed"]

    # On the other work a person replaced the watch's flag and question with their own,
    # though the watch's flag line is still its newest.
    person_flag = {STUCK_LABEL: "The hotfix didn't help: prod 500s", "needs-human": "Roll back?"}
    set_labels(other_id, person_flag)
    if own_question:
        set_labels(ticket_id, {"needs-human": "Should the old certificate stay valid?"})

    # Running again, and a person's comment, aren't the worker being back: the flag stays.
    for session_id in (worker, other_worker):
        assert conversations.replace_label_if(
            session_id, LATEST_ACTIVITY_ERROR_LABEL_KEY, expected="error", value=None
        )
    say(ticket_id, "Looking now.")
    await watch.check_once()
    keys = {label["key"] for label in labels_of(ticket_id)}
    assert STUCK_LABEL in keys and ("needs-human" in keys) is own_question

    # The worker makes progress, and a person's reply after it doesn't hold the lift back.
    say(ticket_id, "Picked it back up.", worker)
    say(ticket_id, "Thanks.")
    say(other_id, "Still on it.", other_worker)
    await watch.check_once()
    labels = {label["key"]: label["value"] for label in labels_of(ticket_id)}
    assert STUCK_LABEL not in labels
    assert labels.get("needs-human") == (
        "Should the old certificate stay valid?" if own_question else None
    )
    lines = _watch_events(tickets, project_id, ticket_id)
    assert lines[-1].payload["text"] == (
        "Not stuck: the worker is back up, so the question is withdrawn."
    )
    other_labels = {label["key"]: label["value"] for label in labels_of(other_id)}
    assert {key: other_labels.get(key) for key in person_flag} == person_flag
    assert [
        event.payload[MARKER_KEY]["kind"] for event in _watch_events(tickets, project_id, other_id)
    ][-2:] == ["stuck", "still_down_told"]

    # A later failure starts its restarts afresh.
    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    clock[0] += RESTART_COOLDOWN_S + 1
    await watch.check_once()
    assert _watch_events(tickets, project_id, ticket_id)[-1].payload["text"] == (
        f"Restarting the worker because its session failed. Try 1 of {MAX_RESTARTS}."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["routine", "urgent, back up", "urgent, back up asking", "urgent, still down"]
)
async def test_an_urgent_workers_first_failure_asks_a_person_while_it_restarts(
    client_for: Any,  # noqa: F811
    db_uri: str,
    outcome: str,
) -> None:
    urgent = outcome != "routine"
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
        title="Rotate the signing key",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
        priority=PRIORITY_URGENT if urgent else PRIORITY_NONE,
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)

    clock = [time.time()]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])

    def labels() -> list[str]:
        stored = tickets.get_ticket(project_id, ticket.id)
        assert stored is not None
        return [label["key"] for label in stored.labels]

    def lines() -> list[str]:
        return [event.payload["text"] for event in _watch_events(tickets, project_id, ticket.id)]

    # The first failure: every worker is restarted, and Urgent work also asks a person now.
    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    await watch.check_once()
    assert [target for target, _ in delivery.sent] == [lead_session]
    limit = URGENT_MAX_RESTARTS if urgent else MAX_RESTARTS
    assert f"try 1 of {limit};" in delivery.sent[0][1].text
    restart = f"Restarting the worker because its session failed. Try 1 of {limit}."
    if urgent:
        restart += " It's Urgent, so a person has been asked too."
    asked = "Flagged Stuck: urgent, and its session failed."
    assert lines() == ([asked, restart] if urgent else [restart])
    assert (
        STUCK_LABEL in labels() and "needs-human" in labels() and URGENT_ASK_LABEL in labels()
    ) is urgent
    # The ask keeps the ticket watched, and within the cooldown nothing piles on.
    await watch.check_once()
    assert len(delivery.sent) == 1 and len(lines()) == (2 if urgent else 1)

    if outcome.startswith("urgent, back up"):
        assert conversations.replace_label_if(
            worker, LATEST_ACTIVITY_ERROR_LABEL_KEY, expected="error", value=None
        )
        # A person's reply to the ask is no sign the worker is back: the ask stays.
        tickets.append_event(
            project_id,
            ticket.id,
            kind="comment",
            payload={"text": "Looking now."},
            actor=EventActor(user_id=ALICE),
        )
        await watch.check_once()
        assert URGENT_ASK_LABEL in labels() and "needs-human" in labels()
        own_question = "Should the old key stay valid for a day?"
        if outcome == "urgent, back up asking":
            # The restarted worker asks a question of its own, in the ask's place.
            stored = tickets.get_ticket(project_id, ticket.id)
            assert stored is not None
            tickets.update_ticket(
                project_id,
                ticket.id,
                actor=EventActor(user_id=ALICE, agent_id=builder.id, session_id=worker),
                labels=[
                    *(label for label in stored.labels if label["key"] != "needs-human"),
                    {"key": "needs-human", "value": own_question},
                ],
            )
        # The restart brings it back: the ask is withdrawn, with no Stuck left behind, and a
        # question the worker asked itself stands.
        tickets.append_event(
            project_id,
            ticket.id,
            kind="comment",
            payload={"text": "Picked it back up."},
            actor=EventActor(user_id=ALICE, agent_id=builder.id, session_id=worker),
        )
        await watch.check_once()
        assert not {STUCK_LABEL, URGENT_ASK_LABEL} & set(labels())
        stored = tickets.get_ticket(project_id, ticket.id)
        assert stored is not None
        assert label_value(stored, "needs-human") == (
            own_question if outcome == "urgent, back up asking" else None
        )
        assert lines()[-2:] == [
            "Not stuck: the worker is back up, so the question is withdrawn.",
            "The worker is back up after 1 restart.",
        ]
        return

    # Still down after the cooldown: Urgent work's ask now says the restart didn't help,
    # and other work retries.
    clock[0] += RESTART_COOLDOWN_S + 1
    await watch.check_once()
    flagged = "Flagged Stuck: urgent, and 1 restart didn't help: its session failed."
    assert (flagged in lines()) is urgent
    retried = "Restarting the worker because its session failed. Try 2 of 3."
    assert (retried in lines()) is not urgent
    if urgent:
        # The early ask gives way to a Stuck flag for the coordinator, with no label
        # question: the Tasks list asks the person about Urgent work in plain words.
        assert STUCK_LABEL in labels() and "needs-human" not in labels()
        assert URGENT_ASK_LABEL not in labels()
        assert lines()[-1] == "Sent to the coordinator to retry or cancel."
        assert [target for target, _ in delivery.sent] == [lead_session, lead_session]
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
        assert len(delivery.sent) == 2


async def _ticket_with_worker(
    client_for: Any,  # noqa: F811
    db_uri: str,
    *,
    urgent: bool,
) -> SimpleNamespace:
    """A builder's ticket with its own worker session, as a ticket's start sets them up."""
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
        title="Rotate the signing key",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
        priority=PRIORITY_URGENT if urgent else PRIORITY_NONE,
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)
    return SimpleNamespace(
        client=client,
        factory=factory,
        conversations=conversations,
        tickets=tickets,
        project_id=project_id,
        ticket=ticket,
        worker=worker,
        lead_session=lead_session,
    )


def _ticket_texts(ctx: SimpleNamespace) -> list[str]:
    return [
        event.payload["text"]
        for event in _watch_events(ctx.tickets, ctx.project_id, ctx.ticket.id)
    ]


def _ticket_flags(ctx: SimpleNamespace) -> set[str]:
    stored = ctx.tickets.get_ticket(ctx.project_id, ctx.ticket.id)
    assert stored is not None
    return {label["key"] for label in stored.labels}


#: Mid-turn with no runner heartbeat, which reads "unknown" and so reads dead.
_UNKNOWN_REASON = "its runner stopped answering mid-turn"


@pytest.mark.asyncio
@pytest.mark.parametrize("start", ["stale_runner", "cleared_heartbeat", "no_runner"])
async def test_an_urgent_worker_reading_unknown_is_asked_and_restarted_only_past_the_grace(
    client_for: Any,  # noqa: F811
    db_uri: str,
    start: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=True)
    now = time.time()
    # The allowance starts when a stale heartbeat went stale, when a cleared heartbeat's worker
    # last wrote, and when a worker with no runner was created; each is no later than now.
    anchor = int(now) - 100 if start == "stale_runner" else int(now)
    if start != "no_runner":
        assert ctx.conversations.set_runner_id(ctx.worker, "runner-1")
    if start == "stale_runner":
        ctx.conversations.touch_runner_liveness(["runner-1"], anchor)
    ctx.conversations.set_session_live_status(ctx.worker, "running")
    delivery = _RecordingDelivery()
    clock = [now]
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery, clock=lambda: clock[0])

    await watch.check_once()
    assert delivery.sent == [] and _ticket_texts(ctx) == []
    assert not {"needs-human", URGENT_ASK_LABEL, STUCK_LABEL} & _ticket_flags(ctx)

    since = anchor + RUNNER_LIVENESS_TTL_S if start == "stale_runner" else anchor
    clock[0] = since + STRANDED_AFTER_SECONDS + 1
    await watch.check_once()
    assert [target for target, _ in delivery.sent] == [ctx.lead_session]
    texts = _ticket_texts(ctx)
    assert texts[0] == f"Flagged Stuck: urgent, and {_UNKNOWN_REASON}."
    assert texts[1].startswith(f"Restarting the worker because {_UNKNOWN_REASON}. Try 1 of")
    assert {STUCK_LABEL, "needs-human", URGENT_ASK_LABEL} <= _ticket_flags(ctx)


@pytest.mark.asyncio
async def test_a_worker_that_comes_back_within_the_grace_is_never_asked_about(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=True)
    now = time.time()
    anchor = int(now) - 100
    assert ctx.conversations.set_runner_id(ctx.worker, "runner-1")
    ctx.conversations.touch_runner_liveness(["runner-1"], anchor)
    ctx.conversations.set_session_live_status(ctx.worker, "running")
    delivery = _RecordingDelivery()
    clock = [now]
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery, clock=lambda: clock[0])
    await watch.check_once()

    # The runner reconnects and its heartbeat is fresh again, still inside the grace.
    ctx.conversations.touch_runner_liveness(["runner-1"], int(now) + 5)
    clock[0] = now + 10
    await watch.check_once()
    clock[0] = anchor + STRANDED_AFTER_SECONDS + 1
    await watch.check_once()

    assert delivery.sent == [] and _ticket_texts(ctx) == []
    assert not {"needs-human", URGENT_ASK_LABEL, STUCK_LABEL} & _ticket_flags(ctx)


@pytest.mark.asyncio
async def test_a_routine_worker_reading_unknown_is_restarted_only_past_the_grace(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    now = time.time()
    ctx.conversations.set_session_live_status(ctx.worker, "running")
    delivery = _RecordingDelivery()
    clock = [now]
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery, clock=lambda: clock[0])

    await watch.check_once()
    assert delivery.sent == [] and _ticket_texts(ctx) == []

    clock[0] = int(now) + STRANDED_AFTER_SECONDS + 1
    await watch.check_once()
    assert [target for target, _ in delivery.sent] == [ctx.lead_session]
    assert _ticket_texts(ctx) == [
        f"Restarting the worker because {_UNKNOWN_REASON}. Try 1 of {MAX_RESTARTS}."
    ]
    assert "needs-human" not in _ticket_flags(ctx)


@pytest.mark.asyncio
async def test_a_stuck_worker_reading_unknown_keeps_its_restart_flag_as_before(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    conversations = ctx.conversations
    clock = [time.time()]
    delivery = _RecordingDelivery()
    watch = FailureWatch(ctx.factory, conversations, delivery, clock=lambda: clock[0])
    conversations.set_labels(ctx.worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    for _ in range(MAX_RESTARTS + 3):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    assert STUCK_LABEL in _ticket_flags(ctx)
    sent, texts = len(delivery.sent), _ticket_texts(ctx)

    # The worker now reads unknown: the restart flag stays and nothing new is written.
    assert conversations.replace_label_if(
        ctx.worker, LATEST_ACTIVITY_ERROR_LABEL_KEY, expected="error", value=None
    )
    conversations.set_session_live_status(ctx.worker, "running")
    clock[0] += STRANDED_AFTER_SECONDS + RESTART_COOLDOWN_S
    await watch.check_once()
    assert len(delivery.sent) == sent and _ticket_texts(ctx) == texts
    assert STUCK_LABEL in _ticket_flags(ctx)


@pytest.mark.asyncio
async def test_an_urgent_worker_whose_session_failed_is_asked_at_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=True)
    ctx.conversations.set_labels(ctx.worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    delivery = _RecordingDelivery()
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery, clock=lambda: time.time())
    await watch.check_once()
    assert "Flagged Stuck: urgent, and its session failed." in _ticket_texts(ctx)
    assert URGENT_ASK_LABEL in _ticket_flags(ctx)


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


def _raise_ask(ctx: SimpleNamespace, question: str, *, session_id: str | None) -> None:
    """A question on the ticket from *session_id*, replacing any open one, as an agent's
    ``needs-human`` raises it."""

    def edit(_project: Any, locked: Any, _latest: Any) -> TicketChange:
        kept = [label for label in locked.labels if label.get("key") != NEEDS_HUMAN_LABEL]
        return TicketChange(labels=[*kept, {"key": NEEDS_HUMAN_LABEL, "value": question}])

    actor = EventActor(user_id=ALICE, session_id=session_id)
    assert ctx.tickets.edit_ticket(ctx.project_id, ctx.ticket.id, actor=actor, edit=edit)
    ctx.tickets.append_event(
        ctx.project_id,
        ctx.ticket.id,
        kind="ask",
        payload={"reason": "question", "responders": [ALICE], "question": question},
        actor=actor,
    )


def _labels(ctx: SimpleNamespace) -> dict[str, str]:
    ticket = ctx.tickets.get_ticket(ctx.project_id, ctx.ticket.id)
    assert ticket is not None
    return {str(label["key"]): str(label.get("value") or "") for label in ticket.labels}


@pytest.mark.asyncio
async def test_a_prompt_raises_a_marked_ask_that_ends_when_the_worker_is_past_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    watch = FailureWatch(ctx.factory, ctx.conversations, _RecordingDelivery())
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    await watch.check_once()
    paused = next(event for event in _watch_events(ctx.tickets, ctx.project_id, ctx.ticket.id))
    assert "It's under Needs you, with Approve and Decline" in paused.payload["text"]
    assert "Answer it in the worker's session" not in paused.payload["text"]
    labels = _labels(ctx)
    assert labels[NEEDS_HUMAN_LABEL].startswith("The worker is waiting on a permission prompt")
    assert labels[NEEDS_HUMAN_LABEL].endswith("Approve or decline it under Needs you.")
    # The ask is marked with the worker and its paused line.
    assert labels[PROMPT_ASK_LABEL] == f"{ctx.worker}:{paused.position}"
    # Asked once, however many passes see the prompt.
    await watch.check_once()
    assert _labels(ctx)[PROMPT_ASK_LABEL] == f"{ctx.worker}:{paused.position}"

    # The worker gets past the prompt: the watch says so and its own ask comes off.
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    labels = _labels(ctx)
    assert NEEDS_HUMAN_LABEL not in labels and PROMPT_ASK_LABEL not in labels
    assert (
        "The worker is no longer waiting on its permission prompt. "
        "The question about it is withdrawn."
    ) in _ticket_texts(ctx)
    # Said once.
    await watch.check_once()
    assert sum("no longer waiting" in text for text in _ticket_texts(ctx)) == 1


@pytest.mark.asyncio
async def test_another_agents_approve_question_stands_when_the_worker_is_past_its_prompt(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    watch = FailureWatch(ctx.factory, ctx.conversations, _RecordingDelivery())
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    await watch.check_once()
    assert PROMPT_ASK_LABEL in _labels(ctx)
    # Another agent asks its own question about approval while the worker waits.
    _raise_ask(ctx, "Can you approve the merge?", session_id="c" * 32)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    labels = _labels(ctx)
    assert labels[NEEDS_HUMAN_LABEL] == "Can you approve the merge?"
    assert PROMPT_ASK_LABEL not in labels
    texts = _ticket_texts(ctx)
    assert "The worker is no longer waiting on its permission prompt." in texts
    assert not any("withdrawn" in text for text in texts)


@pytest.mark.asyncio
async def test_a_worker_leaves_the_ask_marked_for_the_worker_before_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    watch = FailureWatch(ctx.factory, ctx.conversations, _RecordingDelivery())
    question = "The worker is waiting on a permission prompt to push. Approve or decline it."
    _raise_ask(ctx, question, session_id="d" * 32)

    def mark(_project: Any, locked: Any, _latest: Any) -> TicketChange:
        return TicketChange(
            labels=[*locked.labels, {"key": PROMPT_ASK_LABEL, "value": f"{'d' * 32}:4"}]
        )

    actor = EventActor(user_id=ALICE)
    assert ctx.tickets.edit_ticket(ctx.project_id, ctx.ticket.id, actor=actor, edit=mark)
    await watch.check_once()
    labels = _labels(ctx)
    assert labels[NEEDS_HUMAN_LABEL] == question
    assert labels[PROMPT_ASK_LABEL] == f"{'d' * 32}:4"
    assert not any("withdrawn" in text for text in _ticket_texts(ctx))


@pytest.mark.asyncio
async def test_a_question_open_before_the_prompt_stands_and_gets_no_prompt_ask(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    watch = FailureWatch(ctx.factory, ctx.conversations, _RecordingDelivery())
    _raise_ask(ctx, "Should I approve the vendored copy too?", session_id=ctx.worker)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    await watch.check_once()
    labels = _labels(ctx)
    assert labels[NEEDS_HUMAN_LABEL] == "Should I approve the vendored copy too?"
    assert PROMPT_ASK_LABEL not in labels
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    assert _labels(ctx)[NEEDS_HUMAN_LABEL] == "Should I approve the vendored copy too?"
    assert "The worker is no longer waiting on its permission prompt." in _ticket_texts(ctx)


@pytest.mark.asyncio
async def test_the_agent_whose_question_stands_is_told_once_the_worker_is_past_its_prompt(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    delivery = _RecordingDelivery()
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery)
    asker = "c" * 32
    # Raised while the worker sat on its prompt, unmarked, as asks raised before the
    # watch marked its own are.
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    _raise_ask(ctx, "The worker is stuck on a prompt; can you approve it?", session_id=asker)
    await watch.check_once()
    assert delivery.sent == []
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    await watch.check_once()
    assert [session for session, _ in delivery.sent] == [asker]
    text = delivery.sent[0][1].text
    assert "no longer waiting on its permission prompt" in text
    assert "can you approve it?" in text
    # The question is the asker's to take back: it stands.
    assert (
        _labels(ctx)[NEEDS_HUMAN_LABEL] == "The worker is stuck on a prompt; can you approve it?"
    )
    assert sum("no longer waiting" in text for text in _ticket_texts(ctx)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("asker", ["person", "worker"])
async def test_a_persons_or_the_workers_own_open_question_tells_nobody(
    client_for: Any,  # noqa: F811
    db_uri: str,
    asker: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    delivery = _RecordingDelivery()
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    await watch.check_once()
    _raise_ask(ctx, "Which region?", session_id=ctx.worker if asker == "worker" else None)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    assert delivery.sent == []
    assert "The worker is no longer waiting on its permission prompt." in _ticket_texts(ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["raises", "retry"])
async def test_an_asker_that_cant_be_told_is_told_on_the_next_pass(
    client_for: Any,  # noqa: F811
    db_uri: str,
    failure: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    delivery = _RecordingDelivery()
    failing = [True]

    async def deliver(session_id: str, request: TurnDeliveryRequest) -> bool | None:
        if failing[0]:
            if failure == "raises":
                raise RuntimeError("no runner")
            # The plane asks for a retry.
            return None
        return await _RecordingDelivery.deliver(delivery, session_id, request)

    delivery.deliver = deliver  # type: ignore[method-assign]
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    await watch.check_once()
    _raise_ask(ctx, "Approve the push?", session_id="c" * 32)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    assert delivery.sent == []
    assert "The worker is no longer waiting on its permission prompt." not in _ticket_texts(ctx)
    failing[0] = False
    await watch.check_once()
    assert [session for session, _ in delivery.sent] == ["c" * 32]
    assert "The worker is no longer waiting on its permission prompt." in _ticket_texts(ctx)


@pytest.mark.asyncio
async def test_an_asker_that_refuses_the_note_is_not_asked_again(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    tries: list[str] = []

    async def refuse(session_id: str, request: TurnDeliveryRequest) -> bool:
        tries.append(session_id)
        return False

    delivery = _RecordingDelivery()
    delivery.deliver = refuse  # type: ignore[method-assign]
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    await watch.check_once()
    _raise_ask(ctx, "Approve the push?", session_id="c" * 32)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    await watch.check_once()
    assert tries == ["c" * 32]
    assert "The worker is no longer waiting on its permission prompt." in _ticket_texts(ctx)


@pytest.mark.asyncio
async def test_an_ask_answered_before_a_later_question_tells_its_asker_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    delivery = _RecordingDelivery()
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery)
    _raise_ask(ctx, "Approve the push?", session_id="c" * 32)
    # A person answers it, and a question with no ask of its own is set later.
    person = EventActor(user_id=ALICE)
    ticket = ctx.tickets.get_ticket(ctx.project_id, ctx.ticket.id)
    assert ticket is not None
    ctx.tickets.update_ticket(
        ctx.project_id,
        ctx.ticket.id,
        actor=person,
        labels=[label for label in ticket.labels if label["key"] != NEEDS_HUMAN_LABEL],
    )

    def later(_project: Any, locked: Any, _latest: Any) -> TicketChange:
        return TicketChange(
            labels=[*locked.labels, {"key": NEEDS_HUMAN_LABEL, "value": "Retry or cancel?"}]
        )

    assert ctx.tickets.edit_ticket(ctx.project_id, ctx.ticket.id, actor=person, edit=later)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    await watch.check_once()
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    assert delivery.sent == []
    assert "The worker is no longer waiting on its permission prompt." in _ticket_texts(ctx)


@pytest.mark.asyncio
async def test_a_bare_ask_reworded_by_another_hand_still_tells_its_asker_its_question(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    delivery = _RecordingDelivery()
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 1)
    asker = EventActor(user_id=ALICE, session_id="c" * 32)

    def bare(_project: Any, locked: Any, _latest: Any) -> TicketChange:
        return TicketChange(labels=[*locked.labels, {"key": NEEDS_HUMAN_LABEL, "value": ""}])

    assert ctx.tickets.edit_ticket(ctx.project_id, ctx.ticket.id, actor=asker, edit=bare)
    question = {"reason": "question", "responders": [ALICE], "question": "May I push?"}
    ctx.tickets.append_event(
        ctx.project_id, ctx.ticket.id, kind="ask", payload=question, actor=asker
    )
    ctx.tickets.append_event(
        ctx.project_id,
        ctx.ticket.id,
        kind="ask",
        payload={**question, "question": "May it push?", ASK_REWORDED_PAYLOAD_KEY: True},
        actor=EventActor(user_id=ALICE),
    )
    await watch.check_once()
    assert PROMPT_ASK_LABEL not in _labels(ctx)
    ctx.conversations.set_pending_elicitation_count(ctx.worker, 0)
    await watch.check_once()
    assert [session for session, _ in delivery.sent] == ["c" * 32]
    assert "May I push?" in delivery.sent[0][1].text


@pytest.mark.asyncio
async def test_a_back_office_task_worker_on_a_prompt_raises_the_marked_ask(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Watch the inbox",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, BACK_OFFICE_IDENTITY_UUID)
    conversations.set_pending_elicitation_count(worker, 1)
    watch = FailureWatch(factory, conversations, _RecordingDelivery())
    await watch.check_once()
    ctx = SimpleNamespace(tickets=tickets, project_id=project_id, ticket=ticket)
    labels = _labels(ctx)
    assert labels.get(NEEDS_HUMAN_LABEL, "").startswith(
        "The worker is waiting on a permission prompt"
    )
    assert labels.get(PROMPT_ASK_LABEL, "").startswith(f"{worker}:")

    conversations.set_pending_elicitation_count(worker, 0)
    await watch.check_once()
    labels = _labels(ctx)
    assert NEEDS_HUMAN_LABEL not in labels and PROMPT_ASK_LABEL not in labels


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
    assert kinds == [*["restart"] * MAX_RESTARTS, "stuck", "still_down_told"]


@pytest.mark.asyncio
async def test_a_stalled_urgent_worker_that_only_runs_again_still_reaches_stuck(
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
        title="Write the urgent runbook",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
        priority=PRIORITY_URGENT,
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)
    # Two stall thresholds with nothing done on the ticket: an Urgent stall counts as one.
    clock = [time.time() + 2 * 30 * 60 + 1]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])
    await watch.check_once()
    assert conversations.set_runner_id(worker, "runner-1")
    for _ in range(URGENT_MAX_RESTARTS + 2):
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
    assert kinds[0] == "urgent_asked"
    assert kinds[-2:] == ["stuck", "still_down_told"]


def _first_stage(db_uri: str, project_id: str) -> str:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return project_stages(factory_settings(project.config)).stages[0].id


def _say(
    conversations: SqlAlchemyConversationStore, session_id: str, role: str, **extra: Any
) -> None:
    if role == "user":
        data = MessageData(role="user", content=[{"type": "input_text", "text": "Do it"}])
    else:
        data = MessageData(
            role="assistant", agent="worker", content=[{"type": "output_text", "text": "On it"}]
        )
    conversations.append(
        session_id, [NewConversationItem(response_id="turn-1", type="message", data=data, **extra)]
    )


@pytest.mark.asyncio
async def test_a_hand_off_that_never_starts_is_flagged_to_the_chat_and_cleared_once_it_does(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Draft the release notes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": "waiting", "value": "on Builder, which does it"},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )
    # The request reached the thread, but Builder never took a turn on it.
    _say(conversations, thread.id, "user", stable_id=hand_off_item_id(ticket.id, thread.id))

    def row() -> dict[str, Any]:
        listed = list_tasks(factory, ALICE, project_id=project_id)["data"]
        return next(entry for entry in listed if entry["id"] == ticket.id)

    clock = [float(ticket.created_at + HAND_OFF_RETRY_SECONDS - 1)]
    delivery = _RecordingDelivery()
    resumed: list[str] = []

    async def resume_inputs(session_id: str) -> None:
        resumed.append(session_id)

    watch = FailureWatch(
        factory, conversations, delivery, resume_inputs=resume_inputs, clock=lambda: clock[0]
    )
    await watch.check_once()
    assert resumed == []
    # Seconds on with no turn, the thread's saved request is sent on again; no flag yet.
    # A thread whose start failed is left for the person.
    clock[0] = ticket.created_at + HAND_OFF_RETRY_SECONDS
    conversations.set_labels(thread.id, {STARTUP_LABEL: "failed"})
    await watch.check_once()
    assert resumed == []
    conversations.set_labels(thread.id, {STARTUP_LABEL: "ready"})
    await watch.check_once()
    assert resumed == [thread.id]
    # The task says where the request is, once per state, and nothing else.
    await watch.check_once()
    assert delivery.sent == []
    assert [event.payload["text"] for event in _watch_events(tickets, project_id, ticket.id)] == [
        "Sent again to Builder's thread: its thread took the request."
    ]
    assert row()["hand_off"] == {
        "agent": "Builder",
        "session_id": thread.id,
        "started": False,
        "acknowledged": False,
        "their_task": None,
        "asking": None,
        "agent_id": None,
        "agent_icon": None,
        "agent_builtin": None,
        "since": ticket.created_at,
        "stalled": False,
    }

    # Past the stall window: Stuck with the reason, and the chat that handed it off hears.
    clock[0] = ticket.created_at + HAND_OFF_STALL_SECONDS + 1
    await watch.check_once()
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    stuck = [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL]
    assert stuck == ["Builder hasn't started it after 5 min"]
    # Flagged, the watch doesn't send it again: the chat decides, so a stale attempt never
    # restarts on its own.
    resumed.clear()
    await watch.check_once()
    assert resumed == []
    assert [target for target, _ in delivery.sent] == [chat.id]
    notice = delivery.sent[0][1].text
    assert notice.startswith(
        f"[System: Hand-off not started after 5 min]\nBuilder hasn't started T-{ticket.number} "
    )
    assert "Draft the release notes" in notice
    # The chat acts on a stall itself and tells the person after, so no hand-off waits on
    # their answer: a resend names the thread and the task, and a take-over keeps the same
    # task, needs no access only Builder has, and tells Builder's thread.
    assert "whether to" not in notice and "in one line" in notice
    assert "once more" in notice and thread.id in notice
    assert f"T-{ticket.number} and hand-off reference {project_id}:{ticket.id}" in notice
    assert f"`take_over` {ticket.id}" in notice and "no access only Builder has" in notice
    assert "no longer needed" in notice and "so I've sent it again" in notice
    assert [event.payload["text"] for event in _watch_events(tickets, project_id, ticket.id)] == [
        "Sent again to Builder's thread: its thread took the request.",
        "Flagged Stuck: Builder hasn't started it after 5 min.",
    ]

    # The chat sends it again: another input in the thread isn't a start.
    _say(conversations, thread.id, "user")
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None and STUCK_LABEL in [label["key"] for label in stored.labels]
    assert len(delivery.sent) == 1

    # Still not started a window later: one more note, which says take it over, not resend.
    # The quick pass keeps watching it, so the note isn't left to the slower regular one.
    await watch.check_hot_once()
    assert (current_workspace_id(), project_id) in watch._hot
    assert len(delivery.sent) == 1
    clock[0] = ticket.created_at + 2 * HAND_OFF_STALL_SECONDS + 1
    await watch.check_hot_once()
    await watch.check_hot_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL] == [
        "Builder still hasn't started it after 10 min"
    ]
    assert [target for target, _ in delivery.sent] == [chat.id] * 2
    again = delivery.sent[1][1].text
    assert again.startswith("[System: Hand-off not started after 10 min]\nBuilder still ")
    assert "Don't send it again" in again and f"`take_over` {ticket.id}" in again
    assert thread.id in again and "waiting on Builder" in again
    # Told twice, the project leaves the quick pass.
    await watch.check_hot_once()
    assert (current_workspace_id(), project_id) not in watch._hot

    # Builder starts after all: the flag comes off, the chat isn't told again, and the
    # thread is left alone.
    _say(conversations, thread.id, "assistant")
    resumed.clear()
    await watch.check_once()
    assert resumed == []
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert STUCK_LABEL not in [label["key"] for label in stored.labels]
    assert len(delivery.sent) == 2
    assert _watch_events(tickets, project_id, ticket.id)[-1].payload["text"] == (
        "Builder has started it."
    )
    listed = row()
    assert listed["hand_off"]["started"] is True and listed["stuck"] is False


@pytest.mark.asyncio
async def test_a_failed_quick_look_keeps_a_stalled_hand_off_on_the_quick_pass(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        factory = client._transport.app.state.factory
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        chat_id = _chat_headers(db_uri, project_id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
        conversations = SqlAlchemyConversationStore(db_uri)
        thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        ticket = tickets.create_ticket(
            project_id,
            title="Draft the release notes",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, project_id),
            requested_by=ALICE,
            labels=[
                {"key": TASK_LABEL_KEY, "value": ""},
                {"key": HANDED_OFF_LABEL, "value": "Builder"},
                {"key": WAITING_LABEL, "value": "on Builder, which does it"},
                {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
            ],
        )
        _say(conversations, thread.id, "user", stable_id=hand_off_item_id(ticket.id, thread.id))
        clock = [float(ticket.created_at)]
        delivery = _RecordingDelivery()

        async def resume_inputs(session_id: str) -> None:
            pass

        watch = FailureWatch(
            factory, conversations, delivery, resume_inputs=resume_inputs, clock=lambda: clock[0]
        )
        key = (current_workspace_id(), project_id)
        watch.note_hand_off(*key)
        clock[0] = ticket.created_at + HAND_OFF_STALL_SECONDS + 1
        await watch.check_hot_once()
        assert len(delivery.sent) == 1
        # One quick look fails on the task: the project must stay on the quick pass, or the
        # second note waits for the regular pass.
        clock[0] += 15
        with patch(
            "omnigent.omni_agents.failure_watch.hand_off_progress",
            side_effect=RuntimeError("thread read failed"),
        ):
            await watch.check_hot_once()
        assert key in watch._hot
        clock[0] = ticket.created_at + 2 * HAND_OFF_STALL_SECONDS + 1
        await watch.check_hot_once()
        assert len(delivery.sent) == 2
        flags = [
            event.payload
            for event in tickets.list_events(project_id, ticket.id, limit=100).items
            if str(event.payload.get("text", "")).startswith("Flagged Stuck")
        ]
        # Each flag says which pass and replica wrote it, and why the project last left
        # the quick pass, so a late note on a deployed app shows its cause.
        assert [flag["watch"]["pass"] for flag in flags] == ["quick", "quick"]
        assert flags[0]["watch"]["dropped"] is None
        assert flags[1]["watch"]["dropped"].startswith("error RuntimeError at ")
        assert flags[1]["watch"]["replica"]
        # An error that lasts past the notes' windows is left to the regular pass.
        watch.note_hand_off(*key)
        clock[0] = ticket.created_at + 2 * HAND_OFF_STALL_SECONDS + 61
        with patch(
            "omnigent.omni_agents.failure_watch.hand_off_progress",
            side_effect=RuntimeError("thread read failed"),
        ):
            await watch.check_hot_once()
        assert key not in watch._hot
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_stalled_hand_off_sent_again_gets_its_second_note_at_twice_the_window(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        factory = client._transport.app.state.factory
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        headers = _chat_headers(db_uri, project_id, ALICE)
        chat_id = headers[ORCHESTRATION_SOURCE_HEADER]
        conversations = SqlAlchemyConversationStore(db_uri)
        # The receiving agent's thread sits on a host that's offline, so it never starts.
        builder_id = _agent_project(db_uri, name="Builder", builtin=None)
        thread_id = _chat_headers(db_uri, builder_id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
        offline_host = uuid.uuid4().hex
        hosts = HostStore(db_uri)
        hosts.upsert_on_connect(offline_host, "laptop", ALICE)
        hosts.set_offline(offline_host)
        conversations.set_host_id(thread_id, offline_host, workspace="/work/builder")
        thread = conversations.get_conversation(thread_id)
        assert thread is not None
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        ticket = tickets.create_ticket(
            project_id,
            title="Draft the release notes",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, project_id),
            requested_by=ALICE,
            labels=[
                {"key": TASK_LABEL_KEY, "value": ""},
                {"key": HANDED_OFF_LABEL, "value": "Builder"},
                {"key": WAITING_LABEL, "value": "on Builder, which does it"},
                {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
            ],
        )
        _say(conversations, thread.id, "user", stable_id=hand_off_item_id(ticket.id, thread.id))
        clock = [float(ticket.created_at)]
        delivery = _RecordingDelivery()

        async def resume_inputs(session_id: str) -> None:
            pass

        watch = FailureWatch(
            factory, conversations, delivery, resume_inputs=resume_inputs, clock=lambda: clock[0]
        )
        # Recording the hand-off puts its project on the quick pass.
        watch.note_hand_off(current_workspace_id(), project_id)
        notes: list[float] = []
        resent = False
        step = 0
        while clock[0] < ticket.created_at + 2 * HAND_OFF_STALL_SECONDS + 15:
            clock[0] += 15
            step += 1
            await watch.check_hot_once()
            if step % 4 == 0:
                await watch.check_once()
            while len(notes) < len(delivery.sent):
                notes.append(clock[0] - ticket.created_at)
            if notes and not resent:
                # Seconds after the first note, the chat sends it once more to the thread,
                # through the same route its message tool calls.
                clock[0] += 10
                resent = True
                async with httpx.AsyncClient(
                    transport=client._transport,
                    base_url=str(client.base_url),
                    headers={
                        key: value
                        for key, value in headers.items()
                        if key != ORCHESTRATION_SOURCE_HEADER
                    },
                ) as runner_client:
                    sent = json.loads(
                        await execute_message_tool(
                            {
                                "session_id": thread.id,
                                "message": (
                                    f"Please do T-{ticket.number}. Hand-off reference "
                                    f"{project_id}:{ticket.id}."
                                ),
                            },
                            runner_client,
                            chat_id,
                        )
                    )
                # The receiver's host is offline, so the send can't be confirmed, as deployed.
                assert sent.get("delivery") in ("unconfirmed", "refused"), sent
        assert [target for target, _ in delivery.sent] == [chat_id] * 2, notes
        assert notes[0] <= HAND_OFF_STALL_SECONDS + 15
        assert notes[1] <= 2 * HAND_OFF_STALL_SECONDS + 15, notes
        assert delivery.sent[1][1].text.startswith(
            "[System: Hand-off not started after 10 min]\nBuilder still "
        )
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_request_noted_queued_is_followed_by_one_line_once_its_thread_takes_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    from omnigent.omni_agents.failure_watch import (
        FAILURE_WATCH_AGENT_ID,
        SYSTEM_ACTOR_NAME,
    )
    from omnigent.omni_agents.hand_off_delivery import note_delivery

    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    project = factory.project(project_id)
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)

    def hand_off(title: str, sent: str) -> Any:
        thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
        ticket = tickets.create_ticket(
            project_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, project_id),
            labels=[
                {"key": HANDED_OFF_LABEL, "value": "Builder"},
                {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            ],
        )
        _say(conversations, thread.id, "user", stable_id=hand_off_item_id(ticket.id, thread.id))
        note_delivery(
            factory,
            project,
            ticket.id,
            f"Sent to Builder's thread: {sent}.",
            actor_name=SYSTEM_ACTOR_NAME,
            marker_key=MARKER_KEY,
            agent_id=FAILURE_WATCH_AGENT_ID,
        )
        # Builder answers moments later.
        _say(conversations, thread.id, "assistant")
        return ticket

    queued = hand_off("Draft the release notes", "the request is queued; its runner is offline")
    taken = hand_off("Draft the changelog", "its thread took the request")

    def texts(ticket: Any) -> list[str]:
        return [event.payload["text"] for event in _watch_events(tickets, project_id, ticket.id)]

    clock = float(max(queued.created_at, taken.created_at) + HAND_OFF_RETRY_SECONDS)
    for _ in range(2):
        # A restarted watch doesn't say it again.
        watch = FailureWatch(factory, conversations, _RecordingDelivery(), clock=lambda: clock)
        await watch.check_once()
        await watch.check_once()
    assert texts(queued) == [
        "Sent to Builder's thread: the request is queued; its runner is offline.",
        "Builder's thread took the request.",
    ]
    assert texts(taken) == ["Sent to Builder's thread: its thread took the request."]


@pytest.mark.asyncio
async def test_a_stalled_hand_off_taken_over_stays_one_task_and_a_late_reply_isnt_a_start(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        factory = client._transport.app.state.factory
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        end_stage = project_stages(factory_settings(project.config)).end_stages[0].id
        headers = _chat_headers(db_uri, project_id, ALICE)
        chat_id = headers[ORCHESTRATION_SOURCE_HEADER]
        conversations = SqlAlchemyConversationStore(db_uri)
        tickets = SqlAlchemyProjectTicketStore(db_uri)

        def handed(
            title: str,
            stuck: str | None = None,
            stage_id: str | None = None,
            linked_to: str | None = None,
        ) -> Any:
            thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
            ticket = tickets.create_ticket(
                project_id,
                title=title,
                description="",
                actor=EventActor(user_id=ALICE),
                stage_id=stage_id or _first_stage(db_uri, project_id),
                requested_by=ALICE,
                labels=[
                    {"key": TASK_LABEL_KEY, "value": ""},
                    {"key": HANDED_OFF_LABEL, "value": "Builder"},
                    {"key": WAITING_LABEL, "value": "on Builder, which does it"},
                    {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
                    {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
                    *([{"key": STUCK_LABEL, "value": stuck}] if stuck else []),
                    *([{"key": HAND_OFF_TASK_LABEL, "value": linked_to}] if linked_to else []),
                ],
            )
            _say(
                conversations, thread.id, "user", stable_id=hand_off_item_id(ticket.id, thread.id)
            )
            return ticket

        ticket = handed("Draft the release notes")
        clock = [float(ticket.created_at + HAND_OFF_STALL_SECONDS + 1)]
        # The take-over is timed on the same clock as the watch.
        monkeypatch.setattr("omnigent.omni_agents.tools.now_epoch", lambda: int(clock[0]))
        delivery = _RecordingDelivery()

        async def reconcile(project_id: str, ticket_id: str) -> None:
            pass

        watch = FailureWatch(
            factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
        )
        await watch.check_once()
        await watch.check_once()
        assert len(delivery.sent) == 1

        def labels(of: Any = ticket) -> dict[str, str]:
            stored = tickets.get_ticket(project_id, of.id)
            assert stored is not None
            return {label["key"]: label["value"] for label in stored.labels}

        assert labels()[STUCK_LABEL] == "Builder hasn't started it after 5 min"
        thread_id = labels()[HAND_OFF_THREAD_LABEL]

        async def take_over(of: Any, chat: dict[str, str] = headers) -> tuple[bool, Any]:
            return await _call(
                client, chat, TASK_TOOL_NAME, parse_json=False, title="x", take_over=of.id
            )

        # Only this chat's open hand-off that the watch flagged not started or failed.
        refusals = [
            (ticket, _chat_headers(db_uri, project_id, ALICE)),
            (handed("Never stuck"), headers),
            (handed("Stuck otherwise", stuck="Builder didn't get it: no thread"), headers),
            (
                handed(
                    "Closed", stuck="Builder hasn't started it after 5 min", stage_id=end_stage
                ),
                headers,
            ),
            # Linked to Builder's own ticket since it was flagged, so Builder has started it.
            (
                handed(
                    "Linked since",
                    stuck="Builder hasn't started it after 5 min",
                    linked_to=f"{project_id}:{'0' * 32}",
                ),
                headers,
            ),
        ]
        for refused_ticket, chat in refusals:
            before = labels(refused_ticket)
            failed, refused = await take_over(refused_ticket, chat)
            assert failed and "Nothing changed" in refused, (refused_ticket.title, refused)
            assert labels(refused_ticket) == before

        failed, taken = await _call(
            client, headers, TASK_TOOL_NAME, title="Draft the release notes", take_over=ticket.id
        )
        assert not failed, taken
        assert taken["id"] == ticket.id and taken["taken_over_from"] == "Builder"
        assert taken["reply"] == (
            "Builder didn't start it, so I've taken it back and will tell you who's on it."
        )
        # The same task, now its own workers', with nothing left of the hand-off or its flag.
        board = factory.tickets.list_tickets(project_id, limit=100).items
        assert sum(entry.title == "Draft the release notes" for entry in board) == 1
        now = labels()
        assert (
            not {
                HANDED_OFF_LABEL,
                HAND_OFF_THREAD_LABEL,
                HAND_OFF_TASK_LABEL,
                HAND_OFF_REF_LABEL,
                STUCK_VIA_LABEL,
                WAITING_LABEL,
                STUCK_LABEL,
            }
            & now.keys()
        )
        assert now[ASSIGNEE_LABEL] == identity_assignee(BACK_OFFICE_IDENTITY_UUID)
        assert now[HAND_OFF_CHAT_LABEL] == chat_id
        comments = [
            event.payload.get("text")
            for event in tickets.list_events(project_id, ticket.id, limit=100).items
        ]
        assert "Taken over from Builder: this agent's own workers do it now." in comments
        # Taken over twice is refused: it's no longer a hand-off.
        failed, refused = await take_over(ticket)
        assert failed and "Nothing changed" in refused

        # Builder answers the "no longer needed" message later: that isn't a start, so the
        # hand-off isn't written to, flagged or cleared again, and the chat isn't told of it.
        # Its own workers' wait counts from the take-over, so no note comes at once either.
        told = len(delivery.sent)
        _say(conversations, thread_id, "assistant")
        await watch.check_once()
        await watch.check_once()
        texts = [event.payload["text"] for event in _watch_events(tickets, project_id, ticket.id)]
        assert not any("Builder" in text for text in texts[1:]), texts
        assert not {HANDED_OFF_LABEL, HAND_OFF_THREAD_LABEL} & labels().keys()
        assert STUCK_LABEL not in labels()
        assert not any(
            f"T-{ticket.number} " in request.text for _, request in delivery.sent[told:]
        )

        # A failed hand-off is taken over the same way.
        broken = handed("Book the venue", stuck="Builder couldn't start it: model error")
        failed, taken = await _call(
            client, headers, TASK_TOOL_NAME, title="Book the venue", take_over=broken.id
        )
        assert not failed, taken
        assert taken["reply"] == (
            "Builder couldn't start it, so I've taken it back and will tell you who's on it."
        )
        assert STUCK_LABEL not in labels(broken)
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_hand_off_whose_agent_failed_names_the_cause_at_once_and_clears_on_a_start(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    failed = {
        LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
        "omnigent.last_task_error_code": "native_turn_error",
        "omnigent.last_task_error_message": 'API Error: 403 Budget "shared" has reached its limit',
    }

    def hand_off(title: str) -> tuple[Any, Any]:
        thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
        ticket = tickets.create_ticket(
            project_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, project_id),
            labels=[
                {"key": HANDED_OFF_LABEL, "value": "Builder"},
                {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            ],
        )
        _say(conversations, thread.id, "user", stable_id=hand_off_item_id(ticket.id, thread.id))
        return ticket, thread

    def stuck(ticket: Any) -> list[str]:
        stored = tickets.get_ticket(project_id, ticket.id)
        assert stored is not None
        return [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL]

    first, first_thread = hand_off("Draft the release notes")
    conversations.set_labels(first_thread.id, failed)
    clock = [float(first.created_at + HAND_OFF_RETRY_SECONDS)]
    delivery = _RecordingDelivery()
    resumed: list[str] = []

    async def resume_inputs(session_id: str) -> None:
        resumed.append(session_id)

    watch = FailureWatch(
        factory, conversations, delivery, resume_inputs=resume_inputs, clock=lambda: clock[0]
    )
    # Builder's chat failed on its budget: flagged with the cause at once, not sent again.
    await watch.check_once()
    await watch.check_once()
    assert stuck(first) == ["Builder couldn't start it: model error (budget)"]
    assert resumed == []
    assert [target for target, _ in delivery.sent] == [chat.id]
    notice = delivery.sent[0][1].text
    assert notice.startswith(
        f"[System: Hand-off failed]\nBuilder couldn't start T-{first.number}: model error"
    )
    assert "Draft the release notes" in notice
    # A resend meets the same error, so the chat takes it over and says so after.
    assert "whether to" not in notice and f"`take_over` {first.id}" in notice
    assert "no access only Builder has" in notice
    assert "no longer needed" in notice and first_thread.id in notice
    # Work only Builder can do waits for it, and the person hears why.
    assert "waiting until Builder can run again, and why" in notice

    # One already flagged as not started gets the cause once Builder's chat fails.
    second, second_thread = hand_off("Book the venue")
    clock[0] = second.created_at + HAND_OFF_STALL_SECONDS + 1
    await watch.check_once()
    assert stuck(second) == ["Builder hasn't started it after 5 min"]
    conversations.set_labels(second_thread.id, failed)
    await watch.check_once()
    await watch.check_once()
    assert stuck(second) == ["Builder couldn't start it: model error (budget)"]
    assert [event.payload["text"] for event in _watch_events(tickets, project_id, second.id)][
        -2:
    ] == [
        "Flagged Stuck: Builder hasn't started it after 5 min.",
        "Flagged Stuck: Builder couldn't start it: model error (budget).",
    ]
    # The chat hears once per reason: the stall, then its cause.
    assert [target for target, _ in delivery.sent] == [chat.id] * 3
    assert delivery.sent[2][1].text.startswith("[System: Hand-off failed]")

    # Builder runs again and starts it: the flag comes off.
    _say(conversations, first_thread.id, "assistant")
    await watch.check_once()
    assert stuck(first) == []
    assert _watch_events(tickets, project_id, first.id)[-1].payload["text"] == (
        "Builder has started it."
    )


@pytest.mark.asyncio
async def test_a_hand_off_turn_that_ends_without_taking_it_is_flagged_failed_within_a_minute(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A reply that only says it can't take the task is no start: the chat hears why at once."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)

    def hand_off(title: str, reply: str) -> tuple[Any, Any, int]:
        thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
        ticket = tickets.create_ticket(
            project_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, project_id),
            labels=[
                {"key": HANDED_OFF_LABEL, "value": "Builder"},
                {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            ],
        )
        _say(conversations, thread.id, "user", stable_id=hand_off_item_id(ticket.id, thread.id))
        said = MessageData(
            role="assistant", agent="worker", content=[{"type": "output_text", "text": reply}]
        )
        conversations.append(
            thread.id, [NewConversationItem(response_id="turn-1", type="message", data=said)]
        )
        conversations.set_session_live_status(thread.id, "idle")
        replied_at = conversations.list_items(thread.id, limit=1, order="desc").data[0].created_at
        return ticket, thread, int(replied_at)

    def stuck(ticket: Any) -> list[str]:
        stored = tickets.get_ticket(project_id, ticket.id)
        assert stored is not None
        return [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL]

    ticket, thread, replied_at = hand_off(
        "Draft the release notes",
        "\nI couldn't file it yet: the task tools aren't available in this turn.\nNothing filed.",
    )
    clock = [float(replied_at + 30)]
    delivery = _RecordingDelivery()
    resumed: list[str] = []

    async def resume_inputs(session_id: str) -> None:
        resumed.append(session_id)

    watch = FailureWatch(
        factory, conversations, delivery, resume_inputs=resume_inputs, clock=lambda: clock[0]
    )
    hot = (current_workspace_id(), project_id)
    # Its turn ended half a minute ago: not yet, but the project is looked at closely.
    await watch.check_once()
    assert stuck(ticket) == [] and delivery.sent == []
    assert hot in watch._hot
    clock[0] = replied_at + HAND_OFF_DECLINED_SECONDS + 1
    await watch.check_hot_once()
    reason = (
        "Builder couldn't start it: its turn ended without taking it. It said: "
        "\"I couldn't file it yet: the task tools aren't available in this turn.\""
    )
    assert stuck(ticket) == [reason[:200]]
    assert resumed == []
    assert [target for target, _ in delivery.sent] == [chat.id]
    notice = delivery.sent[0][1].text
    assert notice.startswith(
        f"[System: Hand-off failed]\nBuilder couldn't start T-{ticket.number}: "
        "its turn ended without taking it."
    )
    assert f"`take_over` {ticket.id}" in notice
    # Later passes don't say it again.
    await watch.check_once()
    assert len(delivery.sent) == 1 and stuck(ticket) == [reason[:200]]

    # A later turn in the shared thread doesn't change the call or say it again.
    _say(conversations, thread.id, "user")
    _say(conversations, thread.id, "assistant")
    conversations.set_session_live_status(thread.id, "running")
    clock[0] = ticket.created_at + HAND_OFF_STALL_SECONDS + 1
    await watch.check_once()
    assert stuck(ticket) == [reason[:200]] and len(delivery.sent) == 1

    # A turn that answered the chat that handed it off isn't flagged: that chat heard.
    answered, answered_thread, answered_at = hand_off(
        "Book the venue", "I can't book venues; ask someone with the calendar."
    )
    conversations.append(
        chat.id,
        [
            NewConversationItem(
                response_id="peer",
                type="message",
                data=MessageData(
                    role="user",
                    content=[
                        {
                            "type": "input_text",
                            "text": f"[Message from session {answered_thread.id}] I can't.",
                        }
                    ],
                ),
            )
        ],
    )
    clock[0] = answered_at + HAND_OFF_STALL_SECONDS + 1
    watch._hot.clear()
    await watch.check_once()
    assert stuck(answered) == [] and hot not in watch._hot

    # A reply that asks something gets the stall window, not a minute.
    asked, _, asked_at = hand_off(
        "Plan the offsite", "Which week works for the offsite, the 3rd or the 10th?"
    )
    clock[0] = asked_at + HAND_OFF_DECLINED_SECONDS + 1
    await watch.check_once()
    assert stuck(asked) == [] and hot in watch._hot
    clock[0] = asked_at + HAND_OFF_STALL_SECONDS + 1
    await watch.check_once()
    assert stuck(asked) == [
        "Builder couldn't start it: its turn ended without taking it. It said: "
        '"Which week works for the offsite, the 3rd or the 10th?"'
    ]


@pytest.mark.asyncio
async def test_a_queued_hand_off_is_sent_again_within_seconds_and_says_where_it_is(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """The close pass sends a waiting hand-off on, without the full pass reaching its project."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
    tickets = SqlAlchemyProjectTicketStore(db_uri)

    def hand_off(title: str, to_thread: str) -> Any:
        return tickets.create_ticket(
            project_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, project_id),
            labels=[
                {"key": HANDED_OFF_LABEL, "value": "Builder"},
                {"key": "waiting", "value": "on Builder, which does it"},
                {"key": HAND_OFF_THREAD_LABEL, "value": to_thread},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            ],
        )

    # An earlier hand-off Builder is already working on doesn't let the project go.
    earlier_thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
    earlier = hand_off("Fix the login page", earlier_thread.id)
    _say(
        conversations,
        earlier_thread.id,
        "user",
        stable_id=hand_off_item_id(earlier.id, earlier_thread.id),
    )
    _say(conversations, earlier_thread.id, "assistant")
    ticket = hand_off("Draft the release notes", thread.id)
    # Saved in the thread while its runner was gone.
    conversations.append(
        thread.id,
        [
            NewConversationItem(
                type="message",
                response_id=PENDING_INPUT_RESPONSE_ID,
                status="in_progress",
                stable_id=hand_off_item_id(ticket.id, thread.id),
                data=MessageData(role="user", content=[{"type": "input_text", "text": "Do it"}]),
            )
        ],
    )
    clock = [float(ticket.created_at + 1)]
    resumed: list[str] = []

    async def resume_inputs(session_id: str) -> None:
        resumed.append(session_id)

    watch = FailureWatch(
        factory,
        conversations,
        _RecordingDelivery(),
        resume_inputs=resume_inputs,
        clock=lambda: clock[0],
    )
    # The chat that handed it off tells the watch; nothing is due yet.
    hot = (current_workspace_id(), project_id)
    watch.note_hand_off(*hot)
    await watch.check_hot_once()
    assert resumed == [] and hot in watch._hot
    clock[0] = ticket.created_at + HAND_OFF_RETRY_SECONDS
    await watch.check_hot_once()
    await watch.check_hot_once()
    assert resumed == [thread.id, thread.id] and hot in watch._hot
    assert [event.payload["text"] for event in _watch_events(tickets, project_id, ticket.id)] == [
        "Sent again to Builder's thread: the request is queued; its runner is offline."
    ]
    # Once Builder answers, the close pass lets the project go.
    _say(conversations, thread.id, "assistant")
    resumed.clear()
    await watch.check_hot_once()
    assert resumed == [] and hot not in watch._hot


@pytest.mark.asyncio
async def test_own_work_the_person_said_not_to_start_yet_is_neither_started_nor_flagged(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    # Filed an hour ago, so a release now is long after filing.
    import omnigent.factory.ticket_store as ticket_store_module

    filed_at = ticket_store_module.now_epoch() - 3600
    with monkeypatch.context() as aged:
        aged.setattr(ticket_store_module, "now_epoch", lambda: filed_at)
        ticket = tickets.create_ticket(
            project_id,
            title="Write a one-line haiku about tea",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, project_id),
            labels=[
                {"key": TASK_LABEL_KEY, "value": ""},
                {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
                {"key": "waiting", "value": "go"},
            ],
        )
    started: list[tuple[str, str]] = []

    async def reconcile(project_id: str, ticket_id: str) -> None:
        started.append((project_id, ticket_id))

    clock = [float(ticket.created_at + 3600)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
    )
    await watch.check_once()
    await watch.check_once()
    assert started == [] and delivery.sent == []
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert STUCK_LABEL not in [label["key"] for label in stored.labels]

    # The person says go. Its worker gets the usual time to start, counted from then.
    tickets.update_ticket(
        project_id,
        ticket.id,
        actor=EventActor(user_id=ALICE),
        labels=[label for label in stored.labels if label["key"] != "waiting"],
    )
    released = tickets.get_ticket(project_id, ticket.id)
    assert released is not None
    # The reconcile that write wakes makes its first worker, which hasn't written yet.
    _ticket_worker(db_uri, project_id, ticket.id, BACK_OFFICE_IDENTITY_UUID)
    clock[0] = released.updated_at + 61
    await watch.check_once()
    assert started == [(project_id, ticket.id)] and delivery.sent == []
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert STUCK_LABEL not in [label["key"] for label in stored.labels]

    clock[0] = released.updated_at + HAND_OFF_STALL_SECONDS + 1
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    # Past that time it's flagged as usual (this worker has no host to run on).
    assert STUCK_LABEL in [label["key"] for label in stored.labels]


@pytest.mark.asyncio
async def test_own_work_no_worker_starts_is_retried_then_flagged_to_the_chat_and_cleared(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    # As the chat records a task it keeps for its own workers: the back office has it.
    ticket = tickets.create_ticket(
        project_id,
        title="Write the soak test",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )
    started: list[tuple[str, str]] = []

    async def reconcile(project_id: str, ticket_id: str) -> None:
        started.append((project_id, ticket_id))

    clock = [float(ticket.created_at + 30)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
    )
    await watch.check_once()
    assert started == [] and delivery.sent == []

    # A minute on with no worker: its start is tried again, with nothing flagged yet.
    clock[0] = ticket.created_at + 61
    await watch.check_once()
    assert started == [(project_id, ticket.id)]
    assert delivery.sent == [] and _watch_events(tickets, project_id, ticket.id) == []

    # Past the stall window: Stuck, and the chat that recorded it hears once.
    clock[0] = ticket.created_at + HAND_OFF_STALL_SECONDS + 1
    await watch.check_once()
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    stuck = [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL]
    assert stuck == ["Work on it hasn't started after 5 min"]
    assert [target for target, _ in delivery.sent] == [chat.id]
    notice = delivery.sent[0][1].text
    assert notice.startswith(
        f"[System: Task not started after 5 min]\nWork on T-{ticket.number} hasn't started "
    )
    # The note says what the app did; the chat neither asks, does it too, nor files it again.
    assert "Write the soak test" in notice and "The app has tried to start it again." in notice
    assert "ask whether" not in notice and "never record it again" in notice
    assert "don't do it here as well" in notice

    # A worker that only has its kickoff hasn't started.
    worker = _ticket_worker(db_uri, project_id, ticket.id, BACK_OFFICE_IDENTITY_UUID)
    _say(conversations, worker, "user")
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None and STUCK_LABEL in [label["key"] for label in stored.labels]

    # Once it writes, the flag comes off and the chat isn't told again.
    _say(conversations, worker, "assistant")
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert STUCK_LABEL not in [label["key"] for label in stored.labels]
    assert len(delivery.sent) == 1
    assert _watch_events(tickets, project_id, ticket.id)[-1].payload["text"] == (
        "Work on it has started."
    )


@pytest.mark.asyncio
async def test_own_work_waiting_on_its_repo_question_is_not_flagged_unstarted(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Add notes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            {"key": NEEDS_HUMAN_LABEL, "value": NO_REPOSITORY_ASK},
        ],
    )

    async def reconcile(project_id: str, ticket_id: str) -> None:
        return None

    # Long past the stall window, it waits on the person, so it isn't flagged.
    clock = [float(ticket.created_at + 2 * HAND_OFF_STALL_SECONDS)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
    )
    await watch.check_once()
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert STUCK_LABEL not in [label["key"] for label in stored.labels]
    assert delivery.sent == []


@pytest.mark.asyncio
async def test_own_work_whose_worker_started_is_watched_though_its_repo_question_lingers(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Add notes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            {"key": NEEDS_HUMAN_LABEL, "value": NO_REPOSITORY_ASK},
        ],
    )
    # Its worker started from a reply, but never got a host.
    worker = _ticket_worker(db_uri, project_id, ticket.id, BACK_OFFICE_IDENTITY_UUID)
    created = conversations.get_conversation(worker)
    assert created is not None

    async def reconcile(project_id: str, ticket_id: str) -> None:
        return None

    clock = [float(created.created_at + STRANDED_AFTER_SECONDS + 1)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
    )
    await watch.check_once()
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    stuck = [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL]
    assert stuck == ["No host is available to run it"]


@pytest.mark.asyncio
async def test_own_work_taken_over_from_a_hand_off_is_timed_from_the_take_over(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    created_at = int(time.time())
    taken_at = created_at + 2 * HAND_OFF_STALL_SECONDS
    # As a take-over leaves it on a board with no in-progress lane: its own workers', in the
    # first stage, filed well before it was taken over.
    tickets.create_ticket(
        project_id,
        title="Write the soak test",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            {"key": TAKEN_OVER_AT_LABEL, "value": str(taken_at)},
        ],
    )
    started: list[tuple[str, str]] = []

    async def reconcile(project_id: str, ticket_id: str) -> None:
        started.append((project_id, ticket_id))

    clock = [float(taken_at + 30)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
    )
    # Moments after the take-over nothing is retried or flagged, though it was filed long ago.
    await watch.check_once()
    assert started == [] and delivery.sent == []
    # A stall window after the take-over it's flagged as any task of its own.
    clock[0] = taken_at + HAND_OFF_STALL_SECONDS + 1
    await watch.check_once()
    await watch.check_once()
    assert [request.text.split("\n")[0] for _, request in delivery.sent] == [
        "[System: Task not started after 5 min]"
    ]


@pytest.mark.asyncio
async def test_own_work_whose_worker_never_got_a_host_is_flagged_stuck_with_why_early(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Ship the three fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )
    # Its worker exists but never got a host, and no host can take it over.
    worker = _ticket_worker(db_uri, project_id, ticket.id, BACK_OFFICE_IDENTITY_UUID)
    created = conversations.get_conversation(worker)
    assert created is not None and created.host_id is None and created.runner_id is None

    async def reconcile(project_id: str, ticket_id: str) -> None:
        return None

    clock = [float(max(ticket.created_at, created.created_at) + 61)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
    )
    await watch.check_once()
    assert delivery.sent == [] and _watch_events(tickets, project_id, ticket.id) == []

    # Once it's had time to place itself, it reads as stuck with why, before the 5 min.
    clock[0] = created.created_at + STRANDED_AFTER_SECONDS + 1
    assert clock[0] - ticket.created_at < HAND_OFF_STALL_SECONDS
    await watch.check_once()
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    stuck = [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL]
    assert stuck == ["No host is available to run it"]
    assert [target for target, _ in delivery.sent] == [chat.id]
    notice = delivery.sent[0][1].text
    assert f"Work on T-{ticket.number} can't start: no host is available to run it" in notice
    assert "It starts once one of the person's hosts connects." in notice

    # A host takes it and it writes: the flag comes off and the chat isn't told again.
    conversations.set_host_id(worker, uuid.uuid4().hex, workspace="/work")
    _say(conversations, worker, "assistant")
    await watch.check_once()
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert STUCK_LABEL not in [label["key"] for label in stored.labels]
    assert len(delivery.sent) == 1


@pytest.mark.asyncio
async def test_own_work_whose_worker_went_quiet_is_flagged_to_the_chat_and_cleared(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Write the soak test",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )
    # The worker made a couple of calls, then its process died: nothing more is written,
    # and the task never moves on.
    worker = _ticket_worker(db_uri, project_id, ticket.id, BACK_OFFICE_IDENTITY_UUID)
    _say(conversations, worker, "user")
    _say(conversations, worker, "assistant")
    wrote = time.time()

    def stuck() -> list[str]:
        stored = tickets.get_ticket(project_id, ticket.id)
        assert stored is not None
        return [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL]

    clock = [wrote + OWN_WORK_QUIET_SECONDS - 30]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])
    await watch.check_once()
    assert stuck() == [] and delivery.sent == []

    # Quiet past the window: Stuck, and the chat that recorded it hears once.
    clock[0] = wrote + OWN_WORK_QUIET_SECONDS + 30
    await watch.check_once()
    await watch.check_once()
    assert stuck() == ["Work on it stopped 10 min ago"]
    assert [target for target, _ in delivery.sent] == [chat.id]
    notice = delivery.sent[0][1].text
    assert notice.startswith(
        f"[System: Task stopped]\nWork on T-{ticket.number} stopped 10 min ago and the task "
        "hasn't moved, so the task is marked Stuck."
    )
    # The app restarts no quiet worker, so the note says so and how to wake it.
    assert "Write the soak test" in notice and "The app hasn't restarted it." in notice
    assert "already" not in notice and "`omnigent_factory__ticket_comment`" in notice
    assert "ask whether" not in notice and "never record it again" in notice
    assert "don't do it here as well" in notice

    # Once it writes again, the flag comes off and the chat isn't told again.
    _say(conversations, worker, "assistant")
    clock[0] = time.time() + 60
    await watch.check_once()
    assert stuck() == []
    assert len(delivery.sent) == 1
    assert _watch_events(tickets, project_id, ticket.id)[-1].payload["text"] == (
        "Work on it is moving again."
    )

    # A worker that's waiting on the person is quiet by design.
    asked = tickets.create_ticket(
        project_id,
        title="Pick the region",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            {"key": "needs-human", "value": "Which region?"},
        ],
    )
    asking = _ticket_worker(db_uri, project_id, asked.id, BACK_OFFICE_IDENTITY_UUID)
    _say(conversations, asking, "assistant")
    clock[0] = time.time() + OWN_WORK_QUIET_SECONDS + 60
    await watch.check_once()
    flagged = tickets.get_ticket(project_id, asked.id)
    assert flagged is not None and STUCK_LABEL not in [label["key"] for label in flagged.labels]
    assert not any("Pick the region" in request.text for _, request in delivery.sent)

    # Nor is one that filed the work as children: it waits on them.
    routed = tickets.create_ticket(
        project_id,
        title="Route the migration",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )
    child = tickets.create_ticket(
        project_id,
        title="Run the migration",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
    )
    assert tickets.place_child(
        TicketRef(project_id, routed.id),
        TicketRef(project_id, child.id),
        position=None,
        actor=EventActor(user_id=ALICE),
    )
    routing = _ticket_worker(db_uri, project_id, routed.id, BACK_OFFICE_IDENTITY_UUID)
    _say(conversations, routing, "assistant")
    clock[0] = time.time() + OWN_WORK_QUIET_SECONDS + 60
    await watch.check_once()
    placed = tickets.get_ticket(project_id, routed.id)
    assert placed is not None and STUCK_LABEL not in [label["key"] for label in placed.labels]
    assert not any("Route the migration" in request.text for _, request in delivery.sent)


@pytest.mark.asyncio
async def test_the_tasks_list_flags_a_stalled_hand_off_before_the_watch_runs(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Draft the release notes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )
    later = ticket.created_at + HAND_OFF_STALL_SECONDS + 120

    def entry() -> dict[str, Any]:
        with patch("omnigent.factory.global_tasks.now_epoch", return_value=later):
            listed = list_tasks(factory, ALICE, project_id=project_id)["data"]
        return next(entry for entry in listed if entry["id"] == ticket.id)

    # A request that never reached the thread hasn't started either, so it's flagged.
    undelivered = entry()
    assert undelivered["hand_off"]["started"] is False
    assert undelivered["hand_off"]["stalled"] is True and undelivered["stuck"] is True
    _say(conversations, thread.id, "user", stable_id=hand_off_item_id(ticket.id, thread.id))
    stalled = entry()
    assert stalled["hand_off"]["started"] is False and stalled["hand_off"]["stalled"] is True
    assert stalled["hand_off"]["acknowledged"] is False
    assert stalled["stuck"] is True
    assert stalled["stuck_reason"] == "Builder hasn't started it after 7 min"


@pytest.mark.asyncio
async def test_the_tasks_list_reads_a_hand_offs_own_acknowledgement(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(title="Omni", agent_id=IDENTITY_AGENT_ID)
    thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    stage = _first_stage(db_uri, project_id)
    unsent = tickets.create_ticket(
        project_id,
        title="Never sent",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=stage,
        labels=[{"key": HANDED_OFF_LABEL, "value": "Builder"}],
    )
    handed = tickets.create_ticket(
        project_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=stage,
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )
    later = handed.created_at + HAND_OFF_STALL_SECONDS + 120

    def entry(ticket_id: str) -> dict[str, Any]:
        with patch("omnigent.factory.global_tasks.now_epoch", return_value=later):
            listed = list_tasks(factory, ALICE, project_id=project_id)["data"]
        return next(entry for entry in listed if entry["id"] == ticket_id)

    # Not one a chat recorded (an older ticket, or labeled by hand): nothing says it stalled.
    never = entry(unsent.id)
    assert never["hand_off"]["session_id"] is None
    assert never["hand_off"]["started"] is None and never["stuck"] is False

    # The request is in the thread, but the agent's turn on it isn't readable there.
    _say(conversations, thread.id, "user", stable_id=hand_off_item_id(handed.id, thread.id))
    assert entry(handed.id)["stuck"] is True

    # Another session's message, or the person's own words, aren't the agent's answer.
    # Nor is its answer about another task it was handed: they share the thread.
    for text in (
        f"[Message from session {chat.id}]\nfiled as T-9",
        f"Builder said it filed T-{handed.number} as T-9",
        f"[Message from session {thread.id}]\nGot T-{handed.number + 50}: filed as T-4.",
    ):
        conversations.append(
            chat.id,
            [
                NewConversationItem(
                    response_id="turn-2",
                    type="message",
                    data=MessageData(role="user", content=[{"type": "input_text", "text": text}]),
                )
            ],
        )
    assert entry(handed.id)["hand_off"]["acknowledged"] is False

    conversations.append(
        chat.id,
        [
            NewConversationItem(
                response_id="turn-3",
                type="message",
                data=MessageData(
                    role="user",
                    content=[
                        {
                            "type": "input_text",
                            "text": f"[Message from session {thread.id}]\n"
                            f"Got your T-{handed.number}: filed as T-3, and my workers have it.",
                        }
                    ],
                ),
            )
        ],
    )
    # A busy chat afterwards doesn't push the answer out of reach.
    for turn in range(60):
        _say(conversations, chat.id, "assistant")
        conversations.append(
            chat.id,
            [
                NewConversationItem(
                    response_id=f"busy-{turn}",
                    type="message",
                    data=MessageData(
                        role="user", content=[{"type": "input_text", "text": "and then?"}]
                    ),
                )
            ],
        )
    acked = entry(handed.id)
    assert acked["hand_off"]["acknowledged"] is True
    assert acked["hand_off"]["their_task"] == "T-3"
    assert acked["hand_off"]["started"] is True and acked["hand_off"]["stalled"] is False
    assert acked["started"] is True and acked["stuck"] is False


LIMIT_MICROS = 1_000_000


async def _at_limit(client: Any, project_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give *project_id* a $1 limit and report this month's spend as $6.58.

    Only the spend read is stubbed: these tests run no sessions to bill.
    """
    from omnigent.omni_agents import budget as omni_budget

    limited = await client.patch(
        f"/v1/omni-agents/{project_id}",
        json={"monthly_limit_micros": LIMIT_MICROS},
        headers=HEADERS,
    )
    assert limited.status_code == 200, limited.text
    real = omni_budget.month_spent
    monkeypatch.setattr(
        omni_budget,
        "month_spent",
        lambda factory, project, *, now: (
            6_580_000 if project.id == project_id else real(factory, project, now=now)
        ),
    )
    omni_budget.forget(project_id)


def _chat_lines(conversations: SqlAlchemyConversationStore, chat_id: str) -> list[str]:
    items = conversations.list_items(chat_id, limit=100).data
    return [
        item.data.resource["text"]
        for item in items
        if item.type == "resource_event"
        and getattr(item.data, "event_type", None) == "omni.task.outcome_notice"
    ]


@pytest.mark.asyncio
async def test_own_work_held_by_the_spend_limit_is_paused_not_stuck(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri, name="Auto J")
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Auto J", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Write a two-line poem",
        description="",
        actor=EventActor(user_id=ALICE),
        requested_by=ALICE,
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )
    # Flagged by an earlier pass, before the limit was reached.
    tickets.update_ticket(
        project_id,
        ticket.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            *ticket.labels,
            {"key": STUCK_LABEL, "value": "Work on it hasn't started after 5 min"},
        ],
    )
    await _at_limit(client, project_id, monkeypatch)
    started: list[tuple[str, str]] = []

    async def reconcile(project_id: str, ticket_id: str) -> None:
        started.append((project_id, ticket_id))

    clock = [float(ticket.created_at + HAND_OFF_STALL_SECONDS + 240)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
    )
    await watch.check_once()
    await watch.check_once()

    # No worker may start, so none is started again, nothing says "not started", and the
    # earlier flag comes off. The chat that flag prompted hears once that it's paused.
    assert started == []
    assert [request.text.split("\n", 1)[0] for _, request in delivery.sent] == [
        "[System: Task paused]"
    ]
    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert STUCK_LABEL not in [label["key"] for label in stored.labels]
    assert _watch_events(tickets, project_id, ticket.id)[-1].payload["text"] == (
        "Not stuck: paused because Auto J reached its spend limit."
    )
    # The chat gets one line naming the limit and the choices.
    assert _chat_lines(conversations, chat.id) == [
        f"T-{ticket.number} is paused: Auto J reached its $1 monthly limit. "
        "Raise the limit, or it waits until next month."
    ]
    listed = next(
        entry
        for entry in list_tasks(factory, ALICE, project_id=project_id)["data"]
        if entry["id"] == ticket.id
    )
    assert listed["paused"] == "budget" and listed["stuck_reason"] is None


@pytest.mark.asyncio
async def test_work_that_stopped_at_the_spend_limit_is_paused_not_stuck(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The limit holds a running task's turns, so its work goes quiet: that's the pause.
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri, name="Auto J")
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Auto J", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Write a two-line poem",
        description="",
        actor=EventActor(user_id=ALICE),
        requested_by=ALICE,
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            {"key": STUCK_LABEL, "value": own_work_quiet_reason(900)},
        ],
    )
    await _at_limit(client, project_id, monkeypatch)

    async def reconcile(project_id: str, ticket_id: str) -> None:
        return None

    clock = float(ticket.created_at + HAND_OFF_STALL_SECONDS + 240)
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock
    )
    await watch.check_once()
    await watch.check_once()

    stored = tickets.get_ticket(project_id, ticket.id)
    assert stored is not None
    assert STUCK_LABEL not in [label["key"] for label in stored.labels]
    assert len(delivery.sent) == 1
    session, request = delivery.sent[0]
    assert session == chat.id and request.text.startswith("[System: Task paused]\n")
    assert BUDGET_PAUSED_RULE in request.text


@pytest.mark.asyncio
async def test_a_stuck_line_then_the_limit_leaves_both_lines_naming_the_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chat keeps its stuck line and gets one paused line, both naming the task.

    The web settles the earlier line in place from these fields, since a transcript
    item is never rewritten.
    """
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri, name="Auto J")
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Auto J", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Write a two-line poem",
        description="",
        actor=EventActor(user_id=ALICE),
        requested_by=ALICE,
        stage_id=_first_stage(db_uri, project_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
        ],
    )

    async def reconcile(project_id: str, ticket_id: str) -> None:
        return None

    clock = [float(ticket.created_at + HAND_OFF_STALL_SECONDS + 240)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, reconcile=reconcile, clock=lambda: clock[0]
    )
    # Before the limit is reached, a task that never started is flagged Stuck.
    await watch.check_once()
    flagged = tickets.get_ticket(project_id, ticket.id)
    assert flagged is not None and STUCK_LABEL in [label["key"] for label in flagged.labels]

    await _at_limit(client, project_id, monkeypatch)
    await watch.check_once()
    await watch.check_once()

    lines = [
        item.data
        for item in conversations.list_items(chat.id, limit=100).data
        if item.type == "resource_event"
        and getattr(item.data, "event_type", None) == "omni.task.outcome_notice"
    ]
    assert [(line.resource["outcome"], line.resource_id) for line in lines] == [
        ("stuck", ticket.id),
        ("paused", ticket.id),
    ]
    assert lines[0].resource["text"].startswith(f"T-{ticket.number} is stuck")
    assert lines[1].resource["text"] == (
        f"T-{ticket.number} is paused: Auto J reached its $1 monthly limit. "
        "Raise the limit, or it waits until next month."
    )
    assert lines[0].resource_type == lines[1].resource_type == "ticket"
    # Neither note lets the chat do the task as well, so it never spends past the limit on it.
    notes = [(session, request.text) for session, request in delivery.sent]
    assert [session for session, _ in notes] == [chat.id, chat.id]
    assert notes[0][1].startswith("[System: Task not started")
    assert "don't do it here as well" in notes[0][1]
    paused_note = notes[1][1]
    assert paused_note.startswith("[System: Task paused]\n")
    assert f"T-{ticket.number} is no longer stuck" in paused_note
    assert BUDGET_PAUSED_NOTE in paused_note and "take that back" in paused_note
    assert "Write a two-line poem" in paused_note


@pytest.mark.asyncio
async def test_a_hand_off_whose_task_the_spend_limit_holds_is_paused_in_both_chats(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id = _agent_project(db_uri)
    helper_id = _agent_project(db_uri, name="Auto J", builtin=None)
    for agent_id in (omni_id, helper_id):
        activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Auto J", agent_id=IDENTITY_AGENT_ID, project_id=helper_id
    )

    def hand_off(title: str, thread_id: str, requested_by: str) -> Any:
        ticket = tickets.create_ticket(
            omni_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            requested_by=requested_by,
            stage_id=_first_stage(db_uri, omni_id),
            labels=[
                {"key": HANDED_OFF_LABEL, "value": "Auto J"},
                {"key": "waiting", "value": "on Auto J, which does it"},
                {"key": HAND_OFF_THREAD_LABEL, "value": thread_id},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            ],
        )
        _say(conversations, thread_id, "user", stable_id=hand_off_item_id(ticket.id, thread_id))
        return ticket

    # Handed off by someone who can't change Auto J's limit, so the line leaves it out.
    ticket = hand_off("Write a two-line poem", thread.id, "bob@example.com")
    # Auto J's chat answers at its limit; until it files the task, nothing is paused.
    _say(conversations, thread.id, "assistant")
    await _at_limit(client, helper_id, monkeypatch)
    clock = [float(ticket.created_at + HAND_OFF_STALL_SECONDS + 240)]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])
    await watch.check_once()
    assert _chat_lines(conversations, chat.id) == []

    # Auto J's chat files it for its own workers, which the limit holds.
    filed = tickets.create_ticket(
        helper_id,
        title="Write a two-line poem",
        description="",
        actor=EventActor(user_id=ALICE),
        requested_by=ALICE,
        stage_id=_first_stage(db_uri, helper_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": thread.id},
        ],
    )
    clock[0] = filed.created_at + HAND_OFF_STALL_SECONDS + 240
    await watch.check_once()
    await watch.check_once()

    for board, task in ((omni_id, ticket), (helper_id, filed)):
        stored = tickets.get_ticket(board, task.id)
        assert stored is not None
        assert STUCK_LABEL not in [label["key"] for label in stored.labels]
    assert delivery.sent == []
    assert _chat_lines(conversations, chat.id) == [
        f"T-{ticket.number} is paused: Auto J reached its monthly spend limit. "
        "A Manager can raise the limit, or it waits until next month."
    ]
    assert _chat_lines(conversations, thread.id) == [
        f"T-{filed.number} is paused: Auto J reached its $1 monthly limit. "
        "Raise the limit, or it waits until next month."
    ]

    # One its agent acknowledged as a task of its own that's done isn't held by the limit.
    project = SqlAlchemyProjectStore(db_uri).get(helper_id, user_id=ALICE)
    assert project is not None
    for _ in range(3):
        # Numbers apart from the handing board's, which the acknowledgement also quotes.
        tickets.create_ticket(
            helper_id,
            title="Earlier work",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=project_stages(factory_settings(project.config)).end_stages[0].id,
        )
    finished = tickets.create_ticket(
        helper_id,
        title="Summarize the notes",
        description="",
        actor=EventActor(user_id=ALICE),
        requested_by=ALICE,
        stage_id=project_stages(factory_settings(project.config)).end_stages[0].id,
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": HAND_OFF_CHAT_LABEL, "value": thread.id},
        ],
    )
    summary = hand_off("Summarize the notes", thread.id, ALICE)
    conversations.append(
        chat.id,
        [
            NewConversationItem(
                response_id="ack",
                type="message",
                data=MessageData(
                    role="user",
                    content=[
                        {
                            "type": "input_text",
                            "text": f"[Message from session {thread.id}]\nFiled "
                            f"T-{summary.number} as T-{finished.number}; it's done.",
                        }
                    ],
                ),
            )
        ],
    )
    clock[0] = summary.created_at + HAND_OFF_STALL_SECONDS + 240
    await watch.check_once()
    assert len(_chat_lines(conversations, chat.id)) == 1

    # A hand-off whose thread never answers is still a stall, limit or not.
    silent = conversations.create_conversation(
        title="Auto J", agent_id=IDENTITY_AGENT_ID, project_id=helper_id
    )
    unanswered = hand_off("Draft the release notes", silent.id, ALICE)
    clock[0] = unanswered.created_at + HAND_OFF_STALL_SECONDS + 240
    await watch.check_once()
    stored = tickets.get_ticket(omni_id, unanswered.id)
    assert stored is not None
    assert [label["value"] for label in stored.labels if label["key"] == STUCK_LABEL] == [
        "Auto J hasn't started it after 9 min"
    ]


@pytest.mark.parametrize(
    ("reply", "number", "theirs"),
    [
        ("Got T-5. Filed it as my T-3 and I'm on it.", 5, 3),
        ("Got T-7, filed as T-2.", 7, 2),
        # One answer for several hand-offs: each request pairs with its own line or clause.
        ("Filed:\n- T-55 → T-12\n- T-56 → T-13\n- T-57 → T-14", 56, 13),
        ("T-58 as T-15; T-59 as T-22.", 59, 22),
        ("Your T-60 is my T-30 · your T-61 is my T-31", 61, 31),
        # No clear pair: no number, rather than another task's.
        ("Got T-55, T-56: filed as T-12 and T-13.", 55, None),
        ("Got T-7.", 7, None),
        # The chat's other requests in the same batch are never the agent's numbers.
        ("Thanks for T-55 and T-56! Working on them now.", 55, None),
        ("Got T-55 and T-56, filed both as T-12.", 55, None),
        ("Got T-55 and T-56.\n- T-55 → T-12\n- T-56 → T-13", 55, 12),
        ("Got T-55 and T-56.\nT-55 → T-12", 56, None),
    ],
)
def test_a_reply_names_each_hand_offs_own_number(reply: str, number: int, theirs: Any) -> None:
    assert _their_number(reply, number, {55, 56, 57, 58, 59, 60, 61}) == theirs


#: A worker's turn that the model gateway refused at its budget, as the runner records it.
_BUDGET_FAILURE = {
    LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
    "omnigent.last_task_error_code": "native_turn_error",
    "omnigent.last_task_error_message": 'API Error: 403 Budget "shared" has reached its limit',
}


def _outcome_lines(conversations: SqlAlchemyConversationStore, chat_id: str) -> list[str]:
    items = conversations.list_items(chat_id, limit=100).data
    return [
        item.data.resource["text"]
        for item in items
        if getattr(item.data, "event_type", None) == TASK_OUTCOME_EVENT_TYPE
    ]


def _relay(factory: Any, project_id: str, ticket_id: str, seen: set[str]) -> None:
    """Hand the watch's new ticket events to the chat lines, as the board's notifier does."""
    project = factory.project(project_id, refresh_gate=False)
    for event in factory.tickets.list_events(project_id, ticket_id, limit=100).items:
        if event.id not in seen:
            seen.add(event.id)
            post_outcome(factory, project, event)


@pytest.mark.asyncio
async def test_a_failed_sub_task_worker_flags_it_and_its_task_but_leaves_the_hand_off(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id = _agent_project(db_uri)
    builder_id = _agent_project(db_uri, name="Builder", builtin=None)
    for project_id in (omni_id, builder_id):
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text

    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    omni_chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    # Omni handed the job to Builder, which took it up and filed it as its own task.
    handed = tickets.create_ticket(
        omni_id,
        title="Upgrade the parser",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": "waiting", "value": "on Builder, which does it"},
            {"key": HAND_OFF_CHAT_LABEL, "value": omni_chat.id},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )
    _say(conversations, thread.id, "user", stable_id=hand_off_item_id(handed.id, thread.id))
    _say(conversations, thread.id, "assistant")
    project = SqlAlchemyProjectStore(db_uri).get(builder_id, user_id=ALICE)
    assert project is not None
    building = project_stages(factory_settings(project.config)).stages[1].id
    # Builder's board has its own numbering: its task's number isn't the hand-off's.
    tickets.create_ticket(
        builder_id,
        title="Earlier work",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=project_stages(factory_settings(project.config)).stages[-1].id,
    )
    task = tickets.create_ticket(
        builder_id,
        title="Upgrade the parser",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building,
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": thread.id},
        ],
    )
    conversations.append(
        omni_chat.id,
        [
            NewConversationItem(
                response_id="peer",
                type="message",
                data=MessageData(
                    role="user",
                    content=[
                        {
                            "type": "input_text",
                            "text": f"[Message from session {thread.id}]\nGot "
                            f"T-{handed.number}, filed as T-{task.number}.",
                        }
                    ],
                ),
            )
        ],
    )
    # Its back office split the work out, and the Engineer's turn hit the model budget.
    office = _ticket_worker(db_uri, builder_id, task.id, BACK_OFFICE_IDENTITY_UUID)
    _say(conversations, office, "assistant")
    engineer = SqlAlchemyProjectIdentityStore(db_uri).create_identity(
        builder_id, actor_user_id=ALICE, name="Engineer", agent_id=IDENTITY_AGENT_ID
    )
    roles = project_roles(factory.identities, project)
    assert roles.router is not None
    _role_session(db_uri, builder_id, roles.router)
    sub_task = tickets.create_ticket(
        builder_id,
        title="Bump the parser pin",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building,
        labels=[{"key": "assignee", "value": identity_assignee(engineer.id)}],
    )
    assert tickets.place_child(
        TicketRef(builder_id, task.id),
        TicketRef(builder_id, sub_task.id),
        position=None,
        actor=EventActor(user_id=ALICE),
    )
    worker = _ticket_worker(db_uri, builder_id, sub_task.id, engineer.id)
    conversations.set_labels(worker, _BUDGET_FAILURE)

    def stuck(project_id: str, ticket_id: str) -> str | None:
        stored = tickets.get_ticket(project_id, ticket_id)
        assert stored is not None
        return next(
            (label["value"] for label in stored.labels if label["key"] == STUCK_LABEL), None
        )

    clock = [time.time() + 120]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])
    seen: set[str] = set()
    for _ in range(3):
        await watch.check_once()
        for project_id, ticket_id in (
            (builder_id, sub_task.id),
            (builder_id, task.id),
            (omni_id, handed.id),
        ):
            _relay(factory, project_id, ticket_id, seen)

    # The failure is named at once: a restart would only meet the same budget.
    assert stuck(builder_id, sub_task.id) == "Work on it stopped: model error (budget)"
    assert delivery.sent == []
    reference = f"T-{sub_task.number}"
    assert stuck(builder_id, task.id) == f"Work on {reference} stopped: model error (budget)"
    # Builder's own stuck work is its coordinator's to handle: Omni's hand-off isn't
    # flagged and Omni's chat isn't told.
    assert stuck(omni_id, handed.id) is None
    assert _outcome_lines(conversations, thread.id) == [
        f"{reference} (part of T-{task.number}) is stuck: Work on it stopped: model error "
        "(budget)."
    ]
    assert _outcome_lines(conversations, omni_chat.id) == []

    # A person fixes the budget and clears the flag: the worker gets a restart, not a
    # second flag for the error it already showed, and the task and hand-off clear.
    stored = tickets.get_ticket(builder_id, sub_task.id)
    assert stored is not None
    tickets.update_ticket(
        builder_id,
        sub_task.id,
        labels=[
            label for label in stored.labels if label["key"] not in (STUCK_LABEL, "needs-human")
        ],
        actor=EventActor(user_id=ALICE),
    )
    for _ in range(3):
        await watch.check_once()
    assert stuck(builder_id, sub_task.id) is None
    assert len(delivery.sent) == 1 and "try 1 of" in delivery.sent[0][1].text
    assert stuck(builder_id, task.id) is None
    assert stuck(omni_id, handed.id) is None
    assert _watch_events(tickets, builder_id, task.id)[-1].payload["text"] == (
        "Its sub-tasks are moving again."
    )

    # Still failing after that restart, it's named again rather than restarted twice more.
    clock[0] += RESTART_COOLDOWN_S + 1
    await watch.check_once()
    assert stuck(builder_id, sub_task.id) == "Work on it stopped: model error (budget)"
    assert len(delivery.sent) == 1
    for _ in range(2):
        await watch.check_once()
    assert stuck(builder_id, task.id) == f"Work on {reference} stopped: model error (budget)"
    assert stuck(omni_id, handed.id) is None

    # Someone finishes the sub-task by hand without clearing its flag: closed work isn't
    # stuck, so its task and the hand-off clear.
    assert tickets.update_ticket(
        builder_id,
        sub_task.id,
        stage_id=project_stages(factory_settings(project.config)).stages[-1].id,
        actor=EventActor(user_id=ALICE),
    )
    assert stuck(builder_id, sub_task.id) is not None
    for _ in range(2):
        await watch.check_once()
    assert stuck(builder_id, task.id) is None
    assert stuck(omni_id, handed.id) is None


@pytest.mark.asyncio
async def test_a_retry_reply_to_a_budget_stop_restarts_the_work_on_the_model_it_fell_back_from(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    from omnigent.omni_agents.launch_defaults import (
        BUDGET_FALLBACK_LABEL_KEY,
        BUDGET_FALLBACK_TARGET_LABEL_KEY,
    )

    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    # The fallback moved the worker off its default, and the fallback's budget ran out too.
    ctx.conversations.update_conversation_with_changes(
        ctx.worker,
        model_override="claude-opus-5-6",
        label_updates={
            **_BUDGET_FAILURE,
            BUDGET_FALLBACK_LABEL_KEY: "claude-opus-5-5",
            BUDGET_FALLBACK_TARGET_LABEL_KEY: "claude-opus-5-6",
        },
    )
    clock = [time.time() + 120]
    delivery = _RecordingDelivery()
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery, clock=lambda: clock[0])

    def label(key: str) -> str | None:
        stored = ctx.tickets.get_ticket(ctx.project_id, ctx.ticket.id)
        assert stored is not None
        return label_value(stored, key)

    async def reply(text: str) -> None:
        answered = await ctx.client.post(
            f"/v1/projects/{ctx.project_id}/tickets/{ctx.ticket.id}/comments",
            json={"text": text},
            headers=HEADERS,
        )
        assert answered.status_code == 200, answered.text

    await watch.check_once()
    assert label(STUCK_LABEL) == "Work on it stopped: model error (budget)"
    reference = f"T-{ctx.ticket.number}"
    # The person answers in words; there's no label to remove.
    assert label("needs-human") == (
        f'Work on {reference} stopped: model error (budget). Once that\'s fixed, reply "retry" '
        "here and it starts again."
    )

    # Telling it to wait isn't a go-ahead.
    await reply("Don't retry yet, the budget resets tonight.")
    await watch.check_once()
    assert label(STUCK_LABEL) is not None
    assert delivery.sent == []

    await reply("The model budget is back now, please retry.")
    await watch.check_once()
    # The ask is answered, but the task reads Stuck until its worker runs again.
    assert label(STUCK_LABEL) == "Retrying, not running yet: model error (budget)"
    assert label("needs-human") is None
    assert "Trying it again, as asked." in _ticket_texts(ctx)
    session = ctx.conversations.get_conversation(ctx.worker)
    assert session is not None
    # Back on the model whose budget is back; a refusal there may fall back again.
    assert session.model_override == "claude-opus-5-5"
    assert BUDGET_FALLBACK_LABEL_KEY not in session.labels
    await watch.check_once()
    # One restart, not a second flag for the error it already showed.
    assert len(delivery.sent) == 1 and "try 1 of" in delivery.sent[0][1].text
    await watch.check_once()
    assert label(STUCK_LABEL) == "Retrying, not running yet: model error (budget)"

    # Up again, and a person comments: still no turn, so still Stuck.
    for key in _BUDGET_FAILURE:
        ctx.conversations.delete_label(ctx.worker, key)
    await reply("Thanks, keep me posted.")
    await watch.check_once()
    assert label(STUCK_LABEL) == "Retrying, not running yet: model error (budget)"

    # The restarted worker takes a turn: only now is it not stuck.
    clock[0] += 1
    _say(ctx.conversations, ctx.worker, "assistant")
    await watch.check_once()
    assert label(STUCK_LABEL) is None
    assert "Not stuck: the worker is running again." in _ticket_texts(ctx)

    # Nothing is left to retry, and the earlier reply doesn't retry a later stop.
    assert not await watch.retry_stopped_work(
        SqlAlchemyProjectStore(db_uri).get(ctx.project_id, user_id=ALICE), ctx.ticket
    )
    ctx.conversations.set_labels(ctx.worker, _BUDGET_FAILURE)
    clock[0] += RESTART_COOLDOWN_S + 1
    await watch.check_once()
    assert label(STUCK_LABEL) == "Work on it stopped: model error (budget)"
    await watch.check_once()
    assert label(STUCK_LABEL) is not None and len(delivery.sent) == 1


@pytest.mark.asyncio
async def test_a_retried_worker_that_fails_again_is_flagged_and_asked_about_afresh(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    ctx.conversations.update_conversation_with_changes(
        ctx.worker, model_override="claude-opus-5-5", label_updates=_BUDGET_FAILURE
    )
    clock = [time.time() + 120]
    delivery = _RecordingDelivery()
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery, clock=lambda: clock[0])

    def label(key: str) -> str | None:
        stored = ctx.tickets.get_ticket(ctx.project_id, ctx.ticket.id)
        assert stored is not None
        return label_value(stored, key)

    await watch.check_once()
    answered = await ctx.client.post(
        f"/v1/projects/{ctx.project_id}/tickets/{ctx.ticket.id}/comments",
        json={"text": "Please retry."},
        headers=HEADERS,
    )
    assert answered.status_code == 200, answered.text
    await watch.check_once()
    await watch.check_once()
    assert len(delivery.sent) == 1
    # Restarted but not running: Stuck stays, with the reason.
    assert label(STUCK_LABEL) == "Retrying, not running yet: model error (budget)"

    # The restart met the same error: flagged again, with a new ask.
    clock[0] += RESTART_COOLDOWN_S + 1
    await watch.check_once()
    assert label(STUCK_LABEL) == "Work on it stopped: model error (budget)"
    assert label("needs-human") is not None and 'reply "retry"' in label("needs-human")
    assert len(delivery.sent) == 1


@pytest.mark.asyncio
async def test_a_retry_keeps_a_model_the_person_picked_after_the_fallback(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    from omnigent.omni_agents.launch_defaults import (
        BUDGET_FALLBACK_LABEL_KEY,
        BUDGET_FALLBACK_TARGET_LABEL_KEY,
        undo_budget_fallback,
    )

    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    ctx.conversations.update_conversation_with_changes(
        ctx.worker,
        model_override="claude-sonnet-5-5",
        label_updates={
            BUDGET_FALLBACK_LABEL_KEY: "claude-opus-5-5",
            BUDGET_FALLBACK_TARGET_LABEL_KEY: "claude-opus-5-6",
        },
    )
    assert undo_budget_fallback(ctx.conversations, ctx.worker) is None
    session = ctx.conversations.get_conversation(ctx.worker)
    assert session is not None
    assert session.model_override == "claude-sonnet-5-5"
    # The fallback is spent either way, so a later refusal may fall back again.
    assert BUDGET_FALLBACK_LABEL_KEY not in session.labels
    assert BUDGET_FALLBACK_TARGET_LABEL_KEY not in session.labels


@pytest.mark.asyncio
async def test_a_retry_moves_a_worker_still_pinned_to_the_spent_model_back(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    from omnigent.omni_agents.launch_defaults import (
        BUDGET_FALLBACK_LABEL_KEY,
        BUDGET_MOVED_FROM_LABEL_KEY,
        BUDGET_MOVED_MODEL_LABEL_KEY,
        BUDGET_SPENT_MODEL_LABEL_KEY,
    )

    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    # A fallback from before its target was recorded; the last refusal named the model it's on.
    ctx.conversations.update_conversation_with_changes(
        ctx.worker,
        model_override="claude-opus-5-6",
        label_updates={
            **_BUDGET_FAILURE,
            BUDGET_FALLBACK_LABEL_KEY: "claude-opus-5-5",
            BUDGET_MOVED_FROM_LABEL_KEY: "claude-opus-5-5",
            BUDGET_SPENT_MODEL_LABEL_KEY: "claude-opus-5-6",
        },
    )
    delivery = _RecordingDelivery()
    clock = [time.time() + 120]
    watch = FailureWatch(ctx.factory, ctx.conversations, delivery, clock=lambda: clock[0])
    await watch.check_once()
    answered = await ctx.client.post(
        f"/v1/projects/{ctx.project_id}/tickets/{ctx.ticket.id}/comments",
        json={"text": "The budget is back, please retry."},
        headers=HEADERS,
    )
    assert answered.status_code == 200, answered.text
    await watch.check_once()
    session = ctx.conversations.get_conversation(ctx.worker)
    assert session is not None
    assert session.model_override == "claude-opus-5-5"
    assert session.labels[BUDGET_MOVED_MODEL_LABEL_KEY] == "claude-opus-5-5"
    assert BUDGET_FALLBACK_LABEL_KEY not in session.labels
    await watch.check_once()
    assert len(delivery.sent) == 1 and "try 1 of" in delivery.sent[0][1].text


@pytest.mark.asyncio
async def test_a_restart_moves_a_worker_pinned_to_a_model_out_of_budget_first(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    # Pinned by hand, with no fallback to undo.
    ctx.conversations.update_conversation_with_changes(
        ctx.worker, model_override="claude-opus-5-6", label_updates=_BUDGET_FAILURE
    )
    repinned: list[tuple[str, int]] = []

    async def repin(session_id: str) -> str:
        repinned.append((session_id, len(delivery.sent)))
        ctx.conversations.update_conversation_with_changes(
            session_id, model_override="claude-opus-5-5"
        )
        return "claude-opus-5-5"

    delivery = _RecordingDelivery()
    clock = [time.time() + 120]
    watch = FailureWatch(
        ctx.factory,
        ctx.conversations,
        delivery,
        repin_budget_stopped=repin,
        clock=lambda: clock[0],
    )
    await watch.check_once()
    answered = await ctx.client.post(
        f"/v1/projects/{ctx.project_id}/tickets/{ctx.ticket.id}/comments",
        json={"text": "Retry please."},
        headers=HEADERS,
    )
    assert answered.status_code == 200, answered.text
    await watch.check_once()
    await watch.check_once()
    # Moved on the retry, and again before the restart was sent, never after it.
    assert repinned and all(sent == 0 for _, sent in repinned)
    assert {session_id for session_id, _ in repinned} == {ctx.worker}
    assert len(delivery.sent) == 1
    session = ctx.conversations.get_conversation(ctx.worker)
    assert session is not None and session.model_override == "claude-opus-5-5"


def test_a_native_threads_taken_request_reads_as_taken_and_its_reply_as_started(
    db_uri: str,
) -> None:
    """A native thread's transcript takes the saved request under another id; a cancelled
    one leaves only its receipt and never reads as taken or started."""
    from omnigent.entities.conversation import StartupInputOptions
    from omnigent.omni_agents.hand_off_delivery import delivery_state
    from omnigent.omni_agents.hand_offs import hand_off_started
    from omnigent.planes.guards import CONVERSATION_READS

    conversations = SqlAlchemyConversationStore(db_uri)

    def save(thread_id: str, ticket_id: str) -> str:
        [saved] = conversations.append(
            thread_id,
            [
                NewConversationItem(
                    type="message",
                    response_id=PENDING_INPUT_RESPONSE_ID,
                    status="in_progress",
                    stable_id=hand_off_item_id(ticket_id, thread_id),
                    data=MessageData(
                        role="user",
                        content=[{"type": "input_text", "text": "Do it"}],
                        startup_options=StartupInputOptions(factory_delivery=True),
                    ),
                )
            ],
        )
        return saved.id

    def state(thread_id: str, ticket_id: str) -> tuple[str, bool | None]:
        return (
            delivery_state(conversations, ticket_id, thread_id),
            hand_off_started(conversations, ticket_id, thread_id),
        )

    thread = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
    ticket_id = "c" * 32
    assert state(thread.id, ticket_id) == ("the request isn't in its thread", False)
    pending_id = save(thread.id, ticket_id)
    # The transcript's echo replaces the saved request under its own id.
    conversations.append(
        thread.id,
        [
            NewConversationItem(
                type="message",
                response_id="turn-1",
                replaces_pending_id=pending_id,
                data=MessageData(role="user", content=[{"type": "input_text", "text": "Do it"}]),
            )
        ],
    )
    assert conversations.get_item(thread.id, pending_id) is None
    assert state(thread.id, ticket_id) == ("its thread took the request", False)
    _say(conversations, thread.id, "assistant")
    assert state(thread.id, ticket_id) == ("its thread took the request", True)

    # Two requests saved together; the thread takes the second, then the first is
    # cancelled while queued. Its receipt stays, but nothing took it, so the reply to
    # the other request isn't its start.
    other = conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
    save(other.id, ticket_id)
    taken_id = save(other.id, "d" * 32)
    conversations.append(
        other.id,
        [
            NewConversationItem(
                type="message",
                response_id="turn-1",
                replaces_pending_id=taken_id,
                data=MessageData(role="user", content=[{"type": "input_text", "text": "Do it"}]),
            )
        ],
    )
    conversations.settle_pending_inputs(other.id, cancel=True)
    _say(conversations, other.id, "assistant")
    assert state(other.id, ticket_id) == (
        "the request was saved, but it's no longer queued in its thread",
        False,
    )
    assert state(other.id, "d" * 32) == ("its thread took the request", True)
    # The project plane allows the read; a guarded store denies unlisted methods.
    assert "factory_delivery_echo" in CONVERSATION_READS


def test_an_echo_bucket_keeps_its_newest_entries_within_one_label() -> None:
    """Echo records stay inside the receipt range and one label, so reads stay bounded."""
    from omnigent.db.db_models import LABEL_VALUE_MAX_LEN
    from omnigent.stores.factory_delivery import (
        RECEIPT_LABEL_PREFIX,
        RECEIPT_LABEL_PREFIX_END,
        echo_label,
        find_echo,
        record_echo,
    )

    assert RECEIPT_LABEL_PREFIX <= echo_label("x") < RECEIPT_LABEL_PREFIX_END
    value = None
    for index in range(10):
        value = record_echo(value, f"saved-{index}", f"{index:032x}")
        assert value is not None and len(value) <= LABEL_VALUE_MAX_LEN
    assert find_echo(value, "saved-9") == f"{9:032x}"
    assert find_echo(value, "saved-4") == f"{4:032x}"
    assert find_echo(value, "saved-3") is None
    assert record_echo(value, "saved-10", "not-an-item-id") is None


class _RoleStarts:
    """Stands in for the identity start: records each start, and a start with ``fail`` raises.

    A start makes a fresh active session for the role, as the real start does.
    """

    def __init__(self, db_uri: str) -> None:
        self._db_uri = db_uri
        self.calls: list[str] = []
        self.started: list[str] = []
        self.replacing: list[str] = []
        self.fail = False
        self.no_host = False

    async def __call__(
        self, project: Any, identity_id: str, *, replacing: str | None = None
    ) -> str | None:
        self.calls.append(identity_id)
        if replacing is not None:
            self.replacing.append(replacing)
        if self.no_host:
            raise NoConnectedHostForRole(identity_id)
        if self.fail:
            raise RuntimeError("no host is available")
        session = _role_session(self._db_uri, project.id, identity_id, placed=True)
        self.started.append(session)
        return session


async def _board_with_work(client_for: Any, db_uri: str) -> Any:  # noqa: F811
    """An active agent board with a healthy coordinator, back office and one in-flight task."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    builder = SqlAlchemyProjectIdentityStore(db_uri).create_identity(
        project_id, actor_user_id=ALICE, name="Builder", agent_id=IDENTITY_AGENT_ID
    )
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    roles = project_roles(factory.identities, project)
    assert roles.router is not None
    coordinator = _role_session(db_uri, project_id, roles.router, placed=True)
    back_office = _role_session(db_uri, project_id, BACK_OFFICE_IDENTITY_UUID, placed=True)
    building = project_stages(factory_settings(project.config)).stages[1]
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        project_id,
        title="Draft the release notes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)
    return SimpleNamespace(
        app=client._transport.app,
        factory=factory,
        project_id=project_id,
        roles=roles,
        conversations=SqlAlchemyConversationStore(db_uri),
        tickets=tickets,
        ticket=ticket,
        worker=worker,
        coordinator=coordinator,
        back_office=back_office,
        builder=builder.id,
    )


@pytest.mark.asyncio
async def test_a_board_coordinator_that_lost_its_runner_is_revived_once_on_the_timer(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(
        board.coordinator, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "disconnected"}
    )
    starts = _RoleStarts(db_uri)
    delivery = _RecordingDelivery()
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    # No ticket was written: the timer alone notices the coordinator is down and replaces it.
    await watch.check_once()
    assert starts.calls == [board.roles.router]
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["revive"]
    assert lines[0].payload["text"] == "The coordinator wasn't running, so it was started again."
    revived = lines[0].payload[MARKER_KEY]["session_id"]
    assert [target for target, _ in delivery.sent] == [revived]

    # Within the cooldown another pass does nothing, not even a second line.
    await watch.check_once()
    assert len(starts.calls) == 1
    assert len(_watch_events(board.tickets, board.project_id, board.ticket.id)) == 1

    # Once the cooldown has passed and the new coordinator is up, it's left alone.
    clock[0] += RESTART_COOLDOWN_S + 1
    await watch.check_once()
    assert len(starts.calls) == 1


@pytest.mark.asyncio
async def test_a_back_office_still_at_work_mid_turn_is_left_alone_and_one_gone_quiet_is_revived(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    # Its connection dropped mid-turn, but it wrote in its own session just before.
    _say(board.conversations, board.back_office, "assistant")
    board.conversations.set_labels(
        board.back_office, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "disconnected"}
    )
    starts = _RoleStarts(db_uri)
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: clock[0],
    )

    await watch.check_once()
    assert starts.calls == []
    assert _watch_events(board.tickets, board.project_id, board.ticket.id) == []

    # Quiet past the window, it's down: started again once.
    clock[0] += BOARD_BUSY_WITHIN_S + 1
    await watch.check_once()
    assert starts.calls == [BACK_OFFICE_IDENTITY_UUID]
    clock[0] += 1
    await watch.check_once()
    assert len(starts.calls) == 1
    assert len(_watch_events(board.tickets, board.project_id, board.ticket.id)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["pointer", "to a hostless start"])
async def test_a_back_office_that_lost_its_role_gets_its_running_session_back_not_a_new_one(
    client_for: Any,  # noqa: F811
    db_uri: str,
    lost: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    running = board.back_office
    board.conversations.set_host_id(running, uuid.uuid4().hex, workspace="/work")
    _say(board.conversations, running, "assistant")
    # The owner's own sessions, as a role's start files them.
    permissions.grant(ALICE, running, LEVEL_OWNER)
    hostless = None
    if lost == "pointer":
        assert identities.set_active_session(board.project_id, BACK_OFFICE_IDENTITY_UUID, None)
    else:
        hostless = _role_session(db_uri, board.project_id, BACK_OFFICE_IDENTITY_UUID)
        permissions.grant(ALICE, hostless, LEVEL_OWNER)
    # A ticket's worker for the role, newer and on a host, is still not the role's session.
    worker = _ticket_worker(db_uri, board.project_id, board.ticket.id, BACK_OFFICE_IDENTITY_UUID)
    board.conversations.set_host_id(worker, uuid.uuid4().hex, workspace="/work")
    starts = _RoleStarts(db_uri)
    # Past the time a start has to bind its host, so the hostless one isn't still starting.
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: time.time() + IDENTITY_START_TIMEOUT_SECONDS + 1,
    )

    await watch.check_once()
    # One back office, the one that can run; nothing new was started and nothing said.
    assert starts.calls == []
    role = identities.get_identity(board.project_id, BACK_OFFICE_IDENTITY_UUID)
    assert role is not None and role.active_session_id == running
    assert _watch_events(board.tickets, board.project_id, board.ticket.id) == []
    if hostless is not None:
        retired = board.conversations.get_conversation(hostless)
        assert retired is not None and retired.archived


@pytest.mark.asyncio
async def test_a_fresh_start_keeps_the_role_and_a_quiet_session_with_a_host_does_not_get_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    sibling = board.back_office
    board.conversations.set_host_id(sibling, uuid.uuid4().hex, workspace="/work")
    _say(board.conversations, sibling, "assistant")
    permissions.grant(ALICE, sibling, LEVEL_OWNER)
    starting = _role_session(db_uri, board.project_id, BACK_OFFICE_IDENTITY_UUID)
    permissions.grant(ALICE, starting, LEVEL_OWNER)
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=_RoleStarts(db_uri),
        clock=time.time,
    )

    # A start still binding its host keeps the role, even beside a sibling at work.
    await watch.check_once()
    role = identities.get_identity(board.project_id, BACK_OFFICE_IDENTITY_UUID)
    assert role is not None and role.active_session_id == starting
    kept = board.conversations.get_conversation(starting)
    assert kept is not None and not kept.archived

    # Once the sibling has gone quiet, a host alone doesn't give it the role. The start
    # that never got a host is replaced by a fresh one instead.
    starts = _RoleStarts(db_uri)
    late = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: time.time() + BOARD_BUSY_WITHIN_S + 1,
    )
    await late.check_once()
    role = identities.get_identity(board.project_id, BACK_OFFICE_IDENTITY_UUID)
    assert starts.replacing == [starting]
    assert role is not None and role.active_session_id == starts.started[0] != sibling


@pytest.mark.asyncio
async def test_an_agent_coordinator_is_revived_for_a_task_it_has_not_started_yet(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(board.project_id, user_id=ALICE)
    assert project is not None
    first = project_stages(factory_settings(project.config)).stages[0]
    board.tickets.update_ticket(
        board.project_id, board.ticket.id, actor=EventActor(user_id=ALICE), stage_id=first.id
    )
    board.conversations.set_labels(
        board.coordinator, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "disconnected"}
    )
    starts = _RoleStarts(db_uri)
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=time.time,
    )

    # Only the router starts a new task, so a board with nothing past its first stage still
    # gets its router back.
    await watch.check_once()
    assert starts.calls == [board.roles.router]


@pytest.mark.asyncio
async def test_a_board_back_office_that_is_archived_is_started_again_on_the_timer(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    assert board.conversations.archive_conversation_if_project(
        board.back_office, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: time.time(),
    )

    await watch.check_once()
    # An archived session isn't replaced: the back office is simply started.
    assert starts.calls == [BACK_OFFICE_IDENTITY_UUID]
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert [event.payload["text"] for event in lines] == [
        "The back office wasn't running, so it was started again."
    ]
    await watch.check_once()
    assert len(starts.calls) == 1
    assert len(_watch_events(board.tickets, board.project_id, board.ticket.id)) == 1


@pytest.mark.asyncio
async def test_a_revived_back_office_is_bookkeeping_for_agents_not_news_for_the_person(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    before = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert before is not None
    assert board.conversations.archive_conversation_if_project(
        board.back_office, expected_project_id=board.project_id
    )
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=_RoleStarts(db_uri),
        clock=time.time,
    )

    await watch.check_once()
    [line] = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert line.payload["audience"] == "agents"
    assert line.actor.agent_id == FAILURE_WATCH_AGENT_ID
    assert line.actor.session_id is None
    assert event_view(line, Roles())["system"] is True
    after = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert after is not None
    assert after.latest_update == before.latest_update


@pytest.mark.asyncio
async def test_a_board_role_that_cannot_be_started_is_flagged_on_the_ticket_not_only_logged(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    starts.fail = True
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: time.time(),
    )

    await watch.check_once()
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    keys = [label["key"] for label in stored.labels]
    assert STUCK_LABEL in keys and "needs-human" in keys
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["stuck"]
    assert lines[0].payload["text"] == (
        "Flagged Stuck: the coordinator isn't running and couldn't be started."
    )
    # Flagged once, and the start isn't hammered while it stays down.
    await watch.check_once()
    assert len(starts.calls) == 1
    assert len(_watch_events(board.tickets, board.project_id, board.ticket.id)) == 1


def _labels_of(board: Any, ticket_id: str) -> list[str]:
    stored = board.tickets.get_ticket(board.project_id, ticket_id)
    assert stored is not None
    return [label["key"] for label in stored.labels]


@pytest.mark.asyncio
async def test_a_coordinator_that_cannot_be_started_is_one_question_on_the_oldest_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(board.project_id, user_id=ALICE)
    assert project is not None
    building = project_stages(factory_settings(project.config)).stages[1]
    later = board.tickets.create_ticket(
        board.project_id,
        title="Renew the build cache",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(board.builder)}],
    )
    later_worker = _ticket_worker(db_uri, board.project_id, later.id, board.builder)
    # Both tasks' workers fail, so each asks for the coordinator that isn't there.
    for worker in (board.worker, later_worker):
        board.conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    starts.fail = True
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: time.time(),
    )

    await watch.check_once()
    await watch.check_once()
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    assert label_value(stored, "needs-human") == (
        "The coordinator for this board isn't running and couldn't be started, so 2 tasks "
        "can't go on. Check its session, then remove the stuck label to let it be tried again."
    )
    assert STUCK_LABEL not in _labels_of(board, later.id)
    assert "needs-human" not in _labels_of(board, later.id)


@pytest.mark.asyncio
async def test_a_task_the_not_started_question_covers_is_not_flagged_by_the_watch(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(board.project_id, user_id=ALICE)
    assert project is not None
    stages = project_stages(factory_settings(project.config))
    done = next(stage for stage in stages.stages if stage.is_complete)
    # The only open task hasn't started: the not-started question names it already.
    board.tickets.update_ticket(
        board.project_id, board.ticket.id, actor=EventActor(user_id=ALICE), stage_id=done.id
    )
    waiting = board.tickets.create_ticket(
        board.project_id,
        title="Plan the offsite",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=stages.initial.id,
    )
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    starts.fail = True
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: time.time(),
    )

    await watch.check_once()
    assert starts.calls == [board.roles.router]
    assert STUCK_LABEL not in _labels_of(board, waiting.id)
    assert "needs-human" not in _labels_of(board, waiting.id)
    # The task that's done isn't asked about either.
    assert "needs-human" not in _labels_of(board, board.ticket.id)


@pytest.mark.asyncio
async def test_a_started_task_beside_unstarted_ones_carries_the_question_with_its_count(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(board.project_id, user_id=ALICE)
    assert project is not None
    stages = project_stages(factory_settings(project.config))
    unstarted = [
        board.tickets.create_ticket(
            board.project_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=stages.initial.id,
        )
        for title in ("Plan the offsite", "Book the venue")
    ]
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    starts.fail = True
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: time.time(),
    )

    await watch.check_once()
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    # The two unstarted tasks are the not-started question's; only the started one waits here.
    assert "so 1 task can't go on" in (label_value(stored, "needs-human") or "")
    for ticket in unstarted:
        assert "needs-human" not in _labels_of(board, ticket.id)


@pytest.mark.asyncio
async def test_a_task_handed_to_another_agent_gets_no_worker_restart_here(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    # The other agent owns the work, so this board's worker for it being gone isn't a stall.
    board.tickets.update_ticket(
        board.project_id,
        board.ticket.id,
        labels=[*stored.labels, {"key": HANDED_OFF_LABEL, "value": "Accessibility"}],
        actor=EventActor(user_id=ALICE),
    )
    board.conversations.archive_conversation_if_project(
        board.worker, expected_project_id=board.project_id
    )
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=_RoleStarts(db_uri),
        clock=lambda: time.time(),
    )

    await watch.check_once()
    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(board.tickets, board.project_id, board.ticket.id)
    ]
    assert "restart" not in kinds
    assert not [request for _, request in delivery.sent if "Restarting" in request.text]


@pytest.mark.asyncio
async def test_a_worker_restart_with_no_coordinator_starts_one_instead_of_returning_silently(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(board.worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: time.time(),
    )

    await watch.check_once()
    # The coordinator is started, and the worker's restart goes to that new coordinator.
    assert starts.calls == [board.roles.router]
    revived = _watch_events(board.tickets, board.project_id, board.ticket.id)[0]
    revived_id = revived.payload[MARKER_KEY]["session_id"]
    restart = [request for target, request in delivery.sent if target == revived_id]
    assert any("identity_session" in request.text for request in restart)
    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(board.tickets, board.project_id, board.ticket.id)
    ]
    assert kinds == ["revive", "restart"]
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None and STUCK_LABEL not in [label["key"] for label in stored.labels]


@pytest.mark.asyncio
async def test_an_idle_board_coordinator_and_back_office_are_not_restarted(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    # Idle, with no turn running: fine, whatever the clock says.
    starts = _RoleStarts(db_uri)
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: time.time() + 10 * RESTART_COOLDOWN_S,
    )

    await watch.check_once()
    await watch.check_once()
    assert starts.calls == []
    assert _watch_events(board.tickets, board.project_id, board.ticket.id) == []


@pytest.mark.asyncio
async def test_an_idle_coordinator_that_stopped_on_one_turn_is_prompted_not_replaced(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(board.coordinator, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    starts = _RoleStarts(db_uri)
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: time.time(),
    )

    await watch.check_once()
    # The brief to the existing session is the revive: no fresh start.
    assert starts.calls == []
    assert [target for target, _ in delivery.sent] == [board.coordinator]
    assert delivery.sent[0][1].text == REVIVED_BRIEF
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert [event.payload["text"] for event in lines] == [
        "The coordinator wasn't running, so it was started again."
    ]


@pytest.mark.asyncio
async def test_a_coordinator_whose_failure_a_restart_would_repeat_is_flagged_once_not_retried(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(
        board.coordinator,
        {
            LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
            "omnigent.last_task_error_code": "native_turn_error",
            "omnigent.last_task_error_message": (
                'API Error: 403 Budget "shared" has reached its limit'
            ),
        },
    )
    starts = _RoleStarts(db_uri)
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: clock[0],
    )

    for _ in range(3):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    assert starts.calls == []
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert [event.payload["text"] for event in lines] == [
        'Flagged Stuck: the coordinator stopped: its budget "shared" is used up.'
    ]


@pytest.mark.parametrize(
    ("message", "named"),
    [
        (
            "claude-opus-5-6's budget is used up. Pick another model to keep going.",
            "claude-opus-5-6's budget is used up",
        ),
        (
            'API Error: 403 Budget "ai-devtools" (00000000-0000) has reached its limit',
            'its budget "ai-devtools" is used up',
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_board_role_whose_model_budget_is_used_up_is_one_question_naming_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    message: str,
    named: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(
        board.back_office,
        {
            LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
            "omnigent.last_task_error_code": "native_turn_error",
            "omnigent.last_task_error_message": message,
        },
    )
    starts = _RoleStarts(db_uri)
    delivery = _RecordingDelivery()
    clock = [time.time()]

    # Pass after pass, across server restarts, it's never started or prompted again.
    for _ in range(BOARD_REVIVES_PER_WINDOW + 2):
        clock[0] += RESTART_COOLDOWN_S + 1
        await FailureWatch(
            board.factory,
            board.conversations,
            delivery,
            start_role=starts,
            clock=lambda: clock[0],
        ).check_once()
    assert starts.calls == []
    assert board.back_office not in [target for target, _ in delivery.sent]
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert [event.payload["text"] for event in lines] == [
        f"Flagged Stuck: the back office stopped: {named}."
    ]
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    assert label_value(stored, "needs-human") == (
        f"The back office for this board stopped: {named}, so 1 task can't go on. Raise that "
        "budget or pick another model for it, then remove the stuck label."
    )


@pytest.mark.asyncio
async def test_a_coordinator_moved_off_a_used_up_budget_is_prompted_to_go_on(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(
        board.coordinator,
        {
            LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
            "omnigent.last_task_error_code": "budget_exhausted",
            "omnigent.last_task_error_message": (
                "claude-opus-5-6's budget is used up, so this chat switched to "
                "claude-sonnet-5-6. Retry to keep going on it."
            ),
        },
    )
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=_RoleStarts(db_uri),
        clock=lambda: time.time(),
    )

    await watch.check_once()
    # Its next turn runs on the model it moved to, so it's prompted, not flagged.
    assert [target for target, _ in delivery.sent] == [board.coordinator]
    assert STUCK_LABEL not in _labels_of(board, board.ticket.id)


def _cut_by_restart(at: float) -> dict[str, str]:
    """A session's labels once its host restarted under it, as the server records them."""
    return {
        LATEST_ACTIVITY_ERROR_LABEL_KEY: "disconnected",
        "omnigent.last_task_error_code": "runner_disconnected",
        "omnigent.last_task_error_message": "Runner disconnected unexpectedly.",
        "omnigent.last_task_error_at": str(int(at)),
    }


@pytest.mark.asyncio
async def test_a_coordinator_cut_by_each_deploy_is_resumed_without_counting_toward_the_cap(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    starts = _RoleStarts(db_uri)
    delivery = _RecordingDelivery()
    clock = [time.time()]

    def new_watch() -> FailureWatch:
        return FailureWatch(
            board.factory,
            board.conversations,
            delivery,
            start_role=starts,
            clock=lambda: clock[0],
        )

    # Deploy after deploy restarts the host mid-turn, each after the coordinator had run a
    # while, and restarts the server too: every time the role is started again, which resumes
    # it, and none counts toward the cap.
    session = board.coordinator
    for deploy in range(BOARD_REVIVES_PER_WINDOW):
        clock[0] += BOARD_CUT_AFTER_S + 60
        board.conversations.set_labels(session, _cut_by_restart(clock[0] - 30))
        await new_watch().check_once()
        assert len(starts.calls) == deploy + 1
        # A brief alone can't bring a runner back: only the resumed session gets one.
        assert [target for target, _ in delivery.sent] == starts.started
        session = starts.started[-1]
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert {event.payload["text"] for event in lines} == {
        "The coordinator's runner stopped after a long run, so its session was resumed."
    }
    assert {event.payload[MARKER_KEY]["counted"] for event in lines} == {False}

    # Past those in the hour, a runner that drops after a long run counts, as does one cut soon
    # after its start, or a cut a start didn't clear: a role that keeps stopping is capped, and
    # flagged once.
    for attempt in range(BOARD_REVIVES_PER_WINDOW + 1):
        gap, ago = [
            (BOARD_CUT_AFTER_S + 60, 30),
            (RESTART_COOLDOWN_S + 1, 30),
            (RESTART_COOLDOWN_S + 1, 2 * RESTART_COOLDOWN_S),
        ][attempt % 3]
        clock[0] += gap
        at = clock[0] - ago
        board.conversations.set_labels(starts.started[-1], _cut_by_restart(at))
        await new_watch().check_once()
    assert len(starts.calls) == 2 * BOARD_REVIVES_PER_WINDOW
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    kinds = [(e.payload[MARKER_KEY]["kind"], e.payload[MARKER_KEY].get("counted")) for e in lines]
    assert kinds.count(("revive", None)) == BOARD_REVIVES_PER_WINDOW
    stuck = [e for e in lines if e.payload[MARKER_KEY]["kind"] == "stuck"]
    assert [e.payload["text"] for e in stuck] == [
        "Flagged Stuck: the coordinator has been started again 3 times in an hour and keeps "
        "stopping."
    ]


@pytest.mark.asyncio
async def test_a_board_role_that_keeps_stopping_is_capped_and_flagged_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: clock[0],
    )

    # Each revived coordinator stops again straight away.
    for _ in range(BOARD_REVIVES_PER_WINDOW + 2):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
        if starts.started:
            board.conversations.archive_conversation_if_project(
                starts.started[-1], expected_project_id=board.project_id
            )
    assert len(starts.calls) == BOARD_REVIVES_PER_WINDOW
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    stuck = [event for event in lines if event.payload[MARKER_KEY]["kind"] == "stuck"]
    assert len(stuck) == 1
    assert stuck[0].payload["text"].startswith("Flagged Stuck: the coordinator has been started")


@pytest.mark.asyncio
async def test_a_board_role_s_revive_cap_and_flag_hold_across_restarts_of_the_server(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    # Each deploy starts a new watch: the cap and the one flag come from the board, not memory.
    board = await _board_with_work(client_for, db_uri)
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    clock = [time.time()]

    def new_watch() -> FailureWatch:
        return FailureWatch(
            board.factory,
            board.conversations,
            _RecordingDelivery(),
            start_role=starts,
            clock=lambda: clock[0],
        )

    for _ in range(BOARD_REVIVES_PER_WINDOW + 2):
        clock[0] += RESTART_COOLDOWN_S + 1
        await new_watch().check_once()
        if starts.started:
            board.conversations.archive_conversation_if_project(
                starts.started[-1], expected_project_id=board.project_id
            )
    assert len(starts.calls) == BOARD_REVIVES_PER_WINDOW
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    revives = [event for event in lines if event.payload[MARKER_KEY]["kind"] == "revive"]
    assert {event.payload[MARKER_KEY]["identity"] for event in revives} == {board.roles.router}
    stuck = [event for event in lines if event.payload[MARKER_KEY]["kind"] == "stuck"]
    assert len(stuck) == 1


_RUNNER_NOT_STARTED = {
    LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
    "omnigent.last_task_error_code": "runner_failed_to_start",
    "omnigent.last_task_error_message": (
        "The runner on laptop didn't start within 2 minutes. Restart it, or pick another host."
    ),
}


@pytest.mark.asyncio
async def test_a_board_role_whose_runner_never_started_is_started_afresh_then_flagged(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(board.coordinator, _RUNNER_NOT_STARTED)
    starts = _RoleStarts(db_uri)
    delivery = _RecordingDelivery()
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    # A brief to a session whose runner never started fails at once: it's started afresh.
    await watch.check_once()
    assert starts.calls == [board.roles.router]
    assert board.coordinator not in [target for target, _ in delivery.sent]

    # Every fresh start fails the same way: the cap holds, then one flag names the cause.
    for _ in range(BOARD_REVIVES_PER_WINDOW + 1):
        board.conversations.set_labels(starts.started[-1], _RUNNER_NOT_STARTED)
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    assert len(starts.calls) == BOARD_REVIVES_PER_WINDOW
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    stuck = [event for event in lines if event.payload[MARKER_KEY]["kind"] == "stuck"]
    assert [event.payload["text"] for event in stuck] == [
        "Flagged Stuck: the coordinator has been started again 3 times in an hour and its "
        "runner never started: The runner on laptop didn't start within 2 minutes. Restart it, "
        "or pick another host.."
    ]
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None and "needs-human" in [label["key"] for label in stored.labels]


@pytest.mark.asyncio
async def test_a_board_role_no_host_can_run_is_flagged_at_once_and_not_started(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(
        board.coordinator,
        {
            **_RUNNER_NOT_STARTED,
            "omnigent.last_task_error_message": (
                "No online host of yours has Codex set up. Set it up on a host, then restart "
                "the task."
            ),
        },
    )
    starts = _RoleStarts(db_uri)
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: clock[0],
    )

    for _ in range(3):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    assert starts.calls == []
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert [event.payload["text"] for event in lines] == [
        "Flagged Stuck: the coordinator can't start: no host can run this harness. No online "
        "host of yours has Codex set up. Set it up on a host, then restart the task.."
    ]


_NO_HOST_QUESTION = "No connected host can run coordinator; connect one or change its host"
_STALE_HOST = uuid.UUID(int=1).hex
_CAPABLE_HOST = uuid.UUID(int=2).hex


def _board_on_harness(db_uri: str, project_id: str, harness: str) -> None:
    """Make the board's workers start on *harness*, as a board that saves one does."""
    store = SqlAlchemyProjectStore(db_uri)
    project = store.get(project_id, user_id=ALICE)
    assert project is not None
    block = dict(project.config["omni_agent"])
    store.update(
        project_id,
        user_id=ALICE,
        config={**project.config, "omni_agent": {**block, WORKER_HARNESS_KEY: harness}},
    )


def _host_reporting(db_uri: str, host_id: str, harness: str, ready: object) -> None:
    hosts = HostStore(db_uri)
    hosts.upsert_on_connect(host_id, "host", ALICE)
    hosts.update_harness_readiness(host_id, {harness: ready})


@pytest.mark.asyncio
async def test_a_board_role_no_connected_host_can_run_is_asked_once_and_its_tries_not_counted(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    harness = CODEX_NATIVE_CODING_AGENT.harness
    _board_on_harness(db_uri, board.project_id, harness)
    _host_reporting(db_uri, _STALE_HOST, harness, False)
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    started: list[str] = []

    async def start_identity(_request: Any, _factory: Any, _caller: Any, identity_id: str, **_kw):
        started.append(identity_id)
        return {"session_id": f"fresh-{identity_id}"}

    monkeypatch.setattr(identity_sessions, "start_identity_session", start_identity)
    workers = TicketWorkers(board.app, board.factory)
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=workers.start_role,
        clock=lambda: clock[0],
    )

    # More tries than the cap allows: none starts, and none counts against it.
    for _ in range(BOARD_REVIVES_PER_WINDOW + 1):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    assert started == []
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    assert [label["value"] for label in stored.labels if label["key"] == "needs-human"] == [
        _NO_HOST_QUESTION
    ]
    stuck = [
        event
        for event in _watch_events(board.tickets, board.project_id, board.ticket.id)
        if event.payload[MARKER_KEY]["kind"] == "stuck"
    ]
    assert len(stuck) == 1

    # Once a host that can run it is connected, the role is started at once: not capped.
    _host_reporting(db_uri, _STALE_HOST, harness, True)
    clock[0] += RESTART_COOLDOWN_S + 1
    await watch.check_once()
    assert started == [board.roles.router]
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None and "needs-human" not in [label["key"] for label in stored.labels]


@pytest.mark.asyncio
async def test_a_board_whose_only_open_task_is_handed_off_starts_no_back_office(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.archive_conversation_if_project(
        board.back_office, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    starts.no_host = True
    watch = FailureWatch(
        board.factory, board.conversations, _RecordingDelivery(), start_role=starts
    )
    # While the task is the board's own, the back office is wanted and no host can run it.
    await watch.check_once()
    flagged = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert flagged is not None
    assert {"stuck", "needs-human"} <= {label["key"] for label in flagged.labels}

    # Handed to another agent, the task gives the back office nothing to do here.
    thread = board.conversations.create_conversation(title="Builder", agent_id=IDENTITY_AGENT_ID)
    board.tickets.update_ticket(
        board.project_id,
        board.ticket.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            *flagged.labels,
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )
    # The watch's own notice about the agent's chat is no work for the back office either.
    board.tickets.create_ticket(
        board.project_id,
        title="The chat stopped answering",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=flagged.stage_id,
        labels=[{"key": WATCH_FLAG_LABEL, "value": "chat"}],
    )
    tried = list(starts.calls)
    await watch.check_once()

    assert starts.calls == tried
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    assert not {"stuck", "needs-human"} & {label["key"] for label in stored.labels}


@pytest.mark.asyncio
async def test_a_board_role_with_a_capable_host_starts_as_before(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    harness = CODEX_NATIVE_CODING_AGENT.harness
    _board_on_harness(db_uri, board.project_id, harness)
    _host_reporting(db_uri, _STALE_HOST, harness, False)
    _host_reporting(db_uri, _CAPABLE_HOST, harness, True)
    started: list[str] = []

    async def start_identity(_request: Any, _factory: Any, _caller: Any, identity_id: str, **_kw):
        started.append(identity_id)
        return {"session_id": f"fresh-{identity_id}"}

    monkeypatch.setattr(identity_sessions, "start_identity_session", start_identity)
    project = board.factory.project(board.project_id)
    workers = TicketWorkers(board.app, board.factory)

    assert await workers.start_role(project, board.roles.router) == (f"fresh-{board.roles.router}")
    assert started == [board.roles.router]


def _open_task(board: Any, title: str) -> Any:
    """Another open task on the board, in the same stage and assigned to the same worker."""
    return board.tickets.create_ticket(
        board.project_id,
        title=title,
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=board.ticket.stage_id,
        labels=[{"key": "assignee", "value": identity_assignee(board.builder)}],
    )


def _asked_tickets(board: Any, tickets: list[Any]) -> list[str]:
    """The ids of *tickets* that carry a needs-human question right now."""
    asked = []
    for ticket in tickets:
        stored = board.tickets.get_ticket(board.project_id, ticket.id)
        assert stored is not None
        if "needs-human" in [label["key"] for label in stored.labels]:
            asked.append(ticket.id)
    return asked


def _capable_watch(board: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch, clock: list[float]):
    """A failure watch whose role starts go through the real start, recorded, not launched."""
    started: list[str] = []

    async def start_identity(_request: Any, _factory: Any, _caller: Any, identity_id: str, **_kw):
        started.append(identity_id)
        return {"session_id": f"fresh-{identity_id}"}

    monkeypatch.setattr(identity_sessions, "start_identity_session", start_identity)
    workers = TicketWorkers(board.app, board.factory)
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=workers.start_role,
        clock=lambda: clock[0],
    )
    return watch, started


@pytest.mark.asyncio
async def test_a_no_host_question_is_raised_once_across_open_tasks_and_passes(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    harness = CODEX_NATIVE_CODING_AGENT.harness
    _board_on_harness(db_uri, board.project_id, harness)
    _host_reporting(db_uri, _STALE_HOST, harness, False)
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    other = _open_task(board, "Write the changelog")
    watch, started = _capable_watch(board, db_uri, monkeypatch, [time.time()])

    for _ in range(4):
        await watch.check_once()

    assert started == []
    assert len(_asked_tickets(board, [board.ticket, other])) == 1


@pytest.mark.asyncio
async def test_a_no_host_question_survives_a_restart_and_clears_once_a_host_can_run_the_role(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    harness = CODEX_NATIVE_CODING_AGENT.harness
    _board_on_harness(db_uri, board.project_id, harness)
    _host_reporting(db_uri, _STALE_HOST, harness, False)
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    clock = [time.time()]
    watch, started = _capable_watch(board, db_uri, monkeypatch, clock)
    await watch.check_once()
    assert _asked_tickets(board, [board.ticket]) == [board.ticket.id]

    # A restarted watch reads the question back: it doesn't give the role up for good.
    _host_reporting(db_uri, _STALE_HOST, harness, True)
    restarted, started = _capable_watch(board, db_uri, monkeypatch, clock)
    await restarted.check_once()

    assert started == [board.roles.router]
    assert _asked_tickets(board, [board.ticket]) == []


@pytest.mark.asyncio
async def test_failed_workers_on_several_tasks_raise_one_question_while_no_host_can_run_the_role(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    harness = CODEX_NATIVE_CODING_AGENT.harness
    _board_on_harness(db_uri, board.project_id, harness)
    _host_reporting(db_uri, _STALE_HOST, harness, False)
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    other = _open_task(board, "Write the changelog")
    for ticket in (board.ticket, other):
        worker = _ticket_worker(db_uri, board.project_id, ticket.id, board.builder)
        board.conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    watch, started = _capable_watch(board, db_uri, monkeypatch, [time.time()])

    for _ in range(3):
        await watch.check_once()

    assert started == []
    assert len(_asked_tickets(board, [board.ticket, other])) == 1


@pytest.mark.asyncio
async def test_a_board_flag_clears_itself_once_the_role_runs_again_and_leaves_other_work_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    starts.fail = True
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: clock[0],
    )
    await watch.check_once()
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None and STUCK_LABEL in [label["key"] for label in stored.labels]

    # The next start works: the flag lifts, and the ticket says the coordinator is back.
    starts.fail = False
    clock[0] += RESTART_COOLDOWN_S + 1
    await watch.check_once()
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    keys = [label["key"] for label in stored.labels]
    assert STUCK_LABEL not in keys and "needs-human" not in keys
    lines = _watch_events(board.tickets, board.project_id, board.ticket.id)
    assert lines[-1].payload["text"] == "The coordinator is running again."


def _finish(
    tickets: SqlAlchemyProjectTicketStore, project_id: str, ticket_id: str, stage: str
) -> None:
    """Move a ticket into *stage*, as a person's stage move does."""
    tickets.edit_ticket(
        project_id,
        ticket_id,
        actor=EventActor(user_id=ALICE),
        edit=lambda _project, _locked, _latest: TicketChange(stage_id=stage),
    )


def _on_ticket_wait(
    tickets: SqlAlchemyProjectTicketStore, project_id: str, stage: str, assignee: str, title: str
) -> tuple[Any, Any]:
    """A blocker ticket and a ticket waiting on it: (blocker, waiting)."""
    blocker = tickets.create_ticket(
        project_id,
        title=f"{title} blocker",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=stage,
    )
    number = tickets.get_ticket(project_id, blocker.id)
    assert number is not None and number.number is not None
    waiting = tickets.create_ticket(
        project_id,
        title=title,
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=stage,
        labels=[
            {"key": "assignee", "value": identity_assignee(assignee)},
            {"key": WAITING_LABEL, "value": f"on T-{number.number}"},
        ],
    )
    return blocker, waiting


@pytest.mark.asyncio
async def test_a_waiting_ticket_is_not_restarted_for_silence_and_restarts_once_its_wait_ends(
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
    stages = project_stages(factory_settings(project.config)).stages
    building = stages[1]
    done = next(stage for stage in stages if stage.is_complete)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    blocker, waiting = _on_ticket_wait(
        tickets, project_id, building.id, builder.id, "Wait for the signing key"
    )
    worker = _ticket_worker(db_uri, project_id, waiting.id, builder.id)
    # The same silence on work that isn't waiting is a stall, so it is restarted.
    unwaited = tickets.create_ticket(
        project_id,
        title="Renew the build cache",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
    )
    unwaited_worker = _ticket_worker(db_uri, project_id, unwaited.id, builder.id)

    clock = [time.time()]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])

    # Silent for hours while waiting: the watch asks for no restart.
    clock[0] += 3 * 3600
    await watch.check_once()
    assert all(worker not in request.text for _, request in delivery.sent)
    assert any(unwaited_worker in request.text for _, request in delivery.sent)
    assert _watch_events(tickets, project_id, waiting.id) == []

    # Its worker dies during the wait: it is recorded, not restarted.
    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    await watch.check_once()
    assert all(worker not in request.text for _, request in delivery.sent)
    [down] = _watch_events(tickets, project_id, waiting.id)
    assert down.payload[MARKER_KEY]["kind"] == "waiting-down"
    assert "It restarts once the wait ends." in down.payload["text"]

    # The blocker is done: the wait clears, and the worker is restarted with why.
    sent_before = len(delivery.sent)
    _finish(tickets, project_id, blocker.id, done.id)
    await watch.check_once()
    stored = tickets.get_ticket(project_id, waiting.id)
    assert stored is not None
    assert WAITING_LABEL not in [label["key"] for label in stored.labels]
    # The unwaited ticket's stall may be retried in the same pass, so pick out this worker's ask.
    asks = [
        (target, request)
        for target, request in delivery.sent[sent_before:]
        if worker in request.text
    ]
    assert [target for target, _ in asks] == [lead_session]
    assert "Its wait ended: T-" in asks[0][1].text and "is done" in asks[0][1].text
    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(tickets, project_id, waiting.id)
    ]
    assert kinds == ["waiting-down", "restart"]


@pytest.mark.asyncio
@pytest.mark.parametrize("passes", [2, 3])
async def test_a_waiting_ticket_whose_worker_stays_down_writes_one_waiting_down_line(
    client_for: Any,  # noqa: F811
    db_uri: str,
    passes: int,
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
    _, waiting = _on_ticket_wait(
        tickets, project_id, building.id, builder.id, "Wait for the vendor reply"
    )
    worker = _ticket_worker(db_uri, project_id, waiting.id, builder.id)
    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})

    clock = [time.time()]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])
    for _ in range(passes):
        clock[0] += 60
        await watch.check_once()
    lines = _watch_events(tickets, project_id, waiting.id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["waiting-down"]
    assert all(worker not in request.text for _, request in delivery.sent)


@pytest.mark.asyncio
async def test_a_timed_wait_on_a_dead_worker_is_left_to_the_board_scan(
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
    now = time.time()
    until = datetime.fromtimestamp(now + 6 * 3600, UTC)
    timed = tickets.create_ticket(
        project_id,
        title="Wait for the signing window",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[
            {"key": "assignee", "value": identity_assignee(builder.id)},
            {"key": WAITING_LABEL, "value": f"{until.isoformat()} Signing window"},
        ],
    )
    worker = _ticket_worker(db_uri, project_id, timed.id, builder.id)
    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})

    clock = [now]
    delivery = _RecordingDelivery()
    watch = FailureWatch(factory, conversations, delivery, clock=lambda: clock[0])
    await watch.check_once()
    # Once its time passes the watch neither clears the wait nor restarts the worker: the
    # board scan reminds the setter, who replaces the label.
    clock[0] = until.timestamp() + 1
    await watch.check_once()
    stored = tickets.get_ticket(project_id, timed.id)
    assert stored is not None
    assert WAITING_LABEL in [label["key"] for label in stored.labels]
    assert all(worker not in request.text for _, request in delivery.sent)


@pytest.mark.asyncio
async def test_a_dead_worker_on_a_question_wait_is_restarted_now_and_the_wait_is_left(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    asked = board.tickets.create_ticket(
        board.project_id,
        title="Pick the rollout window",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=board.ticket.stage_id,
        labels=[
            {"key": "assignee", "value": identity_assignee(board.builder)},
            {"key": WAITING_LABEL, "value": "question"},
        ],
    )
    worker = _ticket_worker(db_uri, board.project_id, asked.id, board.builder)
    board.conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=_RoleStarts(db_uri),
        clock=lambda: time.time(),
    )

    await watch.check_once()
    restarts = [request for target, request in delivery.sent if worker in request.text]
    assert restarts and "identity_session" in restarts[0].text
    stored = board.tickets.get_ticket(board.project_id, asked.id)
    assert stored is not None
    keys = [label["key"] for label in stored.labels]
    assert WAITING_LABEL in keys and STUCK_LABEL not in keys


@pytest.mark.asyncio
async def test_a_dead_worker_with_no_coordinator_that_cannot_be_revived_is_flagged_stuck(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    board.conversations.set_labels(board.worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    board.conversations.archive_conversation_if_project(
        board.coordinator, expected_project_id=board.project_id
    )
    starts = _RoleStarts(db_uri)
    starts.fail = True
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: time.time(),
    )

    # Nobody can restart the worker: the ticket says so and a person is asked, not silence.
    await watch.check_once()
    assert starts.calls == [board.roles.router]
    assert not [request for _, request in delivery.sent if "identity_session" in request.text]
    stored = board.tickets.get_ticket(board.project_id, board.ticket.id)
    assert stored is not None
    assert STUCK_LABEL in [label["key"] for label in stored.labels]


@pytest.mark.asyncio
async def test_a_dead_worker_on_an_open_question_is_restarted_and_the_ask_is_left_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    asked = board.tickets.create_ticket(
        board.project_id,
        title="Pick the rollout window",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=board.ticket.stage_id,
        labels=[
            {"key": "assignee", "value": identity_assignee(board.builder)},
            {"key": "needs-human", "value": "Which window should we use?"},
        ],
    )
    worker = _ticket_worker(db_uri, board.project_id, asked.id, board.builder)
    board.conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=_RoleStarts(db_uri),
        clock=lambda: time.time(),
    )

    await watch.check_once()
    restarts = [request for target, request in delivery.sent if worker in request.text]
    assert restarts and "identity_session" in restarts[0].text
    stored = board.tickets.get_ticket(board.project_id, asked.id)
    assert stored is not None
    keys = [label["key"] for label in stored.labels]
    assert "needs-human" in keys and STUCK_LABEL not in keys
    assert [label["value"] for label in stored.labels if label["key"] == "needs-human"] == [
        "Which window should we use?"
    ]


async def _quiet_ticket_worker(client_for: Any, db_uri: str) -> tuple[Any, str, Any, str]:  # noqa: F811
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    builder = SqlAlchemyProjectIdentityStore(db_uri).create_identity(
        project_id, actor_user_id=ALICE, name="Builder", agent_id=IDENTITY_AGENT_ID
    )
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    roles = project_roles(factory.identities, project)
    assert roles.router is not None
    _role_session(db_uri, project_id, roles.router)
    building = project_stages(factory_settings(project.config)).stages[1]
    ticket = SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        project_id,
        title="Write the runbook",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)
    return factory, project_id, ticket, worker


def _write_at(
    conversations: SqlAlchemyConversationStore, session_id: str, at: float, item: Any
) -> None:
    with patch(
        "omnigent.stores.conversation_store.sqlalchemy_store.now_epoch", return_value=int(at)
    ):
        conversations.append(session_id, [item])


def _tool_call(index: int) -> NewConversationItem:
    data = FunctionCallData(
        agent="worker", name="create_pull_request", arguments="{}", call_id=f"call-{index}"
    )
    return NewConversationItem(response_id="turn-1", type="function_call", data=data)


def _prompt() -> NewConversationItem:
    data = MessageData(role="user", content=[{"type": "input_text", "text": "Continue"}])
    return NewConversationItem(response_id="turn-1", type="message", data=data)


@pytest.mark.asyncio
async def test_a_worker_busy_in_its_session_is_never_restarted_or_flagged(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    factory, project_id, ticket, worker = await _quiet_ticket_worker(client_for, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    start = time.time()
    clock = [start]
    watch = FailureWatch(factory, conversations, _RecordingDelivery(), clock=lambda: clock[0])
    # Well past the 60 min stall time with no ticket comment, but tool calls (one opening
    # a pull request) keep landing in the worker's own session.
    for index in range(1, 8):
        clock[0] = start + index * 15 * 60
        _write_at(conversations, worker, clock[0] - 60, _tool_call(index))
        await watch.check_once()
    assert clock[0] - start >= 90 * 60
    assert _watch_events(tickets, project_id, ticket.id) == []


@pytest.mark.asyncio
async def test_a_worker_whose_session_holds_only_prompts_still_stalls(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    factory, project_id, ticket, worker = await _quiet_ticket_worker(client_for, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    start = time.time()
    # It did something once, long ago; since then only prompts arrived, which aren't its work.
    _write_at(conversations, worker, start, _tool_call(0))
    clock = [start + 90 * 60]
    _write_at(conversations, worker, clock[0] - 60, _prompt())
    watch = FailureWatch(factory, conversations, _RecordingDelivery(), clock=lambda: clock[0])
    await watch.check_once()
    lines = _watch_events(tickets, project_id, ticket.id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["restart"]
    assert "no progress for 90 min" in lines[0].payload["text"]


def _killed_ticket_worker(client: Any, db_uri: str, project_id: str) -> Any:
    """A builder's ticket whose worker has failed; returns the pieces the watch tests need."""
    factory = client._transport.app.state.factory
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
        title="Rotate the staging key",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=building.id,
        labels=[{"key": "assignee", "value": identity_assignee(builder.id)}],
    )
    worker = _ticket_worker(db_uri, project_id, ticket.id, builder.id)
    conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
    return factory, conversations, tickets, project, project_id, ticket.id, worker


@pytest.mark.asyncio
async def test_a_dead_worker_moves_to_another_host_instead_of_a_lead_restart(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    factory, conversations, tickets, _, project_id, ticket_id, worker = _killed_ticket_worker(
        client, db_uri, project_id
    )
    calls: list[bool] = []

    async def replace(
        project: Any, ticket: Any, role: str, dead: Any, restarted: bool, moved_from: Any = ()
    ) -> Any:
        calls.append(restarted)
        assert dead.id == worker
        return ("moved_session", "host_a", "host_b")

    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, replace_worker=replace, clock=lambda: time.time()
    )
    await watch.check_once()

    assert calls == [False] and delivery.sent == []
    # The try is counted as a restart, then the move says where the worker went.
    lines = _watch_events(tickets, project_id, ticket_id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["restart", "moved"]
    assert "from host host_a to host host_b" in lines[-1].payload["text"]


@pytest.mark.asyncio
async def test_without_another_host_the_dead_worker_is_restarted_as_before(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    factory, conversations, tickets, _, project_id, ticket_id, _ = _killed_ticket_worker(
        client, db_uri, project_id
    )
    calls: list[bool] = []

    async def no_host(
        project: Any, ticket: Any, role: str, dead: Any, restarted: bool, moved_from: Any = ()
    ) -> Any:
        calls.append(restarted)
        return None

    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, replace_worker=no_host, clock=lambda: time.time()
    )
    await watch.check_once()

    assert calls == [False]
    assert len(delivery.sent) == 1
    lines = _watch_events(tickets, project_id, ticket_id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["restart"]


@pytest.mark.asyncio
async def test_repeated_moves_still_reach_the_restart_limit_and_flag_stuck_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    factory, conversations, tickets, _, project_id, ticket_id, _worker = _killed_ticket_worker(
        client, db_uri, project_id
    )
    calls: list[bool] = []
    clock = [time.time()]

    async def move(
        project: Any, ticket: Any, role: str, dead: Any, restarted: bool, moved_from: Any = ()
    ) -> Any:
        calls.append(restarted)
        return ("moved_session", "host_a", "host_b")

    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory, conversations, delivery, replace_worker=move, clock=lambda: clock[0]
    )
    for _ in range(MAX_RESTARTS + 3):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()

    # Each try is one move, so the limit and the Stuck flag apply exactly as for restarts.
    assert calls == [False, *[True] * (MAX_RESTARTS - 1)]
    stored = tickets.get_ticket(project_id, ticket_id)
    assert stored is not None
    keys = [label["key"] for label in stored.labels]
    assert keys.count(STUCK_LABEL) == 1
    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(tickets, project_id, ticket_id)
    ]
    assert kinds == ["restart", "moved"] * MAX_RESTARTS + ["stuck", "still_down_told"]


OLD_HOST = uuid.uuid4().hex
NEW_HOST = uuid.uuid4().hex


class _Socket:
    """A host tunnel that takes frames and never answers, which is all a placement needs."""

    async def send_text(self, data: str) -> None:
        return None

    async def receive_text(self) -> str:
        await asyncio.sleep(3600)
        return ""


@pytest.mark.asyncio
async def test_a_dead_worker_is_moved_by_the_real_ticket_workers_move(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    factory, conversations, tickets, _, project_id, ticket_id, worker = _killed_ticket_worker(
        client, db_uri, project_id
    )
    # The worker ran on a host that is gone; a live host of the owner's is available.
    conversations.set_host_id(worker, OLD_HOST, workspace="/work/ticket")
    app.state.host_registry.register(
        NEW_HOST,
        _Socket(),
        HostHelloFrame(version="0.1.0", frame_protocol_version=1, name="new"),
        owner=ALICE,
    )
    # A real connect stores the host's row too; placement reads the owner's hosts from it.
    app.state.host_store.upsert_on_connect(NEW_HOST, "new", ALICE)
    # The app's own workers object is built at server start; this one shares its stores.
    workers = TicketWorkers(app, factory)
    placed: list[tuple[str, str | None]] = []

    async def start(
        project: Any, ticket: Any, role_id: str, *, placement_override: Any = None, **_: Any
    ) -> str:
        placed.append(placement_override)
        return "moved_session"

    # The start is the one step stubbed; the move decision and its archive run for real.
    monkeypatch.setattr(workers, "_start", start)
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory,
        conversations,
        delivery,
        replace_worker=workers.replace_worker,
        clock=lambda: time.time(),
    )
    await watch.check_once()

    assert [target for target, _ in placed] == [NEW_HOST]
    assert delivery.sent == []
    lines = _watch_events(tickets, project_id, ticket_id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["restart", "moved"]
    assert f"from host {OLD_HOST} to host {NEW_HOST}" in lines[-1].payload["text"]


@pytest.mark.asyncio
async def test_a_refused_move_leaves_the_real_worker_to_the_lead_restart(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    factory, conversations, tickets, _, project_id, ticket_id, worker = _killed_ticket_worker(
        client, db_uri, project_id
    )
    conversations.set_host_id(worker, OLD_HOST, workspace="/work/ticket")
    app.state.host_registry.register(
        NEW_HOST,
        _Socket(),
        HostHelloFrame(version="0.1.0", frame_protocol_version=1, name="new"),
        owner=ALICE,
    )
    # A real connect stores the host's row too; placement reads the owner's hosts from it.
    app.state.host_store.upsert_on_connect(NEW_HOST, "new", ALICE)
    # The app's own workers object is built at server start; this one shares its stores.
    workers = TicketWorkers(app, factory)

    async def refuse(*_: Any, **__: Any) -> str:
        raise RuntimeError("the target refused the start")

    monkeypatch.setattr(workers, "_start", refuse)
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory,
        conversations,
        delivery,
        replace_worker=workers.replace_worker,
        clock=lambda: time.time(),
    )
    await watch.check_once()

    # Nothing moved: the lead is asked to restart the worker it still has.
    assert len(delivery.sent) == 1
    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(tickets, project_id, ticket_id)
    ]
    assert kinds == ["restart"]


@pytest.mark.asyncio
async def test_a_moved_worker_with_its_own_branch_leaves_a_work_lost_notice(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    factory, conversations, tickets, _, project_id, ticket_id, worker = _killed_ticket_worker(
        client, db_uri, project_id
    )
    # The worker committed on its own branch in a worktree on a host that is gone, so that
    # branch and any commit never pushed there stay behind when the worker moves.
    branch = "omni/feature-login-4f2a9c"
    conversations.set_host_id(worker, OLD_HOST, workspace="/work/ticket", git_branch=branch)
    app.state.host_registry.register(
        NEW_HOST,
        _Socket(),
        HostHelloFrame(version="0.1.0", frame_protocol_version=1, name="new"),
        owner=ALICE,
    )
    # A real connect stores the host's row too; placement reads the owner's hosts from it.
    app.state.host_store.upsert_on_connect(NEW_HOST, "new", ALICE)
    workers = TicketWorkers(app, factory)

    async def start(
        project: Any, ticket: Any, role_id: str, *, placement_override: Any = None, **_: Any
    ) -> str:
        return "moved_session"

    monkeypatch.setattr(workers, "_start", start)
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory,
        conversations,
        delivery,
        replace_worker=workers.replace_worker,
        clock=lambda: time.time(),
    )
    await watch.check_once()

    lines = _watch_events(tickets, project_id, ticket_id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == [
        "restart",
        "moved",
        "lost",
    ]
    lost = lines[-1].payload["text"]
    assert f"Work may be lost: branch `{branch}` stayed on host {OLD_HOST}" in lost
    notices = [request.text for _, request in delivery.sent if "Work may be lost" in request.text]
    assert len(notices) == 1
    assert f"`{branch}`" in notices[0]


@pytest.mark.asyncio
async def test_a_moved_worker_without_a_branch_of_its_own_leaves_no_work_lost_notice(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    factory, conversations, tickets, _, project_id, ticket_id, worker = _killed_ticket_worker(
        client, db_uri, project_id
    )
    conversations.set_host_id(worker, OLD_HOST, workspace="/work/ticket")
    app.state.host_registry.register(
        NEW_HOST,
        _Socket(),
        HostHelloFrame(version="0.1.0", frame_protocol_version=1, name="new"),
        owner=ALICE,
    )
    # A real connect stores the host's row too; placement reads the owner's hosts from it.
    app.state.host_store.upsert_on_connect(NEW_HOST, "new", ALICE)
    workers = TicketWorkers(app, factory)

    async def start(
        project: Any, ticket: Any, role_id: str, *, placement_override: Any = None, **_: Any
    ) -> str:
        return "moved_session"

    monkeypatch.setattr(workers, "_start", start)
    delivery = _RecordingDelivery()
    watch = FailureWatch(
        factory,
        conversations,
        delivery,
        replace_worker=workers.replace_worker,
        clock=lambda: time.time(),
    )
    await watch.check_once()

    kinds = [
        event.payload[MARKER_KEY]["kind"]
        for event in _watch_events(tickets, project_id, ticket_id)
    ]
    assert kinds == ["restart", "moved"]
    assert all("Work may be lost" not in request.text for _, request in delivery.sent)


class _RefusingDelivery(_RecordingDelivery):
    """Stands in for a session plane that defers every turn, as one does for a busy session."""

    async def deliver(self, session_id: str, request: TurnDeliveryRequest) -> bool:
        await super().deliver(session_id, request)
        return False


def _lead_wakes(delivery: _RecordingDelivery) -> list[str]:
    return [r.text for _, r in delivery.sent if "Tickets waiting on you" in r.text]


def _lead_ticket(board: Any, db_uri: str, title: str) -> Any:
    """A ticket in the first stage assigned to the board's coordinator, as an agent files it."""
    return board.tickets.create_ticket(
        board.project_id,
        title=title,
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, board.project_id),
        labels=[{"key": "assignee", "value": identity_assignee(board.roles.router)}],
    )


@pytest.mark.asyncio
async def test_an_idle_coordinator_is_woken_for_its_waiting_tickets_then_started_fresh(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    waiting = _lead_ticket(board, db_uri, "Mitigate the failing export")
    starts, delivery = _RoleStarts(db_uri), _RecordingDelivery()
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    # Just filed, the ticket is the coordinator's to take in its own time.
    await watch.check_once()
    assert delivery.sent == []

    # Left waiting while the coordinator sits idle: it's woken, with the ticket named.
    clock[0] += LEAD_BACKLOG_S + 1
    await watch.check_once()
    assert [target for target, _ in delivery.sent] == [board.coordinator]
    brief = delivery.sent[0][1].text
    assert "Tickets waiting on you" in brief
    assert f"T-{waiting.number} “Mitigate the failing export”" in brief

    # Within the grace nothing more happens.
    clock[0] += LEAD_WAKE_GRACE_S - 10
    await watch.check_once()
    assert len(delivery.sent) == 1
    assert starts.calls == []

    # The wake moved nothing, so the turn never ran: its session is retired and a fresh
    # one started, with a line on the ticket.
    clock[0] += 20
    await watch.check_once()
    assert starts.replacing == [board.coordinator]
    assert starts.calls == [board.roles.router]
    lines = _watch_events(board.tickets, board.project_id, waiting.id)
    assert [event.payload[MARKER_KEY]["kind"] for event in lines] == ["revive"]
    assert [target for target, _ in delivery.sent][-1] == starts.started[0]

    # The fresh session is left to its brief while it starts, not woken and retired again.
    sent = len(delivery.sent)
    clock[0] += LEAD_BACKLOG_S + 1
    await watch.check_once()
    clock[0] += LEAD_WAKE_GRACE_S + 1
    await watch.check_once()
    assert len(delivery.sent) == sent
    assert starts.replacing == [board.coordinator]

    # Once it has had that while, the ticket it still hasn't taken wakes it.
    clock[0] += RESTART_COOLDOWN_S
    await watch.check_once()
    assert [target for target, _ in delivery.sent[sent:]] == [starts.started[0]]
    assert len(_lead_wakes(delivery)) == 2


@pytest.mark.asyncio
async def test_a_coordinator_that_hands_its_ticket_off_is_not_restarted_or_woken_again(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    waiting = _lead_ticket(board, db_uri, "Review the queue change")
    kept = _lead_ticket(board, db_uri, "Plan next quarter")
    starts, delivery = _RoleStarts(db_uri), _RecordingDelivery()
    clock = [time.time() + LEAD_BACKLOG_S + 1]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    await watch.check_once()
    assert len(delivery.sent) == 1

    # The woken coordinator hands one ticket to a specialist and leaves the other.
    board.tickets.update_ticket(
        board.project_id,
        waiting.id,
        actor=EventActor(user_id=ALICE),
        labels=[{"key": "assignee", "value": identity_assignee(board.builder)}],
    )
    clock[0] += LEAD_WAKE_GRACE_S + 1
    await watch.check_once()
    assert starts.calls == []

    # The ticket it kept isn't raised again on every pass, only after a long while.
    def wakes() -> list[str]:
        return _lead_wakes(delivery)

    clock[0] += LEAD_BACKLOG_S
    await watch.check_once()
    assert len(wakes()) == 1
    clock[0] += LEAD_REWAKE_S
    await watch.check_once()
    assert len(wakes()) == 2
    assert f"T-{kept.number}" in wakes()[1]
    assert f"T-{waiting.number}" not in wakes()[1]


@pytest.mark.asyncio
async def test_a_coordinator_that_never_takes_its_tickets_is_handed_to_a_person_at_the_cap(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    waiting = _lead_ticket(board, db_uri, "Answer the customer")
    starts, delivery = _RoleStarts(db_uri), _RecordingDelivery()
    clock = [time.time() + LEAD_BACKLOG_S + 1]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    # Each fresh session it gets is woken and again moves nothing.
    for _ in range(BOARD_REVIVES_PER_WINDOW + 1):
        await watch.check_once()
        clock[0] += LEAD_WAKE_GRACE_S + 1
        await watch.check_once()
        clock[0] += RESTART_COOLDOWN_S + LEAD_BACKLOG_S + 1
    assert len(starts.calls) == BOARD_REVIVES_PER_WINDOW
    # One question for a person, on the board's oldest open task, naming why.
    flags = [
        label_value(board.tickets.get_ticket(board.project_id, ticket_id), STUCK_LABEL)
        for ticket_id in (board.ticket.id, waiting.id)
    ]
    assert [flag for flag in flags if flag] == [
        "the coordinator doesn't take the tickets assigned to it, even when started again"
    ]


@pytest.mark.asyncio
async def test_a_coordinator_that_works_after_its_wake_is_not_restarted(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    _lead_ticket(board, db_uri, "Triage the alerts")
    starts, delivery = _RoleStarts(db_uri), _RecordingDelivery()
    clock = [time.time() + LEAD_BACKLOG_S + 1]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    await watch.check_once()
    assert len(_lead_wakes(delivery)) == 1

    # The turn ran, still reading the board, though no ticket has moved yet.
    _write_at(board.conversations, board.coordinator, clock[0] + 5, _tool_call(1))
    clock[0] += LEAD_WAKE_GRACE_S + 1
    await watch.check_once()
    clock[0] += LEAD_WAKE_GRACE_S + 1
    await watch.check_once()
    assert starts.calls == []
    assert len(_lead_wakes(delivery)) == 1


@pytest.mark.asyncio
async def test_a_wake_the_session_plane_defers_is_sent_again_rather_than_counted_as_unrun(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    _lead_ticket(board, db_uri, "Reply to the reviewer")
    starts, delivery = _RoleStarts(db_uri), _RefusingDelivery()
    clock = [time.time() + LEAD_BACKLOG_S + 1]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    await watch.check_once()
    clock[0] += LEAD_WAKE_GRACE_S + 1
    await watch.check_once()
    assert starts.calls == []
    assert len(_lead_wakes(delivery)) == 2


@pytest.mark.asyncio
async def test_the_question_at_the_cap_stays_until_a_person_clears_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    _lead_ticket(board, db_uri, "Answer the customer")
    starts, delivery = _RoleStarts(db_uri), _RecordingDelivery()
    clock = [time.time() + LEAD_BACKLOG_S + 1]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )
    for _ in range(BOARD_REVIVES_PER_WINDOW + 1):
        await watch.check_once()
        clock[0] += LEAD_WAKE_GRACE_S + 1
        await watch.check_once()
        clock[0] += RESTART_COOLDOWN_S + LEAD_BACKLOG_S + 1

    def flagged() -> list[Any]:
        open_tickets = board.tickets.list_tickets(board.project_id, limit=50).items
        return [t for t in open_tickets if label_value(t, STUCK_LABEL)]

    [flag] = flagged()
    wakes = len(_lead_wakes(delivery))

    # Later passes leave the question, and neither wake nor start the coordinator again,
    # even from a watch that starts over, as after a deploy.
    restarted = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )
    for current in (watch, restarted, restarted):
        await current.check_once()
        clock[0] += LEAD_WAKE_GRACE_S + 1
    assert [t.id for t in flagged()] == [flag.id]
    assert len(starts.calls) == BOARD_REVIVES_PER_WINDOW
    assert len(_lead_wakes(delivery)) == wakes

    # Once the person clears it, the coordinator is woken for the ticket again.
    board.tickets.update_ticket(
        board.project_id,
        flag.id,
        actor=EventActor(user_id=ALICE),
        labels=[label for label in flag.labels if label.get("key") != STUCK_LABEL],
    )
    clock[0] += LEAD_BACKLOG_S + 1
    await restarted.check_once()
    assert len(_lead_wakes(delivery)) == wakes + 1


@pytest.mark.asyncio
async def test_a_coordinator_no_connected_host_can_replace_keeps_one_flag_until_it_works(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    waiting = _lead_ticket(board, db_uri, "Rotate the keys")
    starts, delivery = _RoleStarts(db_uri), _RecordingDelivery()
    starts.no_host = True
    clock = [time.time() + LEAD_BACKLOG_S + 1]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    await watch.check_once()
    clock[0] += LEAD_WAKE_GRACE_S + 1
    await watch.check_once()
    assert starts.calls == [board.roles.router]

    def flag() -> str | None:
        return label_value(board.tickets.get_ticket(board.project_id, waiting.id), STUCK_LABEL)

    assert flag() == "no connected host can run the coordinator"

    # The session it couldn't replace still reads healthy, but the question stays, and
    # the coordinator is neither woken again nor tried again.
    for _ in range(4):
        clock[0] += RESTART_COOLDOWN_S + LEAD_WAKE_GRACE_S + 1
        await watch.check_once()
    assert flag() == "no connected host can run the coordinator"
    assert starts.calls == [board.roles.router]
    assert len(_lead_wakes(delivery)) == 1

    # Once its host is back and it works again, the question is cleared.
    _write_at(board.conversations, board.coordinator, clock[0] + 1, _tool_call(1))
    clock[0] += 2
    await watch.check_once()
    await watch.check_once()
    assert flag() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["connected", "none"])
async def test_a_coordinator_that_never_got_a_host_is_started_again_or_flagged_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
    host: str,
) -> None:
    """A coordinator session with no host and no runner reads idle, but nothing runs it."""
    board = await _board_with_work(client_for, db_uri)
    hostless = _role_session(db_uri, board.project_id, board.roles.router)
    waiting = _lead_ticket(board, db_uri, "Triage the import errors")
    starts, delivery = _RoleStarts(db_uri), _RecordingDelivery()
    starts.no_host = host == "none"
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )

    # While its start may still be binding a host, it's left alone.
    await watch.check_once()
    assert starts.calls == []

    # Past that wait it's started again in its place, not woken: a wake would only queue.
    clock[0] += IDENTITY_START_TIMEOUT_SECONDS + 1
    await watch.check_once()
    assert starts.replacing == [hostless]
    assert [target for target, _ in delivery.sent if target == hostless] == []

    def stuck_lines() -> list[Any]:
        return [
            event
            for ticket in (board.ticket, waiting)
            for event in _watch_events(board.tickets, board.project_id, ticket.id)
            if event.payload[MARKER_KEY]["kind"] == "stuck"
        ]

    if host == "connected":
        assert len(starts.started) == 1
        assert stuck_lines() == []
        return
    # No host can take it: one question, however many passes follow, and no wake meanwhile.
    for _ in range(3):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    assert len(stuck_lines()) == 1
    assert stuck_lines()[0].payload[MARKER_KEY]["cause"] == "no_host"
    assert _lead_wakes(delivery) == []


@pytest.mark.asyncio
async def test_a_restarted_coordinator_is_woken_for_the_tickets_its_predecessor_left(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    waiting = _lead_ticket(board, db_uri, "Mitigate the failing export")
    starts, delivery = _RoleStarts(db_uri), _RecordingDelivery()
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        delivery,
        start_role=starts,
        clock=lambda: clock[0],
    )
    clock[0] += LEAD_BACKLOG_S + 1
    await watch.check_once()
    assert [target for target, _ in delivery.sent] == [board.coordinator]

    # Its runner drops before the wake runs: the coordinator is started again.
    board.conversations.set_labels(
        board.coordinator, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "disconnected"}
    )
    clock[0] += 1
    await watch.check_once()
    assert len(starts.started) == 1
    fresh = starts.started[0]

    # Its brief didn't move the ticket, so once it has had the cooldown it's woken for it.
    for _ in range(2):
        clock[0] += RESTART_COOLDOWN_S + 1
        await watch.check_once()
    wakes = [
        r.text for target, r in delivery.sent if target == fresh and "Tickets waiting" in r.text
    ]
    assert len(wakes) == 1
    assert f"T-{waiting.number} “Mitigate the failing export”" in wakes[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("placement", ["sandbox", "named host"])
async def test_a_coordinator_whose_start_places_it_elsewhere_is_not_replaced_for_no_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
    placement: str,
) -> None:
    """A sandbox still provisioning, or a role on a board that names its host, is left be."""
    board = await _board_with_work(client_for, db_uri)
    store = SqlAlchemyProjectStore(db_uri)
    project = store.get(board.project_id, user_id=ALICE)
    assert project is not None
    host = "__sandbox__" if placement == "sandbox" else uuid.uuid4().hex
    store.update(board.project_id, user_id=ALICE, config={**project.config, "host_id": host})
    starting = _role_session(db_uri, board.project_id, board.roles.router)
    if placement == "sandbox":
        board.conversations.set_labels(starting, {STARTUP_LABEL: "pending"})
    starts = _RoleStarts(db_uri)
    clock = [time.time()]
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: clock[0],
    )

    for _ in range(3):
        clock[0] += IDENTITY_START_TIMEOUT_SECONDS + 1
        await watch.check_once()
    assert starts.replacing == []
    assert starts.calls == []


@pytest.mark.asyncio
async def test_a_coordinator_cut_with_no_host_to_restart_it_on_is_flagged_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board_with_work(client_for, db_uri)
    starts = _RoleStarts(db_uri)
    starts.no_host = True
    clock = [time.time() + BOARD_CUT_AFTER_S + 60]
    # Its host restarted under it after a long run, and no other host is connected.
    board.conversations.set_labels(board.coordinator, _cut_by_restart(clock[0] - 30))
    watch = FailureWatch(
        board.factory,
        board.conversations,
        _RecordingDelivery(),
        start_role=starts,
        clock=lambda: clock[0],
    )

    def stuck() -> list[Any]:
        return [
            event
            for event in _watch_events(board.tickets, board.project_id, board.ticket.id)
            if event.payload[MARKER_KEY]["kind"] == "stuck"
        ]

    # Asked at the first try, and not again on the next.
    for tries in (1, 2):
        await watch.check_once()
        assert len(starts.calls) == tries
        assert len(stuck()) == 1
        assert stuck()[0].payload[MARKER_KEY]["cause"] == "no_host"
        clock[0] += RESTART_COOLDOWN_S + 1


@pytest.mark.asyncio
async def test_a_stuck_task_that_reaches_done_drops_its_flag_and_its_question(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    ctx = await _ticket_with_worker(client_for, db_uri, urgent=False)
    ctx.conversations.set_labels(ctx.worker, _BUDGET_FAILURE)
    watch = FailureWatch(
        ctx.factory, ctx.conversations, _RecordingDelivery(), clock=lambda: time.time() + 120
    )
    await watch.check_once()
    assert {STUCK_LABEL, "needs-human"} <= _ticket_flags(ctx)
    path = f"/v1/projects/{ctx.project_id}/tickets/{ctx.ticket.id}"
    asking = await ctx.client.get(path, headers=HEADERS)
    assert asking.status_code == 200, asking.text
    assert asking.json()["ask"] is not None

    # The work finished anyway: a done task is stuck on nothing and asks nothing.
    done = await ctx.client.patch(path, json={"stage_id": "done"}, headers=HEADERS)
    assert done.status_code == 200, done.text
    assert not {STUCK_LABEL, STUCK_VIA_LABEL, "needs-human"} & _ticket_flags(ctx)
    closed = await ctx.client.get(path, headers=HEADERS)
    assert closed.status_code == 200, closed.text
    assert closed.json()["ask"] is None
    assert closed.json()["completed_at"] is not None


@pytest.mark.asyncio
async def test_a_task_stuck_on_another_agents_sub_task_names_that_agent_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id = _agent_project(db_uri)
    builder_id = _agent_project(db_uri, name="Builder", builtin=None)
    for project_id in (omni_id, builder_id):
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    omni = SqlAlchemyProjectStore(db_uri).get(omni_id, user_id=ALICE)
    builder = SqlAlchemyProjectStore(db_uri).get(builder_id, user_id=ALICE)
    assert omni is not None and builder is not None
    working = project_stages(factory_settings(omni.config)).stages[1].id
    task = tickets.create_ticket(
        omni_id,
        title="Build the TODO counter",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=working,
    )
    # Builder numbers its own tickets, so its request is a T-1 too.
    request = tickets.create_ticket(
        builder_id,
        title="Build the TODO counter",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=project_stages(factory_settings(builder.config)).stages[1].id,
        labels=[{"key": STUCK_LABEL, "value": "No connected host can run the back office"}],
    )
    assert task.number == request.number
    assert tickets.place_child(
        TicketRef(omni_id, task.id),
        TicketRef(builder_id, request.id),
        position=None,
        actor=EventActor(user_id=ALICE),
    )

    watch = FailureWatch(
        factory, conversations, _RecordingDelivery(), clock=lambda: time.time() + 120
    )
    await watch.check_once()

    stored = tickets.get_ticket(omni_id, task.id)
    assert stored is not None
    reason = label_value(stored, STUCK_LABEL)
    assert (
        reason
        == f"waiting on Builder's T-{request.number}: no connected host can run the back office"
    )
    line = outcome_line(f"T-{task.number}", "stuck", reason)
    assert line.count("is stuck") == 1, line
