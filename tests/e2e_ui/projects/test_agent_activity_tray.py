"""An agent's chat shows its tasks and its watching automations in a tray above the composer.

Real server, built web app. The agent's chat is a session made its thread. An automation filed
under the agent watches an outside service and has a source chip in the tray; a task that
automation filed, not yet opened, has a task chip beside it. A running task chip is a worker
session on a live runner, which the test seeds in the store.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from PIL import Image
from playwright.sync_api import Page, expect

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.automations import (
    OUTCOME_LABEL_PREFIX,
    TICKET_LABEL_PREFIX,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import (
    _BUILD_OUTPUT,
    _REPO_ROOT,
    _build_hello_world_bundle,
    seed_committed_items,
)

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
# A neutral channel name, long enough to need the label cap.
_SLACK_TEMPLATE = {
    "source": "slack",
    "event": "posted",
    "scope": "release-notification-updates-archive",
    "scope_operator": "in",
    "conditions": [],
    "instructions": "Summarize the new messages.",
}
_LONG_WATCH_NAME = "Omnigent PagerDuty on-call investigator"
# A phone touch target is at least this many CSS pixels on each side.
_TOUCH_MIN_PX = 44
# A running task keeps this much of its chip visible when the row is narrow (the tray's minimum).
_RUNNING_CHIP_MIN_PX = 72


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


def _add_watch(
    base_url: str, project_id: str, name: str, template: dict, runner: str | None = None
) -> str:
    """A watch filed under the agent's board. Returns its id."""
    if runner is None:
        runner = httpx.get(f"{base_url}/v1/agents", timeout=20.0).json()["data"][0]["id"]
    watch = httpx.post(
        f"{base_url}/v1/scheduled-tasks",
        json={
            "name": name,
            "agent_id": runner,
            "omni_agent_id": project_id,
            "trigger_template": template,
            "timezone": "UTC",
        },
        timeout=20.0,
    )
    watch.raise_for_status()
    return str(watch.json()["id"])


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
    watch_id = _add_watch(
        base_url,
        project_id,
        watch_name or f"Inbound mail {suffix}",
        template or _GMAIL_TEMPLATE,
    )
    thread = _agent_thread(base_url, str(agent["id"]), project_id)
    return thread, project_id, watch_id


def _enable_factory(base_url: str, project_id: str) -> None:
    """Turn the factory on for a board, with a managed runtime, so it lists its tasks."""
    project = httpx.get(f"{base_url}/v1/projects/{project_id}", timeout=20.0).json()
    config = {**(project.get("config") or {}), "host_type": "managed"}
    httpx.patch(
        f"{base_url}/v1/projects/{project_id}", json={"config": config}, timeout=20.0
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()


def _file_task_by_watch(
    base_url: str, db_uri: str, project_id: str, watch_id: str, title: str
) -> None:
    """A task the watch just filed: a succeeded run whose chat labels carry the new ticket.

    A watch run needs a live runner to file a task itself, so the run row and its labels are
    written as the scheduler would write them after a run that filed the ticket.
    """
    _enable_factory(base_url, project_id)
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


def _run_task(base_url: str, db_uri: str, project_id: str, title: str) -> None:
    """A task with a worker session running on a live runner, as the board reads a running task.

    The runner is registered only in the store, with a fresh heartbeat, which is what makes the
    worker's status "running" to the board.
    """
    _enable_factory(base_url, project_id)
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
    ticket_id = str(ticket.json()["id"])
    # The board reads a task's workers from the ticket's session links, and a worker is the
    # session labelled as the ticket's worker.
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/tickets/{ticket_id}/sessions/{conversation_id}",
        json={"involvement": "worker"},
        timeout=20.0,
    ).raise_for_status()
    store = SqlAlchemyConversationStore(db_uri)
    runner_id = f"e2e-runner-{uuid.uuid4().hex[:8]}"
    store.set_labels(conversation_id, {TICKET_WORKER_LABEL_KEY: ticket_id})
    store.set_runner_id(conversation_id, runner_id)
    store.touch_runner_liveness([runner_id], int(time.time()))
    store.set_session_live_status(conversation_id, "running")


def _linked_session(base_url: str, project_id: str, ticket_id: str, involvement: str) -> str:
    """A session on the board, linked to the ticket. Returns its id."""
    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": project_id},
        timeout=30.0,
    )
    created.raise_for_status()
    session_id = str(created.json()["session_id"])
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/tickets/{ticket_id}/sessions/{session_id}",
        json={"involvement": involvement},
        timeout=20.0,
    ).raise_for_status()
    return session_id


def _run_sub_task_in_background(
    base_url: str, db_uri: str, project_id: str, title: str, sub_title: str
) -> tuple[str, str, str, str]:
    """A task whose sub-task's worker runs a shell in the background after its turn ended.

    The worker's status is idle and its runner reports background work, which is what makes
    the board read the sub-task as running. Another labelled worker of the sub-task, linked
    after it so it is the newest link, and a chat linked to the sub-task, not its worker, are
    idle beside it. A client that ignored the background work would take the newest worker for
    the running one. Returns (sub-task id, worker session id, idle worker id, linked chat id).
    """
    _enable_factory(base_url, project_id)
    tickets = f"{base_url}/v1/projects/{project_id}/tickets"
    parent = httpx.post(tickets, json={"title": title}, timeout=20.0)
    parent.raise_for_status()
    sub = httpx.post(tickets, json={"title": sub_title}, timeout=20.0)
    sub.raise_for_status()
    parent_id, sub_id = str(parent.json()["id"]), str(sub.json()["id"])
    httpx.put(
        f"{tickets}/{parent_id}/children",
        json={"child_ticket_id": sub_id, "child_project_id": project_id},
        timeout=20.0,
    ).raise_for_status()
    worker_id = _linked_session(base_url, project_id, sub_id, "worker")
    # A link a second later, so the idle worker is the sub-task's newest one.
    time.sleep(1.1)
    idle_worker_id = _linked_session(base_url, project_id, sub_id, "worker")
    time.sleep(1.1)
    chat_id = _linked_session(base_url, project_id, sub_id, "discussion")
    store = SqlAlchemyConversationStore(db_uri)
    runner_id = f"e2e-runner-{uuid.uuid4().hex[:8]}"
    store.set_labels(idle_worker_id, {TICKET_WORKER_LABEL_KEY: sub_id})
    store.set_labels(worker_id, {TICKET_WORKER_LABEL_KEY: sub_id})
    store.set_runner_id(worker_id, runner_id)
    store.touch_runner_liveness([runner_id], int(time.time()))
    store.set_session_live_status(worker_id, "idle")
    store.set_background_work_running(worker_id, True)
    return sub_id, worker_id, idle_worker_id, chat_id


