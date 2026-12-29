"""E2E: a task whose worker went quiet is flagged Stuck, and Omni's chat hears once.

A real ``omnigent server`` and host, with a scripted model. Omni's chat recorded a task its
own back office does; the worker made a couple of calls and then its process died, so it
writes nothing more and the task never moves on. The server's own failure watch flags the
task and tells the chat. Once the worker writes again, the flag comes off.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
import yaml

from omnigent.db.db_models import SqlConversationItem
from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.assignees import identity_assignee
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.failure_watch import STUCK_LABEL
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle
from tests.e2e.conftest import configure_mock_llm

_TITLE = "Write the soak test"
_REPLY = "The soak test stopped partway. Want me to try it again, or do it here?"
#: Longer than the watch lets a started worker go without writing.
_QUIET_S = 15 * 60
_STUCK = STUCK_LABEL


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


def _message(role: str, text: str) -> NewConversationItem:
    kind = "input_text" if role == "user" else "output_text"
    extra = {} if role == "user" else {"agent": "worker"}
    return NewConversationItem(
        response_id="worker-turn",
        type="message",
        data=MessageData(role=role, content=[{"type": kind, "text": text}], **extra),
    )


def _quiet_task(db_uri: str, omni_id: str, owner: str, chat_id: str, agent_id: str) -> tuple:
    """Omni's own task, whose worker wrote twice long ago and nothing since."""
    project = SqlAlchemyProjectStore(db_uri).get(omni_id, user_id=owner)
    assert project is not None
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    ticket = tickets.create_ticket(
        omni_id,
        title=_TITLE,
        description="",
        actor=EventActor(user_id=owner),
        stage_id=project_stages(factory_settings(project.config)).stages[0].id,
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
        ],
    )
    conversations = SqlAlchemyConversationStore(db_uri)
    worker = conversations.create_conversation(
        title="Worker",
        agent_id=agent_id,
        project_id=omni_id,
        labels={
            PROJECT_IDENTITY_LABEL_KEY: BACK_OFFICE_IDENTITY_UUID,
            TICKET_WORKER_LABEL_KEY: ticket.id,
        },
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.grant(owner, worker.id, LEVEL_OWNER)
    assert tickets.link_session(omni_id, ticket.id, worker.id)
    conversations.append(
        worker.id, [_message("user", _TITLE), _message("assistant", "Reading the tests")]
    )
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.update(SqlConversationItem)
                .where(SqlConversationItem.conversation_id == worker.id)
                .values(created_at=int(time.time()) - _QUIET_S)
            )
    finally:
        engine.dispose()
    return ticket.id, worker.id


@pytest.mark.timeout(480)
async def test_a_task_whose_worker_went_quiet_is_flagged_and_cleared_once_it_writes(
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
    configure_mock_llm(mock, [{"text": _REPLY}], match="Tell the person now")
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
                title="Omni",
                agent_id=agent_id,
                project_id=omni["id"],
                host_id=stack.host_id,
                workspace=str(workspace),
            )
            permissions = SqlAlchemyPermissionStore(stack.database_uri)
            permissions.ensure_user(person)
            permissions.grant(person, chat.id, LEVEL_OWNER)
            ticket_id, worker_id = _quiet_task(
                stack.database_uri, omni["id"], person, chat.id, agent_id
            )
            tickets = SqlAlchemyProjectTicketStore(stack.database_uri)

            def stuck() -> str | None:
                ticket = tickets.get_ticket(omni["id"], ticket_id)
                assert ticket is not None
                return next(
                    (label["value"] for label in ticket.labels if label["key"] == _STUCK), None
                )

            def notes() -> list[dict[str, Any]]:
                page = owner.get(f"/v1/sessions/{chat.id}/items", params={"limit": 100})
                page.raise_for_status()
                return [
                    item
                    for item in page.json()["data"]
                    if item.get("type") == "message" and item.get("origin") == "failure_watch"
                ]

            # The watch checks once a minute.
            poll_until(lambda: stuck() is not None and notes(), timeout_s=180)
            reason = stuck()
            assert reason is not None and reason.startswith("Work on it stopped 1"), reason
            assert reason.endswith(" min ago"), reason
            [note] = notes()
            text = "".join(
                block["text"] for block in note["content"] if block.get("type") == "input_text"
            )
            first_line, _, body = text.partition("\n")
            assert first_line == "[System: Task stopped]", first_line
            assert _TITLE in body and "Tell the person now" in body, body
            assert "worker" not in first_line.lower()
            poll_until(
                lambda: (
                    _REPLY
                    in json.dumps(
                        owner.get(f"/v1/sessions/{chat.id}/items", params={"limit": 100}).json()
                    )
                ),
                timeout_s=120,
            )

            # The worker writes again: the flag comes off, and the chat isn't told again.
            conversations.append(worker_id, [_message("assistant", "Running the soak test")])
            poll_until(lambda: stuck() is None, timeout_s=180)
            assert len(notes()) == 1
