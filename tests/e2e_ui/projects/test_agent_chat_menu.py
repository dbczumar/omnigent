"""An agent chat's header keeps only what an agent chat uses; a plain session keeps its own.

Real server, built web app. Omni's thread offers no session Share (Omni can't be shared),
shows its scope line in full, and its "…" menu drops the session tools its right panel
dropped, on desktop and on a phone. A plain session keeps its menu and its phone
menu's workspace entries; its desktop menu leaves Share to the header's button.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1500, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
#: Entries a session's menu lists that an agent chat doesn't use.
_SESSION_TOOLS = (
    "Files",
    "Changes",
    "Pull Requests",
    "Plan",
    "Side chats",
    "Shells",
    "Share",
    "Fork",
    "Export",
    "Pin",
    "Mark as unread",
    "Move session",
    "Add to project",
    "Add nested agent",
)


@pytest.fixture(scope="module")
def agent_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with agents on; yields its URL."""
    root: Path = tmp_path_factory.mktemp("agent_chat_menu_server")
    with isolated_local_server(
        root,
        env={
            "OMNIGENT_FEATURES": "factory,project_kanban",
            "OMNIGENT_WEB_UI_DIST": str(_BUILD_OUTPUT),
            "PYTHONPATH": server_pythonpath(_REPO_ROOT),
        },
        executable=server_executable(),
        cwd=compat_server_cwd(),
        health_timeout=180.0,
    ) as base_url:
        yield base_url


def _session(base_url: str) -> str:
    created = post_session_bundle(
        httpx.post, f"{base_url}/v1/sessions", _build_hello_world_bundle(), timeout=30.0
    )
    created.raise_for_status()
    return str(created.json()["session_id"])


