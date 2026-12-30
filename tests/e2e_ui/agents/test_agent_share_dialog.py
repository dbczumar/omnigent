"""E2E: sharing an agent from its sidebar row gives a second person Editor access.

The owner opens Share… from the agent's row menu; until the agent's first chat
turns its board on, the dialog asks for that chat first. Then they see that they stay the owner
(and that the agent can act as them), and shares with a second person. That
person then finds the agent under "Shared with me" with Editor access, while the
agent keeps its place in the owner's sidebar and its owner. Real multi-user
server and SPA.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from playwright.sync_api import Browser, Locator, Page, expect

from tests._helpers.browser import user_page
from tests.e2e_ui.collaboration._multi_user_server import (
    ADMIN_EMAIL,
    MultiUserServer,
    spawn_multi_user_server,
)

_OWNER = {"X-Forwarded-Email": ADMIN_EMAIL}
_TEAMMATE_EMAIL = "sam@ui.test"
_TEAMMATE = {"X-Forwarded-Email": _TEAMMATE_EMAIL}
_DESKTOP = {"width": 1280, "height": 800}
_PHONE = {"width": 390, "height": 844}


@pytest.fixture(scope="module")
def multi_user_server(
    built_spa: None,
    mock_llm_server_url: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MultiUserServer]:
    """A non-single-user server with Factory on, so a second person can be shared with."""
    server_tmp = tmp_path_factory.mktemp("e2e_ui_agent_share_multi_user")
    yield from spawn_multi_user_server(
        mock_llm_server_url, server_tmp, extra_server_env={"OMNIGENT_FEATURES": "factory"}
    )


def _agents(server: MultiUserServer, headers: dict[str, str]) -> dict[str, dict[str, Any]]:
    resp = httpx.get(f"{server.base_url}/v1/omni-agents", headers=headers, timeout=30.0)
    resp.raise_for_status()
    return {agent["id"]: agent for agent in resp.json()["data"]}


def _place(agent: dict[str, Any]) -> dict[str, Any]:
    """Where the agent sits in its owner's nav, and who owns it."""
    keys = ("owner", "parent_id", "created_by", "promoted", "access", "shared")
    return {key: agent[key] for key in keys}


def test_share_from_row_menu_gives_editor_access_and_moves_nothing(
    browser: Browser, multi_user_server: MultiUserServer
) -> None:
    server = multi_user_server
    name = f"Shared agent {uuid.uuid4().hex[:6]}"
    created = httpx.post(
        f"{server.base_url}/v1/omni-agents",
        json={"name": name, "description": "Answers questions about the release."},
        headers=_OWNER,
        timeout=30.0,
    )
    created.raise_for_status()
    agent_id = created.json()["id"]
    before = _place(_agents(server, _OWNER)[agent_id])
    # The teammate signs in once, so the server knows them.
    httpx.get(f"{server.base_url}/v1/me", headers=_TEAMMATE, timeout=30.0).raise_for_status()
    assert agent_id not in _agents(server, _TEAMMATE)

    with user_page(browser, headers=_OWNER) as page:
        page.goto(server.public_url)
        sidebar = page.get_by_test_id("sidebar-agents")
        row = sidebar.get_by_test_id(f"sidebar-agent-{agent_id}")
        expect(row).to_contain_text(name, timeout=30_000)
        dialog = page.get_by_role("dialog", name=f"Share {name}")

        def open_share() -> None:
            row.hover()
            page.get_by_test_id(f"sidebar-agent-{agent_id}-menu").click()
            page.get_by_test_id(f"sidebar-agent-{agent_id}-share").click()
            expect(dialog).to_be_visible()

        # Shares live on the agent's board, which its first chat turns on.
        open_share()
        expect(dialog.get_by_role("status")).to_have_text(
            f"Open a chat with {name} first. You can share it once it has started."
        )
        expect(dialog.get_by_role("button", name="Share", exact=True)).to_have_count(0)
        dialog.get_by_role("button", name="Close").click()
        expect(dialog).to_be_hidden()
        with page.expect_response(
            lambda resp: (
                resp.url.endswith(f"/v1/omni-agents/{agent_id}/thread")
                and resp.request.method == "GET"
            )
        ) as opened:
            row.click()
        assert opened.value.ok

        # Once started, the agent shares through its project's share form.
        open_share()
        expect(dialog.get_by_text("Open a chat with")).to_have_count(0)
        expect(dialog.get_by_test_id("factory-share-warning")).to_have_text(
            "They'll be able to act as you."
        )
        dialog.get_by_role("combobox", name="Email").fill(_TEAMMATE_EMAIL)
        dialog.get_by_role("combobox", name="Level for the new share").click()
        editor = page.get_by_role("option", name="Editor")
        expect(editor).to_have_attribute("aria-selected", "true")
        # Choosing it closes the menu; Escape could close the whole form instead.
        editor.click()
        expect(editor).to_be_hidden()
        dialog.get_by_role("button", name="Share", exact=True).click()
        expect(dialog.get_by_role("list", name="People with access")).to_contain_text(
            _TEAMMATE_EMAIL, timeout=30_000
        )
        expect(dialog.get_by_label(f"Level for {_TEAMMATE_EMAIL}")).to_have_text("Editor")
        dialog.get_by_role("button", name="Close").click()
        expect(dialog).to_be_hidden()

        # It stays in the owner's own list.
        expect(row).to_be_visible()

    assert _place(_agents(server, _OWNER)[agent_id]) == before

    shared = _agents(server, _TEAMMATE)[agent_id]
    assert shared["access"] == "editor"
    assert shared["shared"] is True
    assert shared["owner"] == before["owner"]

    with user_page(browser, headers=_TEAMMATE) as page:
        page.goto(server.public_url)
        shared_section = page.get_by_test_id("sidebar-agents-shared")
        expect(shared_section).to_contain_text("Shared with me", timeout=30_000)
        expect(shared_section.get_by_test_id(f"sidebar-agent-{agent_id}")).to_contain_text(name)


