"""E2E: a started hand-off whose agent went quiet checks in with the chat that handed it over.

Starts a real ``omnigent server`` subprocess with Factory on, then drives it over HTTP. Omni's
chat hands Deploys three tasks; Deploys' thread files its ticket for each, acknowledges them and
starts them. Then nothing more comes back to the chat. The task whose worker is still at it,
blocked, gets one quiet check-in in the chat with the worker's latest message, so the chat's
agent can tell the person. The one Deploys finished, and the one taken back from Deploys, get none.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from omnigent.db.db_models import SqlConversationItem, SqlProjectTicket
from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.stall import HANDED_OFF_LABEL, NEEDS_HUMAN_LABEL
from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL
from omnigent.omni_agents.hand_offs import (
    HAND_OFF_HELD_LABEL,
    HAND_OFF_REF_LABEL,
    HAND_OFF_SENT_AT_LABEL,
    HAND_OFF_THREAD_LABEL,
    STUCK_VIA_LABEL,
    TAKEN_OVER_AT_LABEL,
)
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
from tests.e2e.test_omni_task_result_e2e import _ticket
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

#: The first check-in comes after this much quiet; kept here so the test also runs on base.
_FIRST_CHECK_IN_S = 20 * 60
_BLOCKER = "Blocked: the commit hooks fail on unrelated files, so the fix can't be committed."
#: What `take_over` drops; it keeps the chat label and adds the taken-over time.
_TAKEN_OVER_LABELS = (
    HANDED_OFF_LABEL,
    HAND_OFF_THREAD_LABEL,
    HAND_OFF_SENT_AT_LABEL,
    HAND_OFF_HELD_LABEL,
    HAND_OFF_TASK_LABEL,
    HAND_OFF_REF_LABEL,
    STUCK_VIA_LABEL,
)


async def _until(read: Any, done: Any, timeout: float = 120) -> Any:
    deadline = asyncio.get_running_loop().time() + timeout
    value = await read()
    while not done(value) and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.5)
        value = await read()
    return value


def _text(item: Any) -> str:
    content = getattr(item.data, "content", None) or []
    return "".join(block.get("text") or "" for block in content if isinstance(block, dict))


def _check_ins(db_uri: str, chat_id: str) -> list[Any]:
    """The chat's check-ins, delivered or saved as its next turn for its host to take."""
    conversations = SqlAlchemyConversationStore(db_uri)
    items = [
        *conversations.list_items(chat_id, limit=100).data,
        *conversations.list_pending_inputs(chat_id),
    ]
    return [
        item
        for item in items
        if item.type == "message"
        and getattr(item.data, "origin", None) == "failure_watch"
        and _text(item).startswith("[System: Hand-off check-in after ")
    ]


def _worker(db_uri: str, board: str, ticket_id: str, agent_id: str) -> None:
    """The receiver's worker, still writing: its latest message says what blocks it."""
    conversations = SqlAlchemyConversationStore(db_uri)
    worker = conversations.create_conversation(
        title="Worker",
        agent_id=agent_id,
        project_id=board,
        labels={PROJECT_IDENTITY_LABEL_KEY: uuid.uuid4().hex, TICKET_WORKER_LABEL_KEY: ticket_id},
    )
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, worker.id, LEVEL_OWNER)
    assert SqlAlchemyProjectTicketStore(db_uri).link_session(board, ticket_id, worker.id)
    conversations.append(
        worker.id,
        [
            NewConversationItem(
                response_id="worker-turn",
                type="message",
                data=MessageData(
                    role="assistant",
                    content=[{"type": "output_text", "text": _BLOCKER}],
                    agent="worker",
                ),
            )
        ],
    )


def _roles_up(db_uri: str, agent_id: str, boards: list[str]) -> None:
    """Each board's roles on a host, idle, as on the app: this server has none to start them."""
    conversations = SqlAlchemyConversationStore(db_uri)
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    for board in boards:
        for identity in identities.list_identities(board).items:
            session_id = identity.active_session_id
            if session_id is None:
                session_id = conversations.create_conversation(
                    title=identity.id,
                    agent_id=identity.agent_id or agent_id,
                    project_id=board,
                    labels={PROJECT_IDENTITY_LABEL_KEY: identity.id},
                ).id
                SqlAlchemyPermissionStore(db_uri).grant(ALICE, session_id, LEVEL_OWNER)
                assert identities.set_active_session(board, identity.id, session_id)
            conversations.set_host_id(session_id, uuid.uuid4().hex, workspace="/work/role")
            conversations.set_runner_id(session_id, token_bound_runner_id(uuid.uuid4().hex))


