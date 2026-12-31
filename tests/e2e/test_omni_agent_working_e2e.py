"""E2E: the agents and tasks with a turn running, for the spinners on their rows.

Runs against a real ``omnigent server`` subprocess with Factory on, in a scrubbed
environment. Alice owns Authoring PRs and shares it with Bob and Carol as Editors. Bob
files a task, and the agent's worker on it starts a turn. Alice and Bob both see the agent
and the task working; Carol, whose task it isn't, sees neither. Once the worker stops on a
permission prompt, or its turn ends, nobody does.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401 — fixture
from tests.e2e.test_omni_requester_steps_e2e import AS_ALICE, AS_BOB, _shared_authoring_prs
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session

CAROL = "carol@example.com"
AS_CAROL = {"X-Forwarded-Email": CAROL}


async def _working(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get("/v1/omni-agents/working", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["object"] == "omni_agents.working"
    return body


async def _listed_spins(client: httpx.AsyncClient, board: str, ticket_id: str) -> bool:
    """Whether the owner's Tasks list shows the task spinning."""
    listed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": board}, headers=AS_ALICE
    )
    assert listed.status_code == 200, listed.text
    return any(row["id"] == ticket_id and row["spinning"] for row in listed.json()["data"])


async def test_an_agents_task_in_progress_spins_it_for_who_watches_it(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    authoring = await _shared_authoring_prs(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(authoring, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_EDIT, actor=ALICE)

    # Held for the person's go, so it stays in the first stage: a task filed to start now
    # goes straight to In progress and spins.
    failed, filed = await _call(
        client,
        _session(db_uri, authoring, BOB),
        "omni_task_record",
        title="Fix the flaky test",
        wait_for_go=True,
    )
    assert not failed, filed
    ticket_id = filed["id"]
    worker = _session(db_uri, authoring, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    store = SqlAlchemyConversationStore(db_uri)
    store.set_labels(worker, {TICKET_WORKER_LABEL_KEY: ticket_id})

    # Filed and not started, so nothing spins.
    for headers in (AS_ALICE, AS_BOB, AS_CAROL):
        assert (await _working(client, headers))["agents"] == []

    linked = await client.put(
        f"/v1/projects/{authoring}/tickets/{ticket_id}/sessions/{worker}",
        json={},
        headers=AS_ALICE,
    )
    assert linked.status_code == 200, linked.text
    # Linked, the task is in progress on an agent's board, so it spins with no worker running.
    for headers in (AS_ALICE, AS_BOB):
        assert (await _working(client, headers))["agents"] == [authoring], headers
    assert (await _working(client, AS_CAROL))["agents"] == []

    session = store.get_conversation(worker)
    assert session is not None and session.runner_id is not None
    store.touch_runner_liveness([session.runner_id], int(time.time()))
    store.set_session_live_status(worker, "running")
    for headers in (AS_ALICE, AS_BOB):
        assert (await _working(client, headers))["agents"] == [authoring], headers
    # Carol edits the agent too, but neither the owner's work nor Bob's task is hers.
    assert (await _working(client, AS_CAROL))["agents"] == []

    # A worker stopped on a prompt is waiting on a person, so its task stops spinning for
    # everyone who watches it, including Bob, who asked for it and can't read the worker.
    store.set_pending_elicitation_count(worker, 1)
    for headers in (AS_ALICE, AS_BOB):
        assert (await _working(client, headers))["agents"] == [], headers
    assert await _listed_spins(client, authoring, ticket_id) is False
    store.set_pending_elicitation_count(worker, 0)
    for headers in (AS_ALICE, AS_BOB):
        assert (await _working(client, headers))["agents"] == [authoring], headers

    # The turn ends, but the task is still in progress on the agent's board, so it keeps spinning.
    store.set_session_live_status(worker, "idle")
    for headers in (AS_ALICE, AS_BOB):
        assert (await _working(client, headers))["agents"] == [authoring], headers

    # A parent with no worker of its own spins only through its sub-task. The first task's
    # prompt stays up, so it can't be what keeps the agent busy.
    store.set_pending_elicitation_count(worker, 1)
    failed, parent = await _call(
        client,
        _session(db_uri, authoring, BOB),
        "omni_task_record",
        title="Ship the export",
        wait_for_go=True,
    )
    assert not failed, parent
    assert not await _listed_spins(client, authoring, parent["id"])
    for headers in (AS_ALICE, AS_BOB):
        assert (await _working(client, headers))["agents"] == [], headers
    office = _session(db_uri, authoring, ALICE, role=True)
    failed, sub_task = await _call(client, office, "ticket_create", title="Find the flake")
    assert not failed, sub_task
    placed = await client.put(
        f"/v1/projects/{authoring}/tickets/{parent['id']}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": sub_task["id"]},
    )
    assert placed.status_code == 200, placed.text
    assert await _listed_spins(client, authoring, parent["id"]) is False
    helper = _session(db_uri, authoring, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    store.set_labels(helper, {TICKET_WORKER_LABEL_KEY: sub_task["id"]})
    linked = await client.put(
        f"/v1/projects/{authoring}/tickets/{sub_task['id']}/sessions/{helper}",
        json={},
        headers=AS_ALICE,
    )
    assert linked.status_code == 200, linked.text
    helper_session = store.get_conversation(helper)
    assert helper_session is not None and helper_session.runner_id is not None
    store.touch_runner_liveness([helper_session.runner_id], int(time.time()))
    store.set_session_live_status(helper, "running")
    assert await _listed_spins(client, authoring, parent["id"]) is True
    for headers in (AS_ALICE, AS_BOB):
        assert (await _working(client, headers))["agents"] == [authoring], headers
    assert (await _working(client, AS_CAROL))["agents"] == []
