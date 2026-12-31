"""E2E: a worker's claimed push is checked before the chat hears it, and a stalled one is told.

Starts a real ``omnigent server`` subprocess with Factory on, then drives it over HTTP. Omni's
chat hands Deploys four tasks, and Deploys starts each. On one, the worker said it was pushing
and then wrote nothing for longer than a task's own worker may stay quiet, with no pull request:
the chat gets a stall notice saying so. On another the worker already said its push was
rejected, and on a third the task lists its pull request: neither stalls. The fourth has been
quiet long enough for a check-in while its worker has just said it's pushing: the check-in says
the task has no pull request yet instead of passing the claim on.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from omnigent.db.db_models import SqlConversation, SqlConversationItem, SqlProjectTicket
from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_hand_off_check_in_e2e import _roles_up, _text, _until
from tests.e2e.test_omni_task_result_e2e import _ticket
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

#: Kept here so the test also runs on a base without these names: the own-work quiet
#: threshold a claimed push may age, and the quiet before a first check-in.
_STALL_S = 10 * 60
_FIRST_CHECK_IN_S = 20 * 60
_CLAIM = "Fixed the failed test, pushing the fix now."
_PR = "https://github.com/example/app/pull/12"


def _notices(db_uri: str, chat_id: str) -> list[str]:
    """The failure watch's notices to the chat, delivered or saved as its next turn."""
    conversations = SqlAlchemyConversationStore(db_uri)
    items = [
        *conversations.list_items(chat_id, limit=100).data,
        *conversations.list_pending_inputs(chat_id),
    ]
    return [
        _text(item)
        for item in items
        if item.type == "message" and getattr(item.data, "origin", None) == "failure_watch"
    ]


def _worker_said(
    db_uri: str, board: str, ticket_id: str, agent_id: str, ago: float, *later: str
) -> None:
    """The receiver's worker, which said it was pushing *ago* seconds back, then *later*."""
    conversations = SqlAlchemyConversationStore(db_uri)
    worker = conversations.create_conversation(
        title="Worker",
        agent_id=agent_id,
        project_id=board,
        labels={PROJECT_IDENTITY_LABEL_KEY: uuid.uuid4().hex, TICKET_WORKER_LABEL_KEY: ticket_id},
    )
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, worker.id, LEVEL_OWNER)
    assert SqlAlchemyProjectTicketStore(db_uri).link_session(board, ticket_id, worker.id)
    said = conversations.append(
        worker.id,
        [
            NewConversationItem(
                response_id="worker-turn",
                type="message",
                data=MessageData(
                    role="assistant",
                    content=[{"type": "output_text", "text": text}],
                    agent="worker",
                ),
            )
            for text in (_CLAIM, *later)
        ],
    )
    at = int(time.time() - ago)
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            for offset, item in enumerate(said):
                connection.execute(
                    sa.update(SqlConversationItem)
                    .where(SqlConversationItem.id == item.id)
                    .values(created_at=at + offset)
                )
            connection.execute(
                sa.update(SqlConversation)
                .where(SqlConversation.id == worker.id)
                .values(updated_at=at + len(said))
            )
    finally:
        engine.dispose()


def _sent_back(db_uri: str, omni_id: str, sent: dict[str, tuple[str, float]]) -> None:
    """Move each hand-off back by its own time, and its acknowledgement just after it.

    *sent* maps each sender to its acknowledgement item and how long ago it was sent.
    """
    now = int(time.time())
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            for sender_id, (ack_id, ago) in sent.items():
                connection.execute(
                    sa.update(SqlProjectTicket)
                    .where(
                        SqlProjectTicket.project_id == omni_id, SqlProjectTicket.id == sender_id
                    )
                    .values(created_at=now - int(ago))
                )
                connection.execute(
                    sa.update(SqlConversationItem)
                    .where(SqlConversationItem.id == ack_id)
                    .values(created_at=now - int(ago) + 30)
                )
    finally:
        engine.dispose()


