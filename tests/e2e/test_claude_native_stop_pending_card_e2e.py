"""E2E: Stop on a pending Bash approval card settles it and leaves the stop on record.

A real server and runner, Claude Code in tmux in Manual (default) permission mode, and the
mock LLM behind them. The mock asks for one Bash call, whose approval card stays pending
until the test sends the interrupt the web app sends for Stop. The card must settle, a new
message must go through, and the transcript must hold what a reload rebuilds the card from:
Claude Code's own rejection, then its interrupt record. It records those even though the
hook denied first with Omnigent's stopped reason, so the web app reads this pair as a stop.

Run with::

    .venv/bin/python -m pytest tests/e2e/test_claude_native_stop_pending_card_e2e.py -q
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from tests._helpers.native_session import create_native_session
from tests._helpers.server_runner import ServerRunner, server_runner
from tests._helpers.session import bind_session_runner, send_user_text
from tests._helpers.system_config import (
    system_config_isolation_unavailable,
    system_config_runner_bootstrap,
)
from tests.e2e._native_tool_prompts import (
    SERVER_FEATURES,
    TOOL_GROUPS,
    process_env,
    server_args,
    session_snapshot,
    wait_for_tools,
)
from tests.e2e.conftest import configure_mock_llm, get_mock_message_requests, set_fallback_mock_llm

# CI provides the namespaces and overlay, so a missing one fails there instead of skipping.
_ISOLATION_UNAVAILABLE = (
    None if os.environ.get("GITHUB_ACTIONS") == "true" else system_config_isolation_unavailable()
)

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.skipif(
        _ISOLATION_UNAVAILABLE is not None,
        reason=f"cannot give the runner test-owned /etc config: {_ISOLATION_UNAVAILABLE}",
    ),
    pytest.mark.skipif(
        sys.platform != "linux" or shutil.which("claude") is None or shutil.which("tmux") is None,
        reason="requires Linux, Claude Code and tmux",
    ),
    pytest.mark.timeout(420),
]

_MODEL = "claude-sonnet-4-20250514"
# echo is auto-allowed as read-only, so Manual mode would never raise a card for it.
_COMMAND = {"command": "touch stop_card_probe.txt"}
_CARD_TIMEOUT_S = 150.0
_OUTPUT_TIMEOUT_S = 120.0
_SETTLE_S = 5.0
# Keep in step with web/src/lib/itemsToBlocks.ts, which rebuilds the stopped card from these.
_CLAUDE_REJECTED = (
    "The user doesn't want to proceed with this tool use. The tool use was rejected "
    "(eg. if it was a file edit, the new_string was NOT written to the file). "
    "STOP what you are doing and wait for the user to tell you how to proceed."
)
_CLAUDE_INTERRUPT_RECORD = "[Request interrupted by user for tool use]"


@dataclass
class _Stack:
    runner: ServerRunner
    client: httpx.Client
    mock_url: str


@pytest.fixture
def stack(tmp_path: Path, isolated_mock_llm_server_url: str) -> Iterator[_Stack]:
    """A server and runner whose Claude Code has no user or managed settings of its own."""
    mock_url = isolated_mock_llm_server_url
    set_fallback_mock_llm(mock_url, key="_policy_llm_", text='{"action":"allow","reason":""}')
    claude_config = tmp_path / "claude-config"
    claude_config.mkdir()
    with ExitStack() as resources:
        runner = resources.enter_context(
            server_runner(
                tmp_path / "stack",
                base_env=process_env(),
                server_env=SERVER_FEATURES,
                server_args=server_args(tmp_path, mock_url),
            )
        )
        (claude_config / ".claude.json").write_text(
            json.dumps(
                {
                    "hasCompletedOnboarding": True,
                    "theme": "dark",
                    "projects": {str(runner.workspace): {"hasTrustDialogAccepted": True}},
                }
            )
        )
        bootstrap = resources.enter_context(system_config_runner_bootstrap({}))
        runner.start_runner(
            bootstrap=bootstrap,
            env={
                "CLAUDE_CONFIG_DIR": str(claude_config),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST": "1",
                "DISABLE_AUTOUPDATER": "1",
                "ANTHROPIC_BASE_URL": mock_url,
                "ANTHROPIC_AUTH_TOKEN": "mock-key",
                "ANTHROPIC_MODEL": _MODEL,
                "TERM": "xterm-256color",
            },
        )
        client = resources.enter_context(
            httpx.Client(
                base_url=runner.base_url,
                timeout=60,
                trust_env=False,
                headers={"x-omnigent-background-session-titles": "off"},
            )
        )
        yield _Stack(runner=runner, client=client, mock_url=mock_url)


def _items(client: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    response = client.get(
        f"/v1/sessions/{session_id}/items", params={"order": "asc", "limit": 1000}
    )
    response.raise_for_status()
    return [
        {**item, **item["data"]} if isinstance(item.get("data"), dict) else item
        for item in response.json()["data"]
    ]


def _text(item: dict[str, Any]) -> str:
    if isinstance(item.get("output"), str):
        return item["output"]
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(block.get("text", "") for block in content if isinstance(block, dict))
    return ""


def _pending_bash_card(client: httpx.Client, session_id: str) -> dict[str, Any] | None:
    for card in session_snapshot(client, session_id).get("pending_elicitations") or []:
        params = card.get("params")
        if isinstance(params, dict) and params.get("phase") == "workflow_request_input":
            continue
        if "Bash" in json.dumps(card):
            return card
    return None


def test_stop_on_a_pending_bash_card_settles_it_and_records_the_stop(stack: _Stack) -> None:
    marker = f"STOPCARD_{uuid.uuid4().hex[:10]}"
    session_id = str(
        create_native_session(
            stack.client,
            stack.runner.base_url,
            harness="claude",
            metadata={
                "workspace": str(stack.runner.workspace),
                # Manual: Claude Code's default permission mode, so Bash asks.
                "terminal_launch_args": PERMISSION_LAUNCH_ARGS["claude-native"]["default"],
            },
            tool_groups=TOOL_GROUPS,
        )["session_id"]
    )
    try:
        bind_session_runner(
            stack.client.patch,
            stack.runner.base_url,
            session_id,
            stack.runner.runner_id,
            timeout=180,
        )
        wait_for_tools(
            stack.client,
            stack.mock_url,
            session_id,
            f"PROBE_{marker}",
            lambda requests: "mcp__omnigent__sys_journal_read" in json.dumps(requests),
        )
        call_id = f"toolu_{marker}_bash"
        run_token = f"{marker}_RUN_THE_TOOLS"
        configure_mock_llm(
            stack.mock_url,
            [
                {
                    "tool_calls": [
                        {"name": "Bash", "arguments": json.dumps(_COMMAND), "call_id": call_id}
                    ]
                },
                {"text": f"{marker}_DONE"},
            ],
            match=run_token,
        )
        send_user_text(stack.client, session_id=session_id, text=f"Run the command. {run_token}")

        # Wait for the approval card to be pending; it stays until something answers it.
        deadline = time.monotonic() + _CARD_TIMEOUT_S
        card = _pending_bash_card(stack.client, session_id)
        while card is None and time.monotonic() < deadline:
            time.sleep(0.5)
            card = _pending_bash_card(stack.client, session_id)
        assert card is not None, (
            f"no pending Bash approval card\n{session_items_dump(stack.client, session_id)}"
        )

        # The request the web app's interrupt() sends: POST /v1/sessions/{id}/events.
        response = stack.client.post(
            f"/v1/sessions/{session_id}/events", json={"type": "interrupt", "data": {}}
        )
        assert response.status_code < 400, response.text

        # Wait until the function_call_output for this call is persisted.
        deadline = time.monotonic() + _OUTPUT_TIMEOUT_S
        items = _items(stack.client, session_id)
        while (
            not any(
                i.get("type") == "function_call_output" and i.get("call_id") == call_id
                for i in items
            )
            and time.monotonic() < deadline
        ):
            time.sleep(0.5)
            items = _items(stack.client, session_id)

        # Let trailing items land before reading what follows the output.
        settled_since = time.monotonic()
        last_count = len(items)
        while time.monotonic() - settled_since < _SETTLE_S:
            time.sleep(0.5)
            current = _items(stack.client, session_id)
            if len(current) != last_count:
                last_count = len(current)
                settled_since = time.monotonic()
            items = current

        index = next(
            (
                n
                for n, i in enumerate(items)
                if i.get("type") == "function_call_output" and i.get("call_id") == call_id
            ),
            None,
        )
        assert index is not None, (
            f"no function_call_output for {call_id}\n"
            f"{session_items_dump(stack.client, session_id)}"
        )
        assert _text(items[index]).strip() == _CLAUDE_REJECTED
        following = items[index + 1] if index + 1 < len(items) else {}
        assert following.get("role") == "user"
        assert _text(following).strip() == _CLAUDE_INTERRUPT_RECORD
        assert _pending_bash_card(stack.client, session_id) is None

        # The composer is free again: a new message reaches the model.
        next_token = f"{marker}_NEXT_MESSAGE"
        configure_mock_llm(stack.mock_url, [{"text": f"ok {next_token}"}], match=next_token)
        send_user_text(stack.client, session_id=session_id, text=f"Carry on. {next_token}")
        deadline = time.monotonic() + _OUTPUT_TIMEOUT_S
        while time.monotonic() < deadline and not any(
            next_token in json.dumps(entry["body"])
            for entry in get_mock_message_requests(stack.mock_url)
        ):
            time.sleep(0.5)
        assert any(
            next_token in json.dumps(entry["body"])
            for entry in get_mock_message_requests(stack.mock_url)
        ), f"the message after Stop never reached the model\n{stack.runner.log_tail()}"
    finally:
        stack.client.delete(f"/v1/sessions/{session_id}")


def session_items_dump(client: httpx.Client, session_id: str) -> str:
    return json.dumps(_items(client, session_id), indent=1, default=str)[:4000]
