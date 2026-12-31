"""E2E: a sub-task whose worker failed for good flags it and its task, not Omni's hand-off.

A real ``omnigent server`` and host. Omni handed a job to Builder, which filed it as its own
task and split part of it out as a sub-task. That sub-task's worker turn was refused at the
model budget, so restarting it would only meet the same refusal. The server's failure watch
names the cause on the sub-task straight away and carries it up to Builder's task, and
Builder's chat gets one line about it. Builder's stall stays with Builder: Omni's hand-off
isn't flagged and Omni's chat hears nothing.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.assignees import identity_assignee
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketRef
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.failure_watch import STUCK_LABEL
from omnigent.omni_agents.hand_offs import (
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_THREAD_LABEL,
    hand_off_item_id,
)
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle

#: A worker turn the model gateway refused at its budget, as the runner records it.
_BUDGET_FAILURE = {
    LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
    "omnigent.last_task_error_code": "native_turn_error",
    "omnigent.last_task_error_message": 'API Error: 403 Budget "shared" has reached its limit',
}
_CAUSE = "model error (budget)"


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


def _message(role: str, text: str, **extra: Any) -> NewConversationItem:
    if role == "user":
        data = MessageData(role="user", content=[{"type": "input_text", "text": text}])
    else:
        data = MessageData(
            role="assistant", agent="worker", content=[{"type": "output_text", "text": text}]
        )
    return NewConversationItem(response_id="turn", type="message", data=data, **extra)


def _worker(db_uri: str, project_id: str, ticket_id: str, owner: str, agent_id: str) -> str:
    """The ticket's back-office worker, labelled and linked as the per-ticket start does."""
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        title="Worker",
        agent_id=agent_id,
        project_id=project_id,
        labels={
            PROJECT_IDENTITY_LABEL_KEY: BACK_OFFICE_IDENTITY_UUID,
            TICKET_WORKER_LABEL_KEY: ticket_id,
        },
    )
    SqlAlchemyPermissionStore(db_uri).grant(owner, session.id, LEVEL_OWNER)
    assert SqlAlchemyProjectTicketStore(db_uri).link_session(project_id, ticket_id, session.id)
    return session.id


