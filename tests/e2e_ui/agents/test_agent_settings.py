"""E2E: renaming an agent on its Settings page reaches its chat header and the Agents list.

The agent's thread chat links to ``/agents/<id>``; a saved rename must show
in the page title, then in the thread's breadcrumb and the sidebar row once the
person goes back to chat. Real server and SPA.
"""

from __future__ import annotations

import re
import uuid

import httpx
from playwright.sync_api import Page, expect

from tests.e2e_ui.sessions._sidebar_helpers import patch_session


def test_rename_on_settings_page_shows_in_chat_header_and_agents_list(
    page: Page, seeded_session: tuple[str, str]
) -> None:
    base_url, thread_id = seeded_session
    tag = uuid.uuid4().hex[:6]
    old_name, new_name = f"Settings agent {tag}", f"Renamed agent {tag}"
    created = httpx.post(
        f"{base_url}/v1/omni-agents",
        json={"name": old_name, "description": "before"},
        timeout=10.0,
    )
    created.raise_for_status()
    agent = created.json()
    patch_session(
        base_url,
        thread_id,
        project_id=agent["project_id"],
        labels={"omni_agent_thread": agent["id"]},
    )
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=10.0,
    ).raise_for_status()

    page.goto(f"{base_url}/c/{thread_id}")
    page.get_by_test_id("chat-header-agent-settings").click(timeout=30_000)
    expect(page).to_have_url(re.compile(rf"/agents/{agent['id']}$"))
    title = page.get_by_test_id("agent-settings-title")
    expect(title).to_have_text(old_name, timeout=30_000)

    page.get_by_label("Name", exact=True).fill(new_name)
    page.get_by_role("button", name="Save", exact=True).click()
    expect(title).to_have_text(new_name)

    page.get_by_role("button", name="Back to chat").click()
    expect(page).to_have_url(re.compile(rf"/c/{thread_id}$"))
    # The breadcrumb names the thread's project (the agent) on its folder tag.
    breadcrumb = page.get_by_role("navigation", name="Conversation")
    expect(breadcrumb.get_by_label(f"Project: {new_name}", exact=True)).to_be_visible(
        timeout=30_000
    )
    row = page.get_by_test_id("sidebar-agents").get_by_test_id(f"sidebar-agent-{agent['id']}")
    expect(row).to_contain_text(new_name)
