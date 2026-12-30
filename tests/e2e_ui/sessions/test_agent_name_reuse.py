"""An archived or deleted agent's name is free to reuse; a live one's is refused in agent words."""

from __future__ import annotations

import uuid

import httpx
from playwright.sync_api import Page, expect

DESKTOP = {"width": 1500, "height": 900}


def _create_agent(live_server: str, name: str) -> httpx.Response:
    return httpx.post(f"{live_server}/v1/omni-agents", json={"name": name}, timeout=20)


def test_an_archived_agents_name_can_be_used_for_a_new_agent(page: Page, live_server: str) -> None:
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
    # The archived one keeps its name in Settings › Archived › Agents and can still come back.
    page.goto(f"{live_server}/settings/archived?tab=agents")
    row = page.get_by_test_id("archived-agent-row").filter(has_text=name)
    row.hover()
    row.get_by_test_id("unarchive-agent").click()
    expect(page.get_by_test_id(f"sidebar-agent-{old_id}")).to_contain_text(f"{name} (restored)")


def test_a_deleted_agents_name_can_be_used_again(page: Page, live_server: str) -> None:
    name = f"Triage desk {uuid.uuid4().hex[:6]}"
    created = _create_agent(live_server, name)
    created.raise_for_status()
    old_id = str(created.json()["id"])

    page.set_viewport_size(DESKTOP)
    page.goto(f"{live_server}/inbox")
    page.get_by_test_id(f"sidebar-agent-{old_id}").hover()
    page.get_by_test_id(f"sidebar-agent-{old_id}-menu").click()
    page.get_by_test_id(f"sidebar-agent-{old_id}-delete").click()
    expect(page.get_by_test_id("delete-agent-summary")).to_contain_text("This cannot be undone.")
    page.get_by_test_id("delete-agent-confirm").click()
    expect(page.get_by_test_id(f"sidebar-agent-{old_id}")).to_have_count(0)

    # Deleted, not archived: it isn't listed among archived agents. Other tests on this shared
    # server may leave archived agents of their own, so wait for the list, whichever form it takes.
    page.goto(f"{live_server}/settings/archived?tab=agents")
    expect(
        page.get_by_test_id("archived-agents").or_(page.get_by_text("No archived agents."))
    ).to_be_visible()
    expect(page.get_by_test_id("archived-agent-row").filter(has_text=name)).to_have_count(0)
    # The list reads as empty when its fetch fails too, so ask the server directly as well.
    deleted = httpx.get(f"{live_server}/v1/omni-agents/deleted", timeout=20)
    deleted.raise_for_status()
    assert old_id not in {str(agent["id"]) for agent in deleted.json()["data"]}
    again = _create_agent(live_server, name)
    again.raise_for_status()
    assert str(again.json()["id"]) != old_id


def test_a_live_agents_name_is_refused(live_server: str) -> None:
    name = f"Docs desk {uuid.uuid4().hex[:6]}"
    _create_agent(live_server, name).raise_for_status()

    duplicate = _create_agent(live_server, name)

    assert duplicate.status_code >= 400
    assert f"You already have an agent named '{name}'" in duplicate.text
