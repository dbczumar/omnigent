"""A standing job's task worker starts with its ticket already moved, so its first call
isn't a stage move that waits on a prompt no one watches."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.system_actors import TASK_START_AGENT_ID
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.omni_agents.automations import SOURCE_TICKET_LABEL_KEY
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests.server.routes.test_factory_identity_sessions import client_for  # noqa: F401
from tests.server.test_factory_ticket_workers import _board, _caller, _settled


async def _started(
    client: Any, db_uri: str, *, handed_off: bool
) -> tuple[Any, Any, str, set[str | None]]:
    """A task for a role on an agent's board, as its worker first sees it."""
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    try:
        labels = [
            {"key": "assignee", "value": role_id},
            {"key": TASK_LABEL_KEY, "value": ""},
        ]
        if handed_off:
            # Handed over by another agent's job: no one here watches it.
            labels.append({"key": SOURCE_TICKET_LABEL_KEY, "value": "via T-1"})
        filed = tickets.create_ticket(
            factory, _caller(app, project_id), title="Review the payments PR", labels=labels
        )
        await _settled(workers)
        project = factory.project(project_id)
        worker = open_ticket_worker(factory, project, filed["id"], role_id)
        assert worker is not None
        [kickoff] = [text for session_id, text in turns.sent if session_id == worker.id]
        moved = [
            event
            for event in factory.tickets.list_events(project_id, filed["id"], limit=50).items
            if (event.payload.get("changes") or {}).get("stage_id") is not None
            or event.payload.get("system_actor") == "task-start"
        ]
        actors = {event.actor.agent_id for event in moved}
        return project, factory.tickets.get_ticket(project_id, filed["id"]), kickoff, actors
    finally:
        await workers.stop()


@pytest.mark.asyncio
async def test_a_standing_jobs_worker_starts_with_its_ticket_moved_and_leaves_the_stage(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    _project, ticket, kickoff, movers = await _started(
        client_for("factory"), db_uri, handed_off=True
    )
    # The default board has one stage between To do and In review.
    assert ticket.stage_id == "in_progress"
    # The server's move, not the owner's: it doesn't count as someone working the ticket.
    assert movers == {TASK_START_AGENT_ID}
    assert "leave its stage as it is until the work is done" in kickoff
    assert "move it to the stage that fits" not in kickoff
    # A category label would be an edit that asks too.
    assert "category" not in kickoff.casefold()


@pytest.mark.asyncio
async def test_a_watched_tasks_worker_still_makes_its_own_opening_move(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    _project, ticket, kickoff, _movers = await _started(
        client_for("factory"), db_uri, handed_off=False
    )
    assert ticket.stage_id == "open"
    assert "move it to the stage that fits" in kickoff
