"""A chat switches from Claude Code to Codex mid-thread and keeps its thread.

A real server and runner, Claude Code in tmux and the Codex CLI with its app-server run
unchanged; only the model is scripted. Turn one runs on Claude Code. The owner then
switches the session to the built-in Codex agent, and turn two must run on Codex in the
same session, with turn one carried over into what Codex sends the model. Run with::

    .venv/bin/python -m pytest tests/e2e/test_session_harness_switch_e2e.py -v
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import ExitStack
from typing import Any

import httpx
import pytest

from dev.repro_env.runtime import write_model_config
from omnigent.server.routes.sessions.routes_harness_switch import HARNESS_SWITCHED_EVENT_TYPE
from tests._helpers.native_session import create_native_session
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import ServerRunner, server_runner
from tests._helpers.session import bind_session_runner, send_user_text
from tests._helpers.system_config import (
    system_config_isolation_unavailable,
    system_config_runner_bootstrap,
)
from tests.e2e._native_tool_prompts import (
    SERVER_FEATURES,
    process_env,
    server_args,
    session_snapshot,
)
from tests.e2e.conftest import configure_mock_llm, get_mock_requests, set_fallback_mock_llm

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
        sys.platform != "linux"
        or shutil.which("claude") is None
        or shutil.which("codex") is None
        or shutil.which("tmux") is None,
        reason="requires Linux, Claude Code, the Codex CLI and tmux",
    ),
    pytest.mark.timeout(420),
]

_CLAUDE_MODEL = "claude-sonnet-4-20250514"
_CODEX_MODEL = "gpt-4o"
_TURN_TIMEOUT_S = 180.0


@pytest.fixture(scope="module")
def stack(
    tmp_path_factory: pytest.TempPathFactory, mock_llm_server_url: str
) -> Iterator[tuple[ServerRunner, httpx.Client]]:
    """One server and runner whose Claude Code and Codex both talk to the mock model."""
    set_fallback_mock_llm(
        mock_llm_server_url, key="_policy_llm_", text='{"action":"allow","reason":""}'
    )
    root = tmp_path_factory.mktemp("harness-switch")
    config = root / "omnigent-config"
    write_model_config(config, mock_llm_server_url, _CLAUDE_MODEL, _CODEX_MODEL)
    claude_config = root / "claude-config"
    claude_config.mkdir()
    codex_home = root / "codex-home"
    codex_home.mkdir()
    with ExitStack() as resources:
        bootstrap = resources.enter_context(system_config_runner_bootstrap({}))
        codex_state = resources.enter_context(
            tempfile.TemporaryDirectory(prefix="harness-switch-codex-", dir="/tmp")
        )
        runner_stack: ServerRunner = resources.enter_context(
            server_runner(
                root / "stack",
                base_env=process_env(),
                server_env={"OMNIGENT_CONFIG_HOME": str(config), **SERVER_FEATURES},
                server_args=server_args(root, mock_llm_server_url),
            )
        )
        (claude_config / ".claude.json").write_text(
            json.dumps(
                {
                    "hasCompletedOnboarding": True,
                    "theme": "dark",
                    "projects": {str(runner_stack.workspace): {"hasTrustDialogAccepted": True}},
                }
            )
        )
        runner_stack.start_runner(
            bootstrap=bootstrap,
            env={
                "OMNIGENT_CONFIG_HOME": str(config),
                "OMNIGENT_CODEX_NATIVE_STATE_DIR": codex_state,
                "CODEX_HOME": str(codex_home),
                "CLAUDE_CONFIG_DIR": str(claude_config),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_AUTOUPDATER": "1",
                "TERM": "xterm-256color",
            },
        )
        client = resources.enter_context(
            httpx.Client(
                base_url=runner_stack.base_url,
                timeout=60,
                trust_env=False,
                headers={"x-omnigent-background-session-titles": "off"},
            )
        )
        yield runner_stack, client


def _requests_with(mock_url: str, token: str) -> list[dict[str, Any]]:
    return [request for request in get_mock_requests(mock_url) if token in json.dumps(request)]


def _run_turn(client: httpx.Client, mock_url: str, session_id: str, token: str) -> None:
    """Send *token*, then wait until the model saw it and the session is idle again."""
    configure_mock_llm(mock_url, [{"text": f"{token}_REPLY"}] * 5, match=token)
    send_user_text(client, session_id=session_id, text=f"Please answer. {token}")

    def done() -> bool:
        return bool(_requests_with(mock_url, token)) and (
            session_snapshot(client, session_id).get("status") == "idle"
        )

    poll_until(done, timeout_s=_TURN_TIMEOUT_S, interval_s=1.0)


def _builtin_agent_id(client: httpx.Client, name: str) -> str:
    response = client.get("/v1/agents", params={"limit": 1000})
    response.raise_for_status()
    body = response.json()
    agents = body.get("data", body) if isinstance(body, dict) else body
    return next(str(agent["id"]) for agent in agents if agent.get("name") == name)


def test_switch_claude_code_to_codex_keeps_the_session_and_its_thread(
    stack: tuple[ServerRunner, httpx.Client], mock_llm_server_url: str
) -> None:
    runner_stack, client = stack
    marker = uuid.uuid4().hex[:10]
    session_id = str(
        create_native_session(
            client,
            runner_stack.base_url,
            harness="claude",
            metadata={"workspace": str(runner_stack.workspace)},
        )["session_id"]
    )
    try:
        bind_session_runner(
            client.patch, runner_stack.base_url, session_id, runner_stack.runner_id, timeout=180
        )
        first = f"FIRST_{marker}"
        _run_turn(client, mock_llm_server_url, session_id, first)
        assert all("messages" in r for r in _requests_with(mock_llm_server_url, first)), (
            "turn one should have run on Claude Code"
        )

        codex_agent_id = _builtin_agent_id(client, "codex-native-ui")
        switched = client.post(
            f"/v1/sessions/{session_id}/switch-harness", json={"agent_id": codex_agent_id}
        )
        assert switched.status_code == 200, switched.text
        assert switched.json()["session_id"] == session_id
        assert switched.json()["harness_label"] == "Codex"
        assert switched.json()["previous_harness_label"] == "Claude Code"

        snapshot = session_snapshot(client, session_id)
        assert snapshot["id"] == session_id
        assert snapshot["agent_id"] == codex_agent_id

        # Longer than turn one's token, so turn two's resent history routes here.
        second = f"SECOND_TURN_AFTER_SWITCH_{marker}"
        _run_turn(client, mock_llm_server_url, session_id, second)
        codex_requests = _requests_with(mock_llm_server_url, second)
        assert codex_requests and all("input" in r for r in codex_requests), (
            "turn two should have run on Codex"
        )
        carried = json.dumps(codex_requests[-1]["input"])
        assert first in carried, "Codex did not get turn one's message"
        assert f"{first}_REPLY" in carried, "Codex did not get turn one's reply"

        items = client.get(
            f"/v1/sessions/{session_id}/items",
            params={"limit": 200, "type": "resource_event"},
        )
        items.raise_for_status()
        listed = items.json()
        events = [
            item.get("data") or item
            for item in listed["data"]
            if (item.get("data") or item).get("event_type") == HARNESS_SWITCHED_EVENT_TYPE
        ]
        assert len(events) == 1, listed
        assert events[0]["resource"]["from_label"] == "Claude Code"
        assert events[0]["resource"]["to_label"] == "Codex"
    finally:
        client.delete(f"/v1/sessions/{session_id}")


def test_switching_back_to_claude_code_restores_its_model_effort_and_auto(
    stack: tuple[ServerRunner, httpx.Client], mock_llm_server_url: str
) -> None:
    runner_stack, client = stack
    marker = uuid.uuid4().hex[:10]
    session_id = str(
        create_native_session(
            client,
            runner_stack.base_url,
            harness="claude",
            metadata={
                "workspace": str(runner_stack.workspace),
                "terminal_launch_args": ["--permission-mode", "auto"],
            },
        )["session_id"]
    )
    try:
        bind_session_runner(
            client.patch, runner_stack.base_url, session_id, runner_stack.runner_id, timeout=180
        )
        chosen = client.patch(
            f"/v1/sessions/{session_id}",
            json={"model_override": _CLAUDE_MODEL, "reasoning_effort": "medium"},
        )
        assert chosen.status_code == 200, chosen.text
        _run_turn(client, mock_llm_server_url, session_id, f"ON_CLAUDE_{marker}")

        claude_agent_id = _builtin_agent_id(client, "claude-native-ui")
        codex_agent_id = _builtin_agent_id(client, "codex-native-ui")
        to_codex = client.post(
            f"/v1/sessions/{session_id}/switch-harness", json={"agent_id": codex_agent_id}
        )
        assert to_codex.status_code == 200, to_codex.text
        on_codex = session_snapshot(client, session_id)
        assert on_codex.get("model_override") is None
        # The chat ran in Auto, so Codex starts in its automatic mode, not Ask for approval.
        assert on_codex.get("terminal_launch_args") == [
            "--sandbox",
            "workspace-write",
            "--ask-for-approval",
            "on-request",
            "-c",
            'approvals_reviewer="auto_review"',
        ]
        # The composer names that mode before Codex reports it.
        codex_labels = on_codex.get("labels") or {}
        assert codex_labels.get("omnigent.codex_native.approval_mode") == "approve-for-me"
        _run_turn(client, mock_llm_server_url, session_id, f"ON_CODEX_TURN_{marker}")

        back = client.post(
            f"/v1/sessions/{session_id}/switch-harness", json={"agent_id": claude_agent_id}
        )
        assert back.status_code == 200, back.text
        restored = session_snapshot(client, session_id)
        assert restored["agent_id"] == claude_agent_id
        assert restored.get("model_override") == _CLAUDE_MODEL
        assert restored.get("reasoning_effort") == "medium"
        assert restored.get("terminal_launch_args") == ["--permission-mode", "auto"]

        back_turn = f"BACK_ON_CLAUDE_TURN_TOKEN_{marker}"
        _run_turn(client, mock_llm_server_url, session_id, back_turn)
        claude_requests = _requests_with(mock_llm_server_url, back_turn)
        assert claude_requests and all("messages" in r for r in claude_requests)
        assert claude_requests[-1].get("model") == _CLAUDE_MODEL
        after_turn = session_snapshot(client, session_id)
        assert after_turn.get("terminal_launch_args") == ["--permission-mode", "auto"]
        assert after_turn.get("reasoning_effort") == "medium"
    finally:
        client.delete(f"/v1/sessions/{session_id}")
