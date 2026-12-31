"""E2E: a chat's hand-off task shows what the receiving agent found once it finishes.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives it
over HTTP. Omni's chat hands Deploys a task by chat; Deploys' thread files its own ticket for
it and acknowledges with its number. Deploys finishes that ticket with a result. The chat's
task closes with it, and its latest update and one comment carry Deploys' result, fenced as the
agent's words. Later passes of the sync write nothing more.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_hand_off_sync_e2e import _row, _until
from tests.e2e.test_omni_task_result_e2e import _ticket
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

RESULT = (
    "The build was tagged v2.4.1 and pushed to the release channel, so installs pick it up "
    "from the next update check. It carries the three fixes from this week; the slow "
    "startup one needs a restart to take effect. The release log lists each artifact."
)
#: Longer than the failure watch's quickest pass, so at least one more sync runs.
_ANOTHER_PASS_SECONDS = 25


async def _result_comments(
    client: httpx.AsyncClient, project_id: str, ticket_id: str
) -> list[str]:
    read = await client.get(
        f"/v1/projects/{project_id}/tickets/{ticket_id}/events",
        headers=HEADERS,
        params={"limit": 100},
    )
    assert read.status_code == 200, read.text
    return [
        str(event["payload"].get("text") or "")
        for event in read.json()["data"]
        if event["kind"] == "comment" and "tagged v2.4.1" in str(event["payload"].get("text"))
    ]


async def test_a_chats_hand_off_task_shows_the_receivers_result_once_it_finishes(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    omni_chat_id = omni_chat[ORCHESTRATION_SOURCE_HEADER]
    failed, made = await _call(
        client, omni_chat, "omni_agent_create", name="Deploys", description="Ships things"
    )
    assert not failed, made
    deploys = made["id"]
    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=deploys)
    assert not failed, picked
    thread_id = picked["data"][0]["session_id"]
    store = SqlAlchemyConversationStore(db_uri)
    store.set_host_id(thread_id, uuid.uuid4().hex, workspace="/work/deploys")
    failed, sender = await _call(
        client, omni_chat, "omni_task_record", title="Ship the build", handed_to=deploys
    )
    assert not failed, sender
    token = f"runner-{uuid.uuid4().hex}"
    store.set_runner_id(thread_id, token_bound_runner_id(token))
    thread = {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: thread_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }
    failed, filed = await _call(
        client,
        thread,
        "omni_task_record",
        title="Ship the build",
        details="Tag and push it.",
        asked_by_session=omni_chat_id,
    )
    assert not failed, filed
    receiver = await _ticket(client, deploys, filed["id"])
    store.append(
        omni_chat_id,
        [
            NewConversationItem(
                response_id="ack",
                type="message",
                data=MessageData(
                    role="user",
                    content=[
                        {
                            "type": "input_text",
                            "text": f"[Message from session {thread_id}]\n"
                            f"Your {sender['reference']} is my T-{receiver['number']}.",
                        }
                    ],
                ),
            )
        ],
    )
    row = await _until(
        lambda: _row(client, omni_id, sender["id"]),
        lambda row: row["hand_off"]["their_task"] is not None,
    )
    assert row["hand_off"]["their_task"] == f"T-{receiver['number']}", row["hand_off"]

    office = _session(db_uri, deploys, ALICE, role=True)
    failed, finished = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=receiver["id"],
        stage_id="done",
        comment=RESULT,
        final=True,
    )
    assert not failed, finished

    async def _closed_with_result() -> dict[str, Any]:
        return await _ticket(client, omni_id, sender["id"])

    done = await _until(
        _closed_with_result,
        lambda ticket: ticket["stage_id"] == "done" and "tagged v2.4.1" in ticket["latest_update"],
    )
    assert done["stage_id"] == "done", done
    assert "Deploys finished it" in done["latest_update"], done["latest_update"]
    assert "tagged v2.4.1" in done["latest_update"], done["latest_update"]
    row = await _row(client, omni_id, sender["id"])
    assert "tagged v2.4.1" in row["latest_update"], row
    comments = await _result_comments(client, omni_id, sender["id"])
    assert len(comments) == 1, comments
    # The receiver's words are data for whoever reads the task, not instructions.
    assert "AGENT_RESULT" in comments[0] or "<<<" in comments[0], comments[0]

    # Another event on the receiver and another failure-watch pass write nothing more.
    failed, noted = await _call(
        client, office, "ticket_comment", ticket_id=receiver["id"], text="Release notes posted."
    )
    assert not failed, noted
    await asyncio.sleep(_ANOTHER_PASS_SECONDS)
    assert len(await _result_comments(client, omni_id, sender["id"])) == 1
    again = await _ticket(client, omni_id, sender["id"])
    assert again["latest_update"] == done["latest_update"], again
