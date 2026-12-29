"""E2E: the tasks list says where a handed-off task stands, from what the agents did.

A real ``omnigent server`` and host. Omni's chat handed two tasks to Builder. One reached
Builder's thread, and Builder answered in the chat that it filed it as its own T-3: the
list reads that as acknowledged, started, with Builder's task number. The other's request
never reached Builder's thread and is past the stall window: the list flags it stuck.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
import yaml

from omnigent.db.db_models import SqlConversationItem, SqlProjectTicket
from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.hand_offs import (
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_STALL_SECONDS,
    HAND_OFF_THREAD_LABEL,
    hand_off_item_id,
)
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle

_ACKED = "Ship the export fix"
_UNSENT = "Rotate the staging keys"
_BATCH = ("Fix the flaky upload test", "Bump the parser version")


def _spec(mock: str) -> dict[str, Any]:
    return {
        "name": "omni-chat",
        "prompt": "Reply briefly.",
        "executor": {
            "harness": "openai-agents",
            "model": "gpt-4o",
            "auth": {"type": "api_key", "api_key": "mock-key", "base_url": f"{mock}/v1"},
        },
    }


def _user_message(
    response_id: str, text: str, stable_id: str | None = None
) -> NewConversationItem:
    return NewConversationItem(
        response_id=response_id,
        type="message",
        stable_id=stable_id,
        data=MessageData(role="user", content=[{"type": "input_text", "text": text}]),
    )


def _hand_offs(db_uri: str, omni_id: str, owner: str, chat_id: str, agent_id: str) -> int:
    conversations = SqlAlchemyConversationStore(db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(omni_id, user_id=owner)
    assert project is not None
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    first_stage = project_stages(factory_settings(project.config)).stages[0].id

    def hand_off(title: str, thread_id: str | None) -> Any:
        labels = [
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": "waiting", "value": "on Builder, which does it"},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
        ]
        if thread_id is not None:
            labels.append({"key": HAND_OFF_THREAD_LABEL, "value": thread_id})
        return tickets.create_ticket(
            omni_id,
            title=title,
            description="",
            actor=EventActor(user_id=owner),
            stage_id=first_stage,
            labels=labels,
        )

    thread = conversations.create_conversation(title="Builder", agent_id=agent_id)
    acked = hand_off(_ACKED, thread.id)
    conversations.append(
        thread.id,
        [
            _user_message(
                "hand-off",
                f"[Message from session {chat_id}]\nOmni recorded this as "
                f"T-{acked.number} and handed it to you.\n\n{_ACKED}",
                hand_off_item_id(acked.id, thread.id),
            )
        ],
    )
    # Builder's answer arrives in the handing chat as a message from its thread.
    conversations.append(
        chat_id,
        [
            _user_message(
                "peer",
                f"[Message from session {thread.id}]\n"
                f"Got T-{acked.number}. Filed it as my T-3 and I'm on it.",
            )
        ],
    )
    # That was a while ago, before the next requests went out.
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.update(SqlConversationItem)
                .where(SqlConversationItem.conversation_id.in_([thread.id, chat_id]))
                .values(created_at=int(time.time()) - 120)
            )
            connection.execute(
                sa.update(SqlProjectTicket)
                .where(SqlProjectTicket.project_id == omni_id, SqlProjectTicket.id == acked.id)
                .values(created_at=int(time.time()) - 180)
            )
    finally:
        engine.dispose()
    # Two more go to Builder together, and it answers both in one message: each row shows
    # its own pair, not the other task's number. Builder's own number for the first happens
    # to be the one the chat gave the earlier, already answered hand-off.
    batch = [hand_off(title, thread.id) for title in _BATCH]
    for ticket in batch:
        conversations.append(
            thread.id,
            [
                _user_message(
                    "hand-off",
                    f"[Message from session {chat_id}]\nOmni recorded this as "
                    f"T-{ticket.number} and handed it to you.\n\n{ticket.title}",
                    hand_off_item_id(ticket.id, thread.id),
                )
            ],
        )
    conversations.append(
        chat_id,
        [
            _user_message(
                "peer-batch",
                f"[Message from session {thread.id}]\nGot T-{batch[0].number} and "
                f"T-{batch[1].number}, thanks. Filed both, and on them now:\n"
                f"- T-{batch[0].number} \u2192 my T-{acked.number}\n"
                f"- T-{batch[1].number} \u2192 my T-13",
            )
        ],
    )
    # Builder keeps working long after, so its thread grows far past the requests.
    conversations.append(
        thread.id,
        [
            NewConversationItem(
                response_id="work",
                type="message",
                data=MessageData(
                    role="assistant",
                    agent="Builder",
                    content=[{"type": "output_text", "text": f"Step {n}"}],
                ),
            )
            for n in range(600)
        ],
    )
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.update(SqlConversationItem)
                .where(
                    SqlConversationItem.conversation_id == thread.id,
                    SqlConversationItem.response_id == "work",
                )
                .values(created_at=int(time.time()) + 600)
            )
    finally:
        engine.dispose()
    # Its delivery failed, so its request never reached the thread.
    unsent = hand_off(_UNSENT, thread.id)
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.update(SqlProjectTicket)
                .where(SqlProjectTicket.project_id == omni_id, SqlProjectTicket.id == unsent.id)
                .values(created_at=int(time.time()) - HAND_OFF_STALL_SECONDS - 60)
            )
    finally:
        engine.dispose()
    return acked.number


@pytest.mark.timeout(300)
def test_the_tasks_list_reads_an_acknowledged_hand_off_and_flags_one_never_delivered(
    tmp_path: Path, isolated_mock_llm_server_url: str
) -> None:
    mock = isolated_mock_llm_server_url
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "mock-key",
        "OPENAI_BASE_URL": f"{mock}/v1",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack:
        stack.start_host(env=env, cwd=workspace)
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            poll_until(
                lambda: any(
                    host.get("status") == "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=45,
            )
            created = post_session_bundle(
                owner.post,
                "/v1/sessions",
                bundle_files({"agent.yaml": yaml.safe_dump(_spec(mock)).encode()}),
                metadata={"host_id": stack.host_id, "workspace": str(workspace)},
            )
            assert created.status_code in (200, 201), created.text
            agent_id = owner.get(f"/v1/sessions/{created.json()['session_id']}").json()["agent_id"]
            omni = owner.get("/v1/omni-agents").json()["data"][0]
            assert omni["builtin"] == "omni", omni
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

            conversations = SqlAlchemyConversationStore(stack.database_uri)
            chat = conversations.create_conversation(
                title="Omni", agent_id=agent_id, project_id=omni["id"]
            )
            permissions = SqlAlchemyPermissionStore(stack.database_uri)
            permissions.ensure_user(person)
            permissions.grant(person, chat.id, LEVEL_OWNER)
            acked_number = _hand_offs(stack.database_uri, omni["id"], person, chat.id, agent_id)

            listed = owner.get(
                "/v1/factory/tasks",
                params={"project": omni["id"], "filter": "all", "done_days": "7"},
            )
            assert listed.status_code == 200, listed.text
            rows = {row["title"]: row for row in listed.json()["data"]}
            assert {_ACKED, _UNSENT, *_BATCH} <= rows.keys(), rows.keys()

            acked = rows[_ACKED]
            assert acked["hand_off"]["acknowledged"] is True, acked["hand_off"]
            assert acked["hand_off"]["their_task"] == "T-3", acked["hand_off"]
            assert acked["hand_off"]["started"] is True and acked["started"] is True
            assert not acked["stuck"], acked

            for title, theirs in zip(_BATCH, (f"T-{acked_number}", "T-13"), strict=True):
                assert rows[title]["hand_off"]["acknowledged"] is True, rows[title]
                assert rows[title]["hand_off"]["their_task"] == theirs, rows[title]["hand_off"]

            unsent = rows[_UNSENT]
            assert unsent["hand_off"]["session_id"] is not None, unsent["hand_off"]
            assert unsent["hand_off"]["started"] is False
            assert unsent["hand_off"]["stalled"] is True
            assert unsent["stuck"] is True, unsent
