"""E2E: a finished sub-task's result is what its task says next, not a count.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives
it over HTTP. A created agent's Back office files a task with two sub-tasks. The first
asks the person a question, so the task waits on them. The person answers and the
worker finishes the first sub-task with its final update. The server's own task watcher
then gives the task that result and the next step, and the task no longer waits on the
person, without the Back office taking another turn.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

_FINAL = (
    "The export is at 0% (merged at 11:43 AM). New exports stop using the old queue "
    "over the next hour, and exports already running there finish as they are. The merged "
    "change and the export dashboard show it."
)


async def _row(client: httpx.AsyncClient, board: str, task: str) -> dict[str, Any]:
    listed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": board}, headers=HEADERS
    )
    assert listed.status_code == 200, listed.text
    return next(row for row in listed.json()["data"] if row["id"] == task)


async def _row_once(
    client: httpx.AsyncClient, board: str, task: str, settled: Any
) -> dict[str, Any]:
    """The task's row once *settled* holds for it, or as it is after 30 seconds."""
    deadline = asyncio.get_running_loop().time() + 30
    row = await _row(client, board, task)
    while not settled(row) and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        row = await _row(client, board, task)
    return row


async def test_a_finished_sub_task_tells_its_task_what_it_delivered_and_whats_next(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    failed, made = await _call(
        client, omni_chat, "omni_agent_create", name="Ramps", description="Runs ramps"
    )
    assert not failed, made
    board = made["id"]
    office = _session(db_uri, board, ALICE, role=True)
    failed, task = await _call(client, office, "ticket_create", title="Turn off the export ramp")
    assert not failed, task
    steps = []
    for title in ("Merge the ramp to 0%", "Check new exports skip the old queue"):
        failed, step = await _call(client, office, "ticket_create", title=title)
        assert not failed, step
        placed = await client.put(
            f"/v1/projects/{board}/tickets/{task['id']}/children",
            headers=HEADERS,
            json={"child_ticket_id": step["id"]},
        )
        assert placed.status_code == 200, placed.text
        steps.append(step["id"])
    ramp = steps[0]

    # The first step waits on the person, and so does the task.
    failed, asked = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=ramp,
        add_labels=[{"key": "needs-human", "value": "Merge the export change?"}],
        comment=f"@{ALICE} Merge the export change?",
    )
    assert not failed, asked
    waiting = await _row_once(client, board, task["id"], lambda row: row["needs_you"])
    assert waiting["needs_you"] is True, waiting

    # The person answers; the worker merges it and finishes the step with its result.
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{ramp}",
        headers=HEADERS,
        json={"remove_labels": ["needs-human"]},
    )
    assert answered.status_code == 200, answered.text
    failed, finished = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=ramp,
        stage_id="done",
        comment=_FINAL,
        final=True,
    )
    assert not failed, finished

    expected = (
        "The export is at 0% (merged at 11:43 AM). Next: “Check new exports skip the old queue”."
    )
    row = await _row_once(client, board, task["id"], lambda row: row["latest_update"] == expected)
    assert row["latest_update"] == expected, row
    assert row["needs_you"] is False, row
    assert row["progress"] == {"done": 1, "total": 2, "state": "in_progress"}, row
