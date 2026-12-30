"""A task spins by one rule everywhere it shows: in progress and an agent's, and neither
waiting on a person nor stuck. The Tasks list and the sidebar both read the server's answer,
and these tests hold the two to the same answer.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.assignees import ASSIGNEE_LABEL, Roles, identity_assignee
from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.factory.task_spin import assigned_to_agent
from omnigent.factory.ticket_store import EventActor, TicketRef
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.task_projects import TASK_PROJECT_CONFIG_KEY, TASK_PROJECT_LABEL
from omnigent.omni_agents.working import clear_busy_cache
from omnigent.server.auth import LEVEL_EDIT, LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401 -- shared fixture
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_omni_hand_off_link import _boards, _stages

#: The stage an open task sits in once work has begun; the first stage is not started.
_IN_PROGRESS = 1


@pytest.fixture(autouse=True)
def _fresh_busy_answers() -> None:
    clear_busy_cache()


def _task(
    factory: Any, db_uri: str, project_id: str, stage: int, labels: Any = (), user: str = ALICE
) -> Any:
    stage_id = _stages(db_uri, project_id).stages[stage].id
    return factory.tickets.create_ticket(
        project_id,
        title="Task",
        description="",
        actor=EventActor(user_id=user),
        requested_by=user,
        stage_id=stage_id,
        labels=list(labels),
    )


def _worker(db_uri: str, factory: Any, board: str, ticket_id: str, *, prompt: bool = False) -> str:
    """A session of Alice's linked to the ticket as its worker, stopped on a prompt if asked."""
    conversations = SqlAlchemyConversationStore(db_uri)
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    worker = conversations.create_conversation(
        title="Worker", agent_id=IDENTITY_AGENT_ID, project_id=board
    )
    permissions.grant(ALICE, worker.id, LEVEL_OWNER)
    conversations.set_labels(worker.id, {TICKET_WORKER_LABEL_KEY: ticket_id})
    factory.tickets.link_session(board, ticket_id, worker.id)
    if prompt:
        conversations.set_pending_elicitation_count(worker.id, 1)
    return worker.id


def _rows(factory: Any, board: str | None = None) -> list[dict[str, Any]]:
    if board is None:
        return list_tasks(factory, ALICE, show="mine", done_days=365)["data"]
    return list_tasks(factory, ALICE, project_id=board, agent_filter="all", done_days=0)["data"]


def _row(factory: Any, ticket_id: str) -> dict[str, Any]:
    matches = [row for row in _rows(factory) if row["id"] == ticket_id]
    assert len(matches) == 1, [row["id"] for row in _rows(factory)]
    return matches[0]


