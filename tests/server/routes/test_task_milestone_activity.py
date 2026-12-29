"""A task's activity says who moved it and which child it gained."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.omni_agents.task_briefs import TaskBriefs
from tests.server.routes.test_factory_routes import (  # noqa: F401 -- shared fixture
    AS_ALICE,
    _project,
    server,
)
from tests.server.routes.test_task_milestones_reopen import _agent_board, _place, _ticket

pytestmark = pytest.mark.asyncio


async def _events(client: httpx.AsyncClient, project_id: str, ticket_id: str) -> list[dict]:
    read = await client.get(
        f"/v1/projects/{project_id}/tickets/{ticket_id}/events", headers=AS_ALICE
    )
    assert read.status_code == 200, read.text
    return read.json()["data"]


async def test_a_task_its_milestones_close_reads_as_an_automatic_move(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the watcher's close isn't shown as the owner's own move: its writer is
    the owner's user id, so without the system flag the activity read "You moved it"."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    task = await _ticket(client, board, "Launch the export", stage_id="in_progress")
    await _place(client, board, task, await _ticket(client, board, "Spec", stage_id="done"))
    await TaskBriefs(app.state.factory).heard(board, task)

    moves = [
        event
        for event in await _events(client, board, task)
        if event["kind"] == "updated" and event["payload"].get("stage", {}).get("id") == "done"
    ]
    assert len(moves) == 1
    assert moves[0]["system"] is True
    # The person's own move to In progress stays theirs.
    own = [
        event
        for event in await _events(client, board, task)
        if event["kind"] == "updated"
        and event["payload"].get("stage", {}).get("id") == "in_progress"
    ]
    assert own and "system" not in own[0]


async def test_a_task_names_the_child_ticket_it_gained(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that "added a child ticket" can name the child: the event stores only its
    reference, so the view adds the number and title the reader may see."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    task = await _ticket(client, board, "Launch the export")
    child = await _ticket(client, board, "Fix merged")
    await _place(client, board, task, child)

    read = await client.get(f"/v1/projects/{board}/tickets/{child}", headers=AS_ALICE)
    number = read.json()["number"]
    added = [
        event["payload"]["changes"]["children"]
        for event in await _events(client, board, task)
        if event["kind"] == "updated" and "children" in event["payload"].get("changes", {})
    ]
    assert len(added) == 1
    assert added[0]["action"] == "added"
    assert added[0]["ticket_id"] == child
    assert added[0]["ticket"] == {"number": number, "title": "Fix merged"}
