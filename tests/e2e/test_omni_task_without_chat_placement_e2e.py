"""E2E: a task filed with no chat starts on the owner's online host.

A real ``omnigent server`` and host. A person files a task on Omni's board from the Tasks
page: no chat recorded it, and the board saves no host. The board's coordinator must
start on the owner's connected host with its brief in its thread, not sit with no host
and no turn.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner

pytestmark = pytest.mark.skipif(
    shutil.which("claude") is None or shutil.which("tmux") is None,
    reason="requires the claude CLI and tmux on PATH",
)


def _lead_session(db_uri: str, project_id: str) -> Any | None:
    """The board's coordinator session, once the server started it."""
    lead = SqlAlchemyProjectIdentityStore(db_uri).get_identity(project_id, LEAD_IDENTITY_UUID)
    if lead is None or lead.active_session_id is None:
        return None
    return SqlAlchemyConversationStore(db_uri).get_conversation(lead.active_session_id)


def _briefed(owner: httpx.Client, session_id: str) -> bool:
    """The coordinator's brief is in its thread, queued or taken."""
    session = owner.get(f"/v1/sessions/{session_id}")
    session.raise_for_status()
    if session.json().get("pending_inputs"):
        return True
    items = owner.get(f"/v1/sessions/{session_id}/items", params={"limit": 50})
    items.raise_for_status()
    return any(
        item.get("type") == "message" and item.get("role") == "user"
        for item in items.json()["data"]
    )


def test_a_task_filed_from_the_tasks_page_starts_on_the_owners_host(tmp_path: Path) -> None:
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
        "PATH": os.environ.get("PATH", ""),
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
            omni = owner.get("/v1/omni-agents").json()["data"][0]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text
            board = owner.get(f"/v1/projects/{omni['id']}").json()
            assert not board["config"].get("host_id"), json.dumps(board["config"])

            filed = owner.post(
                f"/v1/projects/{omni['id']}/tickets",
                json={"title": "UX test: ask me red or green"},
            )
            assert filed.status_code in (200, 201), filed.text

            db_uri = stack.database_uri
            poll_until(lambda: _lead_session(db_uri, omni["id"]) is not None, timeout_s=60)
            lead = _lead_session(db_uri, omni["id"])
            assert lead is not None
            assert lead.host_id == stack.host_id, lead
            poll_until(lambda: _briefed(owner, lead.id), timeout_s=60)
