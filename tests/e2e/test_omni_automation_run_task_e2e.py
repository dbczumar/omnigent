"""E2E: an automation run's task is filed from its reply, never by the agent's task tool.

Starts a real ``omnigent server`` subprocess with Factory on and header auth. Omni's session
gets an automation run's prompt, which carries the agent brief, and calls
``omni_task_record``: the tool files nothing and tells the agent to end its reply with a
``TASK:`` line, the line the server files from (see
``test_omni_agent_automation_outcomes_e2e``). The run's status can't tell, since a run that
continues a session is marked finished once its prompt is delivered. When a person then
writes in the same session, the tool records tasks as it does in any chat.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.omni_agents.automations import AGENT_RUN_BRIEF_MARKER
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


async def _tickets(client: httpx.AsyncClient, project_id: str) -> list[dict[str, Any]]:
    page = await client.get(
        f"/v1/projects/{project_id}/tickets", headers=HEADERS, params={"limit": 50}
    )
    assert page.status_code == 200, page.text
    return page.json()["data"]


async def test_an_automation_run_leaves_filing_its_task_to_the_server(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    run_session = _session(db_uri, omni_id, ALICE)
    session_id = run_session[ORCHESTRATION_SOURCE_HEADER]
    _prompt(
        db_uri, session_id, f"File a follow-up task; don't do it now.\n\n{AGENT_RUN_BRIEF_MARKER}"
    )

    failed, refused = await _call(
        client, run_session, "omni_task_record", parse_json=False, title="Follow up next week"
    )
    assert failed, refused
    assert "Nothing was filed" in refused and "TASK: <short task title>" in refused, refused
    assert await _tickets(client, omni_id) == []

    # A person's own message in the same session is an ordinary chat turn.
    _prompt(db_uri, session_id, "Please track a follow-up for next week.")
    failed, recorded = await _call(
        client, run_session, "omni_task_record", title="Follow up next week"
    )
    assert not failed, recorded
    assert [ticket["title"] for ticket in await _tickets(client, omni_id)] == [
        "Follow up next week"
    ]


def _prompt(db_uri: str, session_id: str, text: str) -> None:
    SqlAlchemyConversationStore(db_uri).append(
        session_id,
        [
            NewConversationItem(
                type="message",
                response_id=f"turn-{uuid.uuid4().hex}",
                data=MessageData(role="user", content=[{"type": "input_text", "text": text}]),
            )
        ],
    )
