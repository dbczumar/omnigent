"""E2E: a person's chat with Omni records a hand-off without stopping on a permission prompt.

Runs against a real ``omnigent server`` subprocess, the way ``test_omni_agent_list_e2e``
does. Claude Code asks before an Omnigent tool it hasn't been told to allow, and its
``PermissionRequest`` hook turns that into a card the chat waits on. The front lead's
own calls are answered at once, and any other call is refused at once with a line telling
it to hand the work off, so the chat never waits. A role session's prompts still wait for
a person.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents.guidance import SOURCES_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.unprompted import (
    FRONT_LEAD_HAND_OFF_MESSAGE,
    FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

RECORD_TOOL = f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{TASK_TOOL_NAME}"
SOURCES_TOOL = f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{SOURCES_TOOL_NAME}"
EDIT_TOOL = f"mcp__omnigent__{FACTORY_MCP_SERVICE}__ticket_update"
SUB_TASK_TOOL = f"mcp__omnigent__{FACTORY_MCP_SERVICE}__ticket_child_place"
assert {RECORD_TOOL, SOURCES_TOOL, EDIT_TOOL, SUB_TASK_TOOL} <= FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS
QUESTION_INPUT = {
    "questions": [
        {
            "question": "Which repo should the fix go in?",
            "header": "Repo",
            "multiSelect": False,
            "options": [
                {"label": "api", "description": "The service"},
                {"label": "web", "description": "The site"},
            ],
        }
    ]
}


def _hook(
    session_id: str,
    tool_name: str,
    client: httpx.AsyncClient,
    tool_input: dict[str, Any] | None = None,
) -> Any:
    """Claude Code's PermissionRequest hook call, as it is made with approval on."""
    return client.post(
        f"/v1/sessions/{session_id}/hooks/permission-request",
        headers=HEADERS,
        json={
            "tool_name": tool_name,
            "tool_input": tool_input or {"title": "Write haiku about tickets"},
            "permission_mode": "default",
        },
        timeout=120.0,
    )


async def _pending(client: httpx.AsyncClient, session_id: str) -> list[dict[str, Any]]:
    shown = await client.get(f"/v1/sessions/{session_id}", headers=HEADERS)
    assert shown.status_code == 200, shown.text
    return shown.json().get("pending_elicitations") or []


async def _parks_a_card(
    client: httpx.AsyncClient,
    session_id: str,
    tool_name: str,
    tool_input: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The hook waits on a card for *tool_name*; a person's answer releases it."""
    call = asyncio.create_task(_hook(session_id, tool_name, client, tool_input))
    try:
        for _ in range(200):
            cards = await _pending(client, session_id)
            if cards:
                break
            assert not call.done(), (await call).text
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("no approval card appeared")
        [card] = cards
        assert card["params"]["tool_name"] == tool_name
        approved = await client.post(
            f"/v1/sessions/{session_id}/elicitations/{card['elicitation_id']}/resolve",
            headers=HEADERS,
            json={"action": "accept"},
        )
        assert approved.status_code < 300, approved.text
        response = await asyncio.wait_for(call, timeout=60)
        assert response.status_code == 200, response.text
        assert response.json()["hookSpecificOutput"]["decision"]["behavior"] == "allow"
        return card
    finally:
        call.cancel()


async def test_the_front_lead_never_waits_on_a_prompt_and_workers_still_ask(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _session(db_uri, omni_id, ALICE)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]

    # The front lead's record call is allowed at once, and no card is left in the chat.
    answered = await asyncio.wait_for(_hook(chat_id, RECORD_TOOL, client), timeout=30)
    assert answered.status_code == 200, answered.text
    assert answered.json() == {
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": {"behavior": "allow"},
        }
    }
    assert await _pending(client, chat_id) == []
    # So is reading the owner's sources, for "anything on my plate?".
    checked = await asyncio.wait_for(_hook(chat_id, SOURCES_TOOL, client), timeout=30)
    assert checked.json()["hookSpecificOutput"]["decision"] == {"behavior": "allow"}
    assert await _pending(client, chat_id) == []

    # The call it lets through records the task on the board.
    failed, task = await _call(client, chat, "omni_task_record", title="Write haiku about tickets")
    assert not failed, task
    shown = await client.get(f"/v1/projects/{omni_id}/tickets/{task['id']}", headers=HEADERS)
    assert shown.status_code == 200, shown.text
    assert shown.json()["title"] == "Write haiku about tickets"

    # So is an edit on its own board.
    edited = await asyncio.wait_for(_hook(chat_id, EDIT_TOOL, client), timeout=30)
    assert edited.json()["hookSpecificOutput"]["decision"] == {"behavior": "allow"}

    # So is laying out a task's sub-tasks, which its guidance has it do on hand-off.
    placed = await asyncio.wait_for(_hook(chat_id, SUB_TASK_TOOL, client), timeout=30)
    assert placed.json()["hookSpecificOutput"]["decision"] == {"behavior": "allow"}

    # Any other call that would prompt is refused at once, telling it to hand the work off.
    for tool_name in ("Bash", "Write", "WebFetch", "mcp__omnigent__sys_terminal_launch"):
        refused = await asyncio.wait_for(_hook(chat_id, tool_name, client), timeout=30)
        assert refused.status_code == 200, refused.text
        assert refused.json() == {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {"behavior": "deny", "message": FRONT_LEAD_HAND_OFF_MESSAGE},
            }
        }
    # A helper the chat started is refused the same way.
    chat_helper = _session(db_uri, omni_id, ALICE, parent=chat_id)[ORCHESTRATION_SOURCE_HEADER]
    refused = await asyncio.wait_for(_hook(chat_helper, "Bash", client), timeout=30)
    assert refused.json()["hookSpecificOutput"]["decision"]["behavior"] == "deny"
    assert await _pending(client, chat_id) == []
    assert await _pending(client, chat_helper) == []
    # Leaving plan mode is the person's call, so it still asks them.
    await _parks_a_card(client, chat_id, "ExitPlanMode")
    # A question it asks the person parks as a card they answer, rather than being refused.
    card = await _parks_a_card(client, chat_id, "AskUserQuestion", QUESTION_INPUT)
    assert card["params"]["ask_user_question"]["questions"][0]["header"] == "Repo"

    # A worker's prompts, and its helpers', still ask a person.
    worker = _session(db_uri, omni_id, ALICE, role=True)
    await _parks_a_card(client, worker[ORCHESTRATION_SOURCE_HEADER], "Bash")
    await _parks_a_card(client, worker[ORCHESTRATION_SOURCE_HEADER], RECORD_TOOL)
    await _parks_a_card(client, worker[ORCHESTRATION_SOURCE_HEADER], SOURCES_TOOL)
    helper = _session(db_uri, omni_id, ALICE, parent=worker[ORCHESTRATION_SOURCE_HEADER])
    await _parks_a_card(client, helper[ORCHESTRATION_SOURCE_HEADER], RECORD_TOOL)
