"""E2E: a person's hand-off in an Omni chat gets a first reply in 10 s and its task in 30 s.

A real ``omnigent server`` and host, and a real model. The person opens a chat with Omni and
sends one plain hand-off. Every time comes from the server's own stamps: the user item's and
the first assistant message's ``created_at`` from ``/v1/sessions/{id}/items``, and the task
ticket's ``created_at`` on Omni's board. The reply also comes before the first tool call.

A real model decides how the turn opens, so the test runs only with a real
``--llm-api-key``; with the mock LLM it skips, and the mock-driven tests cover the ordering.

Run against OpenAI::

    pytest tests/e2e/test_omni_hand_off_first_reply_latency_e2e.py --llm-api-key "$OPENAI_API_KEY"

or through a Databricks workspace, with ``--llm-api-key`` a token for it::

    pytest tests/e2e/test_omni_hand_off_first_reply_latency_e2e.py \
        --llm-api-key "$DATABRICKS_TOKEN" --profile <profile>
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.databricks_ai_gateway import CI_CONTEXT_ENV, ci_request_tags
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle, send_user_text
from tests._model_pools import resolve_model
from tests.e2e.conftest import _DATABRICKS_MODEL_MAP
from tests.e2e.helpers import harness_model_base_url

FIRST_REPLY_TARGET_S = 10.0
TASK_RECORD_TARGET_S = 30.0

_HAND_OFF = "Hand this off: write a small Python function that adds two numbers, with one test."
_HARNESS = "openai-agents"
#: The OpenAI model the suite's real-model e2e use, mapped to its workspace twin under --profile.
_OPENAI_MODEL = "gpt-5.4-mini"
_OPENAI_BASE_URL = "https://api.openai.com/v1"
#: Generous: past the targets the test fails on the timing asserts, not on a poll.
_REPLY_WAIT_S = 120.0
_TASK_WAIT_S = 180.0
#: Item types that are a tool call, whichever way the harness records one.
_TOOL_CALL_TYPES = frozenset({"function_call", "native_tool"})


def _at(stamp: float | str) -> datetime:
    """A server timestamp: Unix seconds, as items and tickets carry it, or ISO 8601."""
    if isinstance(stamp, int | float):
        return datetime.fromtimestamp(stamp).astimezone()
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def _user_item(items: list[dict[str, Any]]) -> dict[str, Any]:
    return next(
        item for item in items if item.get("type") == "message" and item.get("role") == "user"
    )


def _text(item: dict[str, Any]) -> str:
    blocks = item.get("content") or []
    return "".join(block.get("text", "") for block in blocks if isinstance(block, dict))


def first_reply_seconds(items: list[dict[str, Any]]) -> float:
    """Seconds from the person's first user item to the first agent message after it."""
    user = _user_item(items)
    reply = next(
        item
        for item in items
        if item.get("type") == "message"
        and item.get("role") == "assistant"
        and _at(item["created_at"]) >= _at(user["created_at"])
    )
    return (_at(reply["created_at"]) - _at(user["created_at"])).total_seconds()


def task_record_seconds(user_created_at: float | str, ticket_created_at: float | str) -> float:
    """Seconds from the person's message to the task row the board recorded for it."""
    return (_at(ticket_created_at) - _at(user_created_at)).total_seconds()


def reply_precedes_first_tool_call(items: list[dict[str, Any]]) -> bool:
    """Whether the turn's first assistant text comes before its first tool call.

    Stamps are whole seconds, so this goes by the items' order, which is the server's.
    """
    after_user = items[items.index(_user_item(items)) + 1 :]
    for item in after_user:
        if item.get("type") in _TOOL_CALL_TYPES:
            return False
        if item.get("type") == "message" and item.get("role") == "assistant" and _text(item):
            return True
    return False


