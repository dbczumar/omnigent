"""E2E: "Don't ask again" on one task's prompt also approves that person's other waiting
prompts that the new rule allows, and nothing else.

Runs against a real ``omnigent server`` subprocess with Factory on, in a scrubbed
environment. Alice owns Authoring PRs and shares it with Bob and Carol as Editors. Bob has
three workers stopped on prompts: one on a gated Bash call he answers with "Don't ask
again", a second on another Bash call the rule covers, and a third on a WebFetch the rule
doesn't cover. The second is approved as the rule answers the first, and the third keeps
waiting. Carol's worker stopped on a Bash call also keeps waiting, as her session isn't Bob's.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any
from urllib.parse import urlunsplit

import httpx

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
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
BASH_PUSH = {"command": "git push origin fix"}
BASH_PUSH_OTHER = {"command": "git push origin other"}


def _park(
    base_url: str, session_id: str, tool_name: str, tool_input: dict[str, Any]
) -> tuple[threading.Thread, dict[str, Any]]:
    """Park one gated tool call of the worker; the thread returns once it's answered."""
    outcome: dict[str, Any] = {}

    def post() -> None:
        try:
            response = httpx.post(
                f"{base_url}/v1/sessions/{session_id}/hooks/permission-request",
                json={"tool_name": tool_name, "tool_input": tool_input},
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
    client: httpx.AsyncClient, db_uri: str, agent_id: str, person: str, title: str
) -> tuple[str, str]:
    """``(ticket_id, worker_id)``: a new task of *person*'s and the worker started for it."""
    failed, filed = await _call(
        client, _session(db_uri, agent_id, person), "omni_task_record", title=title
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


async def test_dont_ask_again_approves_the_persons_other_prompts_it_covers_and_no_others(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    base_url = str(client.base_url)
    authoring = await _shared_authoring_prs(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(authoring, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_EDIT, actor=ALICE)

    first_ticket, first_worker = await _worker(client, db_uri, authoring, BOB, "Bob's first fix")
    covered_ticket, covered_worker = await _worker(
        client, db_uri, authoring, BOB, "Bob's second fix"
    )
    kept_ticket, kept_worker = await _worker(client, db_uri, authoring, BOB, "Bob's third fix")
    carols_ticket, carols_worker = await _worker(client, db_uri, authoring, CAROL, "Carol's fix")

    first_thread, first_out = _park(base_url, first_worker, "Bash", BASH_PUSH)
    covered_thread, covered_out = _park(base_url, covered_worker, "Bash", BASH_PUSH_OTHER)
    kept_thread, kept_out = _park(
        base_url,
        kept_worker,
        "WebFetch",
        {"url": urlunsplit(("https", "example.com", "/docs", "", ""))},
    )
    carols_thread, carols_out = _park(base_url, carols_worker, "Bash", BASH_PUSH)
    # Prompts still waiting, by session, so the cleanup below declines each one left.
    waiting: dict[str, str] = {}
    try:
        first_row = await _waiting_row(client, first_ticket, AS_BOB)
        waiting[first_worker] = first_row["approval"]["elicitation_id"]
        assert first_row["approval"]["remember"] == "Any Bash call"
        assert first_row["approval"]["remember_kind"] == "Bash"
        covered_row = await _waiting_row(client, covered_ticket, AS_BOB)
        waiting[covered_worker] = covered_row["approval"]["elicitation_id"]
        kept_row = await _waiting_row(client, kept_ticket, AS_BOB)
        waiting[kept_worker] = kept_row["approval"]["elicitation_id"]
        carols_row = await _waiting_row(client, carols_ticket, AS_CAROL)
        waiting[carols_worker] = carols_row["approval"]["elicitation_id"]
        assert kept_row["approval"]["action"] == "approve fetch example.com"

        answered = await client.post(
            f"/v1/omni-agents/{authoring}/tasks/{first_ticket}/prompt",
            json={
                "elicitation_id": first_row["approval"]["elicitation_id"],
                "action": "accept",
                "remember": True,
                "native_delivery_attempt": first_row["approval"]["native_delivery_attempt"],
            },
            headers=AS_BOB,
        )
        assert answered.status_code == 200, answered.text
        await asyncio.to_thread(first_thread.join, 30)
        assert not first_thread.is_alive(), "the answered prompt never got Bob's answer"
        assert "error" not in first_out, first_out.get("error")
        assert first_out["response"]["hookSpecificOutput"]["decision"]["behavior"] == "allow"

        # The rule approves Bob's covered prompt as a normal approval.
        await asyncio.to_thread(covered_thread.join, 30)
        assert not covered_thread.is_alive(), "the covered prompt was not approved"
        assert "error" not in covered_out, covered_out.get("error")
        covered_decision = covered_out["response"]["hookSpecificOutput"]["decision"]
        assert covered_decision["behavior"] == "allow"
        deadline = time.monotonic() + 30.0
        while (listed := _row(await _tasks(client, AS_BOB), covered_ticket)) and listed[
            "approval"
        ]:
            assert time.monotonic() < deadline, "the approved prompt stayed on Bob's list"
            await asyncio.sleep(0.25)

        # Bob's prompt the rule doesn't cover, and Carol's, still wait for their own answers.
        await asyncio.sleep(0.5)
        assert kept_thread.is_alive(), "a prompt the rule doesn't cover was answered"
        assert carols_thread.is_alive(), "another person's prompt was answered"
        assert (await _waiting_row(client, kept_ticket, AS_BOB))["approval"] is not None
        assert (await _waiting_row(client, carols_ticket, AS_CAROL))["approval"] is not None
    finally:
        for session_id, elicitation_id in waiting.items():
            await client.post(
                f"/v1/sessions/{session_id}/elicitations/{elicitation_id}/resolve",
                json={"action": "decline"},
                headers=AS_ALICE,
            )
        for thread in (first_thread, covered_thread, kept_thread, carols_thread):
            await asyncio.to_thread(thread.join, 30)
        assert not kept_thread.is_alive() and not carols_thread.is_alive()
        assert "error" not in kept_out and "error" not in carols_out
