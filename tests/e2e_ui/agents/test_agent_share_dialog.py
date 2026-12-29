"""E2E: sharing an agent from its sidebar row gives a second person Editor access.

The owner opens Share… from the agent's row menu; until the agent's first chat
turns its board on, the dialog asks for that chat first. Then they see that they stay the owner
(and that the agent can act as them), and shares with a second person. That
person then finds the agent under "Shared with me" with Editor access, while the
agent keeps its place in the owner's sidebar and its owner. Real multi-user
server and SPA.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from playwright.sync_api import Browser, expect

from tests._helpers.browser import user_page
from tests.e2e_ui.collaboration._multi_user_server import (
    ADMIN_EMAIL,
    MultiUserServer,
    spawn_multi_user_server,
)

_OWNER = {"X-Forwarded-Email": ADMIN_EMAIL}
_TEAMMATE_EMAIL = "sam@ui.test"
_TEAMMATE = {"X-Forwarded-Email": _TEAMMATE_EMAIL}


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
        expect(dialog.get_by_test_id("agent-share-not-started")).to_be_visible()
        expect(dialog.get_by_test_id("agent-share-submit")).to_be_disabled()
        dialog.get_by_role("button", name="Done").click()
        expect(dialog).to_be_hidden()
        with page.expect_response(
            lambda resp: (
                resp.url.endswith(f"/v1/omni-agents/{agent_id}/thread")
                and resp.request.method == "GET"
            )
        ) as opened:
            row.click()
        assert opened.value.ok

        open_share()
        expect(dialog.get_by_test_id("agent-share-not-started")).to_have_count(0)
        expect(dialog.get_by_test_id("agent-share-with-team")).to_be_disabled()
        expect(dialog).to_contain_text("Teams aren't set up yet")
        expect(dialog.get_by_test_id("agent-share-acts-as-you")).to_contain_text(
            "They'll be able to act as you."
        )
        dialog.get_by_label("Person").fill(_TEAMMATE_EMAIL)
        dialog.get_by_test_id("agent-share-submit").click()
        expect(dialog.get_by_test_id("agent-share-done")).to_have_text(
            f"Shared with {_TEAMMATE_EMAIL} as Editor."
        )
        dialog.get_by_role("button", name="Done").click()
        expect(dialog).to_be_hidden()

        # It stays in the owner's own list, not under "Shared with me".
        expect(row).to_be_visible()
        expect(page.get_by_test_id("sidebar-agents-shared")).to_have_count(0)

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