def test_first_reply_and_task_timing_helpers_measure_server_stamps() -> None:
    items = [
        {"type": "message", "role": "user", "created_at": "2026-12-30T21:56:23Z"},
        {"type": "message", "role": "assistant", "created_at": "2026-12-30T21:56:31Z"},
    ]
    assert first_reply_seconds(items) == 8.0
    assert task_record_seconds("2026-12-30T21:56:23Z", "2026-12-30T21:56:50Z") == 27.0
    # The API's own stamps are Unix seconds.
    assert task_record_seconds(1_798_667_783, 1_798_667_810) == 27.0
    user = {"type": "message", "role": "user", "content": [{"text": "Hand this off"}]}
    said = {"type": "message", "role": "assistant", "content": [{"text": "On it."}]}
    call = {"type": "function_call", "name": "_omnigent_factory__omni_task_record"}
    assert reply_precedes_first_tool_call([user, said, call])
    assert not reply_precedes_first_tool_call([user, call, said])


def _live_model(
    llm_api_key: str, databricks_workspace_host: str | None
) -> tuple[dict[str, Any], dict[str, str]]:
    """The chat's executor and the env its processes need to reach the real model."""
    if databricks_workspace_host is None:
        model, base_url = _OPENAI_MODEL, _OPENAI_BASE_URL
    else:
        model = resolve_model(_DATABRICKS_MODEL_MAP[_OPENAI_MODEL])
        base_url = harness_model_base_url(databricks_workspace_host, _HARNESS)
    env = {"OPENAI_API_KEY": llm_api_key, "OPENAI_BASE_URL": base_url}
    if ci_tags := ci_request_tags(strict=True):
        env[CI_CONTEXT_ENV] = json.dumps(ci_tags, separators=(",", ":"))
    # Expanded from the env when the spec loads, so the key isn't in the bundle.
    auth = {"type": "api_key", "api_key": "$OPENAI_API_KEY", "base_url": base_url}
    return {"harness": _HARNESS, "model": model, "auth": auth}, env


def _hand_off_in_an_omni_chat(
    tmp_path: Path, executor: dict[str, Any], model_env: dict[str, str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Send one hand-off in a person's Omni chat; return its items and the board's tasks.

    Returns once the chat has an assistant message and Omni's board has a task, or the
    waits run out; the caller grades the stamps.
    """
    env = {
        **model_env,
        "OMNIGENT_FEATURES": "factory,memory",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    spec = {"name": "omni-chat-timing", "prompt": "Reply briefly.", "executor": executor}
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with (
        server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack,
        httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner,
    ):
        stack.start_host(env=env, cwd=workspace)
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
            return any(
                row.get("type") == "message" and row.get("role") == "assistant" for row in rows
            )

        send_user_text(owner, session_id=chat, text=_HAND_OFF)
        poll_until(replied, timeout_s=_REPLY_WAIT_S)
        deadline = time.monotonic() + _TASK_WAIT_S
        while not tasks() and time.monotonic() < deadline:
            time.sleep(1.0)
        return items(), tasks()


@pytest.mark.timeout(600)
def test_a_hand_off_replies_and_files_within_target(
    tmp_path: Path,
    llm_api_key: str,
    using_mock_llm: bool,
    databricks_workspace_host: str | None,
) -> None:
    if using_mock_llm:
        pytest.skip("needs a real model: the mock answers in no time, so timings prove nothing")
    executor, model_env = _live_model(llm_api_key, databricks_workspace_host)
    items, tasks = _hand_off_in_an_omni_chat(tmp_path, executor, model_env)

    reply_s = first_reply_seconds(items)
    assert reply_s <= FIRST_REPLY_TARGET_S, (reply_s, items)
    assert tasks, f"no task was recorded on Omni's board; chat items: {items}"
    first_task = min(tasks, key=lambda ticket: ticket["created_at"])
    task_s = task_record_seconds(_user_item(items)["created_at"], first_task["created_at"])
    assert 0 <= task_s <= TASK_RECORD_TARGET_S, (task_s, first_task)
    assert reply_precedes_first_tool_call(items), items
