"""E2E: a Manager of a shared agent opens, changes and deletes it, and each answer
reports their access; a stranger is refused.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, and
drives it over HTTP the way the agent's Settings page does.
"""

from __future__ import annotations

import httpx

from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB

STRANGER = "dave@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def test_a_manager_opens_and_changes_a_shared_agent_and_a_stranger_is_refused(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    path = f"/v1/omni-agents/{agent['id']}"
    opened = await client.get(f"{path}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    granted = await client.put(
        f"/v1/projects/{agent['project_id']}/factory/shares/{BOB}",
        headers=_as(ALICE),
        json={"level": "manager"},
    )
    assert granted.status_code == 200, granted.text

    page = await client.get(path, headers=_as(BOB))
    assert page.status_code == 200, page.text
    assert (page.json()["access"], page.json()["owner"]) == ("manager", ALICE)

    renamed = await client.patch(path, json={"name": "Deploy desk"}, headers=_as(BOB))
    assert renamed.status_code == 200, renamed.text
    assert (renamed.json()["name"], renamed.json()["access"]) == ("Deploy desk", "manager")

    deleted = await client.delete(path, headers=_as(BOB))
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["access"] == "manager"
    restored = await client.post(f"{path}/restore", headers=_as(BOB))
    assert restored.status_code == 200, restored.text
    assert restored.json()["access"] == "manager"

    owners = await client.get(path, headers=_as(ALICE))
    assert (owners.json()["name"], owners.json()["access"]) == ("Deploy desk", "owner")

    for method in ("GET", "PATCH", "DELETE"):
        refused = await client.request(
            method,
            path,
            json={"name": "Mine now"} if method == "PATCH" else None,
            headers=_as(STRANGER),
        )
        assert refused.status_code == 404, (method, refused.text)
