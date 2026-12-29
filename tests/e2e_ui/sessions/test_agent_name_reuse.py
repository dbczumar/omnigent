"""A deleted agent's name is free to reuse; a live one's is refused in agent words."""

from __future__ import annotations

import uuid

import httpx
from playwright.sync_api import Page, expect

DESKTOP = {"width": 1500, "height": 900}


def _create_agent(live_server: str, name: str) -> httpx.Response:
    return httpx.post(f"{live_server}/v1/omni-agents", json={"name": name}, timeout=20)


def test_a_deleted_agents_name_can_be_used_for_a_new_agent(page: Page, live_server: str) -> None:
    name = f"Release desk {uuid.uuid4().hex[:6]}"
    created = _create_agent(live_server, name)
    created.raise_for_status()
    old_id = str(created.json()["id"])
    httpx.delete(f"{live_server}/v1/omni-agents/{old_id}", timeout=20).raise_for_status()

    new = _create_agent(live_server, name)
    new.raise_for_status()
    new_id = str(new.json()["id"])
    assert new_id != old_id

    page.set_viewport_size(DESKTOP)
    page.goto(f"{live_server}/inbox")
    expect(page.get_by_test_id(f"sidebar-agent-{new_id}")).to_contain_text(name)
    # The deleted one keeps its name in Recently deleted and can still come back.
    deleted = page.get_by_test_id("sidebar-agents-deleted")
    deleted.get_by_role("button", name="Recently deleted").click()
    expect(deleted).to_contain_text(name)
    deleted.get_by_test_id(f"sidebar-agent-{old_id}-restore").click()
    expect(page.get_by_test_id(f"sidebar-agent-{old_id}")).to_contain_text(f"{name} (restored)")


def test_a_live_agents_name_is_refused(live_server: str) -> None:
    name = f"Docs desk {uuid.uuid4().hex[:6]}"
    _create_agent(live_server, name).raise_for_status()

    duplicate = _create_agent(live_server, name)

    assert duplicate.status_code >= 400
    assert f"You already have an agent named '{name}'" in duplicate.text