# Each task chip's and merged chip's tap target in the tray, measured from its ::after box: the
# box is positioned by its computed top and margin, and a hit test at its top and bottom edges
# shows the target is reachable there. The tray's own box is reported too, so a target can be
# checked against it.
_HIT_READOUT_JS = """() => {
  const tray = document.querySelector('[data-testid="agent-activity-tray"]');
  const trayRect = tray.getBoundingClientRect();
  // A pseudo-element with no box reads as 'auto', which parses to NaN; report it as 0px.
  const px = (v) => parseFloat(v) || 0;
  return {
    tray: { top: trayRect.top, bottom: trayRect.bottom, right: trayRect.right },
    targets: [...tray.querySelectorAll('[data-hit-kind]')].map((el) => {
      const r = el.getBoundingClientRect();
      const after = getComputedStyle(el, '::after');
      const x = r.left + el.clientLeft + px(after.left);
      const y = r.top + el.clientTop + px(after.top) + px(after.marginTop);
      const w = px(after.width);
      const h = px(after.height);
      const group = el.closest(
        '[data-testid="agent-activity-tasks"], [data-testid="agent-activity-sources"]'
      );
      const clip = group.getBoundingClientRect();
      const chip = el.parentElement.getBoundingClientRect();
      const visibleW = Math.max(0, Math.min(x + w, clip.right) - Math.max(x, clip.left));
      const hitX = Math.max(x, clip.left) + 2;
      const hitsTarget = (hitY) => {
        const hit = document.elementFromPoint(hitX, hitY);
        return hit !== null && el.contains(hit);
      };
      return {
        kind: el.dataset.hitKind, label: el.textContent,
        x, y, w, h, visibleW,
        groupL: clip.left, groupR: clip.right, chipL: chip.left, chipR: chip.right,
        hitTop: hitsTarget(y + 1), hitBottom: hitsTarget(y + h - 1),
      };
    }),
  };
}"""


def _hit_readout(page: Page) -> dict[str, object]:
    """The tray's box, and each task chip's tap target, in CSS pixels."""
    return page.evaluate(_HIT_READOUT_JS)


