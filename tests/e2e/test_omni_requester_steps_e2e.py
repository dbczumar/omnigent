"""E2E: a step only the requester can do comes back to them on the same ticket.

Runs against a real ``omnigent server`` subprocess with Factory on, in a scrubbed
environment. Alice owns Authoring PRs and shares it with Bob as an Editor. Bob's Omni
records a code task and Bob's thread with Authoring PRs files it there, so Bob is its
requester. Authoring PRs' worker never acts as Bob: it pauses and asks him on that
ticket. The ask shows in Bob's Needs you and in his Omni's Tasks panel, Bob answers in
place, and the worker carries on.

Omni handing a task to a shared agent itself is still being built, so the hand-off here
is the step it ends in: Bob's own thread with the shared agent filing the ticket.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401 — fixture
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

AS_ALICE = {"X-Forwarded-Email": ALICE}
AS_BOB = {"X-Forwarded-Email": BOB}
PR_URL = "https://github.com/example/export/pull/12"


async def _activate(client: httpx.AsyncClient, project_id: str, headers: dict[str, str]) -> None:
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=headers)
    assert activated.status_code == 200, activated.text


async def _shared_authoring_prs(client: httpx.AsyncClient, db_uri: str) -> str:
    """Alice's Authoring PRs agent, shared with Bob as an Editor."""
    store = SqlAlchemyProjectStore(db_uri)
    project = store.create(
        uuid.uuid4().hex,
        name="Authoring PRs",
        user_id=ALICE,
        config={"omni_agent": {"v": 1, "instructions": "Turn code changes into PRs."}},
    )
    await _activate(client, project.id, AS_ALICE)
    shared = store.get(project.id, user_id=ALICE)
    assert shared is not None
    SqlProjectShareProvider(db_uri).grant(shared, BOB, LEVEL_EDIT, actor=ALICE)
    return project.id


async def _tasks(client: httpx.AsyncClient, **params: str) -> list[dict[str, Any]]:
    listed = await client.get("/v1/factory/tasks", params=params, headers=AS_BOB)
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


def _row(rows: list[dict[str, Any]], ticket_id: str) -> dict[str, Any] | None:
    return next((row for row in rows if row["id"] == ticket_id), None)


async def test_the_worker_hands_the_approval_back_to_the_requester_and_carries_on(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    authoring = await _shared_authoring_prs(client, db_uri)
    bob_omni = _agent_project(db_uri, owner=BOB)
    await _activate(client, bob_omni, AS_BOB)

    # Bob's Omni tracks the task; his thread with Authoring PRs files it there.
    failed, omni_task = await _call(
        client, _session(db_uri, bob_omni, BOB), "omni_task_record", title="Fix the flaky test"
    )
    assert not failed, omni_task
    failed, filed = await _call(
        client, _session(db_uri, authoring, BOB), "omni_task_record", title="Fix the flaky test"
    )
    assert not failed, filed
    ticket_path = f"/v1/projects/{authoring}/tickets/{filed['id']}"
    # Alice's own work on the same board, which isn't waiting on Bob.
    failed, other = await _call(
        client, _session(db_uri, authoring, ALICE), "omni_task_record", title="Bump the deps"
    )
    assert not failed, other

    # The worker reads who the requester-only step goes back to: Bob, not the owner.
    worker = _session(db_uri, authoring, ALICE, role=True)
    failed, ticket = await _call(client, worker, "ticket_get", ticket_id=filed["id"])
    assert not failed, ticket
    assert ticket["requested_by"] == BOB
    assert ticket["hand_back_to"] == BOB
    assert ticket["escalation"]["escalates_to"] == ALICE

    # It pauses and asks Bob on that same ticket.
    question = f"@{BOB} PR ready, needs your approval: {PR_URL}"
    failed, asked = await _call(
        client,
        worker,
        "ticket_update",
        ticket_id=filed["id"],
        add_labels=[{"key": "needs-human", "value": "Approve the PR"}],
        comment=question,
    )
    assert not failed, asked
    assert asked["ask"]["responders"] == [BOB]

    # It's in Bob's Needs you on his Tasks page...
    waiting = _row(await _tasks(client), filed["id"])
    assert waiting is not None and waiting["needs_you"] is True
    assert waiting["project_id"] == authoring
    assert waiting["ask"]["question"] == question
    # ...and in his Omni's Tasks panel, marked with the agent that asks, next to his own
    # task. Alice's ticket, which isn't his, stays off it.
    panel = await _tasks(client, project=bob_omni)
    shown = _row(panel, filed["id"])
    assert shown is not None and shown["needs_you"] is True
    assert shown["via"] == "Authoring PRs"
    assert _row(panel, omni_task["id"]) is not None
    assert _row(panel, other["id"]) is None
    # Only Bob is asked (above), and nothing is filed on his Omni's board for it.
    omni_board = await client.get(f"/v1/projects/{bob_omni}/tickets", headers=AS_BOB)
    assert omni_board.status_code == 200, omni_board.text
    assert all(item.get("needs_human") is None for item in omni_board.json()["data"])

    # Bob answers in place, which closes the ask.
    answered = await client.post(
        f"{ticket_path}/comments", json={"text": "Approved."}, headers=AS_BOB
    )
    assert answered.status_code == 200, answered.text
    assert "needs-human" not in {label["key"] for label in answered.json()["ticket"]["labels"]}
    # It's Bob's request, so it stays in his Omni's list, no longer waiting on him.
    panel = await _tasks(client, project=bob_omni)
    answered_row = _row(panel, filed["id"])
    assert answered_row is not None and answered_row["needs_you"] is False

    # The worker sees the answer and carries on to the end.
    failed, ticket = await _call(client, worker, "ticket_get", ticket_id=filed["id"])
    assert not failed, ticket
    assert ticket["ask"] is None
    failed, done = await _call(
        client,
        worker,
        "ticket_update",
        ticket_id=filed["id"],
        stage_id="done",
        comment=f"Approved by Bob; merged {PR_URL}.",
    )
    assert not failed, done
    assert done["stage_id"] == "done"


async def test_omnis_panel_lists_only_its_own_owners_waiting_asks(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    authoring = await _shared_authoring_prs(client, db_uri)
    bob_omni = _agent_project(db_uri, owner=BOB)
    await _activate(client, bob_omni, AS_BOB)
    failed, filed = await _call(
        client, _session(db_uri, authoring, BOB), "omni_task_record", title="Fix the flaky test"
    )
    assert not failed, filed
    worker = _session(db_uri, authoring, ALICE, role=True)
    failed, asked = await _call(
        client,
        worker,
        "ticket_update",
        ticket_id=filed["id"],
        add_labels=[{"key": "needs-human", "value": "Approve the PR"}],
        comment=f"@{BOB} PR ready, needs your approval: {PR_URL}",
    )
    assert not failed, asked

    # Alice can read Bob's Omni's tasks only if shared; unshared, its panel is empty
    # for her, and Bob's ask never shows on a panel that isn't his own Omni's.
    others = await client.get("/v1/factory/tasks", params={"project": bob_omni}, headers=AS_ALICE)
    assert others.status_code == 200, others.text
    assert _row(others.json()["data"], filed["id"]) is None
    agent_panel = await _tasks(client, project=authoring)
    row = _row(agent_panel, filed["id"])
    assert row is not None and row.get("via") is None
