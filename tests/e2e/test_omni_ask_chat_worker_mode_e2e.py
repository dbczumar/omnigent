"""E2E: an Ask-mode chat's handed-off work runs no looser than the chat.

A real server, no LLM, each session calling the Factory tool gateway as its tool bridge
does. A chat in Ask mode records a file change as a task. The server starts the back office
on it, which runs in automatic review by default; this one starts in ask instead, and its
first write waits under Waiting on you, so nothing changes before the person approves.
A chat in automatic review still hands its work to an automatic-review worker, except
for what a standing job files: no one watches its run, so its tasks' workers ask too.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import httpx

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_back_office_e2e import _worker
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool

_CLAUDE_MODE_LABEL = "omnigent.claude_native.permission_mode"


def _agent(server: Server) -> str:  # noqa: F811
    created = server.http.post(
        "/v1/projects",
        json={
            "name": "Omni",
            "config": {
                "omni_agent": {"v": 1, "instructions": "Make file changes for me."},
                "host_type": "managed",
            },
        },
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text
    return agent


def _chat_in_mode(server: Server, agent: str, mode: str) -> dict[str, str]:  # noqa: F811
    chat = _session_in(server, agent)
    conversations = SqlAlchemyConversationStore(server.db_uri)
    conversations.set_labels(chat["X-Omnigent-Session-Id"], {_CLAUDE_MODE_LABEL: mode})
    return chat


def _launch(server: Server, session_id: str) -> tuple[str | None, list[str] | None]:  # noqa: F811
    session = SqlAlchemyConversationStore(server.db_uri).get_conversation(session_id)
    assert session is not None
    return session.harness_override, session.terminal_launch_args


def _park_write(server: Server, session_id: str) -> tuple[threading.Thread, dict[str, Any]]:  # noqa: F811
    """The worker's first file write, which waits on the person; the thread holds it."""
    outcome: dict[str, Any] = {}

    def post() -> None:
        try:
            response = httpx.post(
                f"{server.base_url}/v1/sessions/{session_id}/hooks/permission-request",
                json={
                    "tool_name": "Write",
                    "tool_input": {"file_path": "notes.txt", "content": "hello"},
                },
                timeout=120.0,
            )
            response.raise_for_status()
            outcome["response"] = response.json()
        except Exception as exc:  # reported by the test's assertions
            outcome["error"] = exc

    thread = threading.Thread(target=post, daemon=True)
    thread.start()
    return thread, outcome


def _waiting_row(server: Server, ticket_id: str) -> dict[str, Any]:  # noqa: F811
    deadline = time.monotonic() + 30.0
    while True:
        listed = server.http.get("/v1/factory/tasks", params={"show": "all"})
        assert listed.status_code == 200, listed.text
        row = next((row for row in listed.json()["data"] if row["id"] == ticket_id), None)
        if row is not None and row.get("approval") is not None:
            return row
        assert time.monotonic() < deadline, f"the prompt never reached Waiting on you: {row}"
        time.sleep(0.25)


def test_an_ask_chats_file_change_waits_on_the_person_and_an_auto_chats_does_not(
    server: Server,  # noqa: F811
) -> None:
    agent = _agent(server)
    claude = PERMISSION_LAUNCH_ARGS["claude-native"]

    # The Ask chat's task: the back office, automatic by default, starts in ask.
    ask_chat = _chat_in_mode(server, agent, "default")
    task = json.loads(_tool(server, ask_chat, "omni_task_record", title="Create notes.txt"))["id"]
    office = _worker(server, agent, task, BACK_OFFICE_IDENTITY_UUID)
    assert _launch(server, office)[1] == claude["default"]

    # Its write waits under Waiting on you on the task's row until the person answers.
    parked, outcome = _park_write(server, office)
    row = _waiting_row(server, task)
    parked.join(1.0)  # returns early if the hook answered without the person
    assert parked.is_alive(), outcome
    answered = server.http.post(
        f"/v1/omni-agents/{agent}/tasks/{task}/prompt",
        json={
            "elicitation_id": row["approval"]["elicitation_id"],
            "action": "accept",
            "native_delivery_attempt": row["approval"].get("native_delivery_attempt"),
        },
    )
    assert answered.status_code == 200, answered.text
    parked.join(30)
    assert not parked.is_alive(), "the write never got the person's answer"
    assert "error" not in outcome, outcome.get("error")
    assert outcome["response"]["hookSpecificOutput"]["decision"]["behavior"] == "allow"

    # An automatic chat's work keeps the role's automatic default.
    auto_chat = _chat_in_mode(server, agent, "auto")
    other = json.loads(_tool(server, auto_chat, "omni_task_record", title="Create todo.txt"))["id"]
    auto_office = _worker(server, agent, other, BACK_OFFICE_IDENTITY_UUID)
    assert _launch(server, auto_office)[1] == claude["auto"]


def _park_push(server: Server, session_id: str) -> tuple[threading.Thread, dict[str, Any]]:  # noqa: F811
    """The worker's ``git push``, which waits on the person; the thread holds it."""
    outcome: dict[str, Any] = {}

    def post() -> None:
        try:
            response = httpx.post(
                f"{server.base_url}/v1/sessions/{session_id}/hooks/permission-request",
                json={"tool_name": "Bash", "tool_input": {"command": "git push origin fix"}},
                timeout=120.0,
            )
            response.raise_for_status()
            outcome["response"] = response.json()
        except Exception as exc:  # reported by the test's assertions
            outcome["error"] = exc

    thread = threading.Thread(target=post, daemon=True)
    thread.start()
    return thread, outcome


def test_a_standing_jobs_task_never_pushes_without_the_person(
    server: Server,  # noqa: F811
) -> None:
    agent = _agent(server)
    claude = PERMISSION_LAUNCH_ARGS["claude-native"]

    # "Check my PRs each weekday" filed a follow-up, labeled with the job it came from, as
    # its run's outcome is filed; its worker starts in ask, as no one watches the run.
    created = server.http.post(
        f"/v1/projects/{agent}/tickets",
        json={
            "title": "PR 407 and push the fix",
            "labels": [
                {"key": "source", "value": "via Schedule · Check my PRs"},
                {"key": "assignee", "value": f"identity:{BACK_OFFICE_IDENTITY_UUID}"},
            ],
        },
    )
    assert created.status_code in (200, 201), created.text
    filed = created.json()
    office = _worker(server, agent, filed["id"], BACK_OFFICE_IDENTITY_UUID)
    assert _launch(server, office)[1] == claude["default"]

    # Its push waits under Waiting on you; declined, it doesn't happen.
    parked, outcome = _park_push(server, office)
    row = _waiting_row(server, filed["id"])
    parked.join(1.0)  # returns early if the hook answered without the person
    assert parked.is_alive(), outcome
    declined = server.http.post(
        f"/v1/omni-agents/{agent}/tasks/{filed['id']}/prompt",
        json={"elicitation_id": row["approval"]["elicitation_id"], "action": "decline"},
    )
    assert declined.status_code == 200, declined.text
    parked.join(30)
    assert "error" not in outcome, outcome.get("error")
    assert outcome["response"]["hookSpecificOutput"]["decision"]["behavior"] == "deny"
