"""A new session on an Omni Agent's board starts with each skill's name and description.

Runs through the real server, runner and mock LLM: the agent's coordinator writes a skill
with ``omni_skill_write`` through the Factory MCP endpoint its runner uses, then a new
session on the board takes a turn, and the model's request carries the skill's index line
but not its body, which a session reads on demand.

Needs a server with Factory on: run with ``OMNIGENT_FEATURES=factory``.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from typing import Any

import httpx
import pytest

from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER, RUNNER_TUNNEL_TOKEN_HEADER
from tests._helpers.native_session import create_native_session
from tests.e2e_ui.conftest import (
    _REPO_ROOT,
    _bind_session_runner,
    _server_state,
    configure_mock_llm,
    reset_mock_llm,
    set_fallback_mock_llm,
)
from tests.e2e_ui.conftest import (
    _temp_omnigent_mock_config as temp_omnigent_mock_config,
)
from tests.e2e_ui.messages.test_native_codex_render_parity import _CODEX_MOCK_MODEL
from tests.e2e_ui.projects.test_agent_board_wake_latency import (
    _agent_board,
    _bind_coordinator,
    _board_session,
)

pytestmark = pytest.mark.skipif(
    "factory" not in os.environ.get("OMNIGENT_FEATURES", "").split(","),
    reason="needs a server started with OMNIGENT_FEATURES=factory",
)

_DESCRIPTION = "Checklist for reviewing database migrations"
_REPLY = "Seen the skills."
# The model request goes here when set, outside the repository.
_EVIDENCE_DIR_ENV = "AGENT_SKILLS_EVIDENCE_DIR"
_BODY = "1. Every new column has a default.\n2. Indexes are added online.\n"


def _tool(base_url: str, session_id: str, name: str, arguments: dict[str, Any]) -> Any:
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
            "params": {"name": name, "arguments": arguments},
        },
        timeout=30,
    )
    response.raise_for_status()
    result = response.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def _native_codex_session(base_url: str, project_id: str) -> str:
    """A native Codex session on the agent's board; binding it to the runner launches Codex."""
    created = create_native_session(
        httpx, base_url, harness="codex", metadata={"workspace": str(_REPO_ROOT)}
    )
    session_id = str(created["session_id"])
    httpx.patch(
        f"{base_url}/v1/sessions/{session_id}", json={"project_id": project_id}, timeout=30
    ).raise_for_status()
    _bind_session_runner(base_url, session_id, str(_server_state["runner_id"]))
    return session_id


@pytest.mark.nightly
@pytest.mark.timeout(240)
def test_a_new_session_lists_the_agents_skills(live_server: str, mock_llm_server_url: str) -> None:
    if shutil.which("codex") is None:
        pytest.skip("codex CLI required")
    db_uri = str(_server_state["database_uri"])
    project_id = _agent_board(live_server, db_uri)
    coordinator = _board_session(live_server, project_id)
    _bind_coordinator(db_uri, project_id, coordinator)
    name = f"review-migrations-{uuid.uuid4().hex[:6]}"
    made = _tool(
        live_server,
        coordinator,
        "omni_skill_write",
        {"name": name, "description": _DESCRIPTION, "instructions": _BODY},
    )
    assert made["status"] == "created", made

    marker = f"skills probe {uuid.uuid4().hex[:8]}"
    reset_mock_llm(mock_llm_server_url)
    configure_mock_llm(mock_llm_server_url, [{"text": _REPLY}], key=marker, match=marker)
    set_fallback_mock_llm(mock_llm_server_url, _CODEX_MOCK_MODEL, "")
    with (
        temp_omnigent_mock_config(
            mock_llm_server_url,
            "codex",
            workflow_owned=bool(_server_state.get("workflow_owned")),
        ),
        httpx.Client(base_url=live_server, timeout=30) as client,
    ):
        session = _native_codex_session(live_server, project_id)
        try:
            client.post(
                f"/v1/sessions/{session}/events",
                json={
                    "type": "message",
                    "data": {"role": "user", "content": [{"type": "input_text", "text": marker}]},
                },
            ).raise_for_status()
            deadline = time.monotonic() + 150
            seen: list[Any] = []
            while time.monotonic() < deadline and not seen:
                captured = httpx.get(f"{mock_llm_server_url}/mock/requests", timeout=10).json()
                seen = [r for r in captured["requests"] if marker in json.dumps(r)]
                time.sleep(0.5)
            assert seen, "the session's turn never reached the model"
            text = json.dumps(seen[-1])
            evidence = os.environ.get(_EVIDENCE_DIR_ENV)
            if evidence:
                os.makedirs(evidence, exist_ok=True)
                with open(os.path.join(evidence, "startup_request.json"), "w") as handle:
                    handle.write(text)
            # json.dumps escapes the backticks' neighbours the same way on both sides.
            assert json.dumps(f"- `{name}`: {_DESCRIPTION}")[1:-1] in text, "no index line"
            assert "omni_skill_read" in text
            # The body is read on demand, not loaded at startup.
            assert "Every new column has a default" not in text
        finally:
            client.delete(f"/v1/sessions/{session}")
