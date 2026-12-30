"""An agent's Waiting on you lists a tool approval however many sessions are newer.

Real server, built web app: one of an agent's sessions parks a real permission
prompt, then more sessions than one session-list page start in the agent's project.
The agent chat's Tasks tab still counts and shows the approval, and approving it
there releases the parked hook.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.approvals.test_inbox_approval import _assert_allow, _park_in_thread
from tests.e2e_ui.conftest import _build_hello_world_bundle
from tests.e2e_ui.projects.test_agent_chat_tasks_tab import (  # noqa: F401
    _AGENT_THREAD_LABEL,
    _DESKTOP,
    _post,
    board_server,
)

#: One session-list page holds 30 rows (the web app's sessionPageSize).
_NEWER_SESSIONS = 31
_COMMAND = "git push origin release-candidate"


def _agent_board(base_url: str) -> str:
    """A new agent's board, set up as opening its chat does.

    The agent-thread label is kept only on an agent's own board.
    """
    agent = _post(base_url, "/v1/omni-agents", {"name": f"agent-{uuid.uuid4().hex[:6]}"})
    board = str(agent["project_id"])
    httpx.get(f"{base_url}/v1/omni-agents/{board}/thread", timeout=20.0).raise_for_status()
    return board


def _agent_session(base_url: str, board: str, labels: dict[str, str] | None = None) -> str:
    """A session on *board*; the server-owned thread label can only be set at creation."""
    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": board, **({"labels": labels} if labels else {})},
        timeout=30.0,
    )
    created.raise_for_status()
    session_id = str(created.json()["session_id"])
    if labels and _AGENT_THREAD_LABEL in labels:
        httpx.put(
            f"{base_url}/v1/omni-agents/{board}/thread",
            json={"conversation_id": session_id},
            timeout=20.0,
        ).raise_for_status()
    return session_id


def _role_session(base_url: str, db_uri: str, board: str) -> str:
    """A role's session on *board*: in an agent's own chats a prompt is refused, not parked."""
    identity = _post(
        base_url, f"/v1/projects/{board}/identities", {"name": "Releaser", "instructions": "x"}
    )
    session_id = _agent_session(base_url, board)
    # The role label and binding are server-owned, not writable through the API.
    SqlAlchemyConversationStore(db_uri).set_labels(
        session_id, {PROJECT_IDENTITY_LABEL_KEY: str(identity["id"])}
    )
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        board, str(identity["id"]), session_id
    )
    return session_id


@_DESKTOP
@pytest.mark.timeout(300)
def test_an_approval_behind_a_full_page_of_newer_sessions_waits_on_you(
    page: Page,
    board_server: tuple[str, str],  # noqa: F811
) -> None:
    base_url, db_uri = board_server
    board = _agent_board(base_url)

    workers: list[threading.Thread] = []
    waiting = _role_session(base_url, db_uri, board)
    sink = _park_in_thread(
        base_url, waiting, f"elicit_claude_{uuid.uuid4().hex}", workers, command=_COMMAND
    )
    # updated_at is whole seconds; every later session must sort ahead of the waiting one.
    time.sleep(1.1)
    for _ in range(_NEWER_SESSIONS):
        _agent_session(base_url, board)
    thread = _agent_session(base_url, board, {_AGENT_THREAD_LABEL: board})

    page.goto(f"{base_url}/c/{thread}")
    tasks_tab = page.get_by_role("tab", name="Tasks 1 waiting on you")
    expect(tasks_tab).to_be_visible(timeout=60_000)
    card = page.get_by_test_id("global-tasks-needs-you").get_by_test_id("approval-card")
    expect(card).to_be_visible(timeout=30_000)
    expect(card.get_by_text(_COMMAND)).to_be_visible()
    if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-approval-past-first-page.png"))

    card.get_by_role("button", name="Approve", exact=True).click()
    _assert_allow(sink, "approve from the agent's Tasks tab")
    expect(page.get_by_role("tab", name="Tasks", exact=True)).to_be_visible(timeout=30_000)