@pytest.mark.timeout(420)
async def test_a_failed_sub_task_worker_flags_its_task_but_leaves_the_hand_off(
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
            db_uri = stack.database_uri
            projects = SqlAlchemyProjectStore(db_uri)
            builder_id = projects.create(
                uuid.uuid4().hex,
                name="Builder",
                user_id=person,
                config={"omni_agent": {"v": 1, "instructions": "Build what's asked."}},
            ).id
            for project_id in (omni["id"], builder_id):
                activated = owner.post(f"/v1/omni-agents/{project_id}/activate")
                assert activated.status_code == 200, activated.text

            conversations = SqlAlchemyConversationStore(db_uri)
            permissions = SqlAlchemyPermissionStore(db_uri)
            permissions.ensure_user(person)
            omni_chat = conversations.create_conversation(
                title="Omni", agent_id=agent_id, project_id=omni["id"]
            )
            thread = conversations.create_conversation(
                title="Builder", agent_id=agent_id, project_id=builder_id
            )
            for chat in (omni_chat, thread):
                permissions.grant(person, chat.id, LEVEL_OWNER)
            tickets = SqlAlchemyProjectTicketStore(db_uri)
            actor = EventActor(user_id=person)
            omni_project = projects.get(omni["id"], user_id=person)
            builder = projects.get(builder_id, user_id=person)
            assert omni_project is not None and builder is not None
            omni_board = project_stages(factory_settings(omni_project.config)).stages
            board = project_stages(factory_settings(builder.config)).stages

            # Omni handed the job over, and Builder said which of its tasks took it.
            handed = tickets.create_ticket(
                omni["id"],
                title="Upgrade the parser",
                description="",
                actor=actor,
                stage_id=omni_board[0].id,
                labels=[
                    {"key": HANDED_OFF_LABEL, "value": "Builder"},
                    {"key": "waiting", "value": "on Builder, which does it"},
                    {"key": HAND_OFF_CHAT_LABEL, "value": omni_chat.id},
                    {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
                ],
            )
            conversations.append(
                thread.id,
                [
                    _message(
                        "user",
                        "Upgrade the parser",
                        stable_id=hand_off_item_id(handed.id, thread.id),
                    ),
                    _message("assistant", "On it"),
                ],
            )
            # Builder's board numbers its own tickets: its task's number isn't the hand-off's.
            tickets.create_ticket(
                builder_id,
                title="Earlier work",
                description="",
                actor=actor,
                stage_id=board[-1].id,
            )
            task = tickets.create_ticket(
                builder_id,
                title="Upgrade the parser",
                description="",
                actor=actor,
                stage_id=board[1].id,
                labels=[
                    {"key": TASK_LABEL_KEY, "value": ""},
                    {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
                    {"key": HAND_OFF_CHAT_LABEL, "value": thread.id},
                ],
            )
            assert task.number != handed.number
            conversations.append(
                omni_chat.id,
                [
                    _message(
                        "user",
                        f"[Message from session {thread.id}]\nGot T-{handed.number}, "
                        f"filed as T-{task.number}.",
                    )
                ],
            )
            office = _worker(db_uri, builder_id, task.id, person, agent_id)
            conversations.append(office, [_message("assistant", "Splitting it up")])
            sub_task = tickets.create_ticket(
                builder_id,
                title="Bump the parser pin",
                description="",
                actor=actor,
                stage_id=board[1].id,
                labels=[
                    {"key": "assignee", "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)}
                ],
            )
            assert tickets.place_child(
                TicketRef(builder_id, task.id),
                TicketRef(builder_id, sub_task.id),
                position=None,
                actor=actor,
            )
            failed = _worker(db_uri, builder_id, sub_task.id, person, agent_id)
            conversations.set_labels(failed, _BUDGET_FAILURE)

            def stuck(project_id: str, ticket_id: str) -> str | None:
                stored = tickets.get_ticket(project_id, ticket_id)
                assert stored is not None
                return next(
                    (label["value"] for label in stored.labels if label["key"] == STUCK_LABEL),
                    None,
                )

            def lines(chat_id: str) -> list[str]:
                page = owner.get(f"/v1/sessions/{chat_id}/items", params={"limit": 100})
                page.raise_for_status()
                return [
                    item["resource"]["text"]
                    for item in page.json()["data"]
                    if item.get("type") == "resource_event"
                    and item.get("event_type") == "omni.task.outcome_notice"
                ]

            # The watch checks once a minute; each pass carries the flag one level up.
            poll_until(
                lambda: stuck(builder_id, task.id) is not None and lines(thread.id),
                timeout_s=300,
            )
            reference = f"T-{sub_task.number}"
            assert stuck(builder_id, sub_task.id) == f"Work on it stopped: {_CAUSE}"
            assert stuck(builder_id, task.id) == f"Work on {reference} stopped: {_CAUSE}"
            # It wasn't restarted: the same budget would only refuse it again.
            sub_events = tickets.list_events(builder_id, sub_task.id, limit=100).items
            assert not any(
                "Restarting the worker" in str(event.payload) for event in sub_events
            ), sub_events
            # Builder's chat hears it once, from the sub-task.
            assert lines(thread.id) == [
                f"{reference} (part of T-{task.number}) is stuck: Work on it stopped: {_CAUSE}."
            ]
            # Builder's own stall stays with Builder: a further pass leaves Omni's hand-off
            # unflagged and Omni's chat quiet.
            deadline = time.monotonic() + 75
            while time.monotonic() < deadline:
                assert stuck(omni["id"], handed.id) is None
                assert lines(omni_chat.id) == []
                time.sleep(5)
