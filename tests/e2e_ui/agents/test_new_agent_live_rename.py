"""A new agent naming itself renames its chat header and nav row live, without a reload.

Real server, built web app, real WebSocket. The agent's naming call goes through the
same tool gateway its harness uses, as its own chat; the model is left out, since a
Claude Code turn can't reach the mock provider on every machine.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Locator, Page, Route, expect

from omnigent.omni_agents.folders import agent_folder
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import (
    _BUILD_OUTPUT,
    _REPO_ROOT,
    _build_hello_world_bundle,
    fetch_with_retry,
)

_DESKTOP = {"width": 1280, "height": 800}
_PHONE = {"width": 390, "height": 844}


@pytest.fixture(scope="module")
def agent_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with agents on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("new_agent_live_rename_server")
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
        yield base_url, f"sqlite:///{root / 'chat.db'}"


def _unnamed_agent_with_thread(base_url: str) -> tuple[dict[str, object], str]:
    """An agent as a person's first message makes it, unnamed, with its chat."""
    created = httpx.post(f"{base_url}/v1/omni-agents", json={}, timeout=20.0)
    created.raise_for_status()
    agent = dict(created.json())
    session = post_session_bundle(
        httpx.post, f"{base_url}/v1/sessions", _build_hello_world_bundle(), timeout=30.0
    )
    session.raise_for_status()
    thread_id = str(session.json()["session_id"])
    httpx.patch(
        f"{base_url}/v1/sessions/{thread_id}",
        json={"project_id": agent["project_id"]},
        timeout=20.0,
    ).raise_for_status()
    # Claiming the thread labels it as the agent's; that label is the server's to set.
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()
    return agent, thread_id


def _introduce(base_url: str, db_uri: str, thread_id: str, name: str, icon: str) -> None:
    """Call the naming tool as the agent's chat does, through its harness's gateway."""
    token = f"runner-{uuid.uuid4().hex}"
    assert SqlAlchemyConversationStore(db_uri).set_runner_id(
        thread_id, token_bound_runner_id(token)
    )
    response = httpx.post(
        f"{base_url}/v1/factory/mcp",
        headers={"X-Omnigent-Session-Id": thread_id, RUNNER_TUNNEL_TOKEN_HEADER: token},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "omni_agent_introduce",
                "arguments": {"name": name, "icon": icon, "description": "Triages alerts."},
            },
        },
        timeout=30.0,
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result


def _avatar(scope: Locator) -> Locator:
    return scope.locator("[data-pixel-avatar]:visible").first


def _avatar_seed(scope: Locator) -> str | None:
    return _avatar(scope).get_attribute("data-pixel-avatar") if _avatar(scope).count() else None


def _screenshot(page: Page, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


@pytest.mark.sidebar_product_default
@pytest.mark.parametrize("viewport", [_DESKTOP, _PHONE], ids=["desktop", "phone"])
def test_naming_itself_updates_the_header_and_nav_without_a_reload(
    page: Page, agent_server: tuple[str, str], viewport: dict[str, int]
) -> None:
    base_url, db_uri = agent_server
    agent, thread_id = _unnamed_agent_with_thread(base_url)
    page.set_viewport_size(viewport)
    page.goto(f"{base_url}/c/{thread_id}")
    header = page.locator(".chat-header")
    expect(header).to_contain_text("New agent", timeout=30_000)
    phone = viewport is _PHONE
    # A phone's nav is a drawer; the header alone shows the agent there.
    row = page.get_by_test_id("sidebar-agents").get_by_test_id(f"sidebar-agent-{agent['id']}")
    if not phone:
        expect(row).to_have_text(re.compile("New agent"))
    expect(_avatar(header)).to_be_visible()
    unnamed_seed = _avatar_seed(header)
    assert unnamed_seed is not None
    _screenshot(page, f"new-agent-before-naming-{'phone' if phone else 'desktop'}")
    page.evaluate("window.__sameLoad = true")

    # Names are unique per owner, and the cases share one server.
    name = f"Alert Triage {'Phone' if phone else 'Desktop'}"
    # Creation already picked an icon; asking for that same one would leave the avatar unchanged.
    icon = "orbit" if agent["icon"] != "orbit" else "pip"
    _introduce(base_url, db_uri, thread_id, name, icon)

    expect(header).to_contain_text(name, timeout=15_000)
    expect(_avatar(header)).to_be_visible()
    assert _avatar_seed(header) not in (None, unnamed_seed)
    if not phone:
        expect(row).to_have_text(re.compile(name))
        expect(_avatar(row)).to_be_visible()
        assert _avatar_seed(row) == _avatar_seed(header)
    assert page.evaluate("window.__sameLoad") is True
    _screenshot(page, f"new-agent-after-naming-{'phone' if phone else 'desktop'}")


@pytest.mark.sidebar_product_default
@pytest.mark.parametrize("viewport", [_DESKTOP, _PHONE], ids=["desktop", "phone"])
def test_the_agents_folder_shows_its_name_after_it_names_itself(
    page: Page, agent_server: tuple[str, str], viewport: dict[str, int]
) -> None:
    """The folder is made under the placeholder name and keeps it; what a person sees doesn't."""
    base_url, db_uri = agent_server
    agent, thread_id = _unnamed_agent_with_thread(base_url)
    folder = agent_folder("New agent", str(agent["project_id"]))
    # The agent's folder as a host made it: the session snapshot names its absolute path.
    workspace = "/home/me/" + folder.removeprefix("~/")
    folder_name = workspace.rsplit("/", 1)[-1]
    assert folder_name.startswith("new-agent-")

    def session_details(route: Route) -> None:
        response = fetch_with_retry(route)
        route.fulfill(response=response, json={**response.json(), "workspace": workspace})

    page.route(re.compile(rf"/v1/sessions/{thread_id}(?:\?.*)?$"), session_details)
    phone = viewport is _PHONE
    name = f"Release Notes {'Phone' if phone else 'Desktop'}"
    _introduce(base_url, db_uri, thread_id, name, "orbit")
    page.set_viewport_size(viewport)
    page.goto(f"{base_url}/c/{thread_id}")
    expect(page.locator(".chat-header")).to_contain_text(name, timeout=30_000)

    if phone:
        page.get_by_role("button", name=re.compile(r"^(?:Conversation|Session) actions$")).click()
        menu_folder = page.get_by_label(f"Working directory: {workspace}")
        expect(menu_folder).to_have_text(name)
    else:
        chip = page.get_by_test_id("composer-workspace-dir")
        expect(chip).to_have_text(name, timeout=15_000)
        expect(chip).to_have_accessible_name(f"Working directory: {workspace}")
    expect(page.get_by_text(folder_name)).to_have_count(0)
    _screenshot(page, f"agent-folder-name-{'phone' if phone else 'desktop'}")