@pytest.mark.timeout(600)
async def test_a_claimed_push_is_checked_and_a_stalled_one_reaches_the_chat(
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
    conversations = SqlAlchemyConversationStore(db_uri)
    conversations.set_host_id(thread_id, uuid.uuid4().hex, workspace="/work/deploys")
    conversations.set_host_id(omni_chat_id, uuid.uuid4().hex, workspace="/work/omni")
    token = f"runner-{uuid.uuid4().hex}"
    conversations.set_runner_id(thread_id, token_bound_runner_id(token))
    thread = {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: thread_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }
    office = _session(db_uri, deploys, ALICE, role=True)
    agent_id = conversations.get_conversation(omni_chat_id).agent_id
    _roles_up(db_uri, agent_id, [omni_id, deploys])

    pairs: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    acks: dict[str, str] = {}
    for name, title in (
        ("stalled", "Fix the flaky login test"),
        ("blocked", "Bump the parser"),
        ("linked", "Trim the image"),
        ("checking", "Tidy the logging"),
    ):
        failed, sender = await _call(
            client, omni_chat, "omni_task_record", title=title, handed_to=deploys
        )
        assert not failed, sender
        failed, filed = await _call(
            client, thread, "omni_task_record", title=title, asked_by_session=omni_chat_id
        )
        assert not failed, filed
        receiver = await _ticket(client, deploys, filed["id"])
        (ack,) = conversations.append(
            omni_chat_id,
            [
                NewConversationItem(
                    response_id=f"ack-{name}",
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
        pairs[name] = (sender, receiver)
        acks[name] = ack.id

    for sender, receiver in pairs.values():
        linked = await _until(
            lambda sender=sender: _ticket(client, omni_id, sender["id"]),
            lambda ticket: any(label["key"] == HAND_OFF_TASK_LABEL for label in ticket["labels"]),
        )
        assert any(label["key"] == HAND_OFF_TASK_LABEL for label in linked["labels"]), linked
        failed, started = await _call(
            client, office, "ticket_update", ticket_id=receiver["id"], stage_id="in_progress"
        )
        assert not failed, started
    failed, listed = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=pairs["linked"][1]["id"],
        outputs=[{"type": "pull_request", "url": _PR}],
    )
    assert not failed, listed

    for name in ("stalled", "linked"):
        _worker_said(db_uri, deploys, pairs[name][1]["id"], agent_id, ago=_STALL_S + 120)
    # This worker already said its push was blocked, so there's nothing to report.
    _worker_said(
        db_uri,
        deploys,
        pairs["blocked"][1]["id"],
        agent_id,
        _STALL_S + 120,
        "The push was rejected: the remote denied it, so it needs credentials.",
    )
    _worker_said(db_uri, deploys, pairs["checking"][1]["id"], agent_id, ago=60)
    ago = {"stalled": _STALL_S + 180, "blocked": _STALL_S + 180, "linked": _STALL_S + 180}
    ago["checking"] = _FIRST_CHECK_IN_S + 120
    _sent_back(db_uri, omni_id, {pairs[name][0]["id"]: (acks[name], ago[name]) for name in pairs})

    def about(name: str, notices: list[str]) -> list[str]:
        return [text for text in notices if f"hand-off {pairs[name][0]['id']}." in text]

    # The watch checks once a minute.
    async def read() -> list[str]:
        return _notices(db_uri, omni_chat_id)

    notices = await _until(
        read, lambda found: about("stalled", found) and about("checking", found), timeout=200
    )
    stalled = about("stalled", notices)
    assert len(stalled) == 1, notices
    first_line, _, body = stalled[0].partition("\n")
    assert first_line.startswith("[System: Hand-off stalled after "), first_line
    assert "said it was pushing" in body and "no pull request" in body, body
    assert _CLAIM in body and "Fix the flaky login test" in body, body

    checking = about("checking", notices)
    assert len(checking) == 1, notices
    assert checking[0].startswith("[System: Hand-off check-in after "), checking[0]
    assert "Checked: the task has no pull request yet." in checking[0], checking[0]

    # Two more passes: the stall is told once, and the reported and linked pushes never.
    await asyncio.sleep(130)  # custom-lint: disable=sleep-then-assert -- no second notice
    notices = _notices(db_uri, omni_chat_id)
    assert len(about("stalled", notices)) == 1, notices
    assert not about("blocked", notices) and not about("linked", notices), notices
