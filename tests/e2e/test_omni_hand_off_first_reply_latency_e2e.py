"""E2E: a person's hand-off in an Omni chat gets a first reply in 10 s and its task in 30 s.

A real ``omnigent server`` and host, and a real model. The person opens a chat with Omni and
sends one plain hand-off. The chat runs on the claude-native harness, which launches Claude
Code in a terminal on the host and reaches the model through the workspace's Anthropic gateway.
Every time comes from the server's own stamps: the user item's and the first assistant
message's ``created_at`` from ``/v1/sessions/{id}/items``, and the task ticket's ``created_at``
on Omni's board.

The clock starts at the hand-off's user item, and the targets grade that clock. The cold send
before the item, from the client's send until the item lands, is tracked separately: the test
prints send -> first reply and send -> task alongside, but asserts only on the user item. The
turn's first assistant text must also come before its first tool call.

A real model decides how the turn opens, so the test runs only with a real ``--llm-api-key``
under ``--profile``. With the mock LLM it skips, and the mock-driven tests cover the ordering.
It also needs ``claude`` and ``tmux`` on PATH and a host that can isolate system config.

Run against a Databricks workspace, with ``--llm-api-key`` a token for it::

    pytest tests/e2e/test_omni_hand_off_first_reply_latency_e2e.py --profile <profile> \
        --llm-api-key "$(databricks auth token -p <profile> \
            | python -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')" \
        --model <workspace model>

``--model`` defaults to the suite's Claude model; pass the one the app's agents run to time it.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.databricks_ai_gateway import CI_CONTEXT_ENV, ci_gateway_base_url, ci_request_tags
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle, send_user_text
from tests._helpers.system_config import (
    system_config_isolation_unavailable,
    system_config_module_bootstrap,
)
from tests._model_pools import resolve_model

FIRST_REPLY_TARGET_S = 10.0
TASK_RECORD_TARGET_S = 30.0

_HAND_OFF = "Hand this off: write a small Python function that adds two numbers, with one test."
_HARNESS = "claude-native"
#: Generous: past the targets the test fails on the timing asserts, not on a poll.
_REPLY_WAIT_S = 120.0
_TASK_WAIT_S = 180.0
#: Item types that are a tool call, whichever way the harness records one.
_TOOL_CALL_TYPES = frozenset({"function_call", "native_tool"})
#: The task-record tool. The claude-native harness names its MCP tools ``mcp__<server>__<tool>``.
_TASK_RECORD_TOOL = "omni_task_record"


def _at(stamp: float | str) -> datetime:
    """A server timestamp: Unix seconds, as items and tickets carry it, or ISO 8601."""
    if isinstance(stamp, int | float):
        return datetime.fromtimestamp(stamp).astimezone()
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def seconds_between(start: float | str, end: float | str) -> float:
    """Seconds from *start* to *end*, both server stamps or the client's send time."""
    return (_at(end) - _at(start)).total_seconds()


def _text(item: dict[str, Any]) -> str:
    blocks = item.get("content") or []
    return "".join(block.get("text", "") for block in blocks if isinstance(block, dict))


def _user_item(items: list[dict[str, Any]], text: str = _HAND_OFF) -> dict[str, Any]:
    """The hand-off's user item: the first user message whose text is *text*."""
    return next(
        item
        for item in items
        if item.get("type") == "message"
        and item.get("role") == "user"
        and _text(item).strip() == text
    )


def _is_reply(item: dict[str, Any]) -> bool:
    """An assistant message that says something; an empty one is not a reply."""
    return (
        item.get("type") == "message"
        and item.get("role") == "assistant"
        and bool(_text(item).strip())
    )


def has_reply(items: list[dict[str, Any]]) -> bool:
    return any(_is_reply(item) for item in items)


def first_reply(items: list[dict[str, Any]]) -> dict[str, Any]:
    """The first assistant text after the hand-off's user item."""
    after_user = items[items.index(_user_item(items)) + 1 :]
    return next(item for item in after_user if _is_reply(item))


def first_reply_seconds(items: list[dict[str, Any]]) -> float:
    """Seconds from the hand-off's user item to the first assistant text after it."""
    return seconds_between(_user_item(items)["created_at"], first_reply(items)["created_at"])


def _tool_name(item: dict[str, Any]) -> str:
    return str(item.get("name") or "")


