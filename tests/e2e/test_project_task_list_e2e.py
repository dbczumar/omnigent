"""E2E: a project page's List is the Tasks page's list filtered to the project.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP. A task on Omni's board scales up into a project; the project's
list then carries that task once, with its own tickets, and an edit to the task shows
on every list that reads it.
"""

from __future__ import annotations

import httpx

from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_task_scale_up_e2e import BOB, _task_with_milestones
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


async def _listed(client: httpx.AsyncClient, params: dict[str, str], headers=HEADERS) -> list:
    response = await client.get("/v1/factory/tasks", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_a_project_lists_its_tickets_and_the_task_it_realizes_once(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards the project page's List: its board plus its agent task, with no duplicates."""
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _session(db_uri, omni_id, ALICE)
    task_id, milestones = await _task_with_milestones(
        client, chat, "Move the team to the new build system", ["Pilot", "Rollout"]
    )
    failed, scaled = await _call(client, chat, "omni_task_scale_up", task_id=task_id)
    assert not failed, scaled
    project_id = scaled["project_id"]
    filed = await client.post(
        f"/v1/projects/{project_id}/tickets",
        json={"title": "Pick the build tool"},
        headers=HEADERS,
    )
    assert filed.status_code == 200, filed.text
    ticket_id = filed.json()["id"]

    project_scope = {"show": "all", "project": project_id, "done_days": "7"}
    rows = await _listed(client, project_scope)
    ids = [row["id"] for row in rows]
    # The task shows once, with its milestones inside it rather than beside it.
    assert sorted(ids) == sorted([task_id, ticket_id])
    task_row = next(row for row in rows if row["id"] == task_id)
    assert task_row["project_id"] == omni_id
    assert task_row["task_project"]["id"] == project_id
    assert task_row["progress"]["total"] == len(milestones)
    assert not set(milestones) & set(ids)
    # The project's own board is the one it can file on; the agent's isn't listed.
    listed_projects = await client.get("/v1/factory/tasks", params=project_scope, headers=HEADERS)
    assert [entry["id"] for entry in listed_projects.json()["projects"]] == [project_id]

    # The same task on the Tasks page and in Omni's Tasks tab.
    page = await _listed(client, {"show": "mine", "done_days": "7"})
    assert task_id in {row["id"] for row in page}
    tab = await _listed(client, {"project": omni_id, "filter": "mine", "done_days": "7"})
    assert task_id in {row["id"] for row in tab}

    # An edit to the task reads the same on all three.
    renamed = await client.patch(
        f"/v1/projects/{omni_id}/tickets/{task_id}",
        json={"title": "Move everyone to the new build system"},
        headers=HEADERS,
    )
    assert renamed.status_code == 200, renamed.text
    for scope in (
        project_scope,
        {"show": "mine", "done_days": "7"},
        {"project": omni_id, "filter": "mine", "done_days": "7"},
    ):
        row = next(row for row in await _listed(client, scope) if row["id"] == task_id)
        assert row["title"] == "Move everyone to the new build system"


async def test_a_shared_project_hides_a_task_on_a_board_the_viewer_cant_see(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards that sharing the project doesn't expose its owner's agent task to the grantee."""
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _session(db_uri, omni_id, ALICE)
    task_id, _ = await _task_with_milestones(client, chat, "Plan the offsite", ["Venue"])
    shared = await client.post(
        f"/v1/omni-agents/{omni_id}/tasks/{task_id}/share",
        headers=HEADERS,
        json={"user_id": BOB, "level": "editor"},
    )
    assert shared.status_code == 200, shared.text
    project_id = shared.json()["project_id"]
    scope = {"show": "all", "project": project_id, "done_days": "7"}
    assert task_id in {row["id"] for row in await _listed(client, scope)}
    assert await _listed(client, scope, headers={"X-Forwarded-Email": BOB}) == []
