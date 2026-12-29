"""How a task row names the permission prompt it waits on."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.global_tasks import prompts_go_to
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.task_approvals import (
    ACTION_MAX_CHARS,
    _approval,
    _thread,
    approval_action,
    plain_yes_no,
)
from omnigent.omni_agents.hand_offs import HAND_OFF_THREAD_LABEL
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ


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


@pytest.mark.parametrize(
    ("params", "tool_name"),
    [
        (
            {"tool_name": "mcp__omnigent_factory__ticket_update"},
            "mcp__omnigent_factory__ticket_update",
        ),
        (
            {"tool_name": "mcp__omnigent_factory__" + "x" * 80},
            "mcp__omnigent_factory__" + "x" * 80,
        ),
        ({"tool_name": "Bash", "tool_input": {"command": "git push"}}, None),
        ({"tool_name": "Bash"}, None),
        ({"message": "Allow the release?"}, None),
    ],
)
def test_an_approval_names_its_tool_only_when_the_action_is_just_that_name(
    params: dict[str, Any], tool_name: str | None
) -> None:
    assert _approval("s", _event(**params), through_agent=False)["tool_name"] == tool_name


def test_a_long_action_is_shortened() -> None:
    named = approval_action(_event(message="x" * 200))
    assert len(named) == ACTION_MAX_CHARS and named.endswith("…")


def test_only_a_task_still_handed_off_counts_its_thread() -> None:
    thread = {"key": HAND_OFF_THREAD_LABEL, "value": "conv_thread"}
    handed = {"key": HANDED_OFF_LABEL, "value": "agent_1"}
    assert _thread(SimpleNamespace(labels=[thread, handed])) == "conv_thread"
    # Taken back from the agent, the thread no longer works the task.
    assert _thread(SimpleNamespace(labels=[thread])) is None


@pytest.mark.parametrize(
    ("params", "yes_no"),
    [
        ({"tool_name": "Bash", "tool_input": {"command": "git push"}}, True),
        ({"message": "Allow?", "requestedSchema": {"type": "object", "properties": {}}}, True),
        ({"message": "Allow?", "url": "/approve/elicit_1"}, True),
        ({"message": "Pick one", "phase": "ask_user_question"}, False),
        ({"message": "Which?", "ask_user_question": {"questions": []}}, False),
        ({"message": "Plan", "exit_plan_mode": {"plan": "Do it"}}, False),
        ({"message": "Sign in", "url": "https://example.com/oauth"}, False),
        (
            {"message": "Why?", "requestedSchema": {"properties": {"reason": {"type": "string"}}}},
            False,
        ),
    ],
)
def test_only_a_plain_prompt_is_answered_with_approve_or_deny(
    params: dict[str, Any], yes_no: bool
) -> None:
    assert plain_yes_no(_event(**params)) is yes_no


AGENT = SimpleNamespace(config={"omni_agent": {"v": 1}})
BOARD = SimpleNamespace(config={})
BOBS_TASK = SimpleNamespace(requested_by="bob@example.com")


@pytest.mark.parametrize(
    ("project", "level", "user", "goes"),
    [
        # On an agent: the task's requester and the agent's Managers.
        (AGENT, LEVEL_EDIT, "bob@example.com", True),
        (AGENT, LEVEL_MANAGE, "alice@example.com", True),
        # Another Editor's task isn't theirs, and a requester who lost Editor access can't
        # answer for the agent any more.
        (AGENT, LEVEL_EDIT, "carol@example.com", False),
        (AGENT, LEVEL_READ, "bob@example.com", False),
        (AGENT, LEVEL_EDIT, None, False),
        # On a plain board, only its Managers, as before.
        (BOARD, LEVEL_EDIT, "bob@example.com", False),
        (BOARD, LEVEL_MANAGE, "alice@example.com", True),
    ],
)
def test_a_prompt_goes_to_the_requester_and_managers(
    project: Any, level: int, user: str | None, goes: bool
) -> None:
    assert prompts_go_to(project, level, BOBS_TASK, user) is goes
