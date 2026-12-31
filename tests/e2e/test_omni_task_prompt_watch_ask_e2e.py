"""E2E: the failure watch's ask about a worker's prompt leaves the prompt answerable on the row.

Runs against a real ``omnigent server`` subprocess with Factory on. Bob's task on Alice's
agent has a worker stopped on a gated Bash call. The failure watch then asks about it, as it
does for every prompt: a ``needs-human`` question saying to approve or decline it under
Needs you, marked as the watch's own. Bob's row must still show the prompt's Approve and
Decline, and his answer from the row reaches the parked call. A question a person raises
instead still comes first.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.failure_watch import PROMPT_ASK_LABEL
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401 — fixture
from tests.e2e.test_omni_requester_steps_e2e import AS_ALICE, AS_BOB, _row, _shared_authoring_prs
from tests.e2e.test_omni_task_prompt_answer_e2e import _park, _tasks, _waiting_row
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session

# The watch's question, as it words it for a prompt.
_WATCH_QUESTION = (
    "The worker is waiting on a permission prompt to approve git push. "
    "Approve or decline it under Needs you."
)


async def _ask(client: httpx.AsyncClient, path: str, question: str, marker: str | None) -> None:
    labels = [{"key": "needs-human", "value": question}]
    if marker is not None:
        labels.append({"key": PROMPT_ASK_LABEL, "value": marker})
    edited = await client.patch(path, json={"add_labels": labels}, headers=AS_ALICE)
    assert edited.status_code == 200, edited.text


async def test_the_watchs_prompt_ask_leaves_approve_on_the_row(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    authoring = await _shared_authoring_prs(client, db_uri)
    failed, filed = await _call(
        client, _session(db_uri, authoring, BOB), "omni_task_record", title="Fix the flaky test"
    )
    assert not failed, filed
    ticket_id = filed["id"]
    ticket_path = f"/v1/projects/{authoring}/tickets/{ticket_id}"
    worker = _session(db_uri, authoring, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(db_uri).set_labels(worker, {TICKET_WORKER_LABEL_KEY: ticket_id})
    linked = await client.put(f"{ticket_path}/sessions/{worker}", json={}, headers=AS_ALICE)
    assert linked.status_code == 200, linked.text

    parked, outcome = _park(str(client.base_url), worker)
    elicitation_id = ""
    try:
        elicitation_id = (await _waiting_row(client, ticket_id))["approval"]["elicitation_id"]
        await _ask(client, ticket_path, _WATCH_QUESTION, f"{worker}:1")

        row = _row(await _tasks(client, AS_BOB), ticket_id)
        assert row is not None
        assert row["approval"] is not None, (
            f"the watch's ask hid the prompt it points to: ask={row['ask']}"
        )
        assert row["approval"]["elicitation_id"] == elicitation_id
        assert row["ask"] is None
        assert row["needs_you"] is True

        answered = await client.post(
            f"/v1/omni-agents/{authoring}/tasks/{ticket_id}/prompt",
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
        assert outcome["response"]["hookSpecificOutput"]["decision"]["behavior"] == "allow"
    finally:
        if parked.is_alive() and elicitation_id:
            await client.post(
                f"/v1/sessions/{worker}/elicitations/{elicitation_id}/resolve",
                json={"action": "decline"},
                headers=AS_ALICE,
            )

    # A person's own question on the task still comes before the next prompt.
    removed = await client.patch(
        ticket_path, json={"remove_labels": ["needs-human", PROMPT_ASK_LABEL]}, headers=AS_ALICE
    )
    assert removed.status_code == 200, removed.text
    parked, outcome = _park(str(client.base_url), worker)
    try:
        elicitation_id = (await _waiting_row(client, ticket_id))["approval"]["elicitation_id"]
        await _ask(client, ticket_path, "Which branch should the fix go on?", None)
        deadline = time.monotonic() + 10.0
        while (row := _row(await _tasks(client, AS_BOB), ticket_id)) and row["ask"] is None:
            assert time.monotonic() < deadline, "the person's question never showed"
            await asyncio.sleep(0.25)
        assert row is not None and row["approval"] is None
    finally:
        await client.post(
            f"/v1/sessions/{worker}/elicitations/{elicitation_id}/resolve",
            json={"action": "decline"},
            headers=AS_ALICE,
        )
        await asyncio.to_thread(parked.join, 30)
