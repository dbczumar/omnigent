"""E2E: Omni finds another agent with agent_list and reaches it through Alice's thread.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP. Sessions are seeded in the server's SQLite file the way a
runner-bound session is stored, and call tools through the same MCP gateway a native
harness uses. No runner is bound, so an allowed message is accepted and stops at
delivery (``runner_unavailable``); a refused one never gets that far.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


def _acting_as(db_uri: str, session_id: str) -> dict[str, str]:
    """Headers of Alice's existing session once a runner is bound to it."""
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(session_id, token_bound_runner_id(token))
    return {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: session_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


async def _send(
    client: httpx.AsyncClient, source: dict[str, str], target: str, text: str
) -> httpx.Response:
    return await client.post(
        f"/v1/sessions/{target}/events",
        headers=source,
        json={"type": "session_message", "data": {"message": text}},
    )


def _accepted(response: httpx.Response) -> bool:
    return response.status_code == 503 and "runner_unavailable" in response.text


async def test_omni_lists_an_agent_messages_its_thread_and_hears_back(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards agent_list, the thread it makes, filing on the agent's board and word back."""
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    omni_chat_id = omni_chat[ORCHESTRATION_SOURCE_HEADER]
    failed, made = await _call(
        client, omni_chat, "omni_agent_create", name="Deploys", description="Ships releases"
    )
    assert not failed, made
    deploys = made["id"]

    # Omni looks up Alice's agents, then asks for her thread with Deploys.
    failed, listed = await _call(client, omni_chat, "agent_list")
    assert not failed, listed
    row = next(row for row in listed["data"] if row["id"] == deploys)
    assert isinstance(row["session_id"], str) and row["intake"].startswith("Ships releases.")
    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=deploys)
    assert not failed, picked
    thread_id = picked["data"][0]["session_id"]
    assert thread_id == row["session_id"]
    shown = await client.get(f"/v1/omni-agents/{deploys}/thread", headers=HEADERS)
    assert shown.status_code == 200 and shown.json()["conversation_id"] == thread_id
    thread = await client.get(f"/v1/sessions/{thread_id}", headers=HEADERS)
    assert thread.status_code == 200, thread.text
    assert thread.json()["labels"][THREAD_LABEL_KEY] == deploys

    # Omni sends the request into that thread with sys_session_message's route.
    asked = await _send(client, omni_chat, thread_id, "File and do: deploy the spring release.")
    assert _accepted(asked), asked.text

    # Deploys' chat files it on its own board, then acknowledges to Omni's chat.
    deploys_chat = _acting_as(db_uri, thread_id)
    failed, task = await _call(
        client,
        deploys_chat,
        "omni_task_record",
        title="Deploy the spring release",
        details=f"Asked by session {omni_chat_id}",
    )
    assert not failed, task
    ticket = await client.get(f"/v1/projects/{deploys}/tickets/{task['id']}", headers=HEADERS)
    assert ticket.status_code == 200, ticket.text
    assert ticket.json()["requested_by"] == ALICE
    ack = await _send(client, deploys_chat, omni_chat_id, f"Filed as {task['reference']}.")
    assert _accepted(ack), ack.text

    # When the task is done, Deploys' chat tells Omni's chat the same way.
    done: dict[str, Any] = {"stage_id": "done"}
    moved = await client.patch(
        f"/v1/projects/{deploys}/tickets/{task['id']}", headers=HEADERS, json=done
    )
    assert moved.status_code == 200, moved.text
    word = await _send(client, deploys_chat, omni_chat_id, f"{task['reference']} is done.")
    assert _accepted(word), word.text

    # No second thread was made along the way.
    failed, again = await _call(client, omni_chat, "agent_list", agent_id=deploys)
    assert not failed and again["data"][0]["session_id"] == thread_id
