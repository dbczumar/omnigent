"""E2E: Alice transfers an agent to Carol while one of its tickets is running.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP. Sessions are seeded in the server's SQLite file the way a
runner-bound session is stored. It proves:

- someone who doesn't own the agent can't transfer it;
- the ticket Alice's identity was working when it changed hands finishes as Alice;
- once Carol sets the identity, the agent is hers and new work runs as Carol.
"""

from __future__ import annotations

from typing import Any

import httpx

from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _task
from tests.server.test_omni_agent_transfer import CAROL, worker_for_owner

DAVE = "dave@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _agent(client: httpx.AsyncClient, user: str, agent_id: str) -> dict[str, Any]:
    got = await client.get(f"/v1/omni-agents/{agent_id}", headers=_as(user))
    assert got.status_code == 200, got.text
    return got.json()


async def _comment_authors(
    client: httpx.AsyncClient, reader: dict[str, str], ticket_id: str
) -> dict[str, tuple[str | None, str | None]]:
    failed, events = await _call(client, reader, "ticket_events", ticket_id=ticket_id)
    assert not failed, events
    return {
        event["payload"]["text"]: (event["user_id"], event["session_id"])
        for event in events["data"]
        if event["kind"] == "comment"
    }


async def test_a_transferred_agent_finishes_running_work_as_its_old_owner(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    opened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    granted = await client.put(
        f"/v1/projects/{agent_id}/factory/shares/{BOB}",
        headers=_as(ALICE),
        json={"level": "editor"},
    )
    assert granted.status_code == 200, granted.text

    # Alice's task, and the worker her identity is running on it.
    alice = _session(db_uri, agent_id, ALICE)
    running_task = await _task(client, alice, "Cut the spring release")
    running = worker_for_owner(db_uri, agent_id, running_task, ALICE)

    # Bob, an Editor, and Dave, who has no access, can't transfer it.
    for user, status in ((BOB, 403), (DAVE, 404)):
        refused = await client.post(
            f"/v1/omni-agents/{agent_id}/transfer", json={"to": CAROL}, headers=_as(user)
        )
        assert refused.status_code == status, (user, refused.text)

    offered = await client.post(
        f"/v1/omni-agents/{agent_id}/transfer", json={"to": CAROL}, headers=_as(ALICE)
    )
    assert offered.status_code == 200, offered.text
    # Until Carol sets the identity, it still runs as Alice.
    pending = await _agent(client, CAROL, agent_id)
    assert (pending["owner"], pending["identity"], pending["access"]) == (ALICE, ALICE, "viewer")
    assert pending["transfer"]["to"] == CAROL and pending["transfer"]["by"] == ALICE
    failed, got = await _call(client, running, "ticket_get", ticket_id=running_task)
    assert not failed and got["id"] == running_task

    taken = await client.post(f"/v1/omni-agents/{agent_id}/identity", headers=_as(CAROL))
    assert taken.status_code == 200, taken.text
    moved = taken.json()
    assert (moved["owner"], moved["identity"], moved["access"]) == (CAROL, CAROL, "owner")
    [record] = moved["transfers"]
    assert (record["from"], record["to"], record["by"]) == (ALICE, CAROL, ALICE)
    assert isinstance(record["at"], int) and isinstance(record["identity_set_at"], int)

    # The ticket that was running finishes as Alice.
    failed, receipt = await _call(
        client, running, "ticket_comment", ticket_id=running_task, text="Release cut"
    )
    assert not failed, receipt

    # New work runs as Carol: her task, worked by a session of hers.
    carol = _session(db_uri, agent_id, CAROL)
    new_task = await _task(client, carol, "Plan the summer release")
    worker = worker_for_owner(db_uri, agent_id, new_task, CAROL)
    failed, receipt = await _call(
        client, worker, "ticket_comment", ticket_id=new_task, text="Summer plan drafted"
    )
    assert not failed, receipt

    # Each comment is recorded as its worker's identity, from that worker.
    assert (await _comment_authors(client, alice, running_task))["Release cut"] == (
        ALICE,
        running[ORCHESTRATION_SOURCE_HEADER],
    )
    assert (await _comment_authors(client, carol, new_task))["Summer plan drafted"] == (
        CAROL,
        worker[ORCHESTRATION_SOURCE_HEADER],
    )

    # Alice keeps the agent as an Editor; Carol lists it as hers; Bob is still an Editor.
    assert (await _agent(client, ALICE, agent_id))["access"] == "editor"
    assert (await _agent(client, BOB, agent_id))["access"] == "editor"
    carols = (await client.get("/v1/omni-agents", headers=_as(CAROL))).json()["data"]
    assert [row["access"] for row in carols if row["id"] == agent_id] == ["owner"]
    # And Alice, no longer its owner, can't transfer it again.
    again = await client.post(
        f"/v1/omni-agents/{agent_id}/transfer", json={"to": DAVE}, headers=_as(ALICE)
    )
    assert again.status_code == 403, again.text
