"""A worker finishing its ticket on an Omni Agent's board starts the coordinator's turn in seconds.

Runs through the real server and runner: the coordinator files a ticket for a worker role,
and the worker its assignment started moves it to Done with its final update through Factory's
``ticket_update``, as a worker does when it finishes. The test times how long the
coordinator (the Lead's session) takes to get that news, final update included, and answer
it. Before, a finished ticket waited out the router's ten-minute digest, so a person asking
the agent heard "done" minutes late.

Needs a server with Factory on: run with ``OMNIGENT_FEATURES=factory``.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import httpx
import pytest

from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER, RUNNER_TUNNEL_TOKEN_HEADER
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.session import bind_session_runner
from tests.e2e_ui.conftest import _server_state, configure_mock_llm
from tests.e2e_ui.projects.test_agent_board_wake_latency import (
    _WAKE_WITHIN_S,
    _agent_board,
    _bind_coordinator,
    _board_session,
    _record,
    _texts,
)
from tests.e2e_ui.projects.test_agent_board_wake_latency import pytestmark as _needs_factory

pytestmark = _needs_factory

_FINISHED_REPLY = "Coordinator saw the ticket finish."


def _call(base_url: str, session_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call a Factory tool as *session_id*, through the MCP endpoint its runner uses."""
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
            "params": {"name": tool, "arguments": arguments},
        },
        timeout=30,
    )
    response.raise_for_status()
    result = response.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def _worker_role(db_uri: str, project_id: str) -> str:
    """An Engineer role on the board; assigning it a ticket starts its session."""
    owner = SqlAlchemyProjectStore(db_uri).get_for_access([project_id])[project_id].user_id
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    return identities.create_identity(project_id, actor_user_id=owner, name="Engineer").id


def _ticket_worker(db_uri: str, project_id: str, ticket_id: str) -> str:
    """The session the ticket's assignment started for its role to work it."""
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    deadline = time.monotonic() + _WAKE_WITHIN_S
    while time.monotonic() < deadline:
        links = tickets.ticket_sessions(project_id, ticket_id, newest_first=True).items
        if links:
            return links[0].session_id
        time.sleep(0.2)
    raise AssertionError("assigning the ticket started no worker for its role")


def _wait_for_turn(
    base_url: str, session_id: str, notice: str, reply: str, started_at: float
) -> tuple[float | None, float | None]:
    """When *session_id* got a notice containing *notice*, and when it answered with *reply*."""
    noticed_at = replied_at = None
    deadline = started_at + _WAKE_WITHIN_S
    while time.monotonic() < deadline:
        if noticed_at is None and any(
            notice in text for text in _texts(base_url, session_id, "user")
        ):
            noticed_at = time.monotonic()
        if noticed_at is not None and reply in "".join(_texts(base_url, session_id, "assistant")):
            replied_at = time.monotonic()
            break
        time.sleep(0.2)
    return noticed_at, replied_at


@pytest.mark.timeout(180)
def test_a_worker_finishing_its_ticket_starts_the_coordinators_turn_within_seconds(
    live_server: str, mock_llm_server_url: str
) -> None:
    db_uri = str(_server_state["database_uri"])
    project_id = _agent_board(live_server, db_uri)
    coordinator = _board_session(live_server, project_id)
    _bind_coordinator(db_uri, project_id, coordinator)
    role_id = _worker_role(db_uri, project_id)
    token = uuid.uuid4().hex[:8]
    shipped = f"Shipped the upload retry {token}."
    # Several copies so a title-generation call matching the notice can't drain the queue.
    configure_mock_llm(mock_llm_server_url, [{"text": _FINISHED_REPLY}] * 3, match=shipped)

    ticket = _call(
        live_server,
        coordinator,
        "ticket_create",
        {
            "title": f"Add an upload retry {token}",
            "labels": [{"key": ASSIGNEE_LABEL, "value": identity_assignee(role_id)}],
        },
    )

    worker = _ticket_worker(db_uri, project_id, ticket["id"])
    # Factory's MCP endpoint answers a session only through the runner it's bound to.
    bind_session_runner(httpx.patch, live_server, worker, str(_server_state["runner_id"]))

    finished_at = time.monotonic()
    receipt = _call(
        live_server,
        worker,
        "ticket_update",
        {
            "ticket_id": ticket["id"],
            "stage_id": "done",
            "final": True,
            "comment": (
                f"{shipped} Uploads that fail now retry three times with backoff before "
                "showing an error, so short outages no longer lose work. One caveat: very "
                "large files still fail on the first timeout. The tests are in the linked "
                "pull request."
            ),
        },
    )
    assert receipt["stage_id"] == "done"

    noticed_at, replied_at = _wait_for_turn(
        live_server, coordinator, shipped, _FINISHED_REPLY, finished_at
    )
    assert noticed_at is not None, (
        f"the coordinator heard nothing of the finish within {_WAKE_WITHIN_S} s"
    )
    assert replied_at is not None, (
        f"the coordinator's turn about the finish didn't run within {_WAKE_WITHIN_S} s"
    )
    timings = {
        "finished_to_notice_s": round(noticed_at - finished_at, 2),
        "finished_to_reply_s": round(replied_at - finished_at, 2),
    }
    _record(timings)
    print(f"TIMING agent-board finish wake: {timings}")
    # The move to Done wakes it too, in the same notice or one of its own.
    deadline = finished_at + _WAKE_WITHIN_S
    while not any("→ Done" in text for text in _texts(live_server, coordinator, "user")):
        assert time.monotonic() < deadline, "the coordinator never heard of the move to Done"
        time.sleep(0.2)
