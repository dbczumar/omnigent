"""E2E: a linked hand-off's row lists the receiving agent's task as its sub-task.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives it
over HTTP. Omni's chat hands Deploys a task and Deploys files it by the delivered reference.
Bob manages Omni's board and reads Deploys' board without owning either, so Deploys' task is
never a row of his own; his list shows it under the hand-off's row, with its number and stage,
and follows its stage as Deploys moves it. The task's panel reads the same sub-task.
"""

from __future__ import annotations

from typing import Any

import httpx

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_READ
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_hand_off_ref_e2e import _delivered_reference, _deploys
from tests.e2e.test_omni_hand_off_sync_e2e import _until
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_project_access_provider import BOB

AS_BOB = {"X-Forwarded-Email": BOB}


async def _bobs_rows(client: httpx.AsyncClient, omni_id: str) -> list[dict[str, Any]]:
    listed = await client.get(
        "/v1/factory/tasks",
        headers=AS_BOB,
        params={"project": omni_id, "show": "all", "done_days": "7"},
    )
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


async def _bobs_row(client: httpx.AsyncClient, omni_id: str, ticket_id: str) -> dict[str, Any]:
    return next(row for row in await _bobs_rows(client, omni_id) if row["id"] == ticket_id)


async def _bobs_panel(
    client: httpx.AsyncClient, omni_id: str, ticket_id: str
) -> list[dict[str, Any]]:
    read = await client.get(
        f"/v1/projects/{omni_id}/tickets/{ticket_id}/sub-tasks", headers=AS_BOB
    )
    assert read.status_code == 200, read.text
    return read.json()["data"]


async def test_a_linked_hand_off_lists_the_agents_task_as_its_sub_task(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id, omni_chat, deploys, thread_id, thread = await _deploys(client, db_uri)
    failed, sender = await _call(
        client, omni_chat, "omni_task_record", title="Ship the build", handed_to=deploys
    )
    assert not failed, sender
    failed, filed = await _call(
        client,
        thread,
        "omni_task_record",
        title="Ship the build",
        asked_by_session=omni_chat[ORCHESTRATION_SOURCE_HEADER],
        hand_off_ref=_delivered_reference(db_uri, thread_id, sender["id"]),
    )
    assert not failed, filed
    projects = SqlAlchemyProjectStore(db_uri)
    shares = SqlProjectShareProvider(db_uri)
    shares.grant(projects.get(omni_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)

    # Without Deploys' board, Bob sees the hand-off but not the agent's task.
    row = await _bobs_row(client, omni_id, sender["id"])
    assert row["hand_off"] is not None, row
    assert row["sub_tasks"] == [], row
    assert await _bobs_panel(client, omni_id, sender["id"]) == []

    shares.grant(projects.get(deploys, user_id=ALICE), BOB, LEVEL_READ, actor=ALICE)
    rows = await _bobs_rows(client, omni_id)
    assert filed["id"] not in [entry["id"] for entry in rows]
    row = next(entry for entry in rows if entry["id"] == sender["id"])
    (sub,) = row["sub_tasks"]
    assert sub["id"] == filed["id"] and sub["project_id"] == deploys, sub
    assert row["hand_off"]["their_task"] == f"T-{sub['number']}", row["hand_off"]
    first_stage = sub["stage"]["id"]
    (panel,) = await _bobs_panel(client, omni_id, sender["id"])
    assert (panel["project_id"], panel["ticket_id"]) == (deploys, filed["id"]), panel
    assert panel["number"] == sub["number"] and panel["editable"] is False, panel

    office = _session(db_uri, deploys, ALICE, role=True)
    failed, moved = await _call(
        client, office, "ticket_update", ticket_id=filed["id"], stage_id="in_progress"
    )
    assert not failed, moved
    row = await _until(
        lambda: _bobs_row(client, omni_id, sender["id"]),
        lambda row: row["sub_tasks"] and row["sub_tasks"][0]["stage"]["id"] == "in_progress",
    )
    assert first_stage != "in_progress"
    assert row["sub_tasks"][0]["stage"]["id"] == "in_progress", row["sub_tasks"]
    assert row["sub_tasks"][0]["number"] == sub["number"]
    (panel,) = await _bobs_panel(client, omni_id, sender["id"])
    assert panel["status"] == "in_progress", panel
