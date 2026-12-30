"""An Omni Agent board's coordinator can't do a ticket's work itself; its workers can.

Through the real server: the board's coordinator starts with its tool allowlist, and the
policy endpoint the Claude Code and Codex hooks call refuses its file, shell and web tools
while it still files, assigns and comments on tickets and messages sessions. A ticket's
worker, started from the same role, keeps every tool.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.coordinator_tools import (
    COORDINATOR_TOOLS_PARAMS,
    coordinator_tools_policy_id,
    ensure_coordinator_tools,
    release_coordinator_tools,
)
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.policies.builtins.tool_allowlist import allow_only_tools
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.runtime import _globals as runtime_globals
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.policy_store.sqlalchemy_store import SqlAlchemyPolicyStore
from tests.server.helpers import policy_tool_call_request
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    client_for,
)
from tests.server.test_factory_ticket_workers import _board, _caller, _settled

# What each harness calls its own work tools, and the board tools a coordinator needs.
_WORK_TOOLS = {
    "claude-native": [
        ("Edit", {"file_path": "/tmp/x", "old_string": "a", "new_string": "b"}),
        ("Write", {"file_path": "/tmp/x", "content": "b"}),
        ("Bash", {"command": "echo hi"}),
        ("WebFetch", {"url": "https://example.com", "prompt": "read"}),
        ("mcp__omnigent__sys_terminal_launch", {}),
    ],
    "codex-native": [
        ("apply_patch", {"input": "*** Begin Patch\n*** End Patch"}),
        ("exec_command", {"cmd": "echo hi"}),
        ("shell", {"command": ["echo", "hi"]}),
    ],
}
_COORDINATION_TOOLS = [
    ("mcp__omnigent___omnigent_factory__project_ticket_file", {"title": "Renew the cert"}),
    ("mcp__omnigent___omnigent_factory__ticket_update", {"ticket_id": "t"}),
    ("mcp__omnigent___omnigent_factory__ticket_comment", {"ticket_id": "t", "text": "On it"}),
    ("mcp__omnigent__sys_session_message", {"session_id": "s", "message": "Status?"}),
]


def _as_session(db_uri: str, session_id: str) -> dict[str, str]:
    """Headers of the session's own runner, as its harness hook sends them."""
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    permissions.grant(ALICE, session_id, LEVEL_OWNER)
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(session_id, token_bound_runner_id(token))
    return {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: session_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


async def _verdict(client: Any, headers: dict[str, str], tool: str, arguments: dict) -> str:
    session_id = headers[ORCHESTRATION_SOURCE_HEADER]
    response = await client.post(
        f"/v1/sessions/{session_id}/policies/evaluate",
        json=policy_tool_call_request(tool, arguments),
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return str(response.json()["result"]).removeprefix("POLICY_ACTION_")


async def test_an_agent_boards_coordinator_coordinates_and_its_workers_do_the_work(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The policy hooks read the runtime's store, which `omnigent serve` sets.
    policy_store = SqlAlchemyPolicyStore(db_uri)
    monkeypatch.setattr(runtime_globals, "_policy_store", policy_store)
    client = client_for("factory")
    app, project_id, role_id, _turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    coordinator = factory.live_router_session(factory.project(project_id))
    assert coordinator is not None
    policy = policy_store.get(coordinator_tools_policy_id(coordinator.id), coordinator.id)
    assert policy is not None and policy.enabled
    # A coordinator that kept running through a deploy, started before the allowlist was,
    # gets it on the board's next write without being restarted.
    release_coordinator_tools(policy_store, coordinator.id)
    project = factory.project(project_id)
    assert await TicketWorkers(app, factory).keep_coordinator(project) is None
    assert factory.live_router_session(project).id == coordinator.id
    assert policy_store.get(coordinator_tools_policy_id(coordinator.id), coordinator.id)

    conversations = SqlAlchemyConversationStore(db_uri)
    as_coordinator = _as_session(db_uri, coordinator.id)
    for harness, work_tools in _WORK_TOOLS.items():
        conversations.update_conversation(coordinator.id, harness_override=harness)
        for tool, arguments in work_tools:
            assert await _verdict(client, as_coordinator, tool, arguments) == "DENY", (
                harness,
                tool,
            )
        for tool, arguments in _COORDINATION_TOOLS:
            assert await _verdict(client, as_coordinator, tool, arguments) != "DENY", (
                harness,
                tool,
            )

    # A ticket's worker from the same board keeps its file and shell tools.
    workers = TicketWorkers(app, factory)
    workers.start()
    try:
        ticket = tickets.create_ticket(
            factory,
            _caller(app, project_id),
            title="Fix the login form",
            labels=[{"key": "assignee", "value": role_id}],
        )
        await _settled(workers)
    finally:
        await workers.stop()
    worker = open_ticket_worker(factory, factory.project(project_id), ticket["id"], role_id)
    assert worker is not None and worker.id != coordinator.id
    assert policy_store.get(coordinator_tools_policy_id(worker.id), worker.id) is None
    as_worker = _as_session(db_uri, worker.id)
    conversations.update_conversation(worker.id, harness_override="claude-native")
    for tool, arguments in _WORK_TOOLS["claude-native"][:3]:
        assert await _verdict(client, as_worker, tool, arguments) != "DENY", tool


def test_the_coordinators_allowlist_is_set_once(db_uri: str) -> None:
    store = SqlAlchemyPolicyStore(db_uri)
    session_id = uuid.uuid4().hex
    assert ensure_coordinator_tools(store, session_id)
    assert ensure_coordinator_tools(store, session_id)
    assert [policy.name for policy in store.list_for_session(session_id)] == ["coordinator_tools"]
    # Turned off by hand, it stays off.
    store.update(coordinator_tools_policy_id(session_id), session_id, enabled=False)
    assert not ensure_coordinator_tools(store, session_id)
    assert not store.get(coordinator_tools_policy_id(session_id), session_id).enabled
    assert not ensure_coordinator_tools(None, session_id)
    # A session that stops coordinating gets its tools back, and releasing again is a no-op.
    release_coordinator_tools(store, session_id)
    assert store.list_for_session(session_id) == []
    release_coordinator_tools(store, session_id)
    release_coordinator_tools(None, session_id)


def test_the_allowlist_keeps_board_tools_in_every_harness_naming() -> None:
    evaluate = allow_only_tools(**COORDINATOR_TOOLS_PARAMS)

    def denied(name: str) -> bool:
        decision = evaluate({"type": "tool_call", "data": {"name": name, "arguments": {}}})
        return decision is not None

    for name in (
        "omnigent_factory__ticket_create",
        "mcp__omnigent___omnigent_factory__ticket_create",
        "sys_session_message",
        "mcp__omnigent__memory_write",
        "TodoWrite",
        "load_skill",
        "mcp__omnigent__sys_files_upload",
    ):
        assert not denied(name), name
    for name in (
        "Read",
        "Grep",
        "NotebookEdit",
        "web_search",
        "mcp__omnigent__browser_navigate",
        "mcp__omnigent__sys_space_create",
        "mcp__github__create_pull_request",
    ):
        assert denied(name), name
