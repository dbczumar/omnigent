"""A ticket an agent files on an Omni Agent's board starts the coordinator's turn in seconds.

Runs through the real server and runner: a person's chat on the board records a task with
``omni_task_record``, which files it through Factory's ``ticket_create``. The test times how
long the coordinator (the Lead's session) takes to get the notice and answer it. Before
events woke sessions, an agent's new ticket waited out the router's ten-minute background
digest.

Needs a server with Factory on: run with ``OMNIGENT_FEATURES=factory``.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

import httpx
import pytest

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER, RUNNER_TUNNEL_TOKEN_HEADER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e_ui.conftest import _create_runner_bound_session, _server_state, configure_mock_llm

#: The coordinator's turn must start within this; the background digest took 600 s.
_WAKE_WITHIN_S = 15.0
_REPLY = "Coordinator saw the new ticket."
# Timings go here when set, outside the repository.
_EVIDENCE_DIR_ENV = "AGENT_BOARD_WAKE_EVIDENCE_DIR"

pytestmark = pytest.mark.skipif(
    "factory" not in os.environ.get("OMNIGENT_FEATURES", "").split(","),
    reason="needs a server started with OMNIGENT_FEATURES=factory",
)


def _agent_board(base_url: str, db_uri: str) -> str:
    """An Omni Agent's board with Factory on, its config stored as agent creation stores it."""
    created = httpx.post(
        f"{base_url}/v1/projects",
        json={"name": f"agent-{uuid.uuid4().hex[:6]}", "config": {"host_type": "managed"}},
        timeout=30,
    )
    created.raise_for_status()
    project_id = str(created.json()["id"])
    store = SqlAlchemyProjectStore(db_uri)
    project = store.get_for_access([project_id])[project_id]
    store.update(
        project_id,
        user_id=project.user_id,
        config={**(project.config or {}), "omni_agent": {"v": 1}},
    )
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/factory", json={"enabled": True}, timeout=30
    ).raise_for_status()
    return project_id


def _board_session(base_url: str, project_id: str) -> str:
    session_id = _create_runner_bound_session(base_url, str(_server_state["runner_id"]))
    httpx.patch(
        f"{base_url}/v1/sessions/{session_id}", json={"project_id": project_id}, timeout=30
    ).raise_for_status()
    return session_id


def _bind_coordinator(db_uri: str, project_id: str, session_id: str) -> None:
    # The role label and binding are server-owned, not writable through session PATCH.
    SqlAlchemyConversationStore(db_uri).set_labels(
        session_id, {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID}
    )
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        project_id, LEAD_IDENTITY_UUID, session_id
    )


def _file_ticket(base_url: str, session_id: str, title: str) -> dict[str, Any]:
    """Record a task from *session_id* through the Factory MCP endpoint its runner uses."""
    response = httpx.post(
        f"{base_url}/v1/factory/mcp",
        headers={
            "X-Omnigent-Session-Id": session_id,
            ORCHESTRATION_SOURCE_HEADER: session_id,
            RUNNER_TUNNEL_TOKEN_HEADER: str(_server_state["binding_token"]),
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "omni_task_record", "arguments": {"title": title}},
        },
        timeout=30,
    )
    response.raise_for_status()
    result = response.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def _texts(base_url: str, session_id: str, role: str) -> list[str]:
    response = httpx.get(
        f"{base_url}/v1/sessions/{session_id}/items", params={"limit": 100}, timeout=10
    )
    response.raise_for_status()
    texts: list[str] = []
    for item in response.json().get("data", []):
        data = item.get("data") or item
        if data.get("role") != role:
            continue
        for block in data.get("content") or []:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                texts.append(block["text"])
    return texts


def _record(timings: dict[str, float]) -> None:
    raw = os.environ.get(_EVIDENCE_DIR_ENV)
    if not raw:
        return
    os.makedirs(raw, exist_ok=True)
    with open(os.path.join(raw, "wake_timing.jsonl"), "a") as handle:
        handle.write(json.dumps(timings) + "\n")


@pytest.mark.timeout(180)
def test_an_agents_new_ticket_starts_the_coordinators_turn_within_seconds(
    live_server: str, mock_llm_server_url: str
) -> None:
    db_uri = str(_server_state["database_uri"])
    project_id = _agent_board(live_server, db_uri)
    coordinator = _board_session(live_server, project_id)
    _bind_coordinator(db_uri, project_id, coordinator)
    filer = _board_session(live_server, project_id)
    title = f"Wake probe {uuid.uuid4().hex[:8]}"
    # Several copies so a title-generation call matching the notice can't drain the queue.
    configure_mock_llm(mock_llm_server_url, [{"text": _REPLY}] * 3, match=title)

    filed_at = time.monotonic()
    receipt = _file_ticket(live_server, filer, title)
    assert receipt["title"] == title

    noticed_at = replied_at = None
    deadline = filed_at + _WAKE_WITHIN_S
    while time.monotonic() < deadline and replied_at is None:
        if noticed_at is None and any(
            title in text for text in _texts(live_server, coordinator, "user")
        ):
            noticed_at = time.monotonic()
        if noticed_at is not None and _REPLY in "".join(
            _texts(live_server, coordinator, "assistant")
        ):
            replied_at = time.monotonic()
            break
        time.sleep(0.2)

    assert noticed_at is not None, f"the coordinator got no notice within {_WAKE_WITHIN_S} s"
    assert replied_at is not None, f"the coordinator's turn didn't run within {_WAKE_WITHIN_S} s"
    timings = {
        "filed_to_notice_s": round(noticed_at - filed_at, 2),
        "filed_to_reply_s": round(replied_at - filed_at, 2),
    }
    _record(timings)
    print(f"agent-board wake: {timings}")
    # The filer's own session isn't woken by its own ticket.
    assert not any(title in text for text in _texts(live_server, filer, "user"))
