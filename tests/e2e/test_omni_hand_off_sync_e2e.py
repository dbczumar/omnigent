"""E2E: a chat's hand-off row follows the agent's task through start, a question and finish.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives it
over HTTP. Omni's chat hands Deploys a task; Deploys' thread files its ticket for it and
acknowledges with its number. Each move Deploys makes on its ticket shows on the chat's row:
started once it moves, waiting on the person with Deploys' question when it asks, until the
person answers on Deploys' ticket, and done once it finishes. The chat is never told it is stuck.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.failure_watch import STUCK_LABEL
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_task_result_e2e import _outcome_lines, _ticket
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project
from tests.server.test_omni_failure_watch import _first_stage


async def _row(client: httpx.AsyncClient, omni_id: str, ticket_id: str) -> dict[str, Any]:
    listed = await client.get(
        "/v1/factory/tasks",
        headers=HEADERS,
        params={"project": omni_id, "filter": "all", "done_days": "7"},
    )
    assert listed.status_code == 200, listed.text
    return next(row for row in listed.json()["data"] if row["id"] == ticket_id)


async def _until(read: Any, done: Any) -> Any:
    """Poll *read* until *done* holds of its value, or the deadline passes."""
    deadline = asyncio.get_running_loop().time() + 120
    value = await read()
    while not done(value) and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        value = await read()
    return value


async def test_a_chats_hand_off_row_follows_the_agents_task_to_done(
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
    SqlAlchemyConversationStore(db_uri).set_host_id(
        thread_id, uuid.uuid4().hex, workspace="/work/deploys"
    )
    failed, sender = await _call(
        client, omni_chat, "omni_task_record", title="Ship the build", handed_to=deploys
    )
    assert not failed, sender
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(thread_id, token_bound_runner_id(token))
    thread = {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: thread_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }
    # Another ticket on the agent's board first, so its number differs from the chat's.
    SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        deploys,
        title="Earlier work",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, deploys),
        labels=[],
    )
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

    # The thread acknowledges with its number, as the agent does in its reply to the chat.
    SqlAlchemyConversationStore(db_uri).append(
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

    # The link is recorded on the failure watch's pass, so the row reads the agent's number
    # only once that has run.
    row = await _until(
        lambda: _row(client, omni_id, sender["id"]),
        lambda row: row["hand_off"]["their_task"] is not None,
    )
    assert row["hand_off"]["their_task"] == f"T-{receiver['number']}", row["hand_off"]

    office = _session(db_uri, deploys, ALICE, role=True)
    failed, started = await _call(
        client, office, "ticket_update", ticket_id=receiver["id"], stage_id="in_progress"
    )
    assert not failed, started
    row = await _until(
        lambda: _row(client, omni_id, sender["id"]),
        lambda row: row["started"] is True and row["hand_off"]["started"] is True,
    )
    assert row["started"] is True and row["hand_off"]["started"] is True, row
    assert row["hand_off"]["asking"] is None, row["hand_off"]

    failed, asked = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=receiver["id"],
        add_labels=[{"key": "needs-human", "value": "Ship to production?"}],
    )
    assert not failed, asked
    row = await _until(
        lambda: _row(client, omni_id, sender["id"]),
        lambda row: row["hand_off"]["asking"] is not None,
    )
    assert row["hand_off"]["asking"] == {"project_id": deploys, "ticket_id": receiver["id"]}, row
    # The person's own task waits on them with the agent's question, answered on its ticket.
    assert row["needs_you"] is True and row["state"] == "in_progress", row
    waiting = row["waiting_on"]
    assert waiting is not None, row
    assert (waiting["project_id"], waiting["ticket_id"]) == (deploys, receiver["id"]), waiting
    assert waiting["needs_human"] == "Ship to production?", waiting
    assert row["waiting_on_all"] == [waiting], row

    answered = await client.post(
        f"/v1/projects/{deploys}/tickets/{receiver['id']}/comments",
        headers=HEADERS,
        json={"text": "Yes, ship it."},
    )
    assert answered.status_code in (200, 201), answered.text
    ticket = await _ticket(client, deploys, receiver["id"])
    assert "needs-human" not in {label["key"] for label in ticket["labels"]}, ticket
    row = await _row(client, omni_id, sender["id"])
    assert row["hand_off"]["asking"] is None and row["needs_you"] is False, row
    assert row["waiting_on"] is None, row

    failed, finished = await _call(
        client, office, "ticket_update", ticket_id=receiver["id"], stage_id="done"
    )
    assert not failed, finished
    done = await _until(
        lambda: _ticket(client, omni_id, sender["id"]),
        lambda ticket: ticket["stage_id"] == "done",
    )
    assert done["stage_id"] == "done", done
    row = await _row(client, omni_id, sender["id"])
    assert row["state"] == "done", row

    # The chat's ticket closes through the sync, which posts no line of its own, so the one
    # done line is the receiver's, and the chat is never told the task is stuck.
    lines = await _until(
        lambda: _outcome_lines(client, omni_chat_id),
        lambda lines: any("is done" in text for text in lines),
    )
    assert sum("is done" in text for text in lines) == 1, lines
    assert all("stuck" not in text.lower() for text in lines), lines
    assert STUCK_LABEL not in {label["key"] for label in done["labels"]}
    assert not row["stuck"], row
