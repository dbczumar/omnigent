"""E2E: "Don't ask again" on one task's prompt carries to that person's later workers.

Runs against a real ``omnigent server`` subprocess with Factory on, in a scrubbed
environment. Alice owns Authoring PRs and shares it with Bob and Carol as Editors. Bob's
first task's worker stops on a gated Bash call; Bob answers it from Waiting on you with
"Don't ask again". His second task's new worker reads the rule at launch and starts
Claude Code with Bash allowed. Carol's task's worker reads none, and its Bash call still
waits on her.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import httpx

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.standing_approvals import claude_allow_rules
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runner.native.orchestration import (
    _may_have_standing_approvals,
    _standing_approvals_for_launch,
)
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401 — fixture
from tests.e2e.test_omni_requester_steps_e2e import AS_ALICE, AS_BOB, _row, _shared_authoring_prs
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session

CAROL = "carol@example.com"
AS_CAROL = {"X-Forwarded-Email": CAROL}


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


async def _waiting_row(
    client: httpx.AsyncClient, ticket_id: str, headers: dict[str, str]
) -> dict[str, Any]:
    deadline = time.monotonic() + 30.0
    while True:
        listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=headers)
        assert listed.status_code == 200, listed.text
        row = _row(listed.json()["data"], ticket_id)
        if row is not None and row["approval"] is not None:
            return row
        assert time.monotonic() < deadline, f"the prompt never reached the list: {row}"
        await asyncio.sleep(0.25)


async def _worker(
    client: httpx.AsyncClient, db_uri: str, agent_id: str, person: str
) -> tuple[str, str]:
    """``(ticket_id, worker_id)``: a new task of *person*'s and the worker started for it."""
    failed, filed = await _call(
        client, _session(db_uri, agent_id, person), "omni_task_record", title=f"{person}'s fix"
    )
    assert not failed, filed
    # The worker runs as the agent, under its owner.
    worker = _session(db_uri, agent_id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(db_uri).set_labels(worker, {TICKET_WORKER_LABEL_KEY: filed["id"]})
    linked = await client.put(
        f"/v1/projects/{agent_id}/tickets/{filed['id']}/sessions/{worker}",
        json={},
        headers=AS_ALICE,
    )
    assert linked.status_code == 200, linked.text
    return filed["id"], worker


async def _launch_allowed_tools(base_url: str, worker: str) -> tuple[str, ...]:
    """The standing allow rules the runner's Claude launch adds for *worker*."""
    async with httpx.AsyncClient(base_url=base_url, headers=AS_ALICE) as runner:
        ask = _may_have_standing_approvals({TICKET_WORKER_LABEL_KEY: "t"}, has_parent=False)
        return claude_allow_rules(await _standing_approvals_for_launch(runner, worker, ask=ask))


async def test_dont_ask_again_carries_to_the_persons_next_worker_and_no_one_elses(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    base_url = str(client.base_url)
    authoring = await _shared_authoring_prs(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(authoring, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_EDIT, actor=ALICE)

    # Bob's first task: its worker asks, and Bob says don't ask again.
    first_ticket, first_worker = await _worker(client, db_uri, authoring, BOB)
    parked, outcome = _park(base_url, first_worker)
    elicitation_id = ""
    try:
        row = await _waiting_row(client, first_ticket, AS_BOB)
        elicitation_id = row["approval"]["elicitation_id"]
        assert row["approval"]["remember"] == "Any Bash call"
        answered = await client.post(
            f"/v1/omni-agents/{authoring}/tasks/{first_ticket}/prompt",
            json={
                "elicitation_id": row["approval"]["elicitation_id"],
                "action": "accept",
                "remember": True,
                "native_delivery_attempt": row["approval"]["native_delivery_attempt"],
            },
            headers=AS_BOB,
        )
        assert answered.status_code == 200, answered.text
        await asyncio.to_thread(parked.join, 30)
        assert not parked.is_alive(), "the parked call never got Bob's answer"
        assert "error" not in outcome, outcome.get("error")
        decision = outcome["response"]["hookSpecificOutput"]["decision"]
        assert decision["behavior"] == "allow"
        # The running worker stops asking for the rest of its session too.
        assert decision["updatedPermissions"][0]["rules"] == [{"toolName": "Bash"}]
    finally:
        if parked.is_alive() and elicitation_id:
            await client.post(
                f"/v1/sessions/{first_worker}/elicitations/{elicitation_id}/resolve",
                json={"action": "decline"},
                headers=AS_ALICE,
            )

    mine = await client.get(f"/v1/omni-agents/{authoring}/standing-approvals", headers=AS_BOB)
    assert mine.status_code == 200, mine.text
    [rule] = mine.json()["data"]
    assert (rule["owner"], rule["harness"], rule["rule"]) == (
        BOB,
        "claude",
        {"type": "tool", "tool": "Bash"},
    )
    assert rule["created_from_session_id"] == first_worker
    everyone = await client.get(
        f"/v1/omni-agents/{authoring}/standing-approvals",
        params={"owner": "all"},
        headers=AS_BOB,
    )
    assert everyone.status_code == 403
    # The owner is a Manager: everyone's list has Bob's rule, and her own list is empty.
    managed = await client.get(
        f"/v1/omni-agents/{authoring}/standing-approvals",
        params={"owner": "all"},
        headers=AS_ALICE,
    )
    assert managed.status_code == 200, managed.text
    assert [r["id"] for r in managed.json()["data"]] == [rule["id"]]
    hers = await client.get(f"/v1/omni-agents/{authoring}/standing-approvals", headers=AS_ALICE)
    assert hers.status_code == 200, hers.text
    assert hers.json()["data"] == []

    # Bob's second task's new worker starts Claude Code with Bash allowed.
    _, second_worker = await _worker(client, db_uri, authoring, BOB)
    assert await _launch_allowed_tools(base_url, second_worker) == ("Bash",)

    # Carol's task's worker starts with nothing of Bob's, and its Bash call waits on her.
    carols_ticket, carols_worker = await _worker(client, db_uri, authoring, CAROL)
    assert await _launch_allowed_tools(base_url, carols_worker) == ()
    parked, outcome = _park(base_url, carols_worker)
    row = await _waiting_row(client, carols_ticket, AS_CAROL)
    assert row["approval"]["action"] == "approve git push"
    assert parked.is_alive()
    declined = await client.post(
        f"/v1/omni-agents/{authoring}/tasks/{carols_ticket}/prompt",
        json={"elicitation_id": row["approval"]["elicitation_id"], "action": "decline"},
        headers=AS_CAROL,
    )
    assert declined.status_code == 200, declined.text
    await asyncio.to_thread(parked.join, 30)
    assert outcome["response"]["hookSpecificOutput"]["decision"]["behavior"] == "deny"

    # Once Bob revokes it, his next worker asks again.
    revoked = await client.delete(
        f"/v1/omni-agents/{authoring}/standing-approvals/{rule['id']}", headers=AS_BOB
    )
    assert revoked.status_code == 204, revoked.text
    _, third_worker = await _worker(client, db_uri, authoring, BOB)
    assert await _launch_allowed_tools(base_url, third_worker) == ()