async def _busy_agents(client: Any) -> list[str]:
    response = await client.get("/v1/omni-agents/working", headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()["agents"]


async def _spins_and_busy(client: Any, factory: Any, board: str, ticket_id: str) -> bool:
    """Whether the task spins on the Tasks list, after asserting the sidebar agrees with
    the list about the board as a whole."""
    rows = _rows(factory, board)
    spinning = any(row["id"] == ticket_id and row["spinning"] for row in rows)
    clear_busy_cache()
    assert (board in await _busy_agents(client)) == any(row["spinning"] for row in rows)
    return spinning


@pytest.mark.asyncio
async def test_in_progress_agent_task_spins_with_no_worker_running(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    task = _task(factory, db_uri, builder_id, _IN_PROGRESS)

    row = _row(factory, task.id)
    assert row["state"] == "in_progress"
    assert row["running"] is False
    assert row["spinning"] is True


@pytest.mark.asyncio
async def test_task_not_started_done_waiting_or_stuck_does_not_spin(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    not_started = _task(factory, db_uri, builder_id, 0)
    done = _task(factory, db_uri, builder_id, -1)
    waiting = _task(
        factory, db_uri, builder_id, _IN_PROGRESS, [{"key": NEEDS_HUMAN_LABEL, "value": ""}]
    )
    stuck = _task(
        factory,
        db_uri,
        builder_id,
        _IN_PROGRESS,
        [{"key": STUCK_LABEL, "value": "the login expired"}],
    )

    assert _row(factory, not_started.id)["spinning"] is False
    assert _row(factory, done.id)["spinning"] is False
    assert _row(factory, waiting.id)["spinning"] is False
    assert _row(factory, stuck.id)["spinning"] is False


@pytest.mark.asyncio
async def test_parent_spins_through_an_in_progress_sub_task_on_another_board(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    # Not started itself, so only its sub-task on the other board can make it spin.
    parent = _task(factory, db_uri, builder_id, 0)
    child = _task(factory, db_uri, omni_id, _IN_PROGRESS)
    factory.tickets.place_child(
        TicketRef(builder_id, parent.id),
        TicketRef(omni_id, child.id),
        position=None,
        actor=EventActor(),
    )

    assert _row(factory, parent.id)["spinning"] is True


@pytest.mark.asyncio
async def test_sidebar_counts_an_agent_with_a_spinning_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    _task(factory, db_uri, builder_id, _IN_PROGRESS)
    _task(factory, db_uri, builder_id, _IN_PROGRESS, [{"key": NEEDS_HUMAN_LABEL, "value": ""}])

    assert await _busy_agents(client) == [builder_id]


@pytest.mark.asyncio
async def test_a_person_or_a_missing_role_assignee_is_not_an_agents_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    to_person = _task(
        factory,
        db_uri,
        builder_id,
        _IN_PROGRESS,
        [{"key": ASSIGNEE_LABEL, "value": "dana@example.com"}],
    )
    to_missing = _task(
        factory,
        db_uri,
        builder_id,
        _IN_PROGRESS,
        [{"key": ASSIGNEE_LABEL, "value": identity_assignee(uuid.uuid4().hex)}],
    )
    unassigned = _task(factory, db_uri, builder_id, _IN_PROGRESS)

    assert _row(factory, to_person.id)["spinning"] is False
    assert _row(factory, to_missing.id)["spinning"] is False
    assert _row(factory, unassigned.id)["spinning"] is True


@pytest.mark.asyncio
async def test_a_prompt_on_the_worker_stops_its_task_spinning(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    task = _task(factory, db_uri, builder_id, _IN_PROGRESS)
    _worker(db_uri, factory, builder_id, task.id, prompt=True)

    assert _row(factory, task.id)["spinning"] is False
    assert await _spins_and_busy(client, factory, builder_id, task.id) is False


@pytest.mark.asyncio
async def test_sidebar_agrees_with_the_list_on_a_parent_and_its_sub_task_on_another_board(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)

    # A parent whose sub-task waits on a prompt: the sub-task doesn't spin, and neither does
    # a parent that hasn't started.
    parent = _task(factory, db_uri, builder_id, 0)
    waiting = _task(factory, db_uri, omni_id, _IN_PROGRESS)
    _worker(db_uri, factory, omni_id, waiting.id, prompt=True)
    factory.tickets.place_child(
        TicketRef(builder_id, parent.id),
        TicketRef(omni_id, waiting.id),
        position=None,
        actor=EventActor(),
    )
    assert await _spins_and_busy(client, factory, builder_id, parent.id) is False

    # A first-stage sub-task that has a worker has started, so its parent spins through it.
    started = _task(factory, db_uri, omni_id, 0)
    _worker(db_uri, factory, omni_id, started.id)
    factory.tickets.place_child(
        TicketRef(builder_id, parent.id),
        TicketRef(omni_id, started.id),
        position=None,
        actor=EventActor(),
    )
    assert await _spins_and_busy(client, factory, builder_id, parent.id) is True

    # A stuck parent doesn't spin, its spinning sub-task notwithstanding.
    stuck = _task(
        factory, db_uri, builder_id, 0, [{"key": STUCK_LABEL, "value": "the login expired"}]
    )
    factory.tickets.place_child(
        TicketRef(builder_id, stuck.id),
        TicketRef(omni_id, _task(factory, db_uri, omni_id, _IN_PROGRESS).id),
        position=None,
        actor=EventActor(),
    )
    assert await _spins_and_busy(client, factory, builder_id, stuck.id) is False


def test_a_retired_role_assignee_is_not_an_agents_task() -> None:
    """A retired role's task is not the agent's, though the role still exists on the board."""
    role = uuid.uuid4().hex
    labels = [{"key": ASSIGNEE_LABEL, "value": identity_assignee(role)}]
    live = Roles(names={role: "Builder"})
    retired = Roles(names={role: "Builder"}, retired=frozenset({role}))

    assert assigned_to_agent(labels, agent_board=True, roles=live) is True
    assert assigned_to_agent(labels, agent_board=True, roles=retired) is False


@pytest.mark.asyncio
async def test_a_prompt_stops_the_task_spinning_for_the_person_who_asked_for_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Bob asked for the task and can't read the worker, yet the prompt blocks it for him too;
    he sees only the answer, not the session."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(builder_id, user_id=ALICE)
    SqlProjectShareProvider(db_uri).grant(project, BOB, LEVEL_EDIT, actor=ALICE)
    task = _task(factory, db_uri, builder_id, _IN_PROGRESS, user=BOB)
    _worker(db_uri, factory, builder_id, task.id, prompt=True)

    mine = list_tasks(factory, BOB, show="mine", done_days=365)["data"]
    (row,) = [r for r in mine if r["id"] == task.id]
    assert row["spinning"] is False
    assert row["worker_session_ids"] == []


@pytest.mark.asyncio
async def test_a_sub_task_with_a_missing_role_on_another_board_does_not_spin_its_parent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    parent = _task(factory, db_uri, builder_id, 0)
    child = _task(
        factory,
        db_uri,
        omni_id,
        _IN_PROGRESS,
        [{"key": ASSIGNEE_LABEL, "value": identity_assignee(uuid.uuid4().hex)}],
    )
    factory.tickets.place_child(
        TicketRef(builder_id, parent.id),
        TicketRef(omni_id, child.id),
        position=None,
        actor=EventActor(),
    )

    assert _row(factory, parent.id)["spinning"] is False


def _task_project(factory: Any, db_uri: str, board: str, parent_id: str) -> str:
    """A task project as scale_up leaves it: its config names the task, and the task carries
    its label. Built with the store calls scale_up makes, minus the lead it also starts."""
    project = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex,
        name="Project",
        user_id=ALICE,
        config={TASK_PROJECT_CONFIG_KEY: {"board": board, "ticket_id": parent_id}},
    )
    # Enabled as scale_up enables it, or the list doesn't read the project's sub-tasks.
    factory.settings.update(project.id, actor_user_id=ALICE, changes={"enabled": True})
    factory.refresh_project_gate(project.id, project)
    factory.tickets.update_ticket(
        board,
        parent_id,
        actor=EventActor(user_id=ALICE),
        labels=[{"key": TASK_PROJECT_LABEL, "value": project.id}],
    )
    return project.id


def _project_role(factory: Any, project_id: str) -> dict[str, str]:
    """A label assigning a task to a live role of the project's own board, as its lead does."""
    role = factory.identities.create_identity(project_id, actor_user_id=ALICE, name="Builder")
    return {"key": ASSIGNEE_LABEL, "value": identity_assignee(role.id)}


@pytest.mark.asyncio
async def test_parent_spins_through_its_projects_in_progress_sub_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    # Not started itself, so only its project's sub-task can make it spin.
    parent = _task(factory, db_uri, builder_id, 0)
    project_id = _task_project(factory, db_uri, builder_id, parent.id)
    child = _task(factory, db_uri, project_id, _IN_PROGRESS, [_project_role(factory, project_id)])
    factory.tickets.place_child(
        TicketRef(builder_id, parent.id),
        TicketRef(project_id, child.id),
        position=None,
        actor=EventActor(),
    )

    assert await _spins_and_busy(client, factory, builder_id, parent.id) is True
    assert builder_id in await _busy_agents(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("sub_task_stage", [-1, None], ids=["done", "no_sub_task"])
async def test_parent_does_not_spin_through_a_project_without_an_in_progress_sub_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
    sub_task_stage: int | None,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    parent = _task(factory, db_uri, builder_id, 0)
    project_id = _task_project(factory, db_uri, builder_id, parent.id)
    if sub_task_stage is not None:
        child = _task(
            factory, db_uri, project_id, sub_task_stage, [_project_role(factory, project_id)]
        )
        factory.tickets.place_child(
            TicketRef(builder_id, parent.id),
            TicketRef(project_id, child.id),
            position=None,
            actor=EventActor(),
        )

    assert await _spins_and_busy(client, factory, builder_id, parent.id) is False
    assert builder_id not in await _busy_agents(client)
