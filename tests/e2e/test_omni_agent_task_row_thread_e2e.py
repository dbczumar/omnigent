"""E2E: a task on an agent's board leads the Tasks page to the viewer's thread with that agent.

The Tasks page opens an agent's task in the viewer's chat with the agent, never on the
agent's hidden board. It reads the row's ``agent_id`` and asks for that agent's thread, so
on a real server the id the task list gives must be one the thread route takes, and the
thread it names must be the chat the viewer claimed.
"""

from __future__ import annotations

import httpx

from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


async def test_an_agent_task_row_names_the_viewers_thread_with_the_agent(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards the two calls a click on an agent's task row makes, on a real server."""
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text

    # Before the viewer has a thread there's none to name, so the page starts a chat instead.
    before = await client.get(f"/v1/omni-agents/{omni_id}/thread", headers=HEADERS)
    assert before.status_code == 200, before.text
    assert before.json()["conversation_id"] is None

    chat = _session(db_uri, omni_id, ALICE)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    claimed = await client.put(
        f"/v1/omni-agents/{omni_id}/thread", headers=HEADERS, json={"conversation_id": chat_id}
    )
    assert claimed.status_code == 200, claimed.text
    failed, recorded = await _call(
        client, chat, "omni_task_record", title="Add a dry-run flag", details="Preview deploys."
    )
    assert not failed, recorded

    listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=HEADERS)
    assert listed.status_code == 200, listed.text
    row = next(task for task in listed.json()["data"] if task["id"] == recorded["id"])
    # The row is the agent's, so the page goes to a thread rather than a project page.
    assert row["agent_id"] == omni_id
    assert row["project_name"] == "Omni" and row["number"] == recorded["number"]

    thread = await client.get(f"/v1/omni-agents/{row['agent_id']}/thread", headers=HEADERS)
    assert thread.status_code == 200, thread.text
    assert thread.json()["conversation_id"] == chat_id
