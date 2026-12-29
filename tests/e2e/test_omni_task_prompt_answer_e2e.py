"""E2E: an Editor answers their own task's permission prompt through the agent.

Runs against a real ``omnigent server`` subprocess with Factory on, in a scrubbed
environment. Alice owns Authoring PRs and shares it with Bob and Carol as Editors. Bob
files a task; its worker, which runs as the agent, stops on a gated Bash call. The prompt
shows under Bob's Waiting on you, though he can't open the worker's session, and his
answer through the agent's API reaches the parked call. Carol, another Editor, neither
sees the prompt nor can answer it, not even after linking the worker to a task of her
own, and someone the agent isn't shared with can't either. The agent's Manager can
answer it too.
"""

from __future__ import annotations

import asyncio
import threading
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
from tests.e2e.test_omni_requester_steps_e2e import (
    AS_ALICE,
    AS_BOB,
    _row,
    _shared_authoring_prs,
)
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session

CAROL = "carol@example.com"
DAVE = "dave@example.com"
AS_CAROL = {"X-Forwarded-Email": CAROL}
AS_DAVE = {"X-Forwarded-Email": DAVE}


def _park(base_url: str, session_id: str) -> tuple[threading.Thread, dict[str, Any]]:
    """Park the worker's gated Bash call; the thread returns once it's answered."""
    outcome: dict[str, Any] = {}

    def post() -> None:
        try:
            response = httpx.post(
                f"{base_url}/v1/sessions/{session_id}/hooks/permission-request",
                json={"tool_name": "Bash", "tool_input": {"command": "git push origin fix"}},
                headers=AS_ALICE,
                timeout=120.0,
            )
            response.raise_for_status()
            outcome["response"] = response.json()
        except Exception as exc:  # reported by the test once its assertions are done
            outcome["error"] = exc

    thread = threading.Thread(target=post, daemon=True)
    thread.start()
    return thread, outcome


async def _tasks(client: httpx.AsyncClient, headers: dict[str, str]) -> list[dict[str, Any]]:
    listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=headers)
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


async def _waiting_row(client: httpx.AsyncClient, ticket_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30.0
    while True:
        row = _row(await _tasks(client, AS_BOB), ticket_id)
        if row is not None and row["approval"] is not None:
            return row
        assert time.monotonic() < deadline, f"the prompt never reached Bob's list: {row}"
        await asyncio.sleep(0.25)


async def test_an_editor_answers_their_tasks_prompt_and_another_editor_cannot(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    authoring = await _shared_authoring_prs(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(authoring, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_EDIT, actor=ALICE)

    failed, filed = await _call(
        client, _session(db_uri, authoring, BOB), "omni_task_record", title="Fix the flaky test"
    )
    assert not failed, filed
    ticket_id = filed["id"]
    # The worker runs as the agent, under its owner, so Bob can't open its session.
    worker = _session(db_uri, authoring, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    # The label the server puts on the session it starts for a ticket; clients can't set it.
    SqlAlchemyConversationStore(db_uri).set_labels(worker, {TICKET_WORKER_LABEL_KEY: ticket_id})
    linked = await client.put(
        f"/v1/projects/{authoring}/tickets/{ticket_id}/sessions/{worker}",
        json={},
        headers=AS_ALICE,
    )
    assert linked.status_code == 200, linked.text
    assert (await client.get(f"/v1/sessions/{worker}", headers=AS_BOB)).status_code in (403, 404)

    parked, outcome = _park(str(client.base_url), worker)
    elicitation_id = ""
    try:
        row = await _waiting_row(client, ticket_id)
        assert row["needs_you"] is True
        assert row["approval"]["action"] == "approve git push"
        assert row["approval"]["through_agent"] is True
        assert row["approval"]["yes_no"] is True
        elicitation_id = row["approval"]["elicitation_id"]
        answer_path = f"/v1/omni-agents/{authoring}/tasks/{ticket_id}/prompt"

        # Carol edits the agent too, but the task isn't hers: no prompt, and no answer.
        carols = _row(await _tasks(client, AS_CAROL), ticket_id)
        assert carols is None or carols["approval"] is None
        refused = await client.post(
            answer_path,
            json={"elicitation_id": elicitation_id, "action": "accept"},
            headers=AS_CAROL,
        )
        assert refused.status_code == 403, refused.text
        # Dave isn't on the agent at all.
        unknown = await client.post(
            answer_path,
            json={"elicitation_id": elicitation_id, "action": "accept"},
            headers=AS_DAVE,
        )
        assert unknown.status_code == 404, unknown.text

        # Linking Bob's worker to a task of her own doesn't make its prompt hers.
        failed, carols_task = await _call(
            client, _session(db_uri, authoring, CAROL), "omni_task_record", title="Carol's task"
        )
        assert not failed, carols_task
        relinked = await client.put(
            f"/v1/projects/{authoring}/tickets/{carols_task['id']}/sessions/{worker}",
            json={},
            headers=AS_CAROL,
        )
        assert relinked.status_code == 200, relinked.text
        assert _row(await _tasks(client, AS_CAROL), carols_task["id"])["approval"] is None
        hijacked = await client.post(
            f"/v1/omni-agents/{authoring}/tasks/{carols_task['id']}/prompt",
            json={"elicitation_id": elicitation_id, "action": "accept"},
            headers=AS_CAROL,
        )
        assert hijacked.status_code in (403, 409), hijacked.text
        assert parked.is_alive(), "a refused answer reached the worker"

        answered = await client.post(
            answer_path,
            json={
                "elicitation_id": elicitation_id,
                "action": "accept",
                "native_delivery_attempt": row["approval"]["native_delivery_attempt"],
            },
            headers=AS_BOB,
        )
        assert answered.status_code == 200, answered.text
        await asyncio.to_thread(parked.join, 30)
        assert not parked.is_alive(), "the parked call never got Bob's answer"
        assert "error" not in outcome, outcome.get("error")
        decision = outcome["response"]["hookSpecificOutput"]["decision"]["behavior"]
        assert decision == "allow"
    finally:
        if parked.is_alive() and elicitation_id:
            await client.post(
                f"/v1/sessions/{worker}/elicitations/{elicitation_id}/resolve",
                json={"action": "decline"},
                headers=AS_ALICE,
            )

    deadline = time.monotonic() + 30.0
    while (after := _row(await _tasks(client, AS_BOB), ticket_id)) and after["approval"]:
        assert time.monotonic() < deadline, "the answered prompt stayed on Bob's list"
        await asyncio.sleep(0.25)

    # The agent's Manager may answer the next one, though the task is Bob's.
    parked, outcome = _park(str(client.base_url), worker)
    row = await _waiting_row(client, ticket_id)
    denied = await client.post(
        f"/v1/omni-agents/{authoring}/tasks/{ticket_id}/prompt",
        json={"elicitation_id": row["approval"]["elicitation_id"], "action": "decline"},
        headers=AS_ALICE,
    )
    assert denied.status_code == 200, denied.text
    await asyncio.to_thread(parked.join, 30)
    assert not parked.is_alive(), "the parked call never got the Manager's answer"
    assert "error" not in outcome, outcome.get("error")
    assert outcome["response"]["hookSpecificOutput"]["decision"]["behavior"] == "deny"