def _omni_thread(base_url: str) -> str:
    """Omni's thread, as opening Omni's chat makes it.

    The server keeps one thread per person and agent: a later claim returns the existing
    thread and archives the chat it was given. The module shares one server, so the
    thread is whichever chat the claim reports, not the one this call created.
    """
    agents = httpx.get(f"{base_url}/v1/omni-agents", timeout=20.0).json()["data"]
    omni = next(agent for agent in agents if agent.get("builtin") == "omni")
    thread_id = _session(base_url)
    httpx.patch(
        f"{base_url}/v1/sessions/{thread_id}",
        json={"project_id": omni["project_id"], "labels": {"omni_agent_thread": omni["id"]}},
        timeout=20.0,
    ).raise_for_status()
    claim = httpx.put(
        f"{base_url}/v1/omni-agents/{omni['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    )
    claim.raise_for_status()
    return str(claim.json()["conversation_id"])


def _created_agent_thread(base_url: str, name: str) -> str:
    """A person's chat with an agent they made, titled the way the server titles a chat."""
    agent = httpx.post(f"{base_url}/v1/omni-agents", json={"name": name}, timeout=20.0)
    agent.raise_for_status()
    created = agent.json()
    thread_id = _session(base_url)
    httpx.patch(
        f"{base_url}/v1/sessions/{thread_id}",
        json={
            "project_id": created["project_id"],
            "title": f"Greeting for {name}",
            "labels": {"omni_agent_thread": created["id"]},
        },
        timeout=20.0,
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/omni-agents/{created['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()
    return thread_id


def _menu_items(page: Page) -> list[str]:
    page.get_by_test_id("header-conversation-actions").click()
    menu = page.get_by_role("menu")
    # Every chat's menu ends in Delete; an agent chat has no Rename.
    expect(menu.get_by_role("menuitem", name="Delete", exact=True)).to_be_visible()
    return [text.strip() for text in menu.get_by_role("menuitem").all_inner_texts()]


def _show_chat_on_phone(page: Page) -> None:
    """A phone can open on the sidebar; close it to reach the chat's header."""
    close = page.get_by_role("button", name="Close sidebar")
    trigger = page.get_by_test_id("header-conversation-actions")
    expect(close.or_(trigger).first).to_be_visible(timeout=60_000)
    if close.is_visible():
        close.click()
    expect(trigger).to_be_visible(timeout=30_000)


def _shot(page: Page, name: str) -> None:
    if shots := os.environ.get("AGENT_CHAT_MENU_SCREENSHOT_DIR"):
        # Let the open menu finish fading in.
        page.wait_for_function(
            """() => {
                const menu = document.querySelector('[role="menu"]');
                return menu !== null && getComputedStyle(menu).opacity === "1";
            }"""
        )
        page.screenshot(path=str(Path(shots) / name))


def _assert_no_session_tools(items: list[str]) -> None:
    for name in _SESSION_TOOLS:
        assert name not in items, items
    assert not any(item.startswith("Agents") for item in items), items


@_DESKTOP
@pytest.mark.timeout(300)
def test_omni_chat_header_has_no_share_and_a_short_menu(page: Page, agent_server: str) -> None:
    page.goto(f"{agent_server}/c/{_omni_thread(agent_server)}")
    title = page.get_by_test_id("agent-chat-title")
    expect(title).to_contain_text("private to you", timeout=60_000)
    expect(page.get_by_role("button", name="Share session")).to_have_count(0)
    # The scope line reads in full rather than being cut off by the header's buttons.
    page.wait_for_function(
        """() => {
            const el = document.querySelector('[data-testid="agent-chat-title"]');
            return el !== null && el.scrollWidth <= el.clientWidth + 1;
        }"""
    )

    items = _menu_items(page)
    _assert_no_session_tools(items)
    assert items[-1] == "Delete" and items[-2] in ("Archive", "Unarchive"), items
    _shot(page, "agent-chat-menu-desktop.png")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_omni_chat_menu_drops_the_session_tools(page: Page, agent_server: str) -> None:
    page.goto(f"{agent_server}/c/{_omni_thread(agent_server)}")
    _show_chat_on_phone(page)
    expect(page.get_by_test_id("mobile-agent-tasks-button")).to_be_visible(timeout=30_000)

    items = _menu_items(page)
    _assert_no_session_tools(items)
    assert items[-1] == "Delete" and items[-2] in ("Archive", "Unarchive"), items
    _shot(page, "agent-chat-menu-phone.png")


@_DESKTOP
@pytest.mark.timeout(300)
def test_plain_session_keeps_its_desktop_menu(page: Page, agent_server: str) -> None:
    page.goto(f"{agent_server}/c/{_session(agent_server)}")

    # Share is the header's button on desktop (this local server shares nothing).
    items = _menu_items(page)
    assert "Share" not in items, items
    for name in ("Pin", "Export", "Rename", "Archive", "Delete"):
        assert name in items, items
    _shot(page, "plain-session-menu-desktop.png")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_plain_session_menu_keeps_its_entries(page: Page, agent_server: str) -> None:
    page.goto(f"{agent_server}/c/{_session(agent_server)}")
    _show_chat_on_phone(page)

    items = _menu_items(page)
    # A phone hides the right panel, so a session's menu still carries its tabs.
    for name in ("Pin", "Export", "Files", "Changes", "Rename", "Archive", "Delete"):
        assert name in items, items
    assert any(item.startswith("Agents") for item in items), items
    _shot(page, "plain-session-menu-phone.png")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_menu_in_a_made_agents_chat_names_the_agent(page: Page, agent_server: str) -> None:
    page.goto(f"{agent_server}/c/{_created_agent_thread(agent_server, 'Alert watcher')}")
    _show_chat_on_phone(page)

    items = _menu_items(page)
    header = page.get_by_role("menu").locator("[data-slot=dropdown-menu-label]").first
    expect(header).to_have_text("Alert watcher")
    assert "Rename" not in items, items
    _shot(page, "made-agent-chat-menu-phone.png")
