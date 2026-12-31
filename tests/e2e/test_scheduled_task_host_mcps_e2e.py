"""An agent's ``sys_scheduled_task_create`` naming a host's own MCP server still saves the task.

A server with no MCP registry can't resolve a service name, but a run on a connected host
starts with that host's own MCP servers anyway. So the task is created and active, with no
services of its own, rather than refused. The mock model calls the tool in a real session,
so the create crosses the server, the runner's tool dispatch and the session's tool output.
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from tests.e2e.conftest import (
    configure_mock_llm,
    create_runner_bound_session,
    lookup_agent_id,
    poll_session_until_terminal,
    register_inline_agent,
    reset_mock_llm,
    send_user_message_to_session,
)
from tests.e2e.test_tool_call_policy_e2e import _tool_outputs

pytestmark = [
    pytest.mark.min_server_version("0.24.0"),
    pytest.mark.min_runner_version("0.6.0"),
]


def test_a_task_naming_a_hosts_own_mcp_is_created_active_without_a_registry(
    http_client: httpx.Client,
    live_runner_id: str,
    mock_llm_server_url: str | None,
) -> None:
    if http_client.get("/v1/mcp-registry/services").status_code != 404:
        pytest.skip("this server runs an MCP registry, which resolves service names itself")
    model = f"mock-hostmcp-{uuid.uuid4().hex[:6]}"
    name = f"Dashboard check {model}"
    reset_mock_llm(mock_llm_server_url)
    agent_name = register_inline_agent(
        http_client,
        name=f"hostmcp-{uuid.uuid4().hex[:6]}",
        harness="openai-agents",
        model=model,
        profile="",
        prompt="You set up recurring checks with sys_scheduled_task_create when asked.",
        mock_llm_base_url=f"{mock_llm_server_url}/v1",
    )
    agent_id = lookup_agent_id(http_client, agent_name)
    arguments = {
        "name": name,
        "prompt": "Read the performance dashboard and report any regression.",
        "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        "agent_id": agent_id,
        "permission_mode": None,
        "mcp_services": ["workspace-sql"],
    }
    configure_mock_llm(
        mock_llm_server_url,
        [
            {
                "tool_calls": [
                    {
                        "call_id": "call_create",
                        "name": "sys_scheduled_task_create",
                        "arguments": json.dumps(arguments),
                    }
                ]
            },
            {"text": "The daily check is set up."},
        ],
        key=model,
    )
    session_id = create_runner_bound_session(
        http_client, agent_name=agent_name, runner_id=live_runner_id
    )
    created: list[dict[str, object]] = []
    try:
        response_id = send_user_message_to_session(
            http_client, session_id=session_id, content="Check the dashboard every day."
        )
        body = poll_session_until_terminal(
            http_client, session_id=session_id, response_id=response_id, timeout=60
        )
        listed = http_client.get("/v1/scheduled-tasks", params={"limit": 200})
        assert listed.status_code == 200, listed.text
        created = [t for t in listed.json()["scheduled_tasks"] if t["name"] == name]
    finally:
        for task in created:
            http_client.delete(f"/v1/scheduled-tasks/{task['id']}")

    assert body.get("status") == "completed", (
        f"turn did not complete: status={body.get('status')!r} error={body.get('error')!r}"
    )
    [output] = _tool_outputs(body)
    assert "MCP registry is not configured" not in output, output
    [task] = created
    assert task["state"] == "active", task
    assert task["mcp_services"] == [], task
