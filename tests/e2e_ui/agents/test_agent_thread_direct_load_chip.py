"""UI journey: an agent's thread opened from its chat URL shows the Auto permission chip.

A thread made before the harness labels were stamped has only the Omni Agent thread
label. Opening it from the agent's entry already fills the labels in; a bookmark, a
link or a reload of ``/c/<id>`` does not go through that entry, so the composer used to
hide the permission chip. The session snapshot now fills the labels in on the first
load.

Real SPA on a spawned server. The thread is written straight into the server's store
so it carries the old label set, with a claude-native harness override. No host or
runner is needed: the chip is gated on the wrapper label alone.
"""

from __future__ import annotations

import httpx
import pytest
from playwright.sync_api import Page, expect

from omnigent.native.native_coding_agents import CLAUDE_NATIVE_CODING_AGENT
from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e_ui.conftest import _server_state

_DESKTOP = {"width": 1500, "height": 900}


@pytest.mark.timeout(300)
def test_a_thread_loaded_from_its_chat_url_shows_the_auto_chip(
    page: Page,
    live_server: str,
) -> None:
    database_uri = _server_state.get("database_uri")
    if not database_uri:
        pytest.skip("needs the spawned server's database (unavailable with --ui-base-url)")

    agent = httpx.post(f"{live_server}/v1/omni-agents", json={}, timeout=20.0)
    agent.raise_for_status()
    agent_id, project_id = str(agent.json()["id"]), str(agent.json()["project_id"])
    thread = SqlAlchemyConversationStore(str(database_uri)).create_conversation(
        title="Deploys",
        agent_id=agent_id,
        project_id=project_id,
        harness_override=CLAUDE_NATIVE_CODING_AGENT.harness,
        labels={THREAD_LABEL_KEY: agent_id},
        # An Omni thread starts in the automatic reviewer; the chip names that mode.
        terminal_launch_args=PERMISSION_LAUNCH_ARGS["claude-native"]["auto"],
    )
    try:
        page.set_viewport_size(_DESKTOP)
        # Straight to the chat URL, as a bookmark or a reload would.
        page.goto(f"{live_server}/c/{thread.id}")
        chip = page.get_by_test_id("composer-permission-chip")
        expect(chip).to_be_visible(timeout=60_000)
        expect(chip.locator("[data-composer-permission-label]")).to_have_text("Auto")
    finally:
        httpx.delete(f"{live_server}/v1/sessions/{thread.id}", timeout=10.0)
        httpx.delete(f"{live_server}/v1/omni-agents/{agent_id}", timeout=10.0)