def _screenshot(page: Page, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


def _height(control: Locator) -> float:
    box = control.bounding_box()
    assert box is not None, control
    return box["height"]


def test_share_form_speaks_of_the_agent_on_desktop_and_phone(
    browser: Browser, multi_user_server: MultiUserServer
) -> None:
    """The form names the agent, not its board, labels Email, and fits a phone at 44px."""
    server = multi_user_server
    name = f"Share copy agent {uuid.uuid4().hex[:6]}"
    created = httpx.post(
        f"{server.base_url}/v1/omni-agents",
        json={"name": name},
        headers=_OWNER,
        timeout=30.0,
    )
    created.raise_for_status()
    agent_id = created.json()["id"]
    # Shares live on the agent's board, which its owner turns on.
    httpx.post(
        f"{server.base_url}/v1/omni-agents/{agent_id}/activate", headers=_OWNER, timeout=30.0
    ).raise_for_status()

    with user_page(browser, headers=_OWNER, viewport=_DESKTOP) as page:
        page.goto(server.public_url)
        row = page.get_by_test_id("sidebar-agents").get_by_test_id(f"sidebar-agent-{agent_id}")
        expect(row).to_contain_text(name, timeout=30_000)
        row.hover()
        page.get_by_test_id(f"sidebar-agent-{agent_id}-menu").click()
        page.get_by_test_id(f"sidebar-agent-{agent_id}-share").click()
        desktop = page.get_by_role("dialog", name=f"Share {name}")
        expect(desktop).to_be_visible()
        expect(desktop).not_to_contain_text(re.compile(r"board|ticket", re.IGNORECASE))
        expect(desktop.get_by_text("Editors can chat with it and hand it work.")).to_be_visible()
        expect(desktop.get_by_role("combobox", name="Email", exact=True)).to_be_visible()
        expect(desktop.get_by_test_id("factory-share-warning")).to_have_text(
            "They'll be able to act as you."
        )
        _screenshot(page, "agent-share-form-desktop")

    with user_page(browser, headers=_OWNER, viewport=_PHONE) as page:
        page.goto(f"{server.public_url}/agents/{agent_id}")
        page.get_by_test_id("agent-settings-share").click(timeout=30_000)
        phone = page.get_by_role("dialog", name=f"Share {name}")
        expect(phone).to_be_visible()
        expect(phone).not_to_contain_text(re.compile(r"board|ticket", re.IGNORECASE))
        email = phone.get_by_role("combobox", name="Email", exact=True)
        expect(email).to_be_visible()
        # The dialog zooms in; measure once that scale settles.
        phone.evaluate("el => Promise.all(el.getAnimations().map((a) => a.finished))")
        for control in (
            email,
            phone.get_by_role("combobox", name="Level for the new share"),
            phone.get_by_role("button", name="Share", exact=True),
        ):
            assert _height(control) >= 44, control
        _screenshot(page, "agent-share-form-phone")
