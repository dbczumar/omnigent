"""``sys_databricks_sign_in`` turns a workspace the host can't sign in to into one question."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest

from omnigent.native.unprompted_tools import UNPROMPTED_OMNIGENT_TOOLS
from omnigent.runner import databricks_sign_in
from omnigent.runner.databricks_sign_in import execute_databricks_sign_in, workspace_host
from omnigent.tools.builtins.databricks_sign_in import SysDatabricksSignInTool

HOST = "workspace.example.com"
#: Text a real device-code start prints: a link and a one-time code.
STARTED = (
    b"Using a browser on another device, visit:\nhttps://workspace.example.com"
    b"/device/verification\n\nAnd enter the code:\nQWER-TYUI\n"
)
REFUSED = b"Error: device code login is not enabled for this host\n"
SHELL_TEXT = ("!", "ssh", "-l ", "terminal", "session", "port", "auth login", "localhost")


class _FakeProcess:
    def __init__(self, output: bytes, returncode: int) -> None:
        self._output = output
        self.returncode = returncode

    async def communicate(self) -> tuple[bytes, None]:
        return self._output, None


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand in for the Databricks CLI process.

    The real CLI would reach a live workspace and, when device code is allowed, start a
    sign-in waiting on a person, so the test replaces only the subprocess boundary.
    """
    seen: dict[str, Any] = {"output": REFUSED, "returncode": 1}

    async def fake_exec(*argv: str, **kwargs: Any) -> _FakeProcess:
        seen["argv"] = argv
        seen["env"] = kwargs["env"]
        return _FakeProcess(seen["output"], seen["returncode"])

    monkeypatch.setattr(databricks_sign_in.shutil, "which", lambda _name: "/bin/databricks")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return seen


async def test_a_refused_workspace_gives_one_plain_question_naming_it(
    cli: dict[str, Any],
) -> None:
    result = json.loads(await execute_databricks_sign_in({"host": f"https://{HOST}/"}))

    assert result["ask"] == (
        f"{HOST} doesn't allow signing in from here, so I can't query it. "
        "Is there another workspace or profile I should use?"
    )
    for text in SHELL_TEXT:
        assert text not in json.dumps(result).lower()
    assert "--use-device-code" in cli["argv"]
    # The probe never runs in the worker's own home, so no login is left in its config.
    assert set(cli["env"]) == {"PATH", "HOME"}
    assert cli["env"]["HOME"] != databricks_sign_in.os.environ.get("HOME")


async def test_a_started_sign_in_shows_no_link_or_code(
    cli: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    cli["output"], cli["returncode"] = STARTED, 0
    caplog.set_level(logging.DEBUG)

    raw = await execute_databricks_sign_in({"host": HOST})

    assert HOST in json.loads(raw)["ask"]
    for secret in ("QWER-TYUI", "/device/verification"):
        assert secret not in raw
        assert secret not in caplog.text


async def test_a_missing_cli_still_gives_the_question(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(databricks_sign_in.shutil, "which", lambda _name: None)

    assert HOST in json.loads(await execute_databricks_sign_in({"host": HOST}))["ask"]


@pytest.mark.parametrize("bad", ["", "http://x.com", "a b.com", "x.com;rm", None, 3])
async def test_a_host_that_isnt_a_workspace_address_is_refused(bad: object) -> None:
    assert workspace_host(bad) is None
    assert "error" in json.loads(await execute_databricks_sign_in({"host": bad}))


def test_the_tool_says_when_to_call_it_and_never_offers_a_command() -> None:
    description = SysDatabricksSignInTool.description()
    assert "workspace you aren't signed in to" in description
    assert "Never ask the person to run a command" in description
    # Workers run it with nobody watching; a default prompt would stall them.
    assert SysDatabricksSignInTool.name() in UNPROMPTED_OMNIGENT_TOOLS
