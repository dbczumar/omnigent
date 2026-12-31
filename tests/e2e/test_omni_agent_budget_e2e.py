"""E2E: an agent with a tiny monthly limit asks once near it, pauses at it, and resumes.

Starts a real ``omnigent server`` subprocess with Factory on, makes an agent with a $1
limit over HTTP, seeds a worker session on one of its tasks and a chat session the way
runner-bound sessions are stored, and reports their costs and turn ends through the
same events a native harness sends. Then proves:

- crossing 80% files one question for the owner, and a later turn doesn't file another;
- at the limit the running task and a new one show paused, and no role session starts;
- the team's own session can't change the limit, while the chat's tools keep answering;
- raising the limit in chat lifts the pause on both and lets role sessions start again.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import httpx

from omnigent.factory.priority import PRIORITY_URGENT
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents import budget as omni_budget
from omnigent.omni_agents.guidance import BUDGET_TOOL_NAME
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_agent_spend_e2e import _report_cost
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session

_DEADLINE_SECONDS = 30.0
# The cost buffer is written about every 30 seconds.
_FLUSH_DEADLINE_SECONDS = 60.0


async def _turn_ends(client: httpx.AsyncClient, session_id: str) -> None:
    """End a session's turn the way a native harness's idle status frame does."""
    response = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={"type": "external_session_status", "data": {"status": "idle"}},
        headers=HEADERS,
    )
    assert response.status_code == 202, response.text


async def _tasks(client: httpx.AsyncClient, agent_id: str) -> dict[str, dict[str, Any]]:
    listed = await client.get(f"/v1/factory/tasks?show=all&project={agent_id}", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    return {row["id"]: row for row in listed.json()["data"]}


async def _tasks_when(
    client: httpx.AsyncClient, agent_id: str, ready: Callable[[dict[str, Any]], bool]
) -> dict[str, dict[str, Any]]:
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while True:
        rows = await _tasks(client, agent_id)
        if ready(rows):
            return rows
        assert time.monotonic() < deadline, rows
        await asyncio.sleep(0.25)


def _questions(rows: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row
        for row in rows.values()
        # Near the limit it offers raising or waiting; at it, only raising.
        if row.get("ask") and (row["ask"].get("options") or [None])[0] == omni_budget.RAISE_OPTION
    ]


async def test_a_tiny_limit_asks_once_pauses_the_team_and_resumes_when_raised(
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
    limited = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": 1_000_000}, headers=HEADERS
    )
    assert limited.status_code == 200, limited.text

    async def file(title: str, **fields: Any) -> str:
        response = await client.post(
            f"/v1/projects/{agent_id}/tickets",
            json={"title": title, "labels": [{"key": TASK_LABEL_KEY}], **fields},
            headers=HEADERS,
        )
        assert response.status_code == 200, response.text
        return response.json()["id"]

    running = await file("Ship the spring release")
    worker_headers = _session(db_uri, agent_id, ALICE, role=True)
    worker = worker_headers[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyProjectTicketStore(db_uri).link_session(agent_id, running, worker)
    chat_headers = _session(db_uri, agent_id, ALICE)
    chat = chat_headers[ORCHESTRATION_SOURCE_HEADER]

    # Crossing 80% puts one question in front of the owner, with the two choices.
    await _report_cost(client, worker, 0.85)
    await _turn_ends(client, worker)
    rows = await _tasks_when(client, agent_id, lambda rows: len(_questions(rows)) == 1)
    (question,) = _questions(rows)
    assert question["needs_you"] is True
    assert question["ask"]["options"] == [omni_budget.RAISE_OPTION, omni_budget.WAIT_OPTION]
    # The board is shared more widely than spend, so the question names no amounts.
    assert "near its monthly spend limit" in question["ask"]["question"]
    assert "$" not in question["ask"]["question"]
    assert rows[running]["paused"] is None
    # Another turn this month at this limit doesn't ask again.
    await _report_cost(client, worker, 0.9)
    await _turn_ends(client, worker)
    await _turn_ends(client, chat)

    # At the limit the running task pauses after its turn, and a new one waits too.
    await _report_cost(client, worker, 1.2)
    await _turn_ends(client, worker)
    new = await file("Write the changelog", priority=PRIORITY_URGENT)

    def paused_and_reworded(rows: dict[str, Any]) -> bool:
        # Pausing reads the spend at once; the reword lands when the turn's end is handled.
        questions = _questions(rows)
        return (
            rows[running]["paused"] == "budget"
            and rows[new]["paused"] == "budget"
            and len(questions) == 1
            and "has reached" in questions[0]["ask"]["question"]
            and questions[0]["title"] == "Release helper has reached its monthly spend limit"
        )

    rows = await _tasks_when(client, agent_id, paused_and_reworded)
    # The 80% heads-up is reworded in place, never a second item, and still names no dollars.
    (reached,) = _questions(rows)
    assert reached["id"] == question["id"]
    assert reached["ask"]["options"] == [omni_budget.RAISE_OPTION]
    assert reached["title"] == "Release helper has reached its monthly spend limit"
    reworded = reached["ask"]["question"]
    assert "has reached its monthly spend limit, so its new work is paused" in reworded
    assert "$" not in reworded

    # No role session starts on the agent's board.
    identities = await client.get(f"/v1/projects/{agent_id}/identities", headers=HEADERS)
    assert identities.status_code == 200, identities.text
    identity_id = identities.json()["data"][0]["id"]
    refused = await client.post(
        f"/v1/projects/{agent_id}/identities/{identity_id}/session", headers=HEADERS
    )
    assert refused.status_code == 403, refused.text
    assert omni_budget.AT_LIMIT_MESSAGE in refused.text

    # The team's own session can't raise its limit; the chat still answers and can.
    failed, text = await _call(
        client, worker_headers, BUDGET_TOOL_NAME, parse_json=False, action="set", limit_usd=5
    )
    assert failed and "only a person" in text
    failed, listed = await _call(client, chat_headers, "ticket_list", parse_json=False)
    assert not failed, listed
    failed, raised = await _call(client, chat_headers, BUDGET_TOOL_NAME, action="set", limit_usd=5)
    assert not failed, raised

    # Raising the limit resumes both tasks and lets role sessions start again.
    rows = await _tasks_when(
        client,
        agent_id,
        lambda rows: rows[running]["paused"] is None and rows[new]["paused"] is None,
    )
    retried = await client.post(
        f"/v1/projects/{agent_id}/identities/{identity_id}/session", headers=HEADERS
    )
    assert omni_budget.AT_LIMIT_MESSAGE not in retried.text


async def test_a_limit_lowered_below_spend_asks_at_once_and_raising_it_resumes(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """A Manager sets a limit under what's already spent from Settings: the question
    appears without waiting for another turn, the agent's tasks pause, the spend reads
    over the limit, and raising the limit on Settings resumes them and closes the question.
    """
    client, db_uri = factory_server
    created = await client.post("/v1/omni-agents", json={"name": "Docs helper"}, headers=HEADERS)
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    generous = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": 50_000_000}, headers=HEADERS
    )
    assert generous.status_code == 200, generous.text

    response = await client.post(
        f"/v1/projects/{agent_id}/tickets",
        json={"title": "Rebuild the docs index", "labels": [{"key": TASK_LABEL_KEY}]},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    task = response.json()["id"]
    worker = _session(db_uri, agent_id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyProjectTicketStore(db_uri).link_session(agent_id, task, worker)
    await _report_cost(client, worker, 1.2)
    await _turn_ends(client, worker)
    rows = await _tasks(client, agent_id)
    assert _questions(rows) == []

    # No turn follows the change; the change itself asks.
    lowered = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": 1_000_000}, headers=HEADERS
    )
    assert lowered.status_code == 200, lowered.text
    rows = await _tasks_when(
        client,
        agent_id,
        lambda rows: len(_questions(rows)) == 1 and rows[task]["paused"] == "budget",
    )
    (question,) = _questions(rows)
    assert question["needs_you"] is True
    assert question["ask"]["options"] == [omni_budget.RAISE_OPTION]
    # Settings reads at the limit once the cost buffer is written.
    deadline = time.monotonic() + _FLUSH_DEADLINE_SECONDS
    while True:
        spend = await client.get(f"/v1/omni-agents/{agent_id}/spend", headers=HEADERS)
        assert spend.status_code == 200, spend.text
        if spend.json()["over_limit"]:
            break
        assert time.monotonic() < deadline, spend.json()
        await asyncio.sleep(1.0)

    raised = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": 10_000_000}, headers=HEADERS
    )
    assert raised.status_code == 200, raised.text
    rows = await _tasks_when(
        client,
        agent_id,
        lambda rows: (
            rows[task]["paused"] is None
            and (question["id"] not in rows or not rows[question["id"]]["needs_you"])
        ),
    )
