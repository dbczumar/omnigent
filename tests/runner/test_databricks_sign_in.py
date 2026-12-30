"""``sys_databricks_sign_in`` turns a workspace the host can't sign in to into one question."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest

from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.runner import databricks_sign_in
from omnigent.runner.databricks_sign_in import (
    _WORKSPACE_DOMAINS,
    execute_databricks_sign_in,
    workspace_host,
)
from omnigent.spec.types import AgentSpec, MCPServerConfig
from omnigent.tools.builtins.databricks_sign_in import SysDatabricksSignInTool
from omnigent.tools.manager import ToolManager

DATABRICKS, AZURE = _WORKSPACE_DOMAINS
HOST = f"dbc-1234.cloud.{DATABRICKS}"
#: What the CLI printed for a workspace that refuses device code, captured from a real run.
REFUSED = b"Error: device code login is not enabled for this host\n"
#: What it printed, with exit 0 within a second, for one that allows it: a link and a code.
STARTED = (
    f"Using a browser on another device, visit:\nhttps://{HOST}/device/verification"
    "\n\nAnd enter the code:\nQWER-TYUI\n\nOnce finished, complete "
    "the login by running the same command with\n--user-code QWER-TYUI and "
    "--confirmation-code set to the confirmation code\nprovided in your browser.\n"
).encode()
SHELL_TEXT = ("!", "ssh", "-l ", "terminal", "session", " port", "auth login", "localhost")
ANOTHER = "Is there another workspace or profile I should use?"


class _FakeProcess:
    def __init__(self, output: bytes, returncode: int, *, hangs: bool = False) -> None:
        self._output = output
        self.returncode = returncode
        self._hangs = hangs
        self.killed = False

    async def communicate(self) -> tuple[bytes, None]:
        if self._hangs:
            await asyncio.sleep(3600)
        return self._output, None

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return -9


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand in for the Databricks CLI process.

    The real CLI would reach a live workspace and, when device code is allowed, start a
    sign-in waiting on a person, so the test replaces only the subprocess boundary.
    """
    seen: dict[str, Any] = {"output": REFUSED, "returncode": 1, "hangs": False, "calls": 0}

    async def fake_exec(*argv: str, **kwargs: Any) -> _FakeProcess:
        seen["calls"] += 1
        seen["argv"], seen["env"] = argv, kwargs["env"]
        seen["process"] = _FakeProcess(seen["output"], seen["returncode"], hangs=seen["hangs"])
        return seen["process"]

    monkeypatch.setattr(databricks_sign_in.shutil, "which", lambda _name: "/bin/databricks")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return seen


async def _run(host: object = HOST) -> dict[str, Any]:
    return json.loads(await execute_databricks_sign_in({"host": host}))


def _plain(result: dict[str, Any]) -> None:
    for text in SHELL_TEXT:
        assert text not in result["ask"].lower()


async def test_a_refused_workspace_gives_one_plain_question_naming_it(
    cli: dict[str, Any],
) -> None:
    result = await _run(f"https://{HOST}/")

    assert result == {
        "outcome": "refused",
        "ask": f"{HOST} doesn't allow signing in from here, so I can't query it. {ANOTHER}",
    }
    _plain(result)
    assert "--use-device-code" in cli["argv"]


async def test_a_started_sign_in_shows_no_link_or_code(
    cli: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    cli["output"], cli["returncode"] = STARTED, 0
    caplog.set_level(logging.DEBUG)

    raw = await execute_databricks_sign_in({"host": HOST})

    result = json.loads(raw)
    assert result == {
        "outcome": "allowed",
        "ask": f"I can't finish signing in to {HOST} from here yet. {ANOTHER}",
    }
    _plain(result)
    for secret in ("QWER-TYUI", "/device/verification"):
        assert secret not in raw
        assert secret not in caplog.text


async def test_a_hung_cli_is_killed_and_counts_as_unreachable(
    cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cli["hangs"] = True
    monkeypatch.setattr(databricks_sign_in, "_PROBE_TIMEOUT_S", 0.01)

    result = await _run()

    assert cli["process"].killed
    assert result == {
        "outcome": "unavailable",
        "ask": f"I couldn't reach {HOST} to sign in from here. {ANOTHER}",
    }


async def test_another_failure_never_claims_a_refusal(cli: dict[str, Any]) -> None:
    cli["output"] = b"Error: dial tcp: lookup failed\n"

    assert (await _run())["outcome"] == "unavailable"


async def test_a_missing_cli_says_it_couldnt_reach_the_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(databricks_sign_in.shutil, "which", lambda _name: None)

    result = await _run()

    assert result["outcome"] == "unavailable"
    assert result["ask"] == f"I couldn't reach {HOST} to sign in from here. {ANOTHER}"


async def test_the_probe_keeps_proxy_settings_and_drops_databricks_ones(
    cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com:3128")
    monkeypatch.setenv("no_proxy", "localhost")
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/ca.pem")
    monkeypatch.setenv("DATABRICKS_TOKEN", "not-for-the-probe")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", "/home/worker/.databrickscfg")

    await _run()

    env = cli["env"]
    assert env["HTTPS_PROXY"] == "http://proxy.example.com:3128"
    assert env["no_proxy"] == "localhost"
    assert env["SSL_CERT_FILE"] == "/etc/ssl/ca.pem"
    assert not any(name.startswith("DATABRICKS_") for name in env)
    # A started login lands in a throwaway home, never the worker's own config.
    assert env["HOME"] != databricks_sign_in.os.environ.get("HOME")


@pytest.mark.parametrize(
    "host",
    [f"adb-1.{AZURE}", f"https://1234.5.gcp.{DATABRICKS}", f"{HOST}/?o=1"],
)
def test_databricks_workspace_hosts_are_accepted(host: str) -> None:
    assert workspace_host(host) is not None


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "example.com",
        f"{DATABRICKS}.example.com",
        f"http://{HOST}",
        f"a b.{HOST}",
        None,
        3,
    ],
)
async def test_a_non_databricks_host_is_refused_without_running_anything(
    cli: dict[str, Any], bad: object
) -> None:
    assert workspace_host(bad) is None
    assert "error" in await _run(bad)
    assert cli["calls"] == 0


def test_only_a_board_session_gets_the_tool() -> None:
    board = AgentSpec(
        spec_version=1,
        mcp_servers=[MCPServerConfig(name=FACTORY_MCP_SERVICE, transport="registry")],
    )
    name = SysDatabricksSignInTool.name()

    assert name in {s["function"]["name"] for s in ToolManager(board).get_tool_schemas()}
    plain = ToolManager(AgentSpec(spec_version=1)).get_tool_schemas()
    assert name not in {s["function"]["name"] for s in plain}


def test_the_description_says_when_to_call_it_and_what_it_returns() -> None:
    description = SysDatabricksSignInTool.description()
    assert "workspace you aren't signed in to" in description
    assert "`ask`" in description and "`outcome`" in description
