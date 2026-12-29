"""The global Tasks list reads every visible board in one ticket statement."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.server.auth import LEVEL_EDIT
from tests._helpers.statements import recorded_statements
from tests.server.routes.test_factory_routes import (  # noqa: F401 -- shared fixture
    AS_ALICE,
    AS_BOB,
    _counted,
    _project,
    _share,
    server,
)
from tests.server.test_project_access_provider import ALICE, BOB


async def _file(client: Any, project_id: str, title: str, headers: dict[str, str]) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", json={"title": title}, headers=headers
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


@pytest.mark.asyncio
async def test_tasks_list_spans_projects_with_needs_you_and_mine(server: Any, db_uri: str) -> None:  # noqa: F811
    """Tickets on two boards come back from one read, an ask routed to the viewer is
    flagged needs_you, Mine leaves out others' work, and Done reads the end stage."""
    client, _provider, _app = await server("factory")
    first = await _project(client, db_uri)
    second = await _project(client, db_uri)
    _share(db_uri, second, LEVEL_EDIT)
    mine = await _file(client, first, "Draft the launch post", AS_ALICE)
    asked = await _file(client, second, "Pick the export format", AS_BOB)
    raised = await client.patch(
        f"/v1/projects/{second}/tickets/{asked}",
        json={"add_labels": [{"key": "needs-human", "value": "CSV or JSON?"}]},
        headers=AS_BOB,
    )
    assert raised.status_code == 200, raised.text
    finished = await _file(client, first, "Old cleanup", AS_ALICE)
    moved = await client.patch(
        f"/v1/projects/{first}/tickets/{finished}", json={"stage_id": "done"}, headers=AS_ALICE
    )
    assert moved.status_code == 200, moved.text

    with recorded_statements(db_uri) as statements:
        listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    rows = {row["id"]: row for row in body["data"]}
    assert set(rows) == {mine, asked, finished}
    assert {entry["id"] for entry in body["projects"]} == {first, second}
    ticket_reads = [s for s in _counted(statements) if "FROM project_tickets " in s]
    assert len(ticket_reads) == 1, ticket_reads

    assert rows[asked]["needs_you"] is True
    assert rows[asked]["ask"]["responders"] == [ALICE]
    assert rows[mine]["needs_you"] is False
    assert rows[finished]["state"] == "done" and rows[finished]["canceled"] is False
    assert rows[mine]["state"] == "in_progress"
    assert rows[asked]["project_id"] == second

    # Bob sees the shared board only, and Alice's question isn't his to answer.
    bob = (await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_BOB)).json()
    assert {row["id"] for row in bob["data"]} == {asked}
    assert bob["data"][0]["needs_you"] is False
    bob_mine = (await client.get("/v1/factory/tasks", headers=AS_BOB)).json()
    assert [row["id"] for row in bob_mine["data"]] == [asked]
    assert bob_mine["data"][0]["requested_by"] == BOB

    # Done older than the window drops out.
    recent = await client.get("/v1/factory/tasks", params={"done_days": 0}, headers=AS_ALICE)
    assert finished not in {row["id"] for row in recent.json()["data"]}

    # Hold restates the ask's label with its comment, so the ask stays open with Alice.
    assert rows[asked]["needs_human"] == "CSV or JSON?"
    held = await client.patch(
        f"/v1/projects/{second}/tickets/{asked}",
        json={
            "add_labels": [{"key": "needs-human", "value": rows[asked]["needs_human"]}],
            "comment": "On hold: not approved yet.",
        },
        headers=AS_ALICE,
    )
    assert held.status_code == 200, held.text
    after = (
        await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
    ).json()
    still = next(row for row in after["data"] if row["id"] == asked)
    assert still["needs_you"] is True
    assert still["latest_update"] == "On hold: not approved yet."


@pytest.mark.asyncio
async def test_tasks_list_narrows_to_one_board(server: Any, db_uri: str) -> None:  # noqa: F811
    """An agent chat's Tasks tab reads only that agent's board; a board the caller
    can't see reads as empty rather than leaking its tickets."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    other = await _project(client, db_uri)
    _share(db_uri, board, LEVEL_EDIT)
    on_board = await _file(client, board, "Fix the export", AS_ALICE)
    await _file(client, other, "Unrelated", AS_ALICE)
    asked = await client.patch(
        f"/v1/projects/{board}/tickets/{on_board}",
        json={"add_labels": [{"key": "needs-human", "value": "OK to merge?"}]},
        headers=AS_BOB,
    )
    assert asked.status_code == 200, asked.text

    narrowed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": board}, headers=AS_ALICE
    )
    assert narrowed.status_code == 200, narrowed.text
    body = narrowed.json()
    assert [row["id"] for row in body["data"]] == [on_board]
    assert body["data"][0]["needs_you"] is True
    assert [entry["id"] for entry in body["projects"]] == [board]

    hidden = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": other}, headers=AS_BOB
    )
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["data"] == []


@pytest.mark.asyncio
async def test_tasks_list_carries_each_tickets_priority(server: Any, db_uri: str) -> None:  # noqa: F811
    """The Tasks lists sort and mark by priority, so each row names its level."""
    client, _provider, _app = await server("factory")
    project = await _project(client, db_uri)
    urgent = await client.post(
        f"/v1/projects/{project}/tickets",
        json={"title": "Checkout is down", "priority": "urgent"},
        headers=AS_ALICE,
    )
    assert urgent.status_code == 200, urgent.text
    plain = await _file(client, project, "Tidy the docs", AS_ALICE)

    listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    rows = {row["id"]: row for row in listed.json()["data"]}
    assert rows[urgent.json()["id"]]["priority"] == "urgent"
    assert rows[plain]["priority"] == "none"
