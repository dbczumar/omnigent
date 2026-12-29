"""E2E: Bob's Omni hands a task to an agent Alice shared with him, never a Viewer-only one.

Runs against a real ``omnigent server`` subprocess, as ``test_omni_specialist_handoff_e2e``
does. Alice makes and shares agents over HTTP the way the web app does; Bob's Omni chat
calls tools through the MCP gateway a native harness uses.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from omnigent.cli_auth import OMNIGENT_SLICE_KEY_HEADER
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_OWNER
from omnigent.session_host import is_wrong_replica
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_list_e2e import _send
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


def _queued(response: httpx.Response) -> bool:
    """Held for the chat's host, which isn't connected in this test, to take on connect."""
    return response.status_code == 202 and response.json().get("queued") is True


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


def _bobs(db_uri: str, session_id: str, host_id: str) -> dict[str, str]:
    """Headers of Bob's existing session once a runner on *host_id* is bound to it."""
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(session_id, token_bound_runner_id(token))
    return {
        "X-Forwarded-Email": BOB,
        ORCHESTRATION_SOURCE_HEADER: session_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
        # A runner keys its calls to its host, as a session's host routing does.
        OMNIGENT_SLICE_KEY_HEADER: host_id,
    }


async def _alices_shared(client: httpx.AsyncClient, name: str, level: str) -> dict[str, Any]:
    """An agent of Alice's, active, shared with Bob at *level*."""
    created = await client.post(
        "/v1/omni-agents",
        json={"name": name, "instructions": f"{name} work."},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    # Opening it turns its board on; only active boards are shared.
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    granted = await client.put(
        f"/v1/projects/{agent['project_id']}/factory/shares/{BOB}",
        headers=_as(ALICE),
        json={"level": level},
    )
    assert granted.status_code == 200, granted.text
    return agent


async def _bobs_omni(client: httpx.AsyncClient, db_uri: str) -> tuple[str, dict[str, str]]:
    omni_id = _agent_project(db_uri, owner=BOB)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=_as(BOB))
    assert activated.status_code == 200, activated.text
    return omni_id, _session(db_uri, omni_id, BOB)


async def _tickets(client: httpx.AsyncClient, project_id: str, user: str) -> list[dict[str, Any]]:
    listed = await client.get(f"/v1/projects/{project_id}/tickets", headers=_as(user))
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


async def test_bobs_omni_hands_a_task_to_an_agent_shared_with_him(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    deploys = await _alices_shared(client, "Deploys", "editor")
    billing = await _alices_shared(client, "Billing", "manager")
    audit = await _alices_shared(client, "Audit log", "viewer")
    # Alice saved where her own chats with Deploys run; Bob's thread must not take it.
    projects = SqlAlchemyProjectStore(db_uri)
    saved = projects.get(deploys["project_id"], user_id=ALICE)
    assert saved is not None
    alices_launch = {"host_id": "alices-host", "workspace": "/srv/alice/deploys"}
    projects.update(
        deploys["project_id"],
        user_id=ALICE,
        config={**(saved.config or {}), **alices_launch, "agent_id": "alices-harness"},
    )
    omni_id, omni_chat = await _bobs_omni(client, db_uri)
    # Bob's Omni chat runs on his own machine, so the thread he gets can run there too.
    bobs_host = HostStore(db_uri).upsert_on_connect(uuid.uuid4().hex, "bobs-laptop", BOB)
    SqlAlchemyConversationStore(db_uri).set_host_id(
        omni_chat[ORCHESTRATION_SOURCE_HEADER], bobs_host.host_id, "/home/bob"
    )

    # Editor and Manager shares are listed with Bob's access; a Viewer-only one isn't.
    failed, listed = await _call(client, omni_chat, "agent_list")
    assert not failed, listed
    access = {row["id"]: row["access"] for row in listed["data"]}
    assert access[deploys["id"]] == "editor"
    assert access[billing["id"]] == "manager"
    assert audit["id"] not in access

    # Bob names Deploys; the task is his and the thread is his own, not Alice's.
    failed, task = await _call(
        client,
        omni_chat,
        "omni_task_record",
        title="Ship 2.1",
        handed_to=deploys["id"],
        why="you asked for Deploys",
    )
    assert not failed, task
    assert task["handed_to"]["name"] == "Deploys"
    assert task["reply"] == (
        f"I've handed {task['reference']} (Ship 2.1) to Deploys. I'll pass on what it says here."
    )
    thread_id = task["handed_to"]["session_id"]
    mine = await client.get(f"/v1/omni-agents/{deploys['id']}/thread", headers=_as(BOB))
    assert mine.status_code == 200 and mine.json()["conversation_id"] == thread_id
    permissions = SqlAlchemyPermissionStore(db_uri)
    owned = permissions.get(BOB, thread_id)
    assert owned is not None and owned.level == LEVEL_OWNER
    assert permissions.get(ALICE, thread_id) is None
    placed = SqlAlchemyConversationStore(db_uri).get_conversation(thread_id)
    assert placed is not None
    assert placed.host_id == bobs_host.host_id
    assert placed.workspace != "/srv/alice/deploys"
    assert placed.agent_id != "alices-harness"
    [ticket] = [row for row in await _tickets(client, omni_id, BOB) if row["id"] == task["id"]]
    assert {"key": "omni-via", "value": "Deploys"} in [
        {"key": label["key"], "value": label["value"]} for label in ticket["labels"]
    ]

    # The request goes into Bob's thread, which files it on Deploys and answers back.
    asked = await _send(client, omni_chat, thread_id, f"File and do for {task['reference']}.")
    assert _queued(asked), asked.text
    thread = _bobs(db_uri, thread_id, bobs_host.host_id)
    failed, theirs = await _call(client, thread, "omni_task_record", title="Ship 2.1")
    assert not failed, theirs
    on_deploys = await _tickets(client, deploys["project_id"], ALICE)
    assert theirs["id"] in {row["id"] for row in on_deploys}
    # Omni's chat runs on Bob's machine, which isn't connected to this server, so the
    # word back is pointed at that machine rather than dropped.
    unkeyed = {key: value for key, value in thread.items() if key != OMNIGENT_SLICE_KEY_HEADER}
    ack = await _send(
        client, unkeyed, omni_chat[ORCHESTRATION_SOURCE_HEADER], f"Filed as {theirs['reference']}."
    )
    assert is_wrong_replica(ack), ack.text
    assert ack.json()["error"]["slice_key"] == bobs_host.host_id


async def test_an_agent_shared_as_viewer_only_is_never_handed_a_task(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    audit = await _alices_shared(client, "Audit log", "viewer")
    omni_id, omni_chat = await _bobs_omni(client, db_uri)

    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=audit["id"])
    assert failed, picked
    before = await _tickets(client, omni_id, BOB)
    failed, refused = await _call(
        client, omni_chat, "omni_task_record", title="Export the log", handed_to=audit["id"]
    )
    assert failed, refused
    assert len(await _tickets(client, omni_id, BOB)) == len(before)
    # Asking didn't start a thread for Bob on it either.
    mine = await client.get(f"/v1/omni-agents/{audit['id']}/thread", headers=_as(BOB))
    assert mine.status_code == 200, mine.text
    assert mine.json()["conversation_id"] is None
