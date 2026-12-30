"""A worker that stays down after its restarts goes to the board, not to the person.

Runs through the real server app: its Factory runtime, stores, Tasks list and answer route.
Only turn delivery is a recorder, since no session runner runs here to take a turn. Tasks
whose workers stopped for one cause must be one notice to the coordinator with a count, and
no Needs you rows. The person is asked only when the work is Urgent or no coordinator can
take it, in plain words with one-click answers, never to check a session or remove a label.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.factory.assignees import identity_assignee, project_roles
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.priority import PRIORITY_URGENT
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.failure_watch import (
    MAX_RESTARTS,
    RESTART_COOLDOWN_S,
    STUCK_LABEL,
    URGENT_MAX_RESTARTS,
    FailureWatch,
    label_value,
)
from omnigent.server.auth import LEVEL_OWNER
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
from tests.server.test_omni_failure_watch import (
    _RecordingDelivery,
    _role_session,
    _ticket_worker,
    _watch_events,
)

pytestmark = pytest.mark.asyncio

#: The words the person must never be given: a chore only the board can do.
CHORES = ("check its session", "remove the stuck label")


class _Board:
    """An activated agent board with a coordinator session and a Builder role."""

    def __init__(self, client: Any, db_uri: str, project_id: str) -> None:
        self.client = client
        self.db_uri = db_uri
        self.project_id = project_id
        self.factory = client._transport.app.state.factory
        self.conversations = SqlAlchemyConversationStore(db_uri)
        self.tickets = SqlAlchemyProjectTicketStore(db_uri)
        self.builder = SqlAlchemyProjectIdentityStore(db_uri).create_identity(
            project_id, actor_user_id=ALICE, name="Builder", agent_id=IDENTITY_AGENT_ID
        )
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        self.project = project
        roles = project_roles(self.factory.identities, project)
        assert roles.router is not None
        self.router = roles.router
        self.coordinator = _role_session(db_uri, project_id, roles.router)
        # Owned by the board's owner, as a started coordinator is, so it counts as running.
        permissions = SqlAlchemyPermissionStore(db_uri)
        permissions.ensure_user(ALICE)
        permissions.grant(ALICE, self.coordinator, LEVEL_OWNER)
        self.building = project_stages(factory_settings(project.config)).stages[1]
        self.clock = [time.time()]
        self.delivery = _RecordingDelivery()
        self.watch = FailureWatch(
            self.factory, self.conversations, self.delivery, clock=lambda: self.clock[0]
        )

    def task(
        self, title: str, *, priority: int | None = None, role: str | None = None
    ) -> tuple[str, str]:
        """A task in Build with a worker for *role* (the Builder's), killed at once."""
        role = role or self.builder.id
        self.clock[0] += 1
        ticket = self.tickets.create_ticket(
            self.project_id,
            title=title,
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=self.building.id,
            labels=[{"key": "assignee", "value": identity_assignee(role)}],
            **({"priority": priority} if priority is not None else {}),
        )
        worker = _ticket_worker(self.db_uri, self.project_id, ticket.id, role)
        self.conversations.set_labels(worker, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"})
        return ticket.id, worker

    async def run_out_of_restarts(self, limit: int = MAX_RESTARTS) -> None:
        for _ in range(limit + 2):
            self.clock[0] += RESTART_COOLDOWN_S + 1
            await self.watch.check_once()

    def labels(self, ticket_id: str) -> dict[str, str]:
        stored = self.tickets.get_ticket(self.project_id, ticket_id)
        assert stored is not None
        return {label["key"]: label["value"] for label in stored.labels}

    def notices(self, header: str) -> list[tuple[str, str]]:
        return [
            (target, request.text)
            for target, request in self.delivery.sent
            if header in request.text.splitlines()[0]
        ]

    async def listed(self) -> dict[str, Any]:
        listed = await self.client.get("/v1/factory/tasks", headers=HEADERS)
        assert listed.status_code == 200, listed.text
        return listed.json()

    async def still_down_ask(self) -> dict[str, Any] | None:
        listed = await self.listed()
        wanted = f"still_down:{self.project_id}"
        return next((ask for ask in listed["recovery_asks"] if ask["id"] == wanted), None)


async def _board(client_for: Any, db_uri: str) -> _Board:  # noqa: F811
    client = client_for("factory")
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    return _Board(client, db_uri, project_id)


async def test_workers_down_for_one_cause_are_one_coordinator_notice_and_no_needs_you(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board(client_for, db_uri)
    ids = [board.task(title)[0] for title in ("Renew the cert", "Move the bucket", "Tag v2")]

    await board.run_out_of_restarts()

    for ticket_id in ids:
        labels = board.labels(ticket_id)
        assert labels[STUCK_LABEL] == f"{MAX_RESTARTS} restarts didn't help: its session failed"
        # Nothing is asked of the person.
        assert "needs-human" not in labels
        lines = [
            event.payload["text"]
            for event in _watch_events(board.tickets, *_ref(board, ticket_id))
        ]
        assert lines[-1] == (
            "Sent to the coordinator to retry or cancel, with 2 other tasks stopped the same way."
        )

    # One notice for the one cause, to the coordinator, naming the three oldest first.
    told = board.notices("Workers still down")
    assert [target for target, _ in told] == [board.coordinator]
    text = told[0][1]
    numbers = [board.tickets.get_ticket(board.project_id, ticket_id).number for ticket_id in ids]
    assert (
        f"3 tasks stopped because the worker stayed down after its restarts: its session "
        f"failed. Oldest first: {', '.join(f'T-{n}' for n in numbers)}."
    ) in text
    assert "remove its stuck label" in text and "cancelled stage" in text
    # Later passes don't tell it again.
    await board.run_out_of_restarts()
    assert len(board.notices("Workers still down")) == 1

    # The person's Tasks list has no Needs you rows and no question for these.
    listed = await board.listed()
    rows = [row for row in listed["data"] if row["id"] in ids]
    assert len(rows) == 3 and not any(row["needs_you"] for row in rows)
    assert await board.still_down_ask() is None

    # The coordinator retries one by lifting its flag: it gets its restarts again.
    first = ids[0]
    labels = board.labels(first)
    board.tickets.update_ticket(
        board.project_id,
        first,
        actor=EventActor(user_id=ALICE, agent_id=board.router, session_id=board.coordinator),
        labels=[{"key": k, "value": v} for k, v in labels.items() if k != STUCK_LABEL],
    )
    before = len(board.notices("Worker down"))
    board.clock[0] += RESTART_COOLDOWN_S + 1
    await board.watch.check_once()
    assert len(board.notices("Worker down")) == before + 1


def _ref(board: _Board, ticket_id: str) -> tuple[str, str]:
    return board.project_id, ticket_id


async def test_urgent_work_still_down_is_one_plain_question_whose_answers_act(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board(client_for, db_uri)
    retried, _ = board.task("Rotate the signing key", priority=PRIORITY_URGENT)
    cancelled, _ = board.task("Revoke the old token", priority=PRIORITY_URGENT)

    await board.run_out_of_restarts(URGENT_MAX_RESTARTS)

    ask = await board.still_down_ask()
    assert ask is not None
    assert ask["question"] == (
        f"{board.project.name} couldn't keep its work running, so 2 tasks stopped."
    )
    assert not any(chore in ask["question"].lower() for chore in CHORES)
    assert [option["label"] for option in ask["options"]] == ["Try again", "Cancel 2 tasks"]
    covered = {ref["ticket_id"] for ref in ask["ticket_ids"]}
    assert covered == {retried, cancelled}
    for ticket_id in covered:
        # The early Urgent ask gave way: the question is the Tasks list's one, not a label.
        assert "needs-human" not in board.labels(ticket_id)

    answered = await board.client.post(
        f"/v1/omni-agents/recovery-asks/{ask['id']}/answer",
        headers=HEADERS,
        json={"option": "retry"},
    )
    assert answered.status_code == 200, answered.text
    for ticket_id in covered:
        assert STUCK_LABEL not in board.labels(ticket_id)
    assert await board.still_down_ask() is None
    # Retried: the watch restarts the workers again.
    before = len(board.notices("Worker down"))
    board.clock[0] += RESTART_COOLDOWN_S + 1
    await board.watch.check_once()
    assert len(board.notices("Worker down")) == before + 2

    # Down again: Cancel cancels the tasks.
    await board.run_out_of_restarts(URGENT_MAX_RESTARTS)
    ask = await board.still_down_ask()
    assert ask is not None
    answered = await board.client.post(
        f"/v1/omni-agents/recovery-asks/{ask['id']}/answer",
        headers=HEADERS,
        json={"option": "cancel"},
    )
    assert answered.status_code == 200, answered.text
    stages = project_stages(factory_settings(board.project.config))
    for ticket_id in covered:
        stored = board.tickets.get_ticket(board.project_id, ticket_id)
        assert stored is not None
        assert stages.get(stored.stage_id).outcome == "cancelled"
    assert await board.still_down_ask() is None


async def test_with_no_coordinator_to_tell_the_person_is_asked_plainly(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board(client_for, db_uri)
    # The coordinator's own work: when its worker stays down there's no one else to tell.
    ticket_id, _ = board.task("Renew the cert", role=board.router)

    await board.run_out_of_restarts()

    assert "needs-human" not in board.labels(ticket_id)
    assert board.notices("Workers still down") == []
    ask = await board.still_down_ask()
    assert ask is not None
    assert [ref["ticket_id"] for ref in ask["ticket_ids"]] == [ticket_id]
    assert [option["label"] for option in ask["options"]] == ["Try again", "Cancel the task"]


async def test_an_older_builds_label_chore_is_taken_back_and_sent_to_the_coordinator(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board(client_for, db_uri)
    ticket_id, _ = board.task("Renew the cert")
    await board.run_out_of_restarts()
    # As an older build left it: the flag plus a question asking the person to do the chore.
    stored = board.tickets.get_ticket(board.project_id, ticket_id)
    assert stored is not None
    old = (
        f"The worker on T-{stored.number} is still down after {MAX_RESTARTS} restarts. "
        "Check its session, then remove the stuck label to let it be retried."
    )
    board.tickets.update_ticket(
        board.project_id,
        ticket_id,
        actor=EventActor(user_id=ALICE),
        labels=[*stored.labels, {"key": "needs-human", "value": old}],
    )
    row = next(row for row in (await board.listed())["data"] if row["id"] == ticket_id)
    assert row["needs_you"] is True
    board.delivery.sent.clear()

    board.clock[0] += RESTART_COOLDOWN_S + 1
    await board.watch.check_once()

    labels = board.labels(ticket_id)
    assert "needs-human" not in labels and STUCK_LABEL in labels
    assert label_value(board.tickets.get_ticket(board.project_id, ticket_id), STUCK_LABEL)
    row = next(row for row in (await board.listed())["data"] if row["id"] == ticket_id)
    assert row["needs_you"] is False
    told = board.notices("Workers still down")
    assert [target for target, _ in told] == [board.coordinator]
    assert f"T-{stored.number}" in told[0][1]


async def test_a_coordinator_notice_that_fails_is_sent_on_the_next_pass(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board(client_for, db_uri)
    ticket_id, _ = board.task("Renew the cert")
    deliver = board.delivery.deliver
    failing = [True]

    async def flaky(session_id: str, request: Any) -> bool:
        if failing[0] and "Workers still down" in request.text.splitlines()[0]:
            raise RuntimeError("session plane unavailable")
        return await deliver(session_id, request)

    board.delivery.deliver = flaky  # type: ignore[method-assign]
    await board.run_out_of_restarts()
    assert STUCK_LABEL in board.labels(ticket_id)
    assert board.notices("Workers still down") == []
    lines = [
        event.payload["text"] for event in _watch_events(board.tickets, *_ref(board, ticket_id))
    ]
    assert not any(line.startswith("Sent to the coordinator") for line in lines)

    failing[0] = False
    board.clock[0] += RESTART_COOLDOWN_S + 1
    await board.watch.check_once()
    assert [target for target, _ in board.notices("Workers still down")] == [board.coordinator]
    lines = [
        event.payload["text"] for event in _watch_events(board.tickets, *_ref(board, ticket_id))
    ]
    assert lines[-1] == "Sent to the coordinator to retry or cancel."
    # Told once: later passes leave it.
    await board.run_out_of_restarts()
    assert len(board.notices("Workers still down")) == 1


async def test_a_person_flagging_it_first_ends_the_urgent_ask_without_telling_the_coordinator(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    board = await _board(client_for, db_uri)
    ticket_id, _ = board.task("Rotate the signing key", priority=PRIORITY_URGENT)
    board.clock[0] += RESTART_COOLDOWN_S + 1
    await board.watch.check_once()
    labels = board.labels(ticket_id)
    assert "needs-human" in labels
    # A person asks their own question on it before the restarts run out.
    board.tickets.update_ticket(
        board.project_id,
        ticket_id,
        actor=EventActor(user_id=ALICE),
        labels=[
            *[{"key": k, "value": v} for k, v in labels.items() if k != "needs-human"],
            {"key": "needs-human", "value": "Is the old key still in use?"},
        ],
    )

    await board.run_out_of_restarts(URGENT_MAX_RESTARTS)

    assert board.labels(ticket_id)["needs-human"] == "Is the old key still in use?"
    assert board.notices("Workers still down") == []
