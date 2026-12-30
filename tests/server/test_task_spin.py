"""A task spins by one rule everywhere it shows: in progress and an agent's, and neither
waiting on a person nor stuck. The Tasks list and the sidebar both read the server's answer.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.factory.ticket_store import EventActor, TicketRef
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401 -- shared fixture
)
from tests.server.test_omni_hand_off_link import _boards, _stages

#: The stage an open task sits in once work has begun; the first stage is not started.
_IN_PROGRESS = 1


def _task(factory: Any, db_uri: str, project_id: str, stage: int, labels: Any = ()) -> Any:
    stage_id = _stages(db_uri, project_id).stages[stage].id
    return factory.tickets.create_ticket(
        project_id,
        title="Task",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=stage_id,
        labels=list(labels),
    )


def _row(factory: Any, ticket_id: str) -> dict[str, Any]:
    rows = list_tasks(factory, ALICE, show="mine", done_days=365)["data"]
    matches = [row for row in rows if row["id"] == ticket_id]
    assert len(matches) == 1, [row["id"] for row in rows]
    return matches[0]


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
    task = _task(factory, db_uri, builder_id, _IN_PROGRESS)
    waiting = _task(
        factory, db_uri, builder_id, _IN_PROGRESS, [{"key": NEEDS_HUMAN_LABEL, "value": ""}]
    )

    response = await client.get("/v1/omni-agents/working", headers=HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert {"project_id": builder_id, "ticket_id": task.id} in body["tasks"]
    assert {"project_id": builder_id, "ticket_id": waiting.id} not in body["tasks"]
    assert builder_id in body["agents"]
