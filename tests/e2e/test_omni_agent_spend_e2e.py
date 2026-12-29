"""E2E: sessions on an agent's project add up to its monthly spend and its tasks' costs.

Starts a real ``omnigent server`` subprocess with Factory on, makes an agent and its
tasks over HTTP, seeds sessions on the agent's project the way a runner-bound session
is stored, and reports each session's cost through the same usage events a native
harness sends. The agent's spend route then shows the month's total, the limit set on
its Settings page, and each task's cost once its snapshot is rebuilt in the background.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_omni_agent_scope import _session

#: The server's cost buffer flushes every 30 seconds, then the task snapshot rebuilds.
_DEADLINE_SECONDS = 120.0


async def _report_cost(client: httpx.AsyncClient, session_id: str, usd: float) -> None:
    """Report a session's cumulative cost the way a native harness's usage frame does."""
    response = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={
            "type": "external_session_usage",
            "data": {
                "model": "e2e-priced-model",
                "cumulative_input_tokens": 100,
                "cumulative_output_tokens": 20,
                "cumulative_cost_usd": usd,
            },
        },
        headers=HEADERS,
    )
    assert response.status_code == 202, response.text


async def _spend_when(client: httpx.AsyncClient, agent_id: str, ready: Any) -> dict[str, Any]:
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while True:
        response = await client.get(f"/v1/omni-agents/{agent_id}/spend", headers=HEADERS)
        assert response.status_code == 200, response.text
        body = response.json()
        if ready(body):
            return body
        assert time.monotonic() < deadline, body
        await asyncio.sleep(1.0)


async def test_sessions_on_an_agent_add_up_to_its_month_and_its_tasks(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    created = await client.post(
        "/v1/omni-agents", json={"name": "Release helper"}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text

    async def file(title: str, **fields: Any) -> str:
        response = await client.post(
            f"/v1/projects/{agent_id}/tickets",
            json={"title": title, **fields},
            headers=HEADERS,
        )
        assert response.status_code == 200, response.text
        return response.json()["id"]

    task = await file("Ship the spring release", labels=[{"key": "omni-task"}])
    work = await file("Cut the release branch", related_ids=[task])
    other = await file("Answer a quick question", labels=[{"key": "omni-task"}])

    tickets = SqlAlchemyProjectTicketStore(db_uri)
    sessions = {
        name: _session(db_uri, agent_id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
        for name in ("lead", "worker", "helper", "chat")
    }
    tickets.link_session(agent_id, task, sessions["lead"])
    tickets.link_session(agent_id, work, sessions["worker"])
    tickets.link_session(agent_id, other, sessions["helper"])
    costs = {"lead": 0.75, "worker": 2.5, "helper": 1.0, "chat": 0.25}
    for name, usd in costs.items():
        await _report_cost(client, sessions[name], usd)

    # Every session on the agent's project counts toward the month, the unlinked chat too.
    month = await _spend_when(client, agent_id, lambda body: body["spent_micros"] >= 4_500_000)
    assert month["tracked"] is True
    assert month["spent_micros"] == 4_500_000
    assert month["limit_micros"] is None

    # A read builds the task snapshot in the background, and a fresh one isn't rebuilt
    # for minutes; one built before the costs were flushed is rebuilt here, through the
    # board's own refresh route, the way an Editor's refresh would.
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while True:
        refreshed = await client.post(
            f"/v1/projects/{agent_id}/factory/beta/kpis/attribution/refresh",
            params={"days": 90},
            headers=HEADERS,
        )
        assert refreshed.status_code in (200, 409), refreshed.text
        if refreshed.status_code == 200 and refreshed.json().get("complete"):
            break
        assert time.monotonic() < deadline, refreshed.text
        if refreshed.status_code == 409:
            await asyncio.sleep(0.5)

    # A task's cost is its own sessions' plus those of the tickets working on it.
    ready = await _spend_when(client, agent_id, lambda body: body["tasks"]["status"] == "ready")
    assert ready["tasks"]["by_task"] == {task: 3_250_000, other: 1_000_000}

    # The limit set on the Settings page reads back against the month's spend.
    limited = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": 5_000_000}, headers=HEADERS
    )
    assert limited.status_code == 200, limited.text
    assert limited.json()["monthly_limit_micros"] == 5_000_000
    view = (await client.get(f"/v1/omni-agents/{agent_id}/spend", headers=HEADERS)).json()
    assert (view["limit_micros"], view["remaining_micros"], view["over_limit"]) == (
        5_000_000,
        500_000,
        False,
    )
    cleared = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": None}, headers=HEADERS
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["monthly_limit_micros"] is None
