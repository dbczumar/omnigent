"""How a task row names the permission prompt it waits on."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.task_approvals import ACTION_MAX_CHARS, _thread, approval_action
from omnigent.omni_agents.hand_offs import HAND_OFF_THREAD_LABEL


def _event(**params: Any) -> dict[str, Any]:
    return {"type": "response.elicitation_request", "elicitation_id": "e", "params": params}


@pytest.mark.parametrize(
    ("params", "action"),
    [
        (
            {"tool_name": "Bash", "tool_input": {"command": "git checkout -b x"}},
            "approve git checkout",
        ),
        (
            {"tool_name": "Bash", "tool_input": {"command": "FOO=1 sudo npm install"}},
            "approve npm install",
        ),
        ({"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}, "approve rm"),
        (
            {"tool_name": "Bash", "tool_input": {"command": "/usr/bin/git --version"}},
            "approve git",
        ),
        (
            {"tool_name": "Edit", "file_edit": {"tool_input": {"file_path": "/repo/src/app.ts"}}},
            "approve edit app.ts",
        ),
        (
            {"tool_name": "Write", "tool_input": {"file_path": "notes.md"}},
            "approve write notes.md",
        ),
        (
            {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/a?b"}},
            "approve fetch example.com",
        ),
        (
            {"tool_name": "Bash", "tool_input": {"command": "sudo -u deploy env A=1 make build"}},
            "approve make build",
        ),
        (
            {"tool_name": "Bash", "tool_input": {"command": "cd repo && git push origin x"}},
            "approve git push",
        ),
        (
            {"tool_name": "Bash", "tool_input": {"command": "git add . && git commit -m 'a; b'"}},
            "approve git add …",
        ),
        ({"tool_name": "Bash", "tool_input": {"command": "echo 'unclosed"}}, "approve echo"),
        (
            {"tool_name": "WebFetch", "tool_input": {"url": "http://[::1/broken"}},
            "approve WebFetch",
        ),
        ({"tool_name": "mcp__jira__create"}, "approve mcp__jira__create"),
        ({"message": "Allow **the release** to ship?"}, "Allow the release to ship?"),
        ({}, "approve a request"),
    ],
)
def test_approval_action_names_what_the_prompt_asks(params: dict[str, Any], action: str) -> None:
    assert approval_action(_event(**params)) == action


def test_a_long_action_is_shortened() -> None:
    named = approval_action(_event(message="x" * 200))
    assert len(named) == ACTION_MAX_CHARS and named.endswith("…")


def test_only_a_task_still_handed_off_counts_its_thread() -> None:
    thread = {"key": HAND_OFF_THREAD_LABEL, "value": "conv_thread"}
    handed = {"key": HANDED_OFF_LABEL, "value": "agent_1"}
    assert _thread(SimpleNamespace(labels=[thread, handed])) == "conv_thread"
    # Taken back from the agent, the thread no longer works the task.
    assert _thread(SimpleNamespace(labels=[thread])) is None
