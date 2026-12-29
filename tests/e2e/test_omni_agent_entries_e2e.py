"""E2E: an agent's entry names its owner and Managers but no results of finished work,
and an agent that isn't shared with the caller never appears.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, and
drives it over HTTP only: Alice makes an agent, shares it with Bob as a Manager and
finishes tickets on its board with linked PRs.
"""

from __future__ import annotations

import httpx

from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB

STRANGER = "dave@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _finish(client: httpx.AsyncClient, project_id: str, title: str, prs: list[str]) -> None:
    root = f"/v1/projects/{project_id}/tickets"
    filed = await client.post(root, json={"title": title}, headers=_as(ALICE))
    assert filed.status_code == 200, filed.text
    done = await client.patch(
        f"{root}/{filed.json()['id']}",
        json={
            "stage_id": "done",
            "comment": "Shipped.",
            "outputs": [{"type": "pull_request", "url": url} for url in prs],
        },
        headers=_as(ALICE),
    )
    assert done.status_code == 200, done.text


async def test_an_entry_reports_no_results_and_hides_agents_not_shared(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    made = {}
    for name in ("Release desk", "Alice's private desk"):
        created = await client.post(
            "/v1/omni-agents",
            json={"name": name, "description": f"{name} work"},
            headers=_as(ALICE),
        )
        assert created.status_code == 200, created.text
        made[name] = created.json()
        opened = await client.get(f"/v1/omni-agents/{made[name]['id']}/thread", headers=_as(ALICE))
        assert opened.status_code == 200, opened.text
    shared, private = made["Release desk"], made["Alice's private desk"]
    granted = await client.put(
        f"/v1/projects/{shared['project_id']}/factory/shares/{BOB}",
        headers=_as(ALICE),
        json={"level": "manager"},
    )
    assert granted.status_code == 200, granted.text

    pid = shared["project_id"]
    await _finish(
        client,
        pid,
        "Cut the release",
        ["https://github.com/acme/app/pull/11", "https://github.com/acme/app/pull/12"],
    )
    await _finish(client, pid, "Fix the flaky test", ["https://github.com/acme/app/pull/13"])

    rows = (await client.get("/v1/omni-agents", headers=_as(BOB))).json()["data"]
    [entry] = [row for row in rows if row["id"] == shared["id"]]
    assert (entry["name"], entry["description"]) == ("Release desk", "Release desk work")
    assert (entry["owner"], entry["managers"]) == (ALICE, [BOB])
    assert "activity" not in entry
    # Alice's other agent isn't shared with Bob, so it never appears for him.
    assert private["id"] not in {row["id"] for row in rows}

    stranger = (await client.get("/v1/omni-agents", headers=_as(STRANGER))).json()["data"]
    assert {shared["id"], private["id"]}.isdisjoint(row["id"] for row in stranger)
