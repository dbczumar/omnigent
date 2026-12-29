"""E2E: sessions on an agent's project add up to its monthly spend and its tasks' costs.

Starts a real ``omnigent server`` subprocess with Factory on, makes an agent and its
tasks over HTTP, seeds sessions on the agent's project the way a runner-bound session
is stored, and reports each session's cost through the same usage events a native
harness sends. The agent's spend route then shows the month's total, the limit set on
its Settings page, each task's cost, and Coordination, which together add up to the
month.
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

#: The server's cost buffer flushes every 30 seconds.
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
    # A task's cost is its own sessions' plus those of the tickets working on it, charged
    # as the costs are written; the unlinked chat is Coordination.
    assert month["tasks"]["status"] == "ready"
    assert month["tasks"]["by_task"] == {task: 3_250_000, other: 1_000_000}
    assert month["tasks"]["coordination_micros"] == 250_000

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


async def test_unrelated_tasks_cost_what_their_own_sessions_spent(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards that a lead commenting on every task, linked to none, doesn't spread its cost
    evenly over them: each task costs its own sessions' spend, the lead's is Coordination,
    and more work later never lowers a task's cost."""
    client, db_uri = factory_server
    created = await client.post("/v1/omni-agents", json={"name": "Two desks"}, headers=HEADERS)
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    tasks = []
    for title in ("Draft the notes", "Fix the build"):
        response = await client.post(
            f"/v1/projects/{agent_id}/tickets",
            json={"title": title, "labels": [{"key": "omni-task"}]},
            headers=HEADERS,
        )
        assert response.status_code == 200, response.text
        tasks.append(response.json()["id"])
    notes, build = tasks

    tickets = SqlAlchemyProjectTicketStore(db_uri)
    sessions = {
        name: _session(db_uri, agent_id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
        for name in ("lead", "writer", "builder")
    }
    tickets.link_session(agent_id, notes, sessions["writer"])
    tickets.link_session(agent_id, build, sessions["builder"])
    for ticket in tasks:
        commented = await client.post(
            f"/v1/projects/{agent_id}/tickets/{ticket}/comments",
            json={"text": "On it"},
            headers=HEADERS,
        )
        assert commented.status_code == 200, commented.text
    for name, usd in (("lead", 4.0), ("writer", 1.0), ("builder", 3.0)):
        await _report_cost(client, sessions[name], usd)

    first = await _spend_when(client, agent_id, lambda body: body["spent_micros"] >= 8_000_000)
    assert first["tasks"]["by_task"] == {notes: 1_000_000, build: 3_000_000}
    assert first["tasks"]["coordination_micros"] == 4_000_000

    # More of the lead's work, now on a third task it's linked to, adds to that task only.
    third = await client.post(
        f"/v1/projects/{agent_id}/tickets",
        json={"title": "Plan the launch", "labels": [{"key": "omni-task"}]},
        headers=HEADERS,
    )
    assert third.status_code == 200, third.text
    tickets.link_session(agent_id, third.json()["id"], sessions["lead"])
    await _report_cost(client, sessions["lead"], 5.0)
    later = await _spend_when(client, agent_id, lambda body: body["spent_micros"] >= 9_000_000)
    assert later["tasks"]["by_task"] == {
        notes: 1_000_000,
        build: 3_000_000,
        third.json()["id"]: 1_000_000,
    }
    assert later["tasks"]["coordination_micros"] == 4_000_000
    assert (
        sum(later["tasks"]["by_task"].values()) + later["tasks"]["coordination_micros"]
        == (later["spent_micros"])
    )
