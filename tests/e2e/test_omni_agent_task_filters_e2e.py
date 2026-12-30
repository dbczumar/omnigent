"""E2E: an agent's Tasks panel filters, read the way the panel reads them.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, shares one
agent with two requesters, and drives ``/v1/factory/tasks`` over HTTP: Mine is only the
caller's requests, All is a Manager's view of everyone's with who asked, an Editor's All is
only their own requests, and Omni, which the panel shows no filters for, is its owner's
central list.
"""

from __future__ import annotations

import httpx

from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB

EDITOR = "erin@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _request(client: httpx.AsyncClient, board: str, title: str, user: str) -> str:
    filed = await client.post(
        f"/v1/projects/{board}/tickets", json={"title": title}, headers=_as(user)
    )
    assert filed.status_code == 200, filed.text
    return filed.json()["id"]


async def _tasks(
    client: httpx.AsyncClient, board: str, task_filter: str, user: str
) -> httpx.Response:
    return await client.get(
        "/v1/factory/tasks",
        params={"project": board, "filter": task_filter, "done_days": "7"},
        headers=_as(user),
    )


async def test_a_shared_agents_task_filters_keep_each_requesters_tasks_their_own(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    created = await client.post("/v1/omni-agents", json={"name": "Build desk"}, headers=_as(ALICE))
    assert created.status_code == 200, created.text
    board = created.json()["project_id"]
    opened = await client.get(f"/v1/omni-agents/{created.json()['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    shares = f"/v1/projects/{board}/factory/shares"
    for user, level in ((BOB, "manager"), (EDITOR, "editor")):
        granted = await client.put(f"{shares}/{user}", headers=_as(ALICE), json={"level": level})
        assert granted.status_code == 200, granted.text

    bobs = await _request(client, board, "Bob's release notes", BOB)
    erins = await _request(client, board, "Erin's flaky test", EDITOR)

    # Mine is only the caller's own request, for the Manager and the Editor alike.
    for user, own in ((BOB, bobs), (EDITOR, erins)):
        mine = await _tasks(client, board, "mine", user)
        assert mine.status_code == 200, mine.text
        assert [row["id"] for row in mine.json()["data"]] == [own]

    # All is the Manager's: both requests, each saying who asked.
    everyone = await _tasks(client, board, "all", BOB)
    assert everyone.status_code == 200, everyone.text
    assert {row["id"]: row["requested_by"] for row in everyone.json()["data"]} == {
        bobs: BOB,
        erins: EDITOR,
    }

    # An Editor's All is their own requests and their projects' tasks, not others' requests.
    editors = await _tasks(client, board, "all", EDITOR)
    assert editors.status_code == 200, editors.text
    assert {row["id"] for row in editors.json()["data"]} == {erins}

    # Omni is its owner's alone; the panel shows no filters.
    listed = await client.get("/v1/omni-agents", headers=_as(ALICE))
    assert listed.status_code == 200, listed.text
    omni = next(agent for agent in listed.json()["data"] if agent["builtin"] == "omni")
    omni_opened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=_as(ALICE))
    assert omni_opened.status_code == 200, omni_opened.text
    alices = await _request(client, omni["project_id"], "Plan the offsite", ALICE)
    omni_tasks = await _tasks(client, omni["project_id"], "all", ALICE)
    assert omni_tasks.status_code == 200, omni_tasks.text
    # It's her central list: her own, plus everything on the agent she leads, via it.
    rows = {row["id"]: row["via"] for row in omni_tasks.json()["data"]}
    assert rows == {alices: None, bobs: "Build desk", erins: "Build desk"}
