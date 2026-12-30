"""An agent chat's right panel opens on the agent's Tasks, with its asks answered in place.

Real server, built web app: a chat is labeled as a person's thread with an agent, whose
board holds a ticket with an ask routed to that person. The panel shows the agent's
Tasks tab (and not the session tabs), the ask under Waiting on you with a count, and
replying from the card writes the answering comment to the ticket.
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

from omnigent.factory.asks import ASK_EVENT, QUESTION, Ask
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle
from tests.e2e_ui.projects.test_global_tasks_page import expect_toolbar_on_one_phone_row

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
#: The label T-5's agent threads carry; its value is the agent (and its board's) id.
_AGENT_THREAD_LABEL = "omni_agent_thread"


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("agent_tasks_server")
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


def _post(base_url: str, path: str, body: dict[str, object]) -> dict[str, object]:
    resp = httpx.post(f"{base_url}{path}", json=body, timeout=20.0)
    resp.raise_for_status()
    return resp.json()


def _agent_thread_with_ask(
    base_url: str, db_uri: str, question: str, options: tuple[str, ...] = ()
) -> tuple[str, str, str]:
    """An agent thread whose board has an open ticket and one asking the viewer *question*.

    Returns the session id, the board id and the asked ticket's id.
    """
    suffix = uuid.uuid4().hex[:6]
    # The agent-thread label is kept only on an agent's own board, so the board is an agent's.
    board = str(_post(base_url, "/v1/omni-agents", {"name": f"agent-{suffix}"})["project_id"])
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{board}/thread", timeout=20.0).raise_for_status()
    _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Timer wake-ups are never lost"})
    asked = _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Ship the export fix"})
    me = str(asked["requested_by"])
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        str(asked["id"]),
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "merge ok"}],
            events=[(ASK_EVENT, Ask(QUESTION, (me,), question, options=options).payload())],
        ),
    )

    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": board, "labels": {_AGENT_THREAD_LABEL: board}},
        timeout=30.0,
    )
    created.raise_for_status()
    session_id = str(created.json()["session_id"])
    httpx.put(
        f"{base_url}/v1/omni-agents/{board}/thread",
        json={"conversation_id": session_id},
        timeout=20.0,
    ).raise_for_status()
    return session_id, board, str(asked["id"])


@_DESKTOP
@pytest.mark.timeout(300)
def test_agent_chat_opens_on_tasks_and_answers_an_ask_in_place(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    question = "OK to merge the export fix?"
    session_id, board, asked_id = _agent_thread_with_ask(base_url, db_uri, question)

    page.goto(f"{base_url}/c/{session_id}")
    tasks_tab = page.get_by_role("tab", name="Tasks 1 waiting on you")
    expect(tasks_tab).to_be_visible(timeout=60_000)
    expect(tasks_tab).to_have_attribute("aria-selected", "true")
    for name in ("Files", "Changes", "Pull Requests"):
        expect(page.get_by_role("tab", name=name, exact=True)).to_have_count(0)
    waiting = page.get_by_test_id("global-tasks-needs-you")
    expect(waiting.get_by_text(question)).to_be_visible()
    expect(
        page.get_by_test_id("global-tasks-list").get_by_text("Timer wake-ups are never lost")
    ).to_be_visible()
    if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-tasks-tab.png"))

    waiting.get_by_role("button", name="Reply", exact=True).click()
    page.get_by_label("Reply to Ship the export fix").fill("Yes, merge it.")
    waiting.get_by_role("button", name="Send", exact=True).click()

    expect(waiting).to_be_hidden(timeout=30_000)
    expect(page.get_by_role("tab", name="Tasks", exact=True)).to_be_visible()
    events = httpx.get(
        f"{base_url}/v1/projects/{board}/tickets/{asked_id}/events", timeout=20.0
    ).json()["data"]
    assert any(
        e["kind"] == "comment" and e["payload"].get("text") == "Yes, merge it." for e in events
    )


@_PHONE
@pytest.mark.timeout(300)
def test_phone_agent_chat_opens_tasks_from_the_header_in_one_tap(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    question = "OK to ship the phone fix?"
    session_id, _board, _asked_id = _agent_thread_with_ask(base_url, db_uri, question)

    page.goto(f"{base_url}/c/{session_id}")
    tasks = page.get_by_role("button", name="Tasks, 1 waiting on you")
    expect(tasks).to_be_visible(timeout=60_000)
    if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-tasks-phone-header.png"))

    tasks.tap()
    sheet = page.get_by_test_id("tasks-panel-drawer")
    expect(sheet).to_have_attribute("data-state", "open")
    expect(sheet.get_by_test_id("global-tasks-needs-you").get_by_text(question)).to_be_visible()
    expect(
        sheet.get_by_test_id("global-tasks-list").get_by_text("Timer wake-ups are never lost")
    ).to_be_visible()
    # Full screen once the slide-in transition settles.
    page.wait_for_function(
        """() => {
          const r = document.querySelector('[data-testid="tasks-panel-drawer"]')
            .getBoundingClientRect();
          return Math.abs(r.left) < 1 && Math.abs(r.width - innerWidth) < 1
            && Math.abs(r.height - innerHeight) < 1;
        }"""
    )
    if shots:
        page.screenshot(path=str(Path(shots) / "agent-tasks-phone-sheet.png"))

    sheet.get_by_role("button", name="Close", exact=True).tap()
    # The sheet slides off-screen and goes inert rather than unmounting.
    expect(sheet).to_have_attribute("data-state", "closed")
    expect(tasks).to_be_visible()


#: Near the longest choice an ask may offer, as a whole sentence.
_LONG_CHOICE = (
    "Leave the sub-tasks open; I'll describe them in the thread once the release notes "
    "are drafted and checked"
)


@pytest.mark.parametrize(
    "viewport",
    [
        pytest.param({"width": 1440, "height": 900}, id="desktop"),
        pytest.param({"width": 390, "height": 844}, id="phone"),
    ],
)
@pytest.mark.timeout(300)
def test_a_long_answer_choice_keeps_its_row_inside_the_tasks_panel(
    page: Page, board_server: tuple[str, str], viewport: dict[str, int]
) -> None:
    base_url, db_uri = board_server
    page.set_viewport_size(viewport)
    session_id, _board, _asked_id = _agent_thread_with_ask(
        base_url, db_uri, "Which sub-tasks should stay open?", options=("Red", _LONG_CHOICE)
    )

    page.goto(f"{base_url}/c/{session_id}")
    if viewport["width"] < 768:
        tasks = page.get_by_role("button", name="Tasks, 1 waiting on you")
        expect(tasks).to_be_visible(timeout=60_000)
        tasks.click()
        scope = page.get_by_test_id("tasks-panel-drawer")
        expect(scope).to_have_attribute("data-state", "open")
        # Measure once the slide-in transition settles.
        page.wait_for_function(
            """() => Math.abs(document.querySelector('[data-testid="tasks-panel-drawer"]')
              .getBoundingClientRect().left) < 1"""
        )
    else:
        scope = page
    waiting = scope.get_by_test_id("global-tasks-needs-you")
    # The choices sit in the row's reply panel, which Reply opens in place.
    reply = waiting.get_by_role("button", name="Reply", exact=True)
    expect(reply).to_be_visible(timeout=60_000)
    reply.click()
    choice = waiting.get_by_role("button", name=_LONG_CHOICE, exact=True)
    expect(choice).to_be_visible(timeout=60_000)

    list_box = scope.get_by_test_id("global-tasks-list").bounding_box()
    assert list_box is not None
    for button in waiting.get_by_role("button").all():
        box = button.bounding_box()
        assert box is not None
        label = button.inner_text()
        assert box["x"] >= list_box["x"] - 0.5, f"{label!r} starts left of the list"
        assert box["x"] + box["width"] <= list_box["x"] + list_box["width"] + 0.5, (
            f"{label!r} runs past the list's right edge"
        )
        assert button.evaluate("el => el.scrollWidth <= el.clientWidth"), f"{label!r} is cut"
    if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
        name = "desktop" if viewport["width"] >= 768 else "phone"
        page.screenshot(path=str(Path(shots) / f"tasks-long-choice-{name}.png"))


_LONG_TITLE = "Draft three short release-note lines for the CSV export fix"
_LONG_AGENT = "UX test p20-t327 release-notes writer"


@pytest.mark.parametrize(
    "viewport",
    [
        pytest.param({"width": 1440, "height": 900}, id="desktop"),
        pytest.param({"width": 390, "height": 844}, id="phone"),
    ],
)
@pytest.mark.timeout(300)
def test_a_long_hand_off_chip_leaves_the_task_title_its_width(
    page: Page, board_server: tuple[str, str], viewport: dict[str, int]
) -> None:
    """A task handed to a long-named agent keeps its title readable in the Tasks panel.

    The chip goes on its own line under the title and shortens, with the whole status in
    its tooltip, instead of squeezing the title to a few letters beside it.
    """
    from omnigent.factory.stall import HANDED_OFF_LABEL
    from omnigent.omni_agents.hand_offs import HAND_OFF_THREAD_LABEL

    base_url, db_uri = board_server
    page.set_viewport_size(viewport)
    session_id, board, _asked_id = _agent_thread_with_ask(base_url, db_uri, "Merge it?")
    handed = _post(base_url, f"/v1/projects/{board}/tickets", {"title": _LONG_TITLE})
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        str(handed["id"]),
        actor=EventActor(user_id=str(handed["requested_by"]), session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[
                *ticket.labels,
                {"key": HANDED_OFF_LABEL, "value": _LONG_AGENT},
                # A thread with no turns yet: the agent hasn't started.
                {"key": HAND_OFF_THREAD_LABEL, "value": uuid.uuid4().hex},
            ]
        ),
    )

    page.goto(f"{base_url}/c/{session_id}")
    if viewport["width"] < 768:
        tasks = page.get_by_role("button", name="Tasks, 1 waiting on you")
        expect(tasks).to_be_visible(timeout=60_000)
        tasks.click()
        scope = page.get_by_test_id("tasks-panel-drawer")
        expect(scope).to_have_attribute("data-state", "open")
        page.wait_for_function(
            """() => Math.abs(document.querySelector('[data-testid="tasks-panel-drawer"]')
              .getBoundingClientRect().left) < 1"""
        )
    else:
        scope = page
    # ``has=`` matches inside the row, so it must not carry the drawer scope.
    title_in_row = page.locator(
        "[data-testid^='task-row-title-']:not([data-testid^='task-row-title-text-'])",
        has_text=_LONG_TITLE,
    )
    row = scope.locator("[data-testid^='global-task-']", has=title_in_row)
    title = row.locator(
        "[data-testid^='task-row-title-']:not([data-testid^='task-row-title-text-'])"
    )
    expect(title).to_be_visible(timeout=60_000)
    # The hand-off status is no longer a line of its own: it leads the row's hover.
    expect(row).to_have_attribute("title", re.compile(rf"^Handed to {re.escape(_LONG_AGENT)}"))

    row_box, title_box = (locator.bounding_box() for locator in (row, title))
    assert row_box is not None and title_box is not None
    # The title has the row's text column, since nothing sits beside it.
    assert title_box["width"] >= 0.6 * row_box["width"], (title_box, row_box)
    # The whole title shows, however many lines it wraps to: none of it is clipped.
    overflow = row.locator("[data-testid^='task-row-title-text-']").evaluate(
        """el => ({
            height: el.scrollHeight - el.clientHeight,
            width: el.scrollWidth - el.clientWidth,
            outer: el.getBoundingClientRect().bottom
              - el.parentElement.getBoundingClientRect().bottom,
        })"""
    )
    assert overflow["height"] <= 1 and overflow["width"] <= 1, overflow
    assert overflow["outer"] <= 1, overflow
    if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
        name = "desktop" if viewport["width"] >= 768 else "phone"
        page.screenshot(path=str(Path(shots) / f"tasks-hand-off-chip-{name}.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_the_agent_tasks_toolbar_fits_one_row_with_44px_controls(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    session_id, _board, _asked_id = _agent_thread_with_ask(base_url, db_uri, "Ship the phone row?")

    page.goto(f"{base_url}/c/{session_id}")
    tasks = page.get_by_role("button", name="Tasks, 1 waiting on you")
    expect(tasks).to_be_visible(timeout=60_000)
    tasks.tap()
    drawer = page.get_by_test_id("tasks-panel-drawer")
    expect(drawer).to_have_attribute("data-state", "open")
    toolbar = drawer.get_by_test_id("agent-task-toolbar")
    # Sort shows once the agent's list has a task, so the row is complete by then.
    expect(toolbar.get_by_test_id("global-tasks-sort")).to_be_visible(timeout=60_000)
    # Measure once the slide-in transition settles.
    page.wait_for_function(
        """() => Math.abs(document.querySelector('[data-testid="tasks-panel-drawer"]')
          .getBoundingClientRect().left) < 1"""
    )
    expect_toolbar_on_one_phone_row(
        toolbar,
        {
            "Show Mine": "agent-tasks-show",
            "Filter": "agent-tasks-filter",
            "Sort": "global-tasks-sort",
            "Display": "agent-tasks-display",
        },
    )
    if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-tasks-toolbar-phone.png"))


@_DESKTOP
@pytest.mark.timeout(300)
def test_desktop_the_agent_tasks_toolbar_keeps_its_text_labels(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    session_id, _board, _asked_id = _agent_thread_with_ask(
        base_url, db_uri, "Ship the desktop row?"
    )

    page.goto(f"{base_url}/c/{session_id}")
    toolbar = page.get_by_test_id("agent-task-toolbar")
    expect(toolbar.get_by_test_id("global-tasks-sort")).to_be_visible(timeout=60_000)
    for label in ("Filter", "Sort", "Display"):
        expect(toolbar.get_by_role("button", name=label, exact=True)).to_be_visible()
        expect(toolbar.get_by_text(label, exact=True)).to_be_visible()
    if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-tasks-toolbar-desktop.png"))
