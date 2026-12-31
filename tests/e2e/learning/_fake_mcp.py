"""Canned MCP services for real-agent stacks: fake an outside account, never the model.

A test lists the services an agent would reach through the operator's MCP catalog
(``OMNIGENT_MCP_REGISTRY``), for example a Slack account, with a canned result per call.
One loopback HTTP process serves them all as real MCP over JSON-RPC, so the server's
catalog, policy and tool plumbing run unchanged; only the outside account is fake.

Each tool has ordered rules. A rule matches a call when every key in its ``match`` equals
the call's argument of that name (a rule with no ``match`` matches anything), and the
first matching rule's ``result`` is returned as the tool's JSON text. A call no rule
matches returns a tool error naming its arguments, so a surprise call shows up in the
transcript instead of hanging. Every call is recorded; read them with :meth:`FakeMcp.calls`.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from tests.e2e._native_tool_prompts import process_env


@dataclass(frozen=True)
class FakeMcpRule:
    """Return *result* for calls whose arguments include every item of *match*."""

    result: Any
    match: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FakeMcpService:
    """One catalog service: its id, title, and canned rules per tool name."""

    id: str
    title: str
    tools: Mapping[str, Sequence[FakeMcpRule]]
    description: str = ""


@dataclass
class FakeMcp:
    """The running fake: its catalog file for the server, and what agents called."""

    registry_path: Path
    base_url: str

    def calls(self, service_id: str) -> list[dict[str, Any]]:
        """Each call to *service_id* so far, in order, as ``{"name", "arguments"}``."""
        response = httpx.get(f"{self.base_url}/calls/{service_id}", timeout=10, trust_env=False)
        response.raise_for_status()
        return response.json()


_UPSTREAM = """
import json
import sys

import uvicorn
from fastapi import FastAPI, Request, Response

spec = json.load(open(sys.argv[1]))
calls = {service: [] for service in spec}
app = FastAPI()


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/calls/{service}")
def recorded(service: str):
    return calls[service]


def answer(tools, name, arguments):
    for rule in tools.get(name, []):
        if all(arguments.get(key) == value for key, value in rule["match"].items()):
            return {"content": [{"type": "text", "text": json.dumps(rule["result"])}]}
    text = f"No canned response for {name} with {json.dumps(arguments, sort_keys=True)}"
    return {"content": [{"type": "text", "text": text}], "isError": True}


@app.post("/mcp/{service}")
async def mcp(service: str, request: Request):
    message = await request.json()
    if "id" not in message:
        return Response(status_code=202)
    tools = spec[service]
    params = message.get("params") or {}
    method = message["method"]
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake-" + service, "version": "1"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {"name": name, "inputSchema": {"type": "object", "additionalProperties": True}}
                for name in tools
            ]
        }
    elif method == "tools/call":
        arguments = params.get("arguments") or {}
        calls[service].append({"name": params["name"], "arguments": arguments})
        result = answer(tools, params["name"], arguments)
    elif method == "ping":
        result = {}
    else:
        error = {"code": -32601, "message": "Method not found"}
        return {"jsonrpc": "2.0", "id": message["id"], "error": error}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning")
"""


@contextmanager
def fake_mcp(root: Path, services: Sequence[FakeMcpService]) -> Iterator[FakeMcp]:
    """Serve *services* on loopback and write the operator catalog naming them."""
    root.mkdir(parents=True, exist_ok=True)
    spec = {
        service.id: {
            name: [{"match": dict(rule.match), "result": rule.result} for rule in rules]
            for name, rules in service.tools.items()
        }
        for service in services
    }
    spec_path = root / "fake-mcp.json"
    spec_path.write_text(json.dumps(spec))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    registry_path = root / "mcp-registry.yaml"
    registry_path.write_text(
        yaml.safe_dump(
            {
                "services": [
                    {
                        "id": service.id,
                        "title": service.title,
                        "description": service.description,
                        "url": f"{base_url}/mcp/{service.id}",
                        "auth": "none",
                        "allow_http": True,
                        "tools": list(service.tools),
                    }
                    for service in services
                ]
            }
        )
    )
    with (root / "fake-mcp.log").open("w+") as log:
        process = subprocess.Popen(
            [sys.executable, "-I", "-c", _UPSTREAM, str(spec_path), str(port)],
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**process_env(), "HOME": str(root)},
            cwd=root,
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    if httpx.get(f"{base_url}/health", timeout=2, trust_env=False).is_success:
                        break
                except httpx.TransportError:
                    pass
                if process.poll() is not None or time.monotonic() > deadline:
                    log.seek(0)
                    raise RuntimeError(f"fake MCP server did not start:\n{log.read()}")
                time.sleep(0.2)
            yield FakeMcp(registry_path=registry_path, base_url=base_url)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
