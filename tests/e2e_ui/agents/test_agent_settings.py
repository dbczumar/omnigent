"""E2E: renaming an agent on its Settings page reaches its chat header and the Agents list.

The agent's thread chat's actions menu links to ``/agents/<id>``; a saved rename must show
in the page title, then in the thread's breadcrumb and the sidebar row once the
person goes back to chat. Real server and SPA.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.host import isolated_host
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _build_hello_world_bundle

_DESKTOP = {"width": 1280, "height": 800}
_PHONE = {"width": 390, "height": 844}
_CATALOG = [
    {"id": "claude-opus-5-5", "model": "claude-opus-5-5", "displayName": "Claude Opus 5.5"},
    {"id": "claude-sonnet-5", "model": "claude-sonnet-5", "displayName": "Claude Sonnet 5"},
]


def test_rename_on_settings_page_shows_in_chat_header_and_agents_list(
    page: Page, live_server: str
) -> None:
    base_url = live_server
    tag = uuid.uuid4().hex[:6]
    old_name, new_name = f"Settings agent {tag}", f"Renamed agent {tag}"
    created = httpx.post(
        f"{base_url}/v1/omni-agents",
        json={"name": old_name, "description": "before"},
        timeout=10.0,
    )
    created.raise_for_status()
    agent = created.json()
    thread = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": agent["project_id"], "labels": {"omni_agent_thread": agent["id"]}},
        timeout=30.0,
    )
    thread.raise_for_status()
    thread_id = str(thread.json()["session_id"])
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
    httpx.delete(f"{base_url}/v1/sessions/{thread_id}", timeout=10.0)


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
    """Owner alone under People, Transfer in Manage, and the harness in the Model group."""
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
    # The harness sits with the model and effort, so no Advanced section is left.
    expect(page.get_by_test_id("agent-settings-advanced")).to_have_count(0)
    expect(page.get_by_test_id("agent-settings-model")).to_contain_text(
        "Default harness for new workers"
    )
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
    """The Model group holds the default model, effort and harness, editable, then the host."""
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
    # Read-only where the board's harness route is off, as on this server.
    expect(model).to_contain_text("Default harness for new workers")
    expect(model.get_by_test_id("agent-settings-host")).to_have_text("Not set")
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


@pytest.fixture
def online_host(live_server: str, mock_llm_server_url: str, tmp_path: Path) -> Iterator[str]:
    """A real ``omnigent host`` daemon on the mock LLM; yields its host id once online."""
    with (
        httpx.Client(base_url=live_server) as client,
        isolated_host(
            tmp_path / "host",
            live_server,
            env={"OPENAI_BASE_URL": f"{mock_llm_server_url}/v1", "OPENAI_API_KEY": "mock-key"},
        ) as host,
    ):
        host.wait_online(client, timeout=90, poll_interval=1)
        yield host.host_id


@pytest.mark.timeout(600)
def test_agent_settings_show_the_chats_host_and_what_default_resolves_to(
    page: Page,
    live_server: str,
    online_host: str,
    tmp_path: Path,
) -> None:
    """An agent whose board saves no host still shows the host its chat runs on.

    The pickers name what Default resolves to on that host, the same pick the
    server makes for a new chat.
    """
    base_url = live_server
    host_id = online_host
    created = httpx.post(
        f"{base_url}/v1/omni-agents",
        json={"name": f"Host agent {uuid.uuid4().hex[:6]}"},
        timeout=10.0,
    )
    created.raise_for_status()
    agent = created.json()
    assert not agent.get("host_id"), agent
    response = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={
            "host_id": host_id,
            "workspace": str(tmp_path),
            "title": "Agent chat",
            "project_id": agent["project_id"],
            "labels": {"omni_agent_thread": agent["id"]},
        },
        timeout=30.0,
    )
    assert response.is_success, response.text
    chat_id = response.json()["session_id"]
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": chat_id},
        timeout=10.0,
    ).raise_for_status()
    # The rig's host has no Claude Code to list models, so the host's catalog and the
    # server's pick from it are answered in the browser.
    page.route(
        re.compile(r".*/harnesses/[^/]+/model-options$"),
        lambda route: route.fulfill(json={"status": "ok", "models": _CATALOG}),
    )
    page.route(
        re.compile(r".*/harnesses/[^/]+/agent-defaults\?.*"),
        lambda route: route.fulfill(json={"model": "claude-opus-5-5", "effort": "medium"}),
    )
    host_name = next(
        host["name"]
        for host in httpx.get(f"{base_url}/v1/hosts", timeout=10.0).json()["hosts"]
        if host["host_id"] == host_id
    )

    for viewport, label in ((_DESKTOP, "desktop"), (_PHONE, "phone")):
        page.set_viewport_size(viewport)
        page.goto(f"{base_url}/agents/{agent['id']}")
        model = page.get_by_test_id("agent-settings-model")
        host = model.get_by_test_id("agent-settings-host")
        expect(host).to_contain_text(host_name, timeout=30_000)
        expect(host.get_by_test_id("agent-settings-host-status")).to_have_attribute(
            "data-status", "online"
        )
        expect(host.get_by_test_id("agent-settings-host-icon")).to_be_visible()
        expect(model.get_by_role("combobox", name="Default model")).to_have_text(
            "Default · Claude Opus 5.5", timeout=30_000
        )
        expect(model.get_by_role("combobox", name="Default effort")).to_have_text(
            "Default · Medium"
        )
        expect(model.get_by_test_id("agent-settings-model-helper")).to_have_text(
            "Running chats keep their model. Workers use any online host."
        )
        model.scroll_into_view_if_needed()
        _screenshot(page, f"agent-settings-model-host-{label}")
