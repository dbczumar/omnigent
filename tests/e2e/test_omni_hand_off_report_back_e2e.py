"""E2E: the agent a task was handed to reports back to the Omni chat that handed it.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP. Each session is bound to its own runner, as sessions on different
hosts are. No runner answers, so an allowed message is accepted and stops at delivery
(``runner_unavailable``); a refused one never gets that far.

Omni's chat hands a task to Deploys. Deploys' Back office (a role session on Deploys'
project, not a person's chat) then tells Omni's chat the task is waiting on the person.
That one chat, named by the hand-off record, is all it may reach: another of the
person's Omni chats stays out of its reach.
"""

from __future__ import annotations

import uuid

import httpx

from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_list_e2e import _accepted, _send
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


async def test_back_office_reports_back_only_to_the_chat_that_handed_it_the_task(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    omni_chat_id = omni_chat[ORCHESTRATION_SOURCE_HEADER]
    other_chat_id = _session(db_uri, omni_id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
    failed, made = await _call(
        client, omni_chat, "omni_agent_create", name="Deploys", description="Ships releases"
    )
    assert not failed, made
    deploys = made["id"]
    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=deploys)
    assert not failed, picked

    back_office = _session(db_uri, deploys, ALICE, role=True)
    # Deploys' thread runs on its own machine, which is away: the hand-off is saved there for
    # it, as on the app when that host is offline.
    SqlAlchemyConversationStore(db_uri).set_host_id(
        picked["data"][0]["session_id"], uuid.uuid4().hex, workspace="/work/deploys"
    )

    # Before any hand-off, Deploys' team can't reach Omni's chat.
    early = await _send(client, back_office, omni_chat_id, "T-1 needs you.")
    assert early.status_code == 404, early.text

    failed, task = await _call(
        client,
        omni_chat,
        "omni_task_record",
        title="Deploy the spring release",
        handed_to=deploys,
    )
    assert not failed, task
    assert task["handed_to"]["id"] == deploys

    # Deploys' Back office says the handed-off work needs the person.
    word = await _send(
        client, back_office, omni_chat_id, f"{task['reference']} is waiting on you: approve it."
    )
    assert _accepted(word), word.text

    # The hand-off names one chat; the person's other Omni chat stays out of reach.
    stray = await _send(client, back_office, other_chat_id, "Hello from Deploys.")
    assert stray.status_code == 404, stray.text
