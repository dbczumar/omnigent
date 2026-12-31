"""E2E: Omni's own chat and its sweep failing over and over reach the owner as one flag each.

A real ``omnigent server`` and host. The owner's chat with Omni failed its last two turns on
the model's budget, and Omni's sweep failed its last three runs with no output. Neither is a
task's worker, yet the server's failure watch must say so: within a pass the owner's Tasks
list has one question for each under Needs you, in plain words, and later passes add none.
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
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle

_BUDGET_REPLY = "This model's budget is used up. Pick another model to keep going."
#: What the runner leaves on a chat whose turn the model gateway refused for budget.
_BUDGET_FAILED = {
    LATEST_ACTIVITY_ERROR_LABEL_KEY: "error",
    "omnigent.last_task_error_code": "native_turn_error",
    "omnigent.last_task_error_message": _BUDGET_REPLY,
}
_CHAT_FLAG = "Omni's chat has stopped: its model's budget is used up"
_SWEEP_FLAG = "Omni's scheduled sweep has failed 3 runs in a row (no output)"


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
    if role == "user":
        data = MessageData(role="user", content=[{"type": "input_text", "text": text}])
    else:
        data = MessageData(
            role="assistant", agent="omni", content=[{"type": "output_text", "text": text}]
        )
    return NewConversationItem(response_id=uuid.uuid4().hex, type="message", data=data)


@pytest.mark.timeout(420)
async def test_omnis_own_chat_and_sweep_failing_each_reach_the_owner_once(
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
            db_uri = stack.database_uri
            project = SqlAlchemyProjectStore(db_uri).get(omni["id"], user_id=person)
            assert project is not None
            stages = project_stages(factory_settings(project.config))
            # Omni has done work before, so its board is on the watch's rounds.
            SqlAlchemyProjectTicketStore(db_uri).create_ticket(
                omni["id"],
                title="Earlier work",
                description="",
                actor=EventActor(user_id=person),
                stage_id=stages.end_stages[0].id,
            )

            # The owner's own chat with Omni: its last two turns were refused for budget.
            conversations = SqlAlchemyConversationStore(db_uri)
            chat = conversations.create_conversation(
                title="Omni",
                agent_id=agent_id,
                project_id=omni["id"],
                labels={THREAD_LABEL_KEY: omni["id"]},
            )
            permissions = SqlAlchemyPermissionStore(db_uri)
            permissions.ensure_user(person)
            permissions.grant(person, chat.id, LEVEL_OWNER)
            conversations.append(
                chat.id,
                [
                    _message("user", "Morning"),
                    _message("assistant", "Morning!"),
                    _message("user", "What's due today?"),
                    _message("assistant", _BUDGET_REPLY),
                    _message("user", "Hello?"),
                    _message("assistant", _BUDGET_REPLY),
                ],
            )
            conversations.set_labels(chat.id, _BUDGET_FAILED)

            # Omni's standing sweep: its last three runs failed with no output.
            jobs = SqlAlchemyScheduledTaskStore(db_uri)
            sweep_id = uuid.uuid4().hex
            jobs.create(
                sweep_id,
                SWEEP_AUTOMATION_NAME,
                "Check every source.",
                "FREQ=YEARLY",
                person,
                agent_id,
                "UTC",
                project_id=omni["id"],
            )
            start = int(time.time()) - 4 * 3600
            for hour, status in enumerate(("succeeded", "failed", "failed", "failed")):
                at = start + hour * 3600
                jobs.create_run(
                    uuid.uuid4().hex,
                    sweep_id,
                    status,
                    at,
                    fired_at=at,
                    finished_at=at + 180,
                    error="No output" if status == "failed" else None,
                    error_code="no_first_output" if status == "failed" else None,
                )

            def needs_you() -> list[str]:
                listed = owner.get("/v1/factory/tasks", params={"project": omni["id"]})
                listed.raise_for_status()
                return sorted(row["title"] for row in listed.json()["data"] if row["needs_you"])

            # The watch passes once a minute.
            poll_until(lambda: len(needs_you()) >= 2, timeout_s=200)
            assert needs_you() == sorted([_CHAT_FLAG, _SWEEP_FLAG])
            # Later passes raise nothing more.
            deadline = time.monotonic() + 75
            while time.monotonic() < deadline:
                assert needs_you() == sorted([_CHAT_FLAG, _SWEEP_FLAG])
                time.sleep(5)
