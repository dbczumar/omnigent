"""A deleted agent's name is free to reuse; a live one's is refused in agent words."""

from __future__ import annotations

import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

DESKTOP = {"width": 1500, "height": 900}


def _create_agent(live_server: str, name: str) -> str:
    response = httpx.post(f"{live_server}/v1/omni-agents", json={"name": name}, timeout=20)
    response.raise_for_status()
    return str(response.json()["id"])


def _submit_new_agent(page: Page, live_server: str, name: str) -> None:
    page.set_viewport_size(DESKTOP)
    page.goto(f"{live_server}/inbox")
    page.get_by_test_id("sidebar-agents-new").click()
    dialog = page.get_by_role("dialog", name="New agent")
    dialog.get_by_label("Name").fill(name)
    dialog.get_by_role("button", name="Create", exact=True).click()


@pytest.mark.sidebar_product_default
def test_a_deleted_agents_name_can_be_used_for_a_new_agent(page: Page, live_server: str) -> None:
    name = f"Release desk {uuid.uuid4().hex[:6]}"
    old_id = _create_agent(live_server, name)
    httpx.delete(f"{live_server}/v1/omni-agents/{old_id}", timeout=20).raise_for_status()

    _submit_new_agent(page, live_server, name)

    expect(page.get_by_role("dialog", name="New agent")).to_be_hidden()
    agents = httpx.get(f"{live_server}/v1/omni-agents", timeout=20).json()["data"]
    new = next(agent for agent in agents if agent["name"] == name)
    assert new["id"] != old_id
    expect(page.get_by_test_id(f"sidebar-agent-{new['id']}")).to_contain_text(name)
    # The deleted one keeps its name in Recently deleted and can still come back.
    deleted = page.get_by_test_id("sidebar-agents-deleted")
    deleted.get_by_role("button", name="Recently deleted").click()
    expect(deleted).to_contain_text(name)
    deleted.get_by_test_id(f"sidebar-agent-{old_id}-restore").click()
    expect(page.get_by_test_id(f"sidebar-agent-{old_id}")).to_contain_text(f"{name} (restored)")


@pytest.mark.sidebar_product_default
def test_a_live_agents_name_is_refused_in_agent_words(page: Page, live_server: str) -> None:
    name = f"Docs desk {uuid.uuid4().hex[:6]}"
    _create_agent(live_server, name)

    _submit_new_agent(page, live_server, name)

    dialog = page.get_by_role("dialog", name="New agent")
    expect(dialog).to_contain_text(f"You already have an agent named '{name}'")
    expect(dialog).not_to_contain_text("project")
