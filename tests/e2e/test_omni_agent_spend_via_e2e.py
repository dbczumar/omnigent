"""E2E: an agent that files a task on another agent leaves the cost with the agent doing it.

Starts a real ``omnigent server`` subprocess with Factory on and makes two agents over
HTTP. The requester files a task on the doing agent and makes it a milestone of its own
task, as one agent hands work to another. Sessions on the doing agent's project report
their cost through the usage events a native harness sends. The doing agent's month
rises, the requester's doesn't, and the requester's task lists the cost with the doing
agent's name once that agent's task snapshot is built.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_agent_spend_e2e import _DEADLINE_SECONDS, _report_cost, _spend_when
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_omni_agent_scope import _session


async def _agent(client: httpx.AsyncClient, name: str) -> str:
    created = await client.post("/v1/omni-agents", json={"name": name}, headers=HEADERS)
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    return agent_id


async def _task(client: httpx.AsyncClient, project_id: str, title: str) -> str:
    response = await client.post(
        f"/v1/projects/{project_id}/tickets",
        json={"title": title, "labels": [{"key": "omni-task"}]},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _rebuild_task_costs(client: httpx.AsyncClient, project_id: str) -> None:
    """Rebuild a board's task-cost snapshot through its refresh route, as an Editor would."""
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while True:
        refreshed = await client.post(
            f"/v1/projects/{project_id}/factory/beta/kpis/attribution/refresh",
            params={"days": 90},
            headers=HEADERS,
        )
        assert refreshed.status_code in (200, 409), refreshed.text
        if refreshed.status_code == 200 and refreshed.json().get("complete"):
            return
        assert time.monotonic() < deadline, refreshed.text
        if refreshed.status_code == 409:
            await asyncio.sleep(0.5)


async def test_the_doing_agent_pays_and_the_requesters_task_shows_it(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni = await _agent(client, "Omni")
    authoring = await _agent(client, "Authoring PRs")

    request = await _task(client, omni, "Fix the flaky login test")
    handed = await _task(client, authoring, "Open a PR fixing the login test")
    placed = await client.put(
        f"/v1/projects/{omni}/tickets/{request}/children",
        json={"child_ticket_id": handed, "child_project_id": authoring},
        headers=HEADERS,
    )
    assert placed.status_code == 200, placed.text

    tickets = SqlAlchemyProjectTicketStore(db_uri)
    sessions: dict[str, Any] = {}
    for name in ("lead", "worker"):
        sessions[name] = _session(db_uri, authoring, ALICE)[ORCHESTRATION_SOURCE_HEADER]
        tickets.link_session(authoring, handed, sessions[name])
    await _report_cost(client, sessions["lead"], 0.5)
    await _report_cost(client, sessions["worker"], 2.0)

    # The doing agent's sessions raise its own month against its own limit.
    doer = await _spend_when(client, authoring, lambda body: body["spent_micros"] >= 2_500_000)
    assert doer["spent_micros"] == 2_500_000
    # The requester's month is unchanged: none of that work is charged to it.
    requester = await _spend_when(client, omni, lambda body: body["tracked"])
    assert requester["spent_micros"] == 0

    await _rebuild_task_costs(client, authoring)
    # The requester's task shows the work's cost, labeled with the agent that paid.
    shown = await _spend_when(
        client,
        omni,
        lambda body: (
            [paid["micros"] for paid in body["tasks"]["via"].get(request, [])] == [2_500_000]
        ),
    )
    assert shown["tasks"]["via"] == {
        request: [{"agent_id": authoring, "agent_name": "Authoring PRs", "micros": 2_500_000}]
    }
    assert shown["spent_micros"] == 0
