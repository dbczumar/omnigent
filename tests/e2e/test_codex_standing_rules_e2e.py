"""E2E: the real Codex app-server honors standing approvals written into its home's rules.

A standing approval reaches a Codex worker as an execpolicy ``prefix_rule`` that
:func:`write_codex_standing_rules` puts in the worker's private ``CODEX_HOME`` when the
app-server starts. This starts that same app-server, with the ``on-request`` approval
policy the product runs, against the mock LLM, which asks for one escalated command,
twice: without the rule the command must not run unasked, and with it Codex runs it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnigent.harnesses.codex_native.app_server import (
    CodexAppServerClient,
    CodexNativeAppServer,
)
from tests.e2e._codex_loopback_resume import clean_codex_env, loopback_provider_overrides
from tests.e2e.conftest import configure_mock_llm

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.skipif(shutil.which("codex") is None, reason="requires the real Codex CLI"),
    # A machine-wide Codex requirements file can pin the model provider, so Codex would
    # never reach the mock.
    pytest.mark.skipif(
        Path("/etc/codex/requirements.toml").exists(),
        reason="a managed Codex requirements file overrides the test's model provider",
    ),
]

_MODEL = "gpt-5.4-mini"


@pytest.fixture
def short_socket_dir() -> Iterator[Path]:
    """A short directory under /tmp: a Unix socket path must stay under ~104 characters."""
    parent = Path("/tmp") / f"omni-cs-{uuid.uuid4().hex[:8]}"
    parent.mkdir(mode=0o700)
    try:
        yield parent
    finally:
        shutil.rmtree(parent, ignore_errors=True)


async def _run_escalated_touch(
    tmp_path: Path,
    socket_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_llm_server_url: str,
    name: str,
    prefixes: tuple[tuple[str, ...], ...],
) -> tuple[bool, list[str], str]:
    """Whether the app-server's Codex ran ``touch`` unasked, its approval asks, and a report."""
    source, home, bridge, workspace = (
        tmp_path / f"{name}-source",
        tmp_path / f"{name}-home",
        socket_dir / name,
        tmp_path / name,
    )
    for folder in (source / "rules", home, bridge, workspace):
        folder.mkdir(parents=True)
    # The server copies the person's home from CODEX_HOME; keep the developer's own out.
    monkeypatch.setenv("CODEX_HOME", str(source))

    marker = f"STANDING_{name.upper()}_{os.getpid()}"
    target = workspace.parent / f"{marker}.txt"  # outside the workspace: needs escalation
    configure_mock_llm(
        mock_llm_server_url,
        [
            {
                "tool_calls": [
                    {
                        "call_id": f"call_{name}",
                        "name": "exec_command",
                        "arguments": json.dumps(
                            {
                                "cmd": f"touch {target}",
                                "yield_time_ms": 30_000,
                                "sandbox_permissions": "require_escalated",
                                "justification": f"task {marker}",
                            }
                        ),
                    }
                ]
            },
            {"text": f"finished {marker}"},
        ],
        match=marker,
    )
    app_server = CodexNativeAppServer(
        codex_path=shutil.which("codex") or "codex",
        socket_path=bridge / "app-server.sock",
        codex_home=home,
        env=clean_codex_env(tmp_path),
        config_overrides=[
            *loopback_provider_overrides(f"{mock_llm_server_url}/v1"),
            'approval_policy="on-request"',
            'sandbox_mode="workspace-write"',
        ],
        cwd=workspace,
        bridge_dir=bridge,
        pinned_model=_MODEL,
        reconcile_process_registry=False,
        session_id=f"conv_{name}",
        standing_prefix_rules=prefixes,
    )
    client: CodexAppServerClient | None = None
    approvals: list[str] = []
    terminal: dict[str, Any] = {}
    try:
        await app_server.start()
        client = CodexAppServerClient(app_server.socket_path, client_name="omnigent-e2e")
        await client.connect()
        started = await client.request("thread/start", {"model": _MODEL, "cwd": str(workspace)})
        thread_id = started["result"]["thread"]["id"]
        await client.request(
            "turn/start",
            {"threadId": thread_id, "input": [{"type": "text", "text": f"run {marker}"}]},
        )
        async with asyncio.timeout(150):
            async for event in client.iter_events():
                method = event.get("method")
                if method == "item/commandExecution/requestApproval":
                    # Declining is what an unanswered prompt amounts to: it must not run.
                    approvals.append(str(event.get("params")))
                    await client.respond(event["id"], {"decision": "decline"})
                elif method in {"turn/completed", "turn/failed"}:
                    terminal = event
                    break
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                await client.close()
        await app_server.close()
    return (
        target.exists(),
        approvals,
        (f"terminal={terminal}\napprovals={approvals}\nstderr={app_server.recent_stderr}"),
    )


@pytest.mark.timeout(400)
async def test_codex_runs_a_standing_approvals_command_without_asking(
    tmp_path: Path,
    short_socket_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_llm_server_url: str,
) -> None:
    ran, asked, output = await _run_escalated_touch(
        tmp_path, short_socket_dir, monkeypatch, mock_llm_server_url, "control", ()
    )
    assert not ran, f"without the rule Codex ran the escalated command unasked:\n{output}"
    # Proves the control reached the command, so "not ran" isn't a turn that broke early.
    assert asked, f"without the rule Codex never asked to run the command:\n{output}"
    ran, _, output = await _run_escalated_touch(
        tmp_path,
        short_socket_dir,
        monkeypatch,
        mock_llm_server_url,
        "standing",
        (("touch",),),
    )
    assert ran, f"Codex didn't honor the standing approval in its home's rules:\n{output}"