def _write_readout(page: Page) -> list[dict[str, object]]:
    """Print the tray's task targets, one line each, and write them out when asked to."""
    readout = _hit_readout(page)
    tray = readout["tray"]
    lines = [
        f"tray     top={tray['top']:.1f} bottom={tray['bottom']:.1f}",
    ]
    lines += [
        f"{item['kind']:<8} x={item['x']:.1f} y={item['y']:.1f} "
        f"w={item['w']:.1f} h={item['h']:.1f} visible_w={item['visibleW']:.1f}  {item['label']}"
        f" [group {item['groupL']:.1f}-{item['groupR']:.1f}"
        f" chip {item['chipL']:.1f}-{item['chipR']:.1f}]"
        for item in readout["targets"]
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


def _check_tray_top_clear(page: Page) -> None:
    """The tray starts at or below the bottom of the element rendered just above it.

    A negative top margin would pull the tray into that element, where its tap targets could take
    taps meant for the element above.
    """
    gap = page.get_by_test_id("agent-activity-tray").evaluate(
        """(el) => {
          // Climb only while the element has no previous sibling and stay inside the composer
          // form, so the comparison is against what renders just above it in the composer stack.
          const form = el.closest('.chat-composer-form');
          let node = el;
          while (
            node.previousElementSibling === null &&
            node.parentElement !== null &&
            node.parentElement !== form
          ) {
            node = node.parentElement;
          }
          const above = node.previousElementSibling;
          const top = el.getBoundingClientRect().top;
          if (above !== null) return top - above.getBoundingClientRect().bottom;
          return top - node.parentElement.getBoundingClientRect().top;
        }"""
    )
    print(f"tray_top_gap={gap:.1f}")
    assert gap >= -0.5, gap


def _check_touch_targets(page: Page) -> None:
    """Every task chip's tap target is at least 44px tall and 44px visible, and lies in the tray.

    The target must not cross the tray's top or bottom edge, so it never reaches the queued
    messages, the other trays or the composer. No two targets overlap.
    """
    _check_tray_top_clear(page)
    readout = _write_readout(page)
    targets = readout["targets"]
    assert targets, "no tap targets in the tray"
    tray = readout["tray"]
    _check_composer_clearance(page, targets)
    for item in targets:
        assert item["h"] >= _TOUCH_MIN_PX, item
        assert item["visibleW"] >= _TOUCH_MIN_PX, item
        assert item["y"] >= tray["top"] - 0.5, (item, tray)
        assert item["y"] + item["h"] <= tray["bottom"] + 0.5, (item, tray)
        assert item["hitTop"] and item["hitBottom"], item
    for index, first in enumerate(targets):
        for second in targets[index + 1 :]:
            overlap = (
                first["x"] < second["x"] + second["w"]
                and second["x"] < first["x"] + first["w"]
                and first["y"] < second["y"] + second["h"]
                and second["y"] < first["y"] + first["h"]
            )
            assert not overlap, (first, second)


def _label_fits(chip_locator, label: str) -> bool:
    """The chip's label span reads exactly ``label`` and is not cut off by its truncation."""
    return bool(
        chip_locator.evaluate(
            """(el, label) => {
              const span = [...el.querySelectorAll('span')].find((n) => n.textContent === label);
              return span !== undefined && span.scrollWidth <= span.clientWidth;
            }""",
            label,
        )
    )


# The accessible name of a watch chip: its full name, then what it is doing: checking, checked
# just now, or checked some time ago. Before its first check, the name alone.
def _watch_name(watch_name: str) -> re.Pattern[str]:
    return re.compile(
        rf"^{re.escape(watch_name)}(, checking|, checked just now|, checked .+ ago)?$"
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
    # The source label leads the chip with its icon, an SVG with no text. The chip's accessible
    # name is the full automation name, with the age once it has been checked.
    expect(chip.locator("svg").first).to_be_visible()
    expect(chip).to_have_attribute("title", watch_name)
    expect(tray.get_by_role("button", name=_watch_name(watch_name))).to_have_attribute(
        "data-testid", "agent-activity-watch"
    )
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
    assert _label_fits(chip, "Gmail")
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
    # One line: the tray is a single row of one tap-target height, so nothing wraps.
    assert box["height"] <= _TOUCH_MIN_PX + 1, box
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
    # Both titles don't fit a phone row beside the source, so the tasks are one "2 new" chip.
    expect(tray.get_by_test_id("agent-activity-running-count")).to_have_text(
        "2 new", timeout=60_000
    )
    expect(tray.get_by_test_id("agent-activity-tasks").get_by_role("button")).to_have_count(1)
    # The source label is whole and the chip sits inside the row.
    assert _label_fits(chip, "PagerDuty")
    tray_box = tray.bounding_box()
    chip_box = chip.bounding_box()
    assert tray_box and chip_box
    assert chip_box["x"] + chip_box["width"] <= tray_box["x"] + tray_box["width"] + 1, (
        chip_box,
        tray_box,
    )
    # The task chip sits left of the source chip and each tap target is reachable.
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
    # Short titles, which fit a phone row as chips of their own.
    _file_task_by_watch(base_url, db_uri, project_id, watch_id, "Triage")
    _file_task_by_watch(base_url, db_uri, project_id, watch_id, "Reply")

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    expect(
        tray.get_by_test_id("agent-activity-tasks").locator('[data-hit-kind="filed"]')
    ).to_have_count(2, timeout=60_000)
    expect(tray.get_by_test_id("agent-activity-watch").filter(has_text="Gmail")).to_be_visible()
    _check_touch_targets(page)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-phone.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_running_task_keeps_room_beside_long_source_labels(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id, project_id, _watch_id = _seed_agent_with_watch(
        base_url, f"Channel watch {uuid.uuid4().hex[:6]}", template=_SLACK_TEMPLATE
    )
    _add_watch(base_url, project_id, _LONG_WATCH_NAME, _PAGERDUTY_TEMPLATE)
    _run_task(base_url, db_uri, project_id, "Triage the overnight alerts")

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    running = tray.get_by_test_id("agent-activity-tasks").locator('[data-hit-kind="running"]')
    expect(running).to_be_visible(timeout=60_000)
    # The two sources don't fit beside the task, so they are one "Watching 2" chip.
    expect(tray.get_by_test_id("agent-activity-watching")).to_have_text("Watching 2")
    expect(tray.get_by_test_id("agent-activity-watch")).to_have_count(0)

    readout = _write_readout(page)
    running_item = next(item for item in readout["targets"] if item["kind"] == "running")
    # The chip, not its button, is what a person sees, so its visible width is the measure.
    chip_visible_w = min(running_item["chipR"], running_item["groupR"]) - max(
        running_item["chipL"], running_item["groupL"]
    )
    assert chip_visible_w >= _RUNNING_CHIP_MIN_PX, running_item
    # The sources' chip stays inside the row's right edge rather than pushing the task away.
    tray_box = tray.bounding_box()
    assert tray_box
    for watch in tray.get_by_test_id("agent-activity-watching").all():
        box = watch.bounding_box()
        assert box and box["x"] + box["width"] <= tray_box["x"] + tray_box["width"] + 0.5, (
            box,
            tray_box,
        )
    _check_touch_targets(page)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-phone-running.png"))


@_DESKTOP
@pytest.mark.timeout(300)
def test_running_sub_task_with_idle_worker_shows_its_start_and_stop_stops_its_worker(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id, project_id, _watch_id = _seed_agent_with_watch(base_url)
    sub_id, worker_id, idle_worker_id, chat_id = _run_sub_task_in_background(
        base_url, db_uri, project_id, "Ship the export", "Write the export code"
    )
    # The list reports the sub-task running while every session linked to it reads idle.
    listed = httpx.get(
        f"{base_url}/v1/factory/tasks",
        params={"project": project_id, "show": "all", "done_days": "365"},
        timeout=30.0,
    )
    listed.raise_for_status()
    subs = [sub for row in listed.json()["data"] for sub in row.get("sub_tasks") or []]
    sub_row = next(sub for sub in subs if sub["id"] == sub_id)
    assert sub_row["running"] is True and sub_row["state"] == "in_progress", sub_row
    snapshots = {
        linked: httpx.get(f"{base_url}/v1/sessions/{linked}", timeout=20.0).json()
        for linked in (worker_id, idle_worker_id, chat_id)
    }
    for linked, snapshot in snapshots.items():
        assert snapshot["status"] == "idle", (linked, snapshot["status"])
    # The worker's own snapshot reports its background work, so the card follows that rather
    # than the fallback to the task's newest worker.
    assert snapshots[worker_id]["background_work_running"] is True, snapshots[worker_id]
    assert snapshots[worker_id]["runner_online"] is True, snapshots[worker_id]
    assert snapshots[idle_worker_id]["background_work_running"] is False
    # The idle worker is the sub-task's newest link, which the fallback would take.
    assert sub_row["worker_session_ids"][1:] == [idle_worker_id, worker_id], sub_row

    # Stop's requests are recorded and answered here: the seeded runner has no process to stop.
    stopped: list[str] = []

    def record_stop(route) -> None:
        body = route.request.post_data_json or {}
        if body.get("type") == "stop_session":
            stopped.append(route.request.url.split("/v1/sessions/")[1].split("/")[0])
            route.fulfill(status=200, json={"queued": False})
            return
        route.continue_()

    page.route(re.compile(r".*/v1/sessions/[^/]+/events$"), record_stop)
    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    chip = tray.get_by_test_id("agent-activity-tasks").get_by_role(
        "button", name="Ship the export"
    )
    expect(chip).to_be_visible(timeout=60_000)
    expect(chip).to_have_attribute("data-hit-kind", "running")
    chip.hover()
    card = page.locator("[data-radix-popper-content-wrapper]")
    expect(card.get_by_text(re.compile(r"^Started "))).to_be_visible(timeout=30_000)
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-chat-tray-running-sub-task-hover.png"))
    card.get_by_role("button", name="Stop").click()
    deadline = time.time() + 30
    while not stopped and time.time() < deadline:
        page.wait_for_timeout(200)
    # Stop sends its requests together, so a second one would have arrived by now.
    # custom-lint: disable-next=sleep-then-assert -- window for a second, unwanted Stop request
    page.wait_for_timeout(500)
    assert stopped == [worker_id], stopped


_MANY_TASK_TITLES = [
    "Show each task's agent avatar in the Tasks list",
    "Keep the Tasks page filters when coming back from a task",
    "Fix the chat composer losing its draft when switching agents",
    "Find why the builder agents stop after their first hand-off",
    "Drop the Activity card from the agent home page",
    "Make an agent's Settings page remember its last tab",
    "Ship the Skills tab empty state",
    "Retry a failed sync once before asking",
]
_SECOND_SLACK_TEMPLATE = {**_SLACK_TEMPLATE, "scope": "product-feedback"}


def _seed_busy_agent(base_url: str, db_uri: str) -> str:
    """An agent with many running tasks and four watched sources. Returns its thread's id."""
    session_id, project_id, _watch_id = _seed_agent_with_watch(
        base_url, f"Inbound mail {uuid.uuid4().hex[:6]}"
    )
    _add_watch(base_url, project_id, _LONG_WATCH_NAME, _PAGERDUTY_TEMPLATE)
    _add_watch(base_url, project_id, f"Channel watch {uuid.uuid4().hex[:6]}", _SLACK_TEMPLATE)
    _add_watch(
        base_url, project_id, f"Feedback watch {uuid.uuid4().hex[:6]}", _SECOND_SLACK_TEMPLATE
    )
    for title in _MANY_TASK_TITLES:
        _run_task(base_url, db_uri, project_id, title)
    return session_id


# The tray's single-row readout: its box, its own and each group's scroll and client widths, and
# the box of each chip it shows beside its group's edges.
_ROW_READOUT_JS = """(tray) => {
  const groups = [...tray.querySelectorAll(
    '[data-testid="agent-activity-tasks"], [data-testid="agent-activity-sources"]'
  )];
  const chips = groups.flatMap((group) => {
    const g = group.getBoundingClientRect();
    return [...group.children].map((chip) => {
      const r = chip.getBoundingClientRect();
      return {
        top: r.top, bottom: r.bottom, height: r.height, left: r.left, right: r.right,
        groupLeft: g.left, groupRight: g.right, text: chip.textContent,
      };
    });
  });
  const r = tray.getBoundingClientRect();
  return {
    height: r.height,
    right: r.right,
    overflow: [tray, ...groups].map((el) => ({
      scroll: el.scrollWidth, client: el.clientWidth, id: el.dataset.testid,
    })),
    chips,
  };
}"""


def _check_one_row(page: Page) -> None:
    """The tray is one row of chips that nothing overflows."""
    readout = page.get_by_test_id("agent-activity-tray").evaluate(_ROW_READOUT_JS)
    print(readout)
    chips = readout["chips"]
    assert chips, readout
    # Every chip shares one line: their boxes overlap vertically, and the row is no taller than
    # one chip with the row's padding, or a 44px phone row.
    top = max(chip["top"] for chip in chips)
    bottom = min(chip["bottom"] for chip in chips)
    assert top < bottom, chips
    tallest = max(chip["height"] for chip in chips)
    assert readout["height"] <= max(tallest + 16, _TOUCH_MIN_PX + 1), readout
    # A group clips what overflows it, which scroll widths don't show: every chip lies whole
    # inside its group and the tray.
    for chip in chips:
        assert chip["left"] >= chip["groupLeft"] - 0.5, chip
        assert chip["right"] <= chip["groupRight"] + 0.5, chip
        assert chip["right"] <= readout["right"] + 0.5, (chip, readout["right"])
    for box in readout["overflow"]:
        assert box["scroll"] <= box["client"], box


def _shoot(page: Page, name: str) -> None:
    """A screenshot of the page, when a directory is asked for."""
    if shots := os.environ.get("AGENT_ACTIVITY_TRAY_SCREENSHOT_DIR"):
        # An open menu fades in; the shot waits for it to settle.
        page.wait_for_function(
            """() => {
              const menu = document.querySelector('[role="menu"]');
              return menu === null || menu.getAnimations().length === 0;
            }"""
        )
        page.screenshot(path=str(Path(shots) / name))


@_DESKTOP
@pytest.mark.timeout(300)
def test_many_chips_merge_sources_then_tasks_into_one_row(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id = _seed_busy_agent(base_url, db_uri)

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    watching = tray.get_by_role("button", name=re.compile(r"^Watching 4 sources"))
    expect(watching).to_be_visible(timeout=60_000)
    expect(watching).to_have_text("Watching 4")
    expect(tray.get_by_test_id("agent-activity-watch")).to_have_count(0)
    more = tray.get_by_test_id("agent-activity-more")
    expect(more).to_be_visible(timeout=60_000)
    shown = tray.get_by_test_id("agent-activity-tasks").locator('[data-hit-kind="running"]')
    expect(shown.first).to_be_visible()
    hidden = len(_MANY_TASK_TITLES) - shown.count()
    assert 1 <= hidden < len(_MANY_TASK_TITLES), hidden
    expect(more).to_have_text(f"+{hidden} more")
    noun = "task" if hidden == 1 else "tasks"
    expect(more).to_have_attribute("aria-label", f"+{hidden} more running {noun}")
    _check_one_row(page)

    more.click()
    menu = page.get_by_test_id("agent-activity-working-menu")
    expect(menu).to_be_visible()
    expect(menu.get_by_text(f"Working on {len(_MANY_TASK_TITLES)}")).to_be_visible()
    expect(menu.get_by_role("menuitem")).to_have_count(len(_MANY_TASK_TITLES))
    _shoot(page, "tray-desktop-working-on.png")
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()

    # The menus are keyboard reachable: focus the merged chip and open it with Enter.
    watching.focus()
    page.keyboard.press("Enter")
    sources = page.get_by_test_id("agent-activity-watching-menu")
    expect(sources).to_be_visible()
    expect(sources.get_by_text("Watching 4", exact=True)).to_be_visible()
    expect(sources.get_by_test_id("agent-activity-menu-source")).to_have_count(4)
    expect(sources.get_by_role("menuitem", name="Manage in Automations")).to_be_visible()
    _shoot(page, "tray-desktop-watching.png")
    sources.get_by_role("menuitem", name="Manage in Automations").click()
    expect(page).to_have_url(re.compile(r"/automations$"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_many_chips_are_just_n_running_and_watching_n(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id = _seed_busy_agent(base_url, db_uri)

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    running = tray.get_by_test_id("agent-activity-running-count")
    expect(running).to_have_text(f"{len(_MANY_TASK_TITLES)} running", timeout=60_000)
    watching = tray.get_by_test_id("agent-activity-watching")
    expect(watching).to_have_text("Watching 4")
    expect(tray.locator('[data-hit-kind="running"]')).to_have_count(0)
    expect(tray.get_by_test_id("agent-activity-more")).to_have_count(0)
    _check_one_row(page)
    _check_touch_targets(page)

    running.click()
    menu = page.get_by_test_id("agent-activity-working-menu")
    expect(menu.get_by_role("menuitem")).to_have_count(len(_MANY_TASK_TITLES))
    _shoot(page, "tray-phone-working-on.png")
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()

    watching.click()
    sources = page.get_by_test_id("agent-activity-watching-menu")
    expect(sources.get_by_test_id("agent-activity-menu-source")).to_have_count(4)
    _shoot(page, "tray-phone-watching.png")


# A reply several screens tall, so the transcript scrolls under the composer.
_LONG_REPLY = "\n\n".join(
    f"Paragraph {number}: the agent keeps going through the work step by step, so this reply "
    "runs well past the bottom of a phone screen and ends on a line of its own."
    for number in range(1, 13)
)

# How far above the transcript's end the reader sits: the reply's lines pass under the tray row.
_SCROLLED_UP_PX = 300
# How far a sampled pixel's channels may stray from the page background's.
_PAGE_BACKGROUND_TOLERANCE = 6

# The scroller of the first reply, marked for the test.
_MARK_SCROLLER_JS = """() => {
  const replies = document.querySelectorAll(
    '[data-testid="message-bubble"][data-role="assistant"]'
  );
  const reply = [...replies]
    .find((bubble) => bubble.textContent.includes('Paragraph 1:'));
  for (let node = reply?.parentElement; node; node = node.parentElement) {
    const scrolls = ['auto', 'scroll'].includes(getComputedStyle(node).overflowY);
    if (scrolls && node.scrollHeight > node.clientHeight) {
      node.setAttribute('data-probe-scroller', '');
      return true;
    }
  }
  return false;
}"""

# The tray row's box, the gap points in it that no chip covers (relative to the row), what the
# hit test returns at each, the reply text whose line boxes sit inside the row, the composer
# card's top edge and radius, the reply text under the card's corner notches, and the page
# background.
_TRAY_GAPS_JS = """() => {
  const tray = document.querySelector('[data-testid="agent-activity-tray"]');
  const row = tray.getBoundingClientRect();
  // The row and its two groups are what show between the chips; a chip or its edge is not a gap.
  const surfaces = [
    tray,
    ...tray.querySelectorAll(
      '[data-testid="agent-activity-tasks"], [data-testid="agent-activity-sources"]'
    ),
  ];
  const assistantReplies = () =>
    document.querySelectorAll('[data-testid="message-bubble"][data-role="assistant"]');
  const describe = (hit) => hit === null ? null
    : `${hit.tagName.toLowerCase()}[${hit.getAttribute('data-testid') ?? ''}] ` +
      String(hit.className).slice(0, 80);
  const gaps = [];
  for (let y = row.top + 2; y < row.bottom - 1; y += 4) {
    for (let x = row.left + 1; x < row.right - 1; x += 4) {
      const hit = document.elementFromPoint(x, y);
      if (!surfaces.includes(hit)) continue;
      gaps.push({
        x: x - row.left,
        y: y - row.top,
        hit: describe(hit),
      });
    }
  }
  // The reply text whose line boxes overlap the band from top to bottom, within the given spans.
  const textBetween = (top, bottom, spans = [[row.left, row.right]]) => {
    const found = [];
    for (const bubble of assistantReplies()) {
      const walker = document.createTreeWalker(bubble, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const range = document.createRange();
        range.selectNodeContents(node);
        for (const box of range.getClientRects()) {
          const overlaps = box.bottom > top && box.top < bottom;
          if (overlaps && spans.some(([left, right]) => box.right > left && box.left < right)) {
            found.push(node.textContent.slice(0, 40));
          }
        }
      }
    }
    return found;
  };
  // The composer card's top edge and corner radius: the band under the row ends at the corners.
  const card = document.querySelector('[data-composer-card]');
  const cardBox = card.getBoundingClientRect();
  const radius = parseFloat(getComputedStyle(card).borderTopLeftRadius);
  return {
    row: { left: row.left, top: row.top, width: row.width, height: row.height },
    gaps,
    textUnderRow: textBetween(row.top, row.bottom),
    card: { left: cardBox.left, top: cardBox.top, width: cardBox.width, radius },
    // Only the notches count: text under the card's straight middle would make the probe moot.
    textUnderBand: textBetween(row.bottom, cardBox.top + radius, [
      [cardBox.left, cardBox.left + radius + 4],
      [cardBox.right - radius - 4, cardBox.right],
    ]),
    background: getComputedStyle(tray).backgroundColor,
    pageBackground: getComputedStyle(document.body).backgroundColor,
  };
}"""


def _css_rgb(css: str) -> tuple[int, int, int]:
    """The red, green and blue of an opaque computed ``rgb()`` colour."""
    match = re.fullmatch(
        r"rgba?\((\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?)(?:,\s*[\d.]+)?\)",
        css.strip(),
    )
    assert match, f"not an rgb colour: {css}"
    return tuple(round(float(channel)) for channel in match.groups())  # type: ignore[return-value]


def _band_points(row: dict, card: dict) -> list[tuple[float, float]]:
    """Pixel centres between the tray row's bottom and the composer card's rounded top corners.

    Above the card's top edge every point is outside the card. Below it, only the corner notches
    are outside the card's painted rounded shape, so the points are taken from those notches.
    """
    radius = card["radius"]
    row_bottom = row["top"] + row["height"]
    left, right = row["left"], row["left"] + row["width"]
    points: list[tuple[float, float]] = []
    y = row_bottom + 0.5
    while y < card["top"]:
        points += [(x + 0.5, y) for x in range(int(left) + 1, int(right) - 1, 2)]
        y += 2
    card_left, card_right = card["left"], card["left"] + card["width"]
    centres = {
        "left": (card_left + radius, card["top"] + radius),
        "right": (card_right - radius, card["top"] + radius),
    }
    for py in range(math.floor(max(row_bottom, card["top"])), math.ceil(card["top"] + radius)):
        for px in range(math.floor(card_left), math.ceil(card_right)):
            cx, cy = (px + 0.5, py + 0.5)
            if cy >= card["top"] + radius:
                continue
            if card_left + radius <= cx <= card_right - radius:
                continue
            centre = centres["left"] if cx < card_left + radius else centres["right"]
            # The card's glass casts a faint shadow a few pixels past its edge, which the card
            # paints over the page and which is not chat text, so only the deeper notch is probed.
            if math.hypot(cx - centre[0], cy - centre[1]) > radius + 4.0:
                points.append((cx, cy))
    return points


def _pixels_off_background(
    page: Page,
    clip: dict,
    points: list[tuple[float, float]],
    background: tuple[int, int, int],
) -> list[tuple[tuple[float, float], tuple[int, int, int]]]:
    """The points, in CSS pixels, whose screenshot pixel is not the page background."""
    shot = Image.open(io.BytesIO(page.screenshot(clip=clip))).convert("RGB")
    scale = shot.width / clip["width"]
    bad = []
    for x, y in points:
        pixel = shot.getpixel(
            (
                min(int((x - clip["x"]) * scale), shot.width - 1),
                min(int((y - clip["y"]) * scale), shot.height - 1),
            )
        )
        if any(
            abs(channel - expected) > _PAGE_BACKGROUND_TOLERANCE
            for channel, expected in zip(pixel, background, strict=True)
        ):
            bad.append(((x, y), pixel))
    return bad


@_PHONE
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.timeout(300)
def test_phone_tray_row_covers_a_long_reply_scrolled_under_it(
    page: Page, tray_server: tuple[str, str], theme: str
) -> None:
    base_url, db_uri = tray_server
    session_id = _seed_busy_agent(base_url, db_uri)
    # The app follows the system colour scheme unless the person picked one.
    page.emulate_media(color_scheme=theme)
    seed_committed_items(
        session_id,
        [
            NewConversationItem(
                type="message",
                response_id="resp_tray_surface",
                data=MessageData(
                    role="user",
                    content=[{"type": "input_text", "text": "Write it all up."}],
                ),
            ),
            NewConversationItem(
                type="message",
                response_id="resp_tray_surface",
                data=MessageData(
                    role="assistant",
                    content=[{"type": "output_text", "text": _LONG_REPLY}],
                    agent="hello_world",
                ),
            ),
        ],
        database_uri=db_uri,
    )

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    expect(tray.get_by_test_id("agent-activity-running-count")).to_have_text(
        f"{len(_MANY_TASK_TITLES)} running", timeout=60_000
    )
    expect(page.get_by_text("Paragraph 12:")).to_be_attached(timeout=60_000)
    assert page.evaluate("document.documentElement.classList.contains('dark')") == (
        theme == "dark"
    ), "the app did not take the requested colour scheme"
    assert page.evaluate(_MARK_SCROLLER_JS), "no scrolling transcript holds the reply"
    page.evaluate(
        """(offset) => {
          const scroller = document.querySelector('[data-probe-scroller]');
          scroller.scrollTop = scroller.scrollHeight - scroller.clientHeight - offset;
        }""",
        _SCROLLED_UP_PX,
    )
    # The transcript sticks to the bottom and re-renders, so measure only once the scroll has
    # stayed this far above the end across two animation frames.
    page.wait_for_function(
        f"""() => new Promise((resolve) => requestAnimationFrame(() =>
          requestAnimationFrame(() => {{
          const scroller = document.querySelector('[data-probe-scroller]');
          const fromBottom = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
          resolve(Math.abs(fromBottom - {_SCROLLED_UP_PX}) <= 40);
        }})))""",
        timeout=15_000,
    )
    geometry = page.evaluate(_TRAY_GAPS_JS)
    row = geometry["row"]
    card = geometry["card"]
    background = _css_rgb(geometry["pageBackground"])
    print(f"row={row} card={card} background={geometry['background']} page={background}")
    print(f"text under row: {geometry['textUnderRow']}")
    print(f"text under band: {geometry['textUnderBand']}")
    hits = geometry["gaps"]
    assert hits, "no uncovered point in the tray row to sample"
    assert geometry["textUnderRow"], "no reply text sits behind the tray row; the probe is moot"

    # What the reader sees: the pixels between and past the chips must be the page background.
    row_points = [(row["left"] + gap["x"], row["top"] + gap["y"]) for gap in hits]
    row_clip = {"x": row["left"], "y": row["top"], "width": row["width"], "height": row["height"]}
    row_bad = _pixels_off_background(page, row_clip, row_points, background)
    print(f"gap points={len(row_points)} not page background={len(row_bad)} first={row_bad[:3]}")

    # The band from the row's bottom to the card's corner reach, outside the card's painted
    # corners: with the tray row extended behind the card, the reader sees the page background.
    band_bottom = card["top"] + card["radius"]
    band_clip = {
        "x": row["left"],
        "y": row["top"] + row["height"],
        "width": row["width"],
        "height": band_bottom - (row["top"] + row["height"]),
    }
    band_points = _band_points(row, card)
    assert band_points, "no point between the tray row and the composer card's corners"
    assert geometry["textUnderBand"], (
        "no reply text sits under the card's corners; the probe is moot"
    )
    band_bad = _pixels_off_background(page, band_clip, band_points, background)
    print(
        f"band points={len(band_points)} not page background={len(band_bad)} first={band_bad[:3]}"
    )

    assert not row_bad, f"reply text shows in the tray row's gaps: {row_bad[:5]}"
    assert not band_bad, f"reply text shows at the composer card's top corners: {band_bad[:5]}"


@pytest.mark.browser_context_args(
    viewport={"width": 320, "height": 700}, has_touch=True, is_mobile=True
)
@pytest.mark.timeout(300)
def test_narrowest_phone_keeps_the_busy_tray_on_one_row(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id = _seed_busy_agent(base_url, db_uri)

    page.goto(f"{base_url}/c/{session_id}")
    tray = page.get_by_test_id("agent-activity-tray")
    expect(tray.get_by_test_id("agent-activity-running-count")).to_be_visible(timeout=60_000)
    expect(tray.get_by_test_id("agent-activity-watching")).to_be_visible()
    _check_one_row(page)
    _check_touch_targets(page)
    _shoot(page, "tray-phone-320.png")


# The task a Tasks-tab click focuses a chat on: the pink tray above the composer names it.
_FOCUSED_TASK = {
    "projectId": "proj_e2e",
    "ticketId": "tick_e2e",
    "number": 1,
    "title": _MANY_TASK_TITLES[0],
}


def _open_chat_focused_on_task(page: Page, base_url: str, session_id: str) -> None:
    stored = json.dumps(json.dumps(_FOCUSED_TASK))
    page.add_init_script(f"sessionStorage.setItem('omnigent.taskFocus.{session_id}', {stored})")
    page.goto(f"{base_url}/c/{session_id}")


def _check_activity_tray_clears_task_focus_tray(page: Page, name: str) -> None:
    """The activity tray starts at or below the task focus tray's bottom edge, chips included.

    The focus tray tucks 16px under the element after it, so an activity tray placed right after
    it would have its chips painted over the pink banner's bottom edge.
    """
    task_tray = page.get_by_test_id("composer-task-tray")
    expect(task_tray).to_contain_text("Chatting about", timeout=60_000)
    activity = page.get_by_test_id("agent-activity-tray")
    chips = activity.get_by_test_id("agent-activity-tasks").locator(":scope > *")
    expect(chips.first).to_be_visible(timeout=60_000)
    expect(chips.first).to_be_in_viewport()

    tray_box = task_tray.bounding_box()
    row_box = activity.bounding_box()
    chip_box = chips.first.bounding_box()
    assert tray_box and row_box and chip_box, (tray_box, row_box, chip_box)
    tray_bottom = tray_box["y"] + tray_box["height"]
    print(
        f"{name}: task_tray y={tray_box['y']:.1f}-{tray_bottom:.1f} "
        f"activity_row y={row_box['y']:.1f}-{row_box['y'] + row_box['height']:.1f} "
        f"first_chip y={chip_box['y']:.1f}-{chip_box['y'] + chip_box['height']:.1f}"
    )
    assert row_box["y"] >= tray_bottom - 0.5, (row_box, tray_box)
    assert chip_box["y"] >= tray_bottom - 0.5, (chip_box, tray_box)
    _shoot(page, name)


def _check_desktop_stack_above_workspace_bar(page: Page, name: str) -> None:
    """On desktop the chips row sits above the task focus tray, and the tray tucks onto the bar.

    The tray tucks 16px under the element after it, which is the workspace bar, so the bar's top
    edge lands 16px above the tray's bottom edge with no gap between them.
    """
    task_tray = page.get_by_test_id("composer-task-tray")
    expect(task_tray).to_contain_text("Chatting about", timeout=60_000)
    activity = page.get_by_test_id("agent-activity-tray")
    chips = activity.get_by_test_id("agent-activity-tasks").locator(":scope > *")
    expect(chips.first).to_be_visible(timeout=60_000)
    bar = page.get_by_test_id("composer-workspace-controls")
    expect(bar).to_be_visible(timeout=60_000)

    tray_box = task_tray.bounding_box()
    row_box = activity.bounding_box()
    bar_box = bar.bounding_box()
    assert tray_box and row_box and bar_box, (tray_box, row_box, bar_box)
    row_bottom = row_box["y"] + row_box["height"]
    tray_top = tray_box["y"]
    tray_bottom = tray_box["y"] + tray_box["height"]
    print(
        f"{name}: activity_row y={row_box['y']:.1f}-{row_bottom:.1f} "
        f"task_tray y={tray_top:.1f}-{tray_bottom:.1f} "
        f"workspace_bar y={bar_box['y']:.1f}-{bar_box['y'] + bar_box['height']:.1f}"
    )
    assert row_bottom <= tray_top + 0.5, (row_box, tray_box)
    assert abs(bar_box["y"] - (tray_bottom - 16)) <= 0.5, (bar_box, tray_box)
    _shoot(page, name)


@_DESKTOP
@pytest.mark.timeout(300)
def test_activity_tray_sits_above_task_focus_tray_on_desktop(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id = _seed_busy_agent(base_url, db_uri)
    _open_chat_focused_on_task(page, base_url, session_id)
    _check_desktop_stack_above_workspace_bar(page, "task-focus-desktop.png")


@_PHONE
@pytest.mark.timeout(300)
def test_activity_tray_sits_below_task_focus_tray_on_phone(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    session_id = _seed_busy_agent(base_url, db_uri)
    _open_chat_focused_on_task(page, base_url, session_id)
    _check_activity_tray_clears_task_focus_tray(page, "task-focus-phone.png")


def _check_filed_task_line(page: Page, base_url: str, db_uri: str) -> None:
    """The chat shows one line for a task a watch filed, and none for a task made by hand."""
    watch_name = f"Inbound mail {uuid.uuid4().hex[:6]}"
    session_id, project_id, watch_id = _seed_agent_with_watch(base_url, watch_name)
    _file_task_by_watch(base_url, db_uri, project_id, watch_id, "Fix the composer draft")
    hand_made = httpx.post(
        f"{base_url}/v1/projects/{project_id}/tickets",
        json={"title": "Write the release notes"},
        timeout=20.0,
    )
    hand_made.raise_for_status()

    page.goto(f"{base_url}/c/{session_id}")
    # The tray already shows the filed task, so the setup reached the chat.
    tray = page.get_by_test_id("agent-activity-tray")
    expect(
        tray.get_by_test_id("agent-activity-tasks").get_by_role(
            "button", name="Fix the composer draft"
        )
    ).to_be_visible(timeout=60_000)
    lines = page.get_by_test_id("filed-task-line")
    expect(lines).to_have_count(1, timeout=60_000)
    line = lines.first
    expect(line).to_contain_text("Filed")
    expect(line).to_contain_text("from Gmail")
    expect(line).to_contain_text(re.compile(r"\d{1,2}:\d{2}"))
    # The title is the line's link to the task, and the hand-made task has no line.
    expect(line.get_by_role("button", name="Fix the composer draft")).to_be_visible()
    expect(lines.filter(has_text="Write the release notes")).to_have_count(0)
    # One row: the line is a single line of small text, not a wrapped block.
    box = line.bounding_box()
    assert box is not None
    assert box["height"] <= 48, box


@_DESKTOP
@pytest.mark.timeout(300)
def test_agent_chat_shows_a_line_for_a_task_a_watch_filed(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    _check_filed_task_line(page, base_url, db_uri)
    if shots := os.environ.get("FILED_TASK_LINE_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "filed-task-line-desktop.png"))
        page.get_by_test_id("filed-task-line").first.screenshot(
            path=str(Path(shots) / "filed-task-line-desktop-row.png")
        )


@_PHONE
@pytest.mark.timeout(300)
def test_phone_agent_chat_shows_a_line_for_a_task_a_watch_filed(
    page: Page, tray_server: tuple[str, str]
) -> None:
    base_url, db_uri = tray_server
    _check_filed_task_line(page, base_url, db_uri)
    line_box = page.get_by_test_id("filed-task-line").first.bounding_box()
    assert line_box is not None
    # The row fits the phone's width, and the title truncates before the source does.
    assert line_box["x"] + line_box["width"] <= 390 + 0.5, line_box
    source = page.get_by_test_id("filed-task-line-source").first
    assert source.evaluate("el => el.scrollWidth <= el.clientWidth"), "source is cut off"
    if shots := os.environ.get("FILED_TASK_LINE_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "filed-task-line-phone.png"))
        page.get_by_test_id("filed-task-line").first.screenshot(
            path=str(Path(shots) / "filed-task-line-phone-row.png")
        )
