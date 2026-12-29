"""E2E: the watch tool Claude Code and Codex hand the model never models a post.

A real server and runner, Claude Code and Codex in tmux, and the mock LLM behind them (the
stack the skill-delivery e2e builds). A person asking to "watch and investigate" gets a
watch made with ``sys_scheduled_task_create``'s ``trigger_template``, and models copy its
example nearly word for word. So the tool definition each harness sends the model must
say a watch reports what it finds, and posts only when the person asked for that post.
Codex sends only a tool's top-level description, so that rule has to be there too.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_watch_no_post_e2e.py -v
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import pytest

from tests.e2e.conftest import get_mock_message_requests, get_mock_requests
from tests.e2e.test_omni_agent_skill_delivery_e2e import (  # noqa: F401 — the fixture
    _TIMEOUT_S,
    _Stack,
    _token,
    pytestmark,
    stack,
)

_TOOL = "sys_scheduled_task_create"
_CLAUDE_TOOL = f"mcp__omnigent__{_TOOL}"
_NO_POST_RULE = "A watch's sessions only read and report what they find"


def _codex_tool(live: _Stack, session_id: str) -> dict[str, Any]:
    token = _token()
    live.model_request_with(session_id, token)
    for request in get_mock_requests(live.mock_url):
        if token not in json.dumps(request):
            continue
        for tool in request.get("tools", []):
            if tool.get("name") == _TOOL:
                return tool
            for nested in tool.get("tools", []):
                if nested.get("name") == _TOOL:
                    return nested
    raise AssertionError(f"Codex never offered {_TOOL}")


def _claude_tool(live: _Stack, session_id: str) -> dict[str, Any]:
    # Claude Code defers MCP tools: the model sees the full definition only once ToolSearch
    # loads it, so script that search and read the definition from the next request.
    live.model_request_with(session_id, _token())
    token = _token()
    search = {
        "name": "ToolSearch",
        "arguments": json.dumps({"query": f"select:{_CLAUDE_TOOL}"}),
        "call_id": f"toolu_{uuid.uuid4().hex[:20]}",
    }
    live.model_request_with(
        session_id,
        token,
        [{"tool_calls": [search]}, {"text": f"ok {token}"}],
        required_tools=["ToolSearch"],
    )
    deadline = time.monotonic() + _TIMEOUT_S
    while time.monotonic() < deadline:
        for entry in get_mock_message_requests(live.mock_url):
            for tool in entry["body"].get("tools", []):
                if tool.get("name") == _CLAUDE_TOOL and "input_schema" in tool:
                    return tool
        time.sleep(0.5)
    raise AssertionError(f"Claude Code never loaded {_CLAUDE_TOOL}\n{live.stack.log_tail()}")


@pytest.mark.timeout(600)
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_the_watch_tool_each_harness_sends_reports_rather_than_posts(
    stack: _Stack,  # noqa: F811 — the imported fixture
    harness: str,
) -> None:
    session_id = stack.session(harness)
    tool = (
        _claude_tool(stack, session_id) if harness == "claude" else _codex_tool(stack, session_id)
    )
    sent = json.dumps(tool)

    assert _NO_POST_RULE in tool["description"]
    assert "only when the person asked for a post" in tool["description"]
    assert "post what you find" not in sent
    if harness == "claude":
        # Claude Code keeps property descriptions, so the example and per-key rules reach it.
        assert "Investigate the incident and report what you find." in sent
        assert "goes in only when the person asked for it" in sent
        assert "Only set it true when they asked for that post" in sent