def first_tool_call(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((item for item in items if item.get("type") in _TOOL_CALL_TYPES), None)


def reply_precedes_first_tool_call(items: list[dict[str, Any]]) -> bool:
    """Whether the turn's first assistant text comes before its first tool call.

    Stamps are whole seconds, so this goes by the items' order, which is the server's.
    """
    after_user = items[items.index(_user_item(items)) + 1 :]
    for item in after_user:
        if item.get("type") in _TOOL_CALL_TYPES:
            return False
        if _is_reply(item):
            return True
    return False


def test_first_reply_and_task_timing_helpers_measure_server_stamps() -> None:
    user = {
        "type": "message",
        "role": "user",
        "created_at": "2026-12-30T21:56:23Z",
        "content": [{"text": _HAND_OFF}],
    }
    said = {
        "type": "message",
        "role": "assistant",
        "created_at": "2026-12-30T21:56:31Z",
        "content": [{"text": "On it."}],
    }
    assert first_reply_seconds([user, said]) == 8.0
    assert seconds_between("2026-12-30T21:56:23Z", "2026-12-30T21:56:50Z") == 27.0
    # The API's own stamps are Unix seconds, and the client's send time is a float.
    assert seconds_between(1_798_667_783, 1_798_667_810) == 27.0
    assert seconds_between(1_798_667_780.5, 1_798_667_783) == 2.5

    # An empty assistant message is not a reply: the first one that says something is.
    empty = {
        "type": "message",
        "role": "assistant",
        "created_at": "2026-12-30T21:56:25Z",
        "content": [],
    }
    later = {**said, "created_at": "2026-12-30T21:56:40Z"}
    assert first_reply_seconds([user, empty, later]) == 17.0
    assert not has_reply([user, empty])
    assert has_reply([user, said])

    # The clock starts at the hand-off, not at whatever person message came first.
    chatter = {
        "type": "message",
        "role": "user",
        "created_at": "2026-12-30T21:56:10Z",
        "content": [{"text": "Thanks for the update"}],
    }
    assert _user_item([chatter, user, said]) is user
    assert first_reply_seconds([chatter, user, said]) == 8.0

    record = {"type": "function_call", "name": f"mcp__omnigent__{_TASK_RECORD_TOOL}"}
    read = {"type": "function_call", "name": "Read"}
    assert reply_precedes_first_tool_call([user, said, record])
    assert not reply_precedes_first_tool_call([user, record, said])
    # The first tool call decides, not any later one.
    assert reply_precedes_first_tool_call([user, said, read, record])
    assert first_tool_call([user, said, read, record]) is read
    assert first_tool_call([user, said]) is None
    first_call = first_tool_call([user, said, record])
    assert first_call is not None and _tool_name(first_call).endswith(_TASK_RECORD_TOOL)


def _live_model(
    llm_api_key: str, workspace_host: str, model: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str | None]]:
    """The chat's executor, the host's provider config, and the env every process gets.

    Claude Code reaches the model through the host's own provider, on the workspace's
    Anthropic gateway, as the learning suite's stack runs it.
    """
    providers = {
        "runner": {"idle_timeout_s": 0},
        "providers": {
            "timing-gateway": {
                "kind": "key",
                "default": ["anthropic"],
                "anthropic": {
                    "base_url": ci_gateway_base_url(workspace_host, "anthropic"),
                    "api_key": llm_api_key,
                    "models": {"default": resolve_model(model)},
                },
            }
        },
    }
    env: dict[str, str | None] = {
        # A key in the environment makes Claude Code's "use this API key?" gate block the TUI.
        "ANTHROPIC_API_KEY": None,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "TERM": "xterm-256color",
    }
    if ci_tags := ci_request_tags(strict=True):
        env[CI_CONTEXT_ENV] = json.dumps(ci_tags, separators=(",", ":"))
    return {"harness": _HARNESS}, providers, env


def _host_config(home: Path, providers: dict[str, Any], workspace: Path) -> dict[str, str]:
    """Write the host's own Omnigent and Claude config; return the env that points at them."""
    config_home = home / "omnigent-config"
    config_home.mkdir(parents=True)
    config = config_home / "config.yaml"
    config.write_text(yaml.safe_dump(providers, sort_keys=False))
    config.chmod(0o600)
    claude_config = home / "claude-config"
    claude_config.mkdir()
    (claude_config / ".claude.json").write_text(
        json.dumps(
            {
                "hasCompletedOnboarding": True,
                "theme": "dark",
                "projects": {str(workspace): {"hasTrustDialogAccepted": True}},
            }
        )
    )
    return {"OMNIGENT_CONFIG_HOME": str(config_home), "CLAUDE_CONFIG_DIR": str(claude_config)}


