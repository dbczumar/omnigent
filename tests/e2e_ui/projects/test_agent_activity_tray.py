"""An agent's chat shows its tasks and its watching automations in a tray above the composer.

Real server, built web app. The agent's chat is a session made its thread. An automation filed
under the agent watches an outside service and has a source chip in the tray; a task that
automation filed, not yet opened, has a task chip beside it. A worker session that runs a task
needs a live runner, so running task chips are covered by the unit tests only.
"""

from __future__ import annotations

import os
import re
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from omnigent.omni_agents.automations import (
    OUTCOME_LABEL_PREFIX,
    TICKET_LABEL_PREFIX,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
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
# The longest watch name a person is likely to give an automation on call.
_LONG_WATCH_NAME = "Omnigent PagerDuty on-call investigator"
# A phone touch target is at least this many CSS pixels on each side.
_TOUCH_MIN_PX = 44


@pytest.fixture(scope="module")
def tray_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with agents and project boards on; yields its URL and database URI."""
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
        yield base_url, f"sqlite:///{root / 'chat.db'}"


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


def _seed_agent_with_watch(base_url: str, watch_name: str | None = None) -> tuple[str, str, str]:
    """An agent with a Gmail watch filed under it.

    Returns (thread session id, project id, watch id). The watch is named ``watch_name``, or a
    unique name when none is given.
    """
    suffix = uuid.uuid4().hex[:6]
    agent = httpx.post(
        f"{base_url}/v1/omni-agents",
        json={"name": f"Mailer {suffix}", "description": "x"},
        timeout=20.0,
    ).json()
    project_id = str(agent["project_id"])
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}/thread", timeout=20.0).raise_for_status()
    # The watch runs as a registered agent and is filed under the Omni agent's board.
    runner = httpx.get(f"{base_url}/v1/agents", timeout=20.0).json()["data"][0]["id"]
    watch = httpx.post(
        f"{base_url}/v1/scheduled-tasks",
        json={
            "name": watch_name or f"Inbound mail {suffix}",
            "agent_id": runner,
            "omni_agent_id": project_id,
            "trigger_template": _GMAIL_TEMPLATE,
            "timezone": "UTC",
        },
        timeout=20.0,
    )
    watch.raise_for_status()
    thread = _agent_thread(base_url, str(agent["id"]), project_id)
    return thread, project_id, str(watch.json()["id"])


def _file_task_by_watch(
    base_url: str, db_uri: str, project_id: str, watch_id: str, title: str
) -> None:
    """A task the watch just filed: a succeeded run whose chat labels carry the new ticket.

    A watch run needs a live runner to file a task itself, so the run row and its labels are
    written as the scheduler would write them after a run that filed the ticket.
    """
    # The board lists its tasks only once its factory is on, and a factory board needs a
    # runtime: a managed one, as a board in the Tasks page gets.
    project = httpx.get(f"{base_url}/v1/projects/{project_id}", timeout=20.0).json()
    config = {**(project.get("config") or {}), "host_type": "managed"}
    httpx.patch(
        f"{base_url}/v1/projects/{project_id}", json={"config": config}, timeout=20.0
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    ticket = httpx.post(
        f"{base_url}/v1/projects/{project_id}/tickets", json={"title": title}, timeout=20.0
    )
    ticket.raise_for_status()
    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": project_id},
        timeout=30.0,
    )
    created.raise_for_status()
    conversation_id = str(created.json()["session_id"])
    run_id = uuid.uuid4().hex
    now = int(time.time())
    SqlAlchemyScheduledTaskStore(db_uri).create_run(
        run_id,
        watch_id,
        "succeeded",
        now,
        conversation_id=conversation_id,
        finished_at=now,
    )
    SqlAlchemyConversationStore(db_uri).set_labels(
        conversation_id,
        {
            OUTCOME_LABEL_PREFIX + run_id: f"Filed: {title}",
            TICKET_LABEL_PREFIX + run_id: str(ticket.json()["id"]),
        },
    )


# Each tap target in the tray with its box in CSS pixels. A task chip's visible width is its
# box clipped to its group, which is what a finger can reach.
_HIT_READOUT_JS = """() => {
  const tray = document.querySelector('[data-testid="agent-activity-tray"]');
  return [...tray.querySelectorAll('[data-hit-kind]')].map((el) => {
    const r = el.getBoundingClientRect();
    const group = el.closest('[data-testid="agent-activity-tasks"]');
    const clip = group ? group.getBoundingClientRect() : r;
    const visibleW = Math.max(0, Math.min(r.right, clip.right) - Math.max(r.left, clip.left));
    return {
      kind: el.dataset.hitKind, label: el.textContent,
      x: r.x, y: r.y, w: r.width, h: r.height, visibleW,
    };
  });
}"""


def _hit_readout(page: Page) -> list[dict[str, object]]:
    """Each tap target in the tray: its kind, its label and its box in CSS pixels."""
    return page.evaluate(_HIT_READOUT_JS)


def _write_readout(page: Page) -> list[dict[str, object]]:
    """Print the tray's tap targets, one line each, and write them out when asked to."""
    readout = _hit_readout(page)
    lines = [
        f"{item['kind']:<8} x={item['x']:.1f} y={item['y']:.1f} "
        f"w={item['w']:.1f} h={item['h']:.1f} visible_w={item['visibleW']:.1f}  {item['label']}"
        for item in readout
    ]
    print("\n".join(lines))
    if path := os.environ.get("AGENT_ACTIVITY_TRAY_HIT_READOUT"):
        Path(path).write_text("\n".join(lines) + "\n")
    return readout


def _check_touch_targets(page: Page) -> None:
    """Every tap target is at least 44px each way and none overlaps its neighbours."""
    readout = _write_readout(page)
    assert readout, "no tap targets in the tray"
    for item in readout:
        assert item["h"] >= _TOUCH_MIN_PX, item
        assert item["w"] >= _TOUCH_MIN_PX, item
    for index, first in enumerate(readout):
        for second in readout[index + 1 :]:
            overlap = (
                first["x"] < second["x"] + second["w"]
                and second["x"] < first["x"] + first["w"]
                and first["y"] < second["y"] + second["h"]
                and second["y"] < first["y"] + first["h"]
            )
            assert not overlap, (first, second)


def _name_fits(chip_locator, name: str) -> bool:
    """The chip's name is laid out whole, not truncated."""
    return bool(
        chip_locator.evaluate(
            """(el, name) => {
              const span = [...el.querySelectorAll('span')].find((n) => n.textContent === name);
              return span !== undefined && span.scrollWidth <= span.clientWidth;
            }""",
            name,
        )
    )


@_DESKTOP
@pytest.mark.timeout(300)
def test_agent_chat_tray_shows_the_automation_watching_for_it(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    watch_name = f"Inbound mail {uuid.uuid4().hex[:6]}"
    session_id, project_id, watch_id = _seed_agent_with_watch(base_url, watch_name)
    _file_task_by_watch(base_url, db_uri, project_id, watch_id, "Triage the overnight alerts")

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    chip = tray.get_by_test_id("agent-activity-watch").filter(has_text=watch_name)
    expect(chip).to_be_visible(timeout=60_000)
    # The chip leads with the source's icon, which is an SVG with no text.
    expect(chip.locator("svg").first).to_be_visible()
    # The tray is its own row on the page, above the workspace bar and outside the composer card.
    expect(tray).to_have_class(re.compile(r"flex-nowrap"))
    expect(tray).to_have_class(re.compile(r"justify-between"))
    card = page.locator("[data-composer-card]")
    assert card.locator('[data-testid="agent-activity-tray"]').count() == 0
    tray_box = tray.bounding_box()
    bar_box = page.get_by_test_id("composer-workspace-controls").bounding_box()
    card_box = card.bounding_box()
    assert tray_box and bar_box and card_box
    assert tray_box["y"] + tray_box["height"] <= bar_box["y"] + 1, (tray_box, bar_box)
    assert tray_box["y"] + tray_box["height"] <= card_box["y"] + 1, (tray_box, card_box)

    # Task chips sit left of the source chip, and the source chip shows its whole name.
    task_chip = tray.get_by_test_id("agent-activity-tasks").get_by_role(
        "button", name="Triage the overnight alerts"
    )
    expect(task_chip).to_be_visible(timeout=60_000)
    task_box = task_chip.bounding_box()
    chip_box = chip.bounding_box()
    assert task_box and chip_box
    assert task_box["x"] + task_box["width"] <= chip_box["x"] + 1, (task_box, chip_box)
    assert _name_fits(chip, watch_name)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-desktop.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_agent_chat_tray_fits_one_line(page: Page, tray_server: tuple[str, str]) -> None:
    base_url, _db_uri = tray_server
    watch_name = f"Inbound mail {uuid.uuid4().hex[:6]}"
    session_id, _project_id, _watch_id = _seed_agent_with_watch(base_url, watch_name)

    page.goto(f"{base_url}/c/{session_id}")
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
def test_phone_long_watch_name_keeps_its_whole_name_and_tasks_clip_instead(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id, project_id, watch_id = _seed_agent_with_watch(base_url, _LONG_WATCH_NAME)
    _file_task_by_watch(base_url, db_uri, project_id, watch_id, "Triage the overnight alerts")
    _file_task_by_watch(
        base_url, db_uri, project_id, watch_id, "Reply to the vendor about the invoice"
    )

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    chip = tray.get_by_test_id("agent-activity-watch").filter(has_text=_LONG_WATCH_NAME)
    expect(chip).to_be_visible(timeout=60_000)
    expect(tray.get_by_test_id("agent-activity-tasks").get_by_role("button")).to_have_count(
        2, timeout=60_000
    )
    # The source chip is never cut: its whole name fits and it sits inside the row.
    assert _name_fits(chip, _LONG_WATCH_NAME)
    tray_box = tray.bounding_box()
    chip_box = chip.bounding_box()
    group_box = tray.get_by_test_id("agent-activity-tasks").bounding_box()
    assert tray_box and chip_box and group_box
    assert chip_box["x"] + chip_box["width"] <= tray_box["x"] + tray_box["width"] + 1, (
        chip_box,
        tray_box,
    )
    # The task group clips at its own edge, so it never reaches under the source chip.
    assert group_box["x"] + group_box["width"] <= chip_box["x"] + 1, (group_box, chip_box)
    _write_readout(page)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-phone-long-name.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_task_chips_are_touch_sized_and_do_not_overlap(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id, project_id, watch_id = _seed_agent_with_watch(base_url, "Inbound mail")
    _file_task_by_watch(base_url, db_uri, project_id, watch_id, "Triage the overnight alerts")
    _file_task_by_watch(
        base_url, db_uri, project_id, watch_id, "Reply to the vendor about the invoice"
    )

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    expect(tray.get_by_test_id("agent-activity-tasks").get_by_role("button")).to_have_count(
        2, timeout=60_000
    )
    _check_touch_targets(page)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-phone.png"))
