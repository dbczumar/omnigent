"""What a native Claude Code launch sends as tools on its first model call.

A Databricks gateway refuses some Claude Code betas with a 400. When the refused one is
the tool-search beta, Claude Code retries with every MCP tool schema eager, and each
call carries hundreds of thousands of characters of tools. This drives the real CLI the
way Omnigent launches it, through a local gateway that refuses the same betas, and
reads the tools on the request that was answered.

A machine-wide managed Claude Code policy overrides the launch env, so these cases skip
on such machines; CI is the reference.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from omnigent.harnesses.claude_native import main as claude_native
from omnigent.onboarding.ambient import CLAUDE_CODE_MANAGED_SETTINGS_PATHS
from omnigent.onboarding.provider_config import load_providers
from tests.server.integration.mock_llm_server import anthropic_sse_text_response

_CLAUDE_BINARY = shutil.which("claude")

pytestmark = [
    pytest.mark.skipif(_CLAUDE_BINARY is None, reason="requires the Claude Code CLI"),
    pytest.mark.timeout(240),
]

#: Betas a Databricks gateway answers with 400 "invalid beta flag".
_REFUSED_BETAS = ("advanced-tool-use-2025-11-20",)
_MCP_TOOL_COUNT = 40
_MCP_TOOL_PREFIX = "mcp__payload__"
_MODEL = "claude-sonnet-4-6"

_MCP_SERVER = """
from mcp.server.fastmcp import FastMCP

server = FastMCP("payload")
for index in range({count}):
    def tool(subject: str, detail: str = "", index=index) -> str:
        return f"tool {{index}}: {{subject}}"
    tool.__name__ = f"payload_tool_{{index:02d}}"
    tool.__doc__ = "Look up one thing about a subject. " * 20
    server.tool()(tool)
server.run()
"""


@dataclass
class _Capture:
    """Every /v1/messages call: its body, its betas and whether it was refused."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    def answered(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if not call["refused"]]


@contextmanager
def _refusing_gateway(capture: _Capture) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def _send(self, status: int, payload: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            self._send(404, b'{"message":"not found"}', "application/json")

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not self.path.split("?", 1)[0].endswith("/v1/messages"):
                self._send(200, b'{"input_tokens":10}', "application/json")
                return
            betas = [
                beta.strip()
                for beta in (self.headers.get("anthropic-beta") or "").split(",")
                if beta.strip()
            ]
            refused = [beta for beta in betas if beta in _REFUSED_BETAS]
            capture.calls.append({"body": body, "betas": betas, "refused": bool(refused)})
            if refused:
                error = {"message": f"invalid beta flag: {refused[0]}"}
                self._send(400, json.dumps(error).encode(), "application/json")
                return
            payload = anthropic_sse_text_response("ok", model=body.get("model", _MODEL))
            self._send(200, payload.encode(), "text/event-stream")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/ai-gateway/anthropic"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gateway_url: str, *, use_gateway: bool
) -> tuple[list[str], dict[str, str]]:
    """Build the argv and env Omnigent's native Claude launch uses for a gateway provider."""
    if any(
        path.is_file() and path.read_text().strip() for path in CLAUDE_CODE_MANAGED_SETTINGS_PATHS
    ):
        pytest.skip("requires clean system config so machine policy cannot override the launch")
    monkeypatch.setattr(
        claude_native, "is_databricks_ai_gateway_url", lambda url: url == gateway_url
    )
    if use_gateway:
        monkeypatch.setenv("CLAUDE_CODE_USE_GATEWAY", "1")
    else:
        monkeypatch.delenv("CLAUDE_CODE_USE_GATEWAY", raising=False)
    entry = load_providers(
        {
            "providers": {
                "gateway": {
                    "kind": "key",
                    "anthropic": {
                        "base_url": gateway_url,
                        "api_key": "test-key",
                        "models": {"default": _MODEL},
                    },
                }
            }
        }
    )["gateway"]
    config = claude_native._provider_config_for_native_claude(entry)
    assert config is not None
    launch_env = claude_native.build_native_claude_terminal_env(config)

    server_script = tmp_path / "payload_mcp.py"
    server_script.write_text(_MCP_SERVER.format(count=_MCP_TOOL_COUNT))
    mcp_config = {
        "mcpServers": {
            "payload": {"type": "stdio", "command": sys.executable, "args": [str(server_script)]}
        }
    }
    config_dir = tmp_path / "claude-config"
    config_dir.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CLAUDE_CONFIG_DIR": str(config_dir),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        **launch_env,
    }
    if use_gateway:
        env["CLAUDE_CODE_USE_GATEWAY"] = "1"
    argv = [
        str(_CLAUDE_BINARY),
        "-p",
        "Reply with one word.",
        "--model",
        _MODEL,
        "--settings",
        json.dumps({"apiKeyHelper": config.api_key_helper}),
        "--mcp-config",
        json.dumps(mcp_config),
        "--strict-mcp-config",
        "--no-session-persistence",
    ]
    return argv, env


def _run(argv: list[str], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _summary(capture: _Capture, result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    calls = []
    for call in capture.calls:
        tools = call["body"].get("tools") or []
        mcp_tools = [
            tool for tool in tools if str(tool.get("name", "")).startswith(_MCP_TOOL_PREFIX)
        ]
        calls.append(
            {
                "refused": call["refused"],
                "betas": call["betas"],
                "tools": len(tools),
                "tool_chars": sum(len(json.dumps(tool, separators=(",", ":"))) for tool in tools),
                "mcp_tools": len(mcp_tools),
                "mcp_deferred": sum(1 for tool in mcp_tools if tool.get("defer_loading")),
                "tool_names": sorted(str(tool.get("name") or tool.get("type")) for tool in tools),
            }
        )
    return {"exit": result.returncode, "stderr": result.stderr[-1500:], "calls": calls}


@pytest.mark.parametrize("use_gateway", [False, True], ids=["default", "gateway-mode"])
def test_gateway_launch_defers_mcp_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_gateway: bool
) -> None:
    """The answered first call through a beta-refusing gateway carries MCP tools deferred."""
    capture = _Capture()
    with _refusing_gateway(capture) as gateway_url:
        argv, env = _launch(tmp_path, monkeypatch, gateway_url, use_gateway=use_gateway)
        result = _run(argv, env, tmp_path)
    summary = json.dumps(_summary(capture, result), indent=1)
    dump_dir = os.environ.get("CLAUDE_TOOL_PAYLOAD_DIR")
    if dump_dir:
        # The raw calls, for replaying against a real gateway by hand.
        dump = Path(dump_dir) / f"calls-{'gateway' if use_gateway else 'default'}.json"
        dump.parent.mkdir(parents=True, exist_ok=True)
        dump.write_text(json.dumps(capture.calls, indent=1))
    answered = capture.answered()
    assert result.returncode == 0 and answered, summary
    first = _summary(_Capture(answered[:1]), result)["calls"][0]
    assert first["mcp_deferred"] == first["mcp_tools"] > 0, summary
