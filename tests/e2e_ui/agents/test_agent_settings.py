"""E2E: renaming an agent on its Settings page reaches its chat header and the Agents list.

The agent's thread chat's actions menu links to ``/agents/<id>``; a saved rename must show
in the page title, then in the thread's breadcrumb and the sidebar row once the
person goes back to chat. Real server and SPA.
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import httpx
import pytest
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
    # Settings sits in the header's actions menu; the bar keeps no separate button.
    header = page.get_by_role("banner")
    expect(header.get_by_role("link", name="Agent settings")).to_have_count(0)
    header.get_by_role("button", name="Conversation actions").click(timeout=30_000)
    page.get_by_role("menuitem", name="Agent settings").click()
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


def _screenshot(page: Page, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


@pytest.mark.parametrize(
    ("viewport", "phone"),
    [({"width": 1280, "height": 900}, False), ({"width": 390, "height": 844}, True)],
    ids=["desktop", "phone"],
)
def test_a_fresh_agents_settings_keep_people_short_and_move_the_rest_down(
    page: Page, seeded_session: tuple[str, str], viewport: dict[str, int], phone: bool
) -> None:
    """Owner alone under People, Transfer in Manage, and the harness under Advanced."""
    base_url, _ = seeded_session
    page.set_viewport_size(viewport)
    created = httpx.post(
        f"{base_url}/v1/omni-agents",
        json={"name": f"Prune agent {uuid.uuid4().hex[:6]}"},
        timeout=10.0,
    )
    created.raise_for_status()
    agent = created.json()

    page.goto(f"{base_url}/agents/{agent['id']}")
    people = page.get_by_test_id("agent-settings-people")
    expect(people.get_by_text("Owner", exact=True)).to_be_visible(timeout=30_000)
    expect(people).not_to_contain_text("Runs as")
    expect(people).not_to_contain_text("Transfer")

    manage = page.get_by_test_id("agent-settings-manage")
    transfer = manage.get_by_role("button", name="Transfer…")
    expect(transfer).to_be_visible()
    expect(manage.get_by_role("button", name="Delete agent…")).to_be_visible()
    box = transfer.bounding_box()
    assert box is not None
    if phone:
        assert box["height"] >= 44, box

    expect(page.get_by_role("heading", name="Workers", exact=True)).to_have_count(0)
    advanced = page.get_by_test_id("agent-settings-advanced")
    expect(advanced.get_by_role("heading", name="Advanced")).to_be_visible()
    expect(advanced).to_contain_text("Default harness for new workers")
    # On a phone every control is a 44px tap target; desktop keeps its compact rows.
    controls = page.locator(".agent-settings-touch").evaluate(
        """root => [...root.querySelectorAll('button, a[href], input:not([type="hidden"])')]
            .filter(el => el.getClientRects().length && !el.closest('p, [data-streamdown]'))
            .map(el => [el.textContent.trim() || el.tagName, el.getBoundingClientRect().height])"""
    )
    assert len(controls) >= 6, controls
    short = [c for c in controls if c[1] < 44]
    if phone:
        assert short == [], short
    else:
        assert short, controls
    shot = f"agent-settings-{'phone' if phone else 'desktop'}"
    _screenshot(page, f"{shot}-top")
    manage.scroll_into_view_if_needed()
    _screenshot(page, f"{shot}-bottom")


@pytest.mark.parametrize(
    ("viewport", "phone"),
    [({"width": 1280, "height": 800}, False), ({"width": 390, "height": 844}, True)],
    ids=["desktop", "phone"],
)
def test_agent_settings_show_its_model_effort_and_host(
    page: Page, seeded_session: tuple[str, str], viewport: dict[str, int], phone: bool
) -> None:
    """The Model group names the agent's host and holds its default model and effort, editable."""
    base_url, _ = seeded_session
    page.set_viewport_size(viewport)
    created = httpx.post(
        f"{base_url}/v1/omni-agents",
        json={"name": f"Model agent {uuid.uuid4().hex[:6]}"},
        timeout=10.0,
    )
    created.raise_for_status()
    agent = created.json()

    page.goto(f"{base_url}/agents/{agent['id']}")
    model = page.get_by_test_id("agent-settings-model")
    model_trigger = model.get_by_role("combobox", name="Default model")
    effort_trigger = model.get_by_role("combobox", name="Default effort")
    expect(model_trigger).to_be_visible(timeout=30_000)
    expect(effort_trigger).to_be_visible()
    expect(model.get_by_test_id("agent-settings-host")).to_be_visible()
    if phone:
        for trigger in (model_trigger, effort_trigger):
            box = trigger.bounding_box()
            assert box is not None
            assert box["height"] >= 44, box

    shot = f"agent-settings-model-{'phone' if phone else 'desktop'}"
    _screenshot(page, f"{shot}-closed")

    # Picking the first real model saves it on the agent, and the page keeps it.
    model_trigger.click()
    page.get_by_role("option").nth(1).click()
    expect(model_trigger).not_to_have_text("Default", timeout=30_000)
    saved = httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}", timeout=10.0).json()
    assert saved["model"], saved
    _screenshot(page, f"{shot}-picked")
