"""An agent's chat shows its watching automations in a tray above the composer.

Real server, built web app. The agent's chat is a session made its thread, and an
automation filed under the agent that watches an outside service has a chip in the tray,
on desktop and on a phone. Running tasks and just-filed tasks come from worker sessions
and automation runs, which need a live runner, so this test covers the watch chip only.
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

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1440, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
_GMAIL_TEMPLATE = {
    "source": "gmail",
    "event": "received",
    "scope": "INBOX",
    "scope_operator": "in",
    "conditions": [{"field": "from", "operator": "contains", "value": "example.com"}],
    "instructions": "Read the email and draft a reply.",
}


@pytest.fixture(scope="module")
def tray_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with agents and project boards on; yields its URL."""
    root: Path = tmp_path_factory.mktemp("agent_activity_tray_server")
    config_path = root / "server.yaml"
    config_path.write_text("scheduled_task_scheduler:\n  poll_seconds: 1\n")
    with isolated_local_server(
        root,
        env={
            "OMNIGENT_CONFIG": str(config_path),
            "OMNIGENT_FEATURES": "factory,project_kanban,automations,automations_v2",
            "OMNIGENT_WEB_UI_DIST": str(_BUILD_OUTPUT),
            "PYTHONPATH": server_pythonpath(_REPO_ROOT),
        },
        executable=server_executable(),
        cwd=compat_server_cwd(),
        health_timeout=180.0,
    ) as base_url:
        yield base_url


def _agent_thread(base_url: str, agent_id: str, project_id: str) -> str:
    """A session made the agent's thread, as opening its chat does."""
    # The server keeps the thread label only on a create in the agent's own project.
    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": project_id, "labels": {"omni_agent_thread": agent_id}},
        timeout=30.0,
    )
    created.raise_for_status()
    session_id = str(created.json()["session_id"])
    labels = httpx.get(f"{base_url}/v1/sessions/{session_id}", timeout=20.0).json().get("labels")
    assert (labels or {}).get("omni_agent_thread") == agent_id, labels
    return session_id


def _seed_agent_with_watch(base_url: str) -> tuple[str, str, str]:
    """An agent with a Gmail watch filed under it; returns (session id, watch name, project id)."""
    suffix = uuid.uuid4().hex[:6]
    agent = httpx.post(
        f"{base_url}/v1/omni-agents",
        json={"name": f"Mailer {suffix}", "description": "x"},
        timeout=20.0,
    ).json()
    project_id = str(agent["project_id"])
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}/thread", timeout=20.0).raise_for_status()
    watch_name = f"Inbound mail {suffix}"
    # The watch runs as a registered agent and is filed under the Omni agent's board.
    runner = httpx.get(f"{base_url}/v1/agents", timeout=20.0).json()["data"][0]["id"]
    httpx.post(
        f"{base_url}/v1/scheduled-tasks",
        json={
            "name": watch_name,
            "agent_id": runner,
            "omni_agent_id": project_id,
            "trigger_template": _GMAIL_TEMPLATE,
            "timezone": "UTC",
        },
        timeout=20.0,
    ).raise_for_status()
    return _agent_thread(base_url, str(agent["id"]), project_id), watch_name, project_id


@_DESKTOP
@pytest.mark.timeout(300)
def test_agent_chat_tray_shows_the_automation_watching_for_it(
    page: Page, tray_server: str
) -> None:
    session_id, watch_name, _project_id = _seed_agent_with_watch(tray_server)

    page.goto(f"{tray_server}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    chip = tray.get_by_test_id("agent-activity-watch").filter(has_text=watch_name)
    expect(chip).to_be_visible(timeout=60_000)
    # The chip leads with the source's icon, which is an SVG with no text.
    expect(chip.locator("svg").first).to_be_visible()
    # The tray is its own row on the page, above the workspace bar and outside the composer card.
    expect(tray).to_have_class(re.compile(r"flex-nowrap"))
    expect(tray).to_have_class(re.compile(r"justify-end"))
    card = page.locator("[data-composer-card]")
    assert card.locator('[data-testid="agent-activity-tray"]').count() == 0
    tray_box = tray.bounding_box()
    bar_box = page.get_by_test_id("composer-workspace-controls").bounding_box()
    card_box = card.bounding_box()
    assert tray_box and bar_box and card_box
    assert tray_box["y"] + tray_box["height"] <= bar_box["y"] + 1, (tray_box, bar_box)
    assert tray_box["y"] + tray_box["height"] <= card_box["y"] + 1, (tray_box, card_box)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-desktop.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_agent_chat_tray_fits_one_line(page: Page, tray_server: str) -> None:
    session_id, watch_name, _project_id = _seed_agent_with_watch(tray_server)

    page.goto(f"{tray_server}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    expect(tray.get_by_test_id("agent-activity-watch").filter(has_text=watch_name)).to_be_visible(
        timeout=60_000
    )
    card = page.locator("[data-composer-card]")
    assert card.locator('[data-testid="agent-activity-tray"]').count() == 0
    box = tray.bounding_box()
    assert box is not None
    card_box = card.bounding_box()
    assert card_box is not None
    assert box["y"] + box["height"] <= card_box["y"] + 1, (box, card_box)
    # One line: the row is no taller than a chip plus the tray's own padding, so nothing wraps.
    chip_box = tray.get_by_test_id("agent-activity-watch").first.bounding_box()
    assert chip_box is not None
    assert box["height"] <= chip_box["height"] + 16, (box, chip_box)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-phone.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_tray_chips_share_the_row_instead_of_spilling_off_screen(
    page: Page, tray_server: str
) -> None:
    session_id, _first_name, project_id = _seed_agent_with_watch(tray_server)
    runner = httpx.get(f"{tray_server}/v1/agents", timeout=20.0).json()["data"][0]["id"]
    second_name = f"Escalations from the on-call pager rotation {uuid.uuid4().hex[:6]}"
    httpx.post(
        f"{tray_server}/v1/scheduled-tasks",
        json={
            "name": second_name,
            "agent_id": runner,
            "omni_agent_id": project_id,
            "trigger_template": _GMAIL_TEMPLATE,
            "timezone": "UTC",
        },
        timeout=20.0,
    ).raise_for_status()

    page.goto(f"{tray_server}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    chips = tray.get_by_test_id("agent-activity-watch")
    expect(chips).to_have_count(2, timeout=60_000)
    tray_box = tray.bounding_box()
    assert tray_box is not None
    for index in range(2):
        chip_box = chips.nth(index).bounding_box()
        assert chip_box is not None
        # Each chip, icon included, sits wholly inside the row.
        assert chip_box["x"] >= tray_box["x"] - 1, (chip_box, tray_box)
        assert chip_box["x"] + chip_box["width"] <= tray_box["x"] + tray_box["width"] + 1
        expect(chips.nth(index).locator("svg").first).to_be_in_viewport()