def _hand_off_in_an_omni_chat(
    tmp_path: Path,
    executor: dict[str, Any],
    providers: dict[str, Any],
    model_env: dict[str, str | None],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
    """Send one hand-off in a person's Omni chat; return its items, the board's tasks, and
    the client's send time.

    Returns once the chat has an assistant message and Omni's board has a task, or the
    waits run out; the caller grades the stamps.
    """
    env: dict[str, str | None] = {
        **model_env,
        "OMNIGENT_FEATURES": "factory,memory",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    spec = {
        "name": "omni-chat-timing",
        "prompt": "Reply briefly.",
        "executor": executor,
        "os_env": {"type": "caller_process", "cwd": ".", "sandbox": {"type": "none"}},
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with (
        contextlib.ExitStack() as stack_resources,
        server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack,
        httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner,
    ):
        host_env = {**env, **_host_config(tmp_path / "host-config", providers, workspace)}
        # The machine's own /etc/claude-code would route Claude Code off the gateway.
        bootstrap = stack_resources.enter_context(
            system_config_module_bootstrap(
                {}, "omnigent.host._daemon_entry", ("--server", stack.base_url)
            )
        )
        stack.start_host(env=host_env, cwd=workspace, bootstrap=bootstrap)
        poll_until(
            lambda: any(
                host.get("status") == "online"
                for host in owner.get("/v1/hosts").json().get("hosts", [])
            ),
            timeout_s=45,
        )
        agents = owner.get("/v1/omni-agents")
        assert agents.status_code == 200, agents.text
        omni = agents.json()["data"][0]
        assert omni["builtin"] == "omni", omni
        board = omni["project_id"]
        activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
        assert activated.status_code == 200, activated.text
        # The person's chat with Omni on the host, made their thread as the web makes it.
        created = post_session_bundle(
            owner.post,
            "/v1/sessions",
            bundle_files({"agent.yaml": yaml.safe_dump(spec).encode()}),
            metadata={"host_id": stack.host_id, "workspace": str(workspace), "project_id": board},
        )
        assert created.status_code in (200, 201), created.text
        chat = created.json()["session_id"]
        claimed = owner.put(f"/v1/omni-agents/{omni['id']}/thread", json={"conversation_id": chat})
        assert claimed.status_code == 200, claimed.text
        assert claimed.json()["conversation_id"] == chat, claimed.json()

        def items() -> list[dict[str, Any]]:
            page = owner.get(f"/v1/sessions/{chat}/items", params={"order": "asc", "limit": 200})
            page.raise_for_status()
            return list(page.json()["data"])

        def tasks() -> list[dict[str, Any]]:
            page = owner.get(f"/v1/projects/{board}/tickets", params={"limit": 50})
            page.raise_for_status()
            return [
                ticket
                for ticket in page.json()["data"]
                if any(label["key"] == TASK_LABEL_KEY for label in ticket.get("labels", []))
            ]

        def replied() -> bool:
            rows = items()
            errors = [row for row in rows if row.get("type") == "error"]
            assert not errors, f"the chat's turn failed: {errors}\n{stack.log_tail()}"
            return has_reply(rows)

        sent_at = time.time()
        send_user_text(owner, session_id=chat, text=_HAND_OFF)
        poll_until(replied, timeout_s=_REPLY_WAIT_S)
        deadline = time.monotonic() + _TASK_WAIT_S
        while not tasks() and time.monotonic() < deadline:
            time.sleep(1.0)
        return items(), tasks(), sent_at


@pytest.mark.timeout(600)
@pytest.mark.skipif(
    shutil.which("claude") is None or shutil.which("tmux") is None,
    reason="claude-native needs Claude Code and tmux on PATH",
)
def test_a_hand_off_replies_and_files_within_target(
    tmp_path: Path,
    llm_api_key: str,
    using_mock_llm: bool,
    databricks_workspace_host: str | None,
    pytestconfig: pytest.Config,
) -> None:
    if using_mock_llm:
        pytest.skip("needs a real model: the mock answers in no time, so timings prove nothing")
    if databricks_workspace_host is None:
        pytest.skip("claude-native's real-model route is the workspace gateway: pass --profile")
    if isolation := system_config_isolation_unavailable():
        pytest.skip(f"needs private /etc for the CLIs: {isolation}")
    # --model picks the workspace model, so a run can time the one the app's agents use.
    executor, providers, model_env = _live_model(
        llm_api_key, databricks_workspace_host, pytestconfig.getoption("--model")
    )
    items, tasks, sent_at = _hand_off_in_an_omni_chat(tmp_path, executor, providers, model_env)

    assert has_reply(items), f"no reply to the hand-off; chat items: {items}"
    assert tasks, f"no task was recorded on Omni's board; chat items: {items}"
    first_task = min(tasks, key=lambda ticket: ticket["created_at"])
    user_at = _user_item(items)["created_at"]
    reply_s = first_reply_seconds(items)
    task_s = seconds_between(user_at, first_task["created_at"])
    # The cold send is outside the targets; it is reported so a slow send is visible.
    print(
        f"hand-off timing: user item -> first reply {reply_s:.1f} s, "
        f"send -> first reply {seconds_between(sent_at, first_reply(items)['created_at']):.1f} s, "
        f"user item -> task {task_s:.1f} s, "
        f"send -> task {seconds_between(sent_at, first_task['created_at']):.1f} s"
    )
    assert reply_s <= FIRST_REPLY_TARGET_S, (reply_s, items)
    assert 0 <= task_s <= TASK_RECORD_TARGET_S, (task_s, first_task)
    assert reply_precedes_first_tool_call(items), items
    call = first_tool_call(items)
    assert call is not None, f"the hand-off made no tool call; chat items: {items}"
    assert _tool_name(call).endswith(_TASK_RECORD_TOOL), call