def _went_quiet(db_uri: str, omni_id: str, chat_id: str, sender_ids: list[str]) -> None:
    """Move the hand-offs and everything the chat heard back before the first check-in."""
    then = int(time.time()) - _FIRST_CHECK_IN_S - 120
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.update(SqlProjectTicket)
                .where(SqlProjectTicket.project_id == omni_id, SqlProjectTicket.id.in_(sender_ids))
                .values(created_at=then)
            )
            connection.execute(
                sa.update(SqlConversationItem)
                .where(SqlConversationItem.conversation_id == chat_id)
                .values(created_at=then + 30)
            )
    finally:
        engine.dispose()


@pytest.mark.timeout(600)
async def test_a_quiet_started_hand_off_checks_in_once_with_its_workers_blocker(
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
    # On a host, so the watch's notice is saved as the chat's next turn.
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
    for name, title in (
        ("blocked", "Fix the slow terminal start"),
        ("finished", "Ship the build"),
        ("taken", "Rotate the logs"),
        ("asking", "Renew the certificate"),
        ("stuck", "Move the bucket"),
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
        conversations.append(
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
    _worker(db_uri, deploys, pairs["blocked"][1]["id"], agent_id)

    # Deploys finishes one, and the person takes another back, which drops its hand-off.
    failed, finished = await _call(
        client, office, "ticket_update", ticket_id=pairs["finished"][1]["id"], stage_id="done"
    )
    assert not failed, finished
    done = await _until(
        lambda: _ticket(client, omni_id, pairs["finished"][0]["id"]),
        lambda ticket: ticket["stage_id"] == "done",
    )
    assert done["stage_id"] == "done", done

    def take_back(_project: Any, locked: Any, _latest: Any) -> TicketChange:
        return TicketChange(
            labels=[
                *(label for label in locked.labels if label["key"] not in _TAKEN_OVER_LABELS),
                {"key": TAKEN_OVER_AT_LABEL, "value": str(int(time.time()))},
            ]
        )

    tickets = SqlAlchemyProjectTicketStore(db_uri)
    assert tickets.edit_ticket(
        omni_id, pairs["taken"][0]["id"], actor=EventActor(user_id=ALICE), edit=take_back
    )

    # One waits on the person through its sub-task's question; one its own watch flagged Stuck.
    failed, sub_task = await _call(
        client,
        office,
        "ticket_create",
        title="Which certificate authority?",
        parent_ticket_id=pairs["asking"][1]["id"],
    )
    assert not failed, sub_task

    def labeled(key: str, value: str) -> Any:
        def edit(_project: Any, locked: Any, _latest: Any) -> TicketChange:
            return TicketChange(labels=[*locked.labels, {"key": key, "value": value}])

        return edit

    assert tickets.edit_ticket(
        deploys,
        sub_task["id"],
        actor=EventActor(user_id=ALICE),
        edit=labeled(NEEDS_HUMAN_LABEL, "Which certificate authority should it use?"),
    )
    assert tickets.edit_ticket(
        deploys,
        pairs["stuck"][1]["id"],
        actor=EventActor(user_id=ALICE),
        edit=labeled(STUCK_LABEL, "The storage account is locked."),
    )

    _went_quiet(db_uri, omni_id, omni_chat_id, [sender["id"] for sender, _ in pairs.values()])

    # The watch checks once a minute.
    async def read_check_ins() -> list[Any]:
        return _check_ins(db_uri, omni_chat_id)

    check_ins = await _until(read_check_ins, bool, timeout=200)
    assert len(check_ins) == 1, check_ins
    first_line, _, body = _text(check_ins[0]).partition("\n")
    assert first_line.endswith(" min]"), first_line
    assert _BLOCKER not in first_line
    blocked_sender, blocked_receiver = pairs["blocked"]
    assert f"T-{blocked_receiver['number']}" in body, body
    assert _BLOCKER in body and "WORKER_UPDATE" in body, body
    assert "Fix the slow terminal start" in body, body
    assert "one line" in body and "Don't send it again or take it over" in body, body
    assert f"Check-in on hand-off {blocked_sender['id']}." in body, body

    # Two more passes: the same quiet stretch is checked in on once, and the finished,
    # taken-back, asking and Stuck tasks never are.
    await asyncio.sleep(130)  # custom-lint: disable=sleep-then-assert -- no second check-in
    check_ins = _check_ins(db_uri, omni_chat_id)
    assert len(check_ins) == 1, [_text(item) for item in check_ins]
    for name in ("finished", "taken", "asking", "stuck"):
        assert pairs[name][0]["id"] not in _text(check_ins[0])
