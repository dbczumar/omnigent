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
_PAGERDUTY_TEMPLATE = {
    "source": "pagerduty",
    "event": "triggered",
    "scope": "Omnigent",
    "scope_operator": "contains",
    "conditions": [],
    "instructions": "Summarize the incident and start an investigation.",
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


def _seed_agent_with_watch(
    base_url: str, watch_name: str | None = None, template: dict | None = None
) -> tuple[str, str, str]:
    """An agent with a watch filed under it, a Gmail one unless ``template`` says otherwise.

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
            "trigger_template": template or _GMAIL_TEMPLATE,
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


# Each tap target in the tray, measured as its extended box: the element's own box plus the
# invisible ::after extension that makes the target at least 44px tall. The visible pill is
# reported too. A task chip's extension is clipped to its group's width, as a finger reaches it.
_HIT_READOUT_JS = """() => {
  const tray = document.querySelector('[data-testid="agent-activity-tray"]');
  return [...tray.querySelectorAll('[data-hit-kind]')].map((el) => {
    const r = el.getBoundingClientRect();
    const after = getComputedStyle(el, '::after');
    const originX = r.left + el.clientLeft;
    const originY = r.top + el.clientTop;
    // An element with no ::after box reads as 'auto', which parses to NaN; report it as 0px.
    const px0 = (v) => parseFloat(v) || 0;
    const x = originX + px0(after.left);
    const y = originY + px0(after.top);
    const w = px0(after.width);
    const h = px0(after.height);
    const group = el.closest('[data-testid="agent-activity-tasks"]');
    const clip = group ? group.getBoundingClientRect() : r;
    const visibleW = Math.max(0, Math.min(x + w, clip.right) - Math.max(x, clip.left));
    // The extension's top and bottom edges must hit-test to the target, not to whatever is
    // underneath, which proves no ancestor clips the extension.
    const px = Math.max(x, clip.left) + 2;
    const hitsTarget = (py) => {
      const hit = document.elementFromPoint(px, py);
      return hit !== null && el.contains(hit);
    };
    return {
      kind: el.dataset.hitKind, label: el.textContent,
      x, y, w, h, pillH: r.height, visibleW,
      hitTop: hitsTarget(y + 1), hitBottom: hitsTarget(y + h - 1),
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
        f"w={item['w']:.1f} h={item['h']:.1f} pill_h={item['pillH']:.1f} "
        f"visible_w={item['visibleW']:.1f}  {item['label']}"
        for item in readout
    ]
    print("\n".join(lines))
    if path := os.environ.get("AGENT_ACTIVITY_TRAY_HIT_READOUT"):
        Path(path).write_text("\n".join(lines) + "\n")
    return readout


def _check_composer_clearance(page: Page, readout: list[dict[str, object]]) -> None:
    """No extended target reaches the composer card or the workspace bar below the tray."""
    card = page.locator("[data-composer-card]").bounding_box()
    assert card
    # The workspace bar is desktop-only, so the card alone bounds the tray on a phone.
    bar_locator = page.get_by_test_id("composer-workspace-controls")
    limits = [card["y"]]
    if bar_locator.count():
        bar = bar_locator.bounding_box()
        assert bar
        limits.append(bar["y"])
    limit = min(limits)
    lowest = max(float(item["y"]) + float(item["h"]) for item in readout)
    print(
        f"composer_limit_y={limit:.1f} lowest_target_bottom={lowest:.1f} gap={limit - lowest:.1f}"
    )
    assert lowest <= limit + 0.5, (lowest, limit)


def _check_touch_targets(page: Page) -> None:
    """Every extended tap target is at least 44px each way and none overlaps its neighbours."""
    readout = _write_readout(page)
    assert readout, "no tap targets in the tray"
    _check_composer_clearance(page, readout)
    for item in readout:
        assert item["h"] >= _TOUCH_MIN_PX, item
        assert item["w"] >= _TOUCH_MIN_PX, item
        assert item["hitTop"] and item["hitBottom"], item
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
    chip = tray.get_by_test_id("agent-activity-watch").filter(has_text="Gmail")
    expect(chip).to_be_visible(timeout=60_000)
    # The source label leads the chip with its icon, an SVG with no text, and the full name is
    # the chip's title and accessible name.
    expect(chip.locator("svg").first).to_be_visible()
    expect(chip).to_have_attribute("title", watch_name)
    expect(chip).to_have_attribute("aria-label", watch_name)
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

    # Task chips sit left of the source chip, and the source label shows whole.
    task_chip = tray.get_by_test_id("agent-activity-tasks").get_by_role(
        "button", name="Triage the overnight alerts"
    )
    expect(task_chip).to_be_visible(timeout=60_000)
    task_box = task_chip.bounding_box()
    chip_box = chip.bounding_box()
    assert task_box and chip_box
    assert task_box["x"] + task_box["width"] <= chip_box["x"] + 1, (task_box, chip_box)
    assert _name_fits(chip, "Gmail")
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-desktop.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_agent_chat_tray_fits_one_line(page: Page, tray_server: tuple[str, str]) -> None:
    base_url, _db_uri = tray_server
    session_id, _project_id, _watch_id = _seed_agent_with_watch(
        base_url, f"Inbound mail {uuid.uuid4().hex[:6]}"
    )

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    expect(tray.get_by_test_id("agent-activity-watch").filter(has_text="Gmail")).to_be_visible(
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
def test_phone_long_watch_name_shows_its_source_whole_and_tasks_stay_reachable(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id, project_id, watch_id = _seed_agent_with_watch(
        base_url, _LONG_WATCH_NAME, template=_PAGERDUTY_TEMPLATE
    )
    _file_task_by_watch(base_url, db_uri, project_id, watch_id, "Triage the overnight alerts")
    _file_task_by_watch(
        base_url, db_uri, project_id, watch_id, "Reply to the vendor about the invoice"
    )

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    chip = tray.get_by_test_id("agent-activity-watch").filter(has_text="PagerDuty")
    expect(chip).to_be_visible(timeout=60_000)
    expect(chip).to_have_attribute("title", _LONG_WATCH_NAME)
    expect(tray.get_by_test_id("agent-activity-tasks").get_by_role("button")).to_have_count(
        2, timeout=60_000
    )
    # The source label is whole and the chip sits inside the row.
    assert _name_fits(chip, "PagerDuty")
    tray_box = tray.bounding_box()
    chip_box = chip.bounding_box()
    assert tray_box and chip_box
    assert chip_box["x"] + chip_box["width"] <= tray_box["x"] + tray_box["width"] + 1, (
        chip_box,
        tray_box,
    )
    # Both task chips sit left of the source chip and each tap target is reachable.
    for task_chip in tray.get_by_test_id("agent-activity-tasks").get_by_role("button").all():
        task_box = task_chip.bounding_box()
        assert task_box and task_box["x"] + task_box["width"] <= chip_box["x"] + 1, (
            task_box,
            chip_box,
        )
    _check_touch_targets(page)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-phone-long-name.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_task_chips_are_touch_sized_and_do_not_overlap(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id, project_id, watch_id = _seed_agent_with_watch(
        base_url, f"Inbound mail {uuid.uuid4().hex[:6]}"
    )
    _file_task_by_watch(base_url, db_uri, project_id, watch_id, "Triage the overnight alerts")
    _file_task_by_watch(
        base_url, db_uri, project_id, watch_id, "Reply to the vendor about the invoice"
    )

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    expect(tray.get_by_test_id("agent-activity-tasks").get_by_role("button")).to_have_count(
        2, timeout=60_000
    )
    expect(tray.get_by_test_id("agent-activity-watch").filter(has_text="Gmail")).to_be_visible()
    _check_touch_targets(page)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-phone.png"))
