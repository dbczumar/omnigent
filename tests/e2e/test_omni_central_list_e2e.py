"""E2E: Omni's Tasks panel is the central list, the Tasks page's Mine with each item "via".

Starts a real ``omnigent server`` subprocess with Factory on and header auth. Bob shares his
agent with Alice, Alice files a task directly on it and Bob asks her a question there. Read
the way the panel reads it, Alice's Omni lists that task "via" Bob's agent with the question
waiting on her, and the panel's set is the Tasks page's Mine.
"""

from __future__ import annotations

import httpx

from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _file(client: httpx.AsyncClient, board: str, title: str, user: str) -> str:
    filed = await client.post(
        f"/v1/projects/{board}/tickets", json={"title": title}, headers=_as(user)
    )
    assert filed.status_code == 200, filed.text
    return filed.json()["id"]


async def _ids(client: httpx.AsyncClient, params: dict[str, str]) -> dict[str, dict]:
    listed = await client.get("/v1/factory/tasks", params=params, headers=_as(ALICE))
    assert listed.status_code == 200, listed.text
    return {row["id"]: row for row in listed.json()["data"]}


async def test_a_task_filed_on_a_shared_agent_shows_in_omnis_panel_via_it(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    created = await client.post(
        "/v1/omni-agents", json={"name": "Authoring PRs"}, headers=_as(BOB)
    )
    assert created.status_code == 200, created.text
    shared = created.json()["project_id"]
    opened = await client.get(f"/v1/omni-agents/{created.json()['id']}/thread", headers=_as(BOB))
    assert opened.status_code == 200, opened.text
    granted = await client.put(
        f"/v1/projects/{shared}/factory/shares/{ALICE}",
        headers=_as(BOB),
        json={"level": "editor"},
    )
    assert granted.status_code == 200, granted.text

    listed = await client.get("/v1/omni-agents", headers=_as(ALICE))
    assert listed.status_code == 200, listed.text
    omni = next(agent for agent in listed.json()["data"] if agent["builtin"] == "omni")
    omni_opened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=_as(ALICE))
    assert omni_opened.status_code == 200, omni_opened.text

    own = await _file(client, omni["project_id"], "Plan the offsite", ALICE)
    requested = await _file(client, shared, "Split the vendored patch", ALICE)
    bobs = await _file(client, shared, "Bob's own cleanup", BOB)
    asked = await client.patch(
        f"/v1/projects/{shared}/tickets/{requested}",
        json={"add_labels": [{"key": "needs-human", "value": "Two PRs or three?"}]},
        headers=_as(BOB),
    )
    assert asked.status_code == 200, asked.text

    panel = await _ids(client, {"project": omni["project_id"], "filter": "all", "done_days": "7"})
    mine = await _ids(client, {"show": "mine", "done_days": "7"})
    assert set(panel) == set(mine) == {own, requested}
    assert bobs not in panel
    assert panel[own]["via"] is None
    assert panel[requested]["via"] == "Authoring PRs"
    # Its question is in Omni's Waiting on you, answerable in place.
    assert panel[requested]["needs_you"] is True
    assert panel[requested]["needs_human"] == "Two PRs or three?"
