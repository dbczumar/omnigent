"""The Tasks page lists tickets from every board and answers an agent's ask in place.

Real server, built web app: two projects each get a ticket, an agent asks this
user a question on one, and the page shows both tickets with the ask on top.
Replying from the row writes a comment that answers the ask.
"""

from __future__ import annotations

import os
import re
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Locator, Page, expect

from omnigent.factory.asks import ASK_EVENT, QUESTION, Ask
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("global_tasks_server")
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


def _board(base_url: str, name: str) -> str:
    project_id = str(
        _post(base_url, "/v1/projects", {"name": name, "config": {"host_type": "managed"}})["id"]
    )
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    return project_id


@_DESKTOP
@pytest.mark.timeout(300)
def test_tasks_page_lists_both_boards_and_answers_an_ask_in_place(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    suffix = uuid.uuid4().hex[:6]
    launch = _board(base_url, f"launch-{suffix}")
    exports = _board(base_url, f"exports-{suffix}")
    _post(base_url, f"/v1/projects/{launch}/tickets", {"title": "Draft the launch post"})
    asked = _post(base_url, f"/v1/projects/{exports}/tickets", {"title": "Pick the export format"})
    me = str(asked["requested_by"])

    # An agent's ask, as a worker session raises it: routed to the person who filed.
    question = "CSV or JSON for the first export?"
    ask = Ask(QUESTION, (me,), question)
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        exports,
        str(asked["id"]),
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "export format"}],
            events=[(ASK_EVENT, ask.payload())],
        ),
    )

    page.goto(f"{base_url}/inbox")
    needs_you = page.get_by_test_id("global-tasks-needs-you")
    expect(needs_you.get_by_text("Pick the export format")).to_be_visible(timeout=60_000)
    expect(needs_you.get_by_text(question)).to_be_visible()
    # Nobody has picked it up yet, so it waits under To do with the board's To do icon.
    to_do = page.get_by_test_id("global-tasks-group-to-do")
    unpicked = to_do.locator('[data-testid^="global-task-"]', has_text="Draft the launch post")
    expect(unpicked).to_be_visible()
    expect(unpicked.get_by_role("img", name="To do", exact=True)).to_be_visible()
    # The nav's Tasks row counts what needs you, not the old Inbox's sources.
    tasks_badge = page.get_by_test_id("inbox-button").get_by_label("1 thing needs you")
    expect(tasks_badge).to_have_text("1")
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-page.png"), full_page=True)

    needs_you.get_by_role("button", name="Reply", exact=True).click()
    page.get_by_label("Reply to Pick the export format").fill("JSON, please.")
    page.get_by_role("button", name="Send", exact=True).click()

    expect(needs_you).to_be_hidden(timeout=30_000)
    expect(tasks_badge).to_be_hidden()
    expect(page.get_by_text("Pick the export format")).to_be_visible()
    events = httpx.get(
        f"{base_url}/v1/projects/{exports}/tickets/{asked['id']}/events", timeout=20.0
    ).json()["data"]
    assert any(
        e["kind"] == "comment" and e["payload"].get("text") == "JSON, please." for e in events
    )


@_PHONE
@pytest.mark.timeout(300)
def test_phone_tapping_an_agent_task_before_its_thread_starts_the_thread_from_it(
    page: Page, board_server: tuple[str, str], tmp_path: Path, mock_llm_server_url: str
) -> None:
    base_url, db_uri = board_server
    suffix = uuid.uuid4().hex[:6]
    # Sending from the agent's composer needs a host to run it; the landing shows
    # "Connect a host to start" until one is online.
    with (
        httpx.Client(base_url=base_url) as client,
        # Claude's own gateway auth, aimed at the mock: a host whose Claude reads as signed
        # out can't take the Claude chat the first message starts.
        isolated_host(
            tmp_path / "host",
            base_url,
            env={
                "ANTHROPIC_BASE_URL": mock_llm_server_url,
                "ANTHROPIC_AUTH_TOKEN": "mock-key",
            },
        ) as host,
    ):
        host.wait_online(client, timeout=60)
        _open_task_and_send(page, base_url, db_uri, suffix)


@_DESKTOP
@pytest.mark.timeout(360)
def test_an_agent_task_starts_its_chat_on_the_agents_host_and_reopens_it(
    page: Page, board_server: tuple[str, str], tmp_path: Path, mock_llm_server_url: str
) -> None:
    base_url, db_uri = board_server
    suffix = uuid.uuid4().hex[:6]
    with (
        httpx.Client(base_url=base_url) as client,
        # Signed in to Claude through the mock, so the host can take the Claude chat the
        # first message starts.
        isolated_host(
            tmp_path / "host",
            base_url,
            env={
                "ANTHROPIC_BASE_URL": mock_llm_server_url,
                "ANTHROPIC_AUTH_TOKEN": "mock-key",
            },
        ) as host,
    ):
        host.wait_online(client, timeout=60)
        agent_id, task_id, title = _open_task_and_send(page, base_url, db_uri, suffix, touch=False)
        thread_id = client.get(f"/v1/omni-agents/{agent_id}/thread").json()["conversation_id"]
        assert thread_id

        # With a thread, the task opens beside it: the thread stays, with the task's detail.
        page.goto(f"{base_url}/inbox")
        row = page.get_by_test_id(f"global-task-{task_id}")
        expect(row).to_be_visible(timeout=60_000)
        row.click()
        expect(page.get_by_test_id("task-detail")).to_be_visible(timeout=60_000)
        expect(page).to_have_url(re.compile(rf"/c/{re.escape(thread_id)}$"), timeout=60_000)
        chat = client.get(f"/v1/omni-agents/{agent_id}/tasks/{task_id}/chat").json()
        assert chat["conversation_id"] is None

        # The detail starts the task's own chat, apart from the thread, on the agent's host.
        page.get_by_role("button", name="Chat about this task", exact=True).click()
        page.wait_for_url(
            lambda url: url.rsplit("/", 1)[-1] not in ("", thread_id), timeout=60_000
        )
        chat_id = page.url.rsplit("/", 1)[-1]
        tray = page.get_by_test_id("composer-task-tray")
        expect(tray).to_have_text(
            re.compile(rf"Chatting about\s*{re.escape(title)}"), timeout=60_000
        )
        # The chat stays about its task, so its tray has no way to end that.
        expect(tray.get_by_role("button", name="Stop chatting about this task")).to_have_count(0)
        chat = client.get(f"/v1/omni-agents/{agent_id}/tasks/{task_id}/chat").json()
        assert chat["conversation_id"] == chat_id
        session = client.get(f"/v1/sessions/{chat_id}").json()
        assert session["host_id"] == host.host_id

        # The tray's back button returns to the thread, and the chat is left as it was.
        tray.get_by_role("button", name=f"← Back to Helper {suffix}", exact=True).click()
        expect(page).to_have_url(re.compile(rf"/c/{re.escape(thread_id)}$"), timeout=60_000)

        # Opening the task again opens the same chat from its detail.
        expect(row).to_be_visible(timeout=60_000)
        row.click()
        page.get_by_role("button", name="Open task chat", exact=True).click()
        expect(page).to_have_url(re.compile(rf"/c/{re.escape(chat_id)}$"), timeout=60_000)


def _open_task_and_send(
    page: Page, base_url: str, db_uri: str, suffix: str, *, touch: bool = True
) -> tuple[str, str, str]:
    """Open an agent's task before its thread exists and start the thread from it.

    :param touch: Tap the task's row, as on a phone; else click it.

    :returns: The agent's id, the task's id and its title.
    """
    agent = _post(base_url, "/v1/omni-agents", {"name": f"Helper {suffix}", "description": "x"})
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}/thread", timeout=20.0).raise_for_status()
    title = f"Rotate the build keys {suffix}"
    task = _post(base_url, f"/v1/projects/{agent['project_id']}/tickets", {"title": title})
    # Marked as a task, as the agent's task tool files it; only tasks get a chat of their own.
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        str(agent["project_id"]),
        str(task["id"]),
        actor=EventActor(user_id=str(task["requested_by"]), session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": TASK_LABEL_KEY, "value": ""}]
        ),
    )

    page.goto(f"{base_url}/inbox")
    row = page.get_by_test_id(f"global-task-{task['id']}")
    expect(row).to_be_visible(timeout=60_000)
    open_row = row.tap if touch else row.click
    open_row()

    # Before the agent has a thread, the new-chat page carries the task in its tray.
    tray = page.get_by_test_id("composer-task-tray")
    expect(tray).to_have_text(re.compile(rf"Chatting about\s*{re.escape(title)}"), timeout=30_000)
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-page-phone-task-detail.png"))

    # The browser's back gesture returns to the Tasks page.
    page.go_back()
    expect(page).to_have_url(re.compile(r"/inbox$"), timeout=30_000)
    expect(row).to_be_visible(timeout=30_000)

    # Opening it again and sending a first message creates the thread, which opens focused on
    # the task with its detail, and the message carries the task.
    open_row()
    expect(tray).to_have_text(re.compile(rf"Chatting about\s*{re.escape(title)}"), timeout=30_000)
    # The first message starts a Claude chat on the host, which needs the CLI installed.
    if shutil.which("claude") is None:
        pytest.skip("claude CLI is required to start the agent's first chat")
    page.get_by_test_id("new-chat-landing-input").fill("Start on this.")
    page.get_by_role("button", name="Start session", exact=True).click()
    expect(page).to_have_url(re.compile(r"/c/"), timeout=60_000)
    expect(page.get_by_test_id("composer-task-tray")).to_have_text(
        re.compile(rf"Chatting about\s*{re.escape(title)}"), timeout=60_000
    )
    # The workspace's Tasks panel beside the chat shows the detail itself; without one, as on
    # a phone, a dialog does.
    detail = (
        page.get_by_role("dialog", name=title)
        .get_by_test_id("task-detail")
        .or_(
            page.get_by_role("complementary", name="Workspace").get_by_role(
                "region", name=title, exact=True
            )
        )
    )
    expect(detail).to_be_visible(timeout=60_000)
    return str(agent["id"]), str(task["id"]), title


@_DESKTOP
@pytest.mark.timeout(300)
def test_an_open_reply_shows_a_reworded_question_and_says_it_changed(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    board = _board(base_url, f"rename-{uuid.uuid4().hex[:6]}")
    asked = _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Name the beta"})
    me = str(asked["requested_by"])
    store = SqlAlchemyProjectTicketStore(db_uri)

    def ask(question: str) -> None:
        store.edit_ticket(
            board,
            str(asked["id"]),
            actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
            edit=lambda _project, ticket, _event: TicketChange(
                labels=[*ticket.labels, {"key": "needs-human", "value": "beta name"}],
                events=[(ASK_EVENT, Ask(QUESTION, (me,), question).payload())],
            ),
        )

    ask("Call it Beta or Preview?")
    page.goto(f"{base_url}/inbox")
    row = page.get_by_test_id(f"global-task-{asked['id']}")
    question = page.get_by_test_id(f"task-row-question-{asked['id']}")
    expect(question).to_have_text("Call it Beta or Preview?", timeout=60_000)
    row.get_by_role("button", name="Reply", exact=True).click()
    page.get_by_label("Reply to Name the beta").fill("Preview")

    # The agent rewords the question while the reply is open; the next refresh brings it.
    ask("Call it Preview or Early access?")
    expect(question).to_have_text("Call it Preview or Early access?", timeout=60_000)
    changed = row.locator("[data-testid^='task-ask-question-changed-']")
    expect(changed).to_have_text("This question changed while you had it open.")
    # The draft stays, and the answer goes to the question now shown.
    expect(page.get_by_label("Reply to Name the beta")).to_have_value("Preview")
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-page-question-changed.png"))
    page.get_by_role("button", name="Send", exact=True).click()
    expect(row.get_by_role("button", name="Reply", exact=True)).to_be_hidden(timeout=30_000)
    events = httpx.get(
        f"{base_url}/v1/projects/{board}/tickets/{asked['id']}/events", timeout=20.0
    ).json()["data"]
    assert any(e["kind"] == "comment" and e["payload"].get("text") == "Preview" for e in events)


def _ask_with_context(page: Page, board_server: tuple[str, str]) -> str:
    """Raises an ask that carries Waiting/Meanwhile context; returns the ticket id."""
    base_url, db_uri = board_server
    board = _board(base_url, f"keys-{uuid.uuid4().hex[:6]}")
    asked = _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Rotate the signing key"})
    me = str(asked["requested_by"])
    ask = Ask(
        QUESTION,
        (me,),
        "Rotate the key tonight or after the release? "
        "Waiting: the rotation step. Meanwhile: drafting the runbook.",
    )
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        str(asked["id"]),
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "rotation time"}],
            events=[(ASK_EVENT, ask.payload())],
        ),
    )
    page.goto(f"{base_url}/inbox")
    return str(asked["id"])


def _expect_question_without_context(page: Page, ticket_id: str, shot: str) -> None:
    # The row's line is the question alone; the waiting and meanwhile context stays with the task.
    question = page.get_by_test_id(f"task-row-question-{ticket_id}")
    expect(question).to_have_text("Rotate the key tonight or after the release?", timeout=60_000)
    row = page.get_by_test_id(f"global-task-{ticket_id}")
    expect(row).not_to_contain_text("Waiting: the rotation step")
    expect(row).not_to_contain_text("Meanwhile: drafting the runbook")
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / shot), full_page=True)


@_DESKTOP
@pytest.mark.timeout(300)
def test_an_asks_row_shows_its_question_and_leaves_the_context_to_the_task(
    page: Page, board_server: tuple[str, str]
) -> None:
    ticket_id = _ask_with_context(page, board_server)
    _expect_question_without_context(page, ticket_id, "tasks-page-ask-question.png")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_an_asks_row_shows_its_question_without_the_context(
    page: Page, board_server: tuple[str, str]
) -> None:
    ticket_id = _ask_with_context(page, board_server)
    _expect_question_without_context(page, ticket_id, "tasks-page-phone-ask-question.png")


def _desktop_sized_with_a_full_hit_area(button: Locator) -> None:
    """On a phone, a row button is drawn at desktop size with an invisible 44px hit area."""
    box = button.bounding_box()
    assert box is not None and box["height"] < 44, f"drawn too tall on a phone: {box}"
    hit = button.evaluate("el => parseFloat(getComputedStyle(el, '::before').height)")
    assert hit >= 44, f"hit area is {hit}px on a phone"


@_PHONE
@pytest.mark.timeout(300)
def test_phone_a_long_token_wraps_and_reply_and_send_keep_a_full_hit_area(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    board = _board(base_url, f"sha-{uuid.uuid4().hex[:6]}")
    asked = _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Check the fix landed"})
    me = str(asked["requested_by"])
    sha = "0123456789abcdef0123456789abcdef01234567"
    ask = Ask(QUESTION, (me,), f"Has {sha} reached the app, and should I recheck it?")
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        str(asked["id"]),
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "recheck"}],
            events=[(ASK_EVENT, ask.payload())],
        ),
    )
    page.goto(f"{base_url}/inbox")
    question = page.get_by_test_id(f"task-row-question-{asked['id']}")
    expect(question).to_contain_text(sha, timeout=60_000)
    width = page.viewport_size["width"] if page.viewport_size else 390

    def inside_screen(locator: Locator) -> None:
        box = locator.bounding_box()
        assert box is not None
        assert box["x"] + box["width"] <= width, box
        # Clipped text keeps the box on screen, so also check nothing overflows it.
        assert locator.evaluate("el => el.scrollWidth <= el.clientWidth + 1")

    # The SHA wraps instead of running the question past the screen's edge.
    inside_screen(question)
    reply = page.get_by_test_id(f"task-row-reply-{asked['id']}")
    _desktop_sized_with_a_full_hit_area(reply)
    reply.click()
    inside_screen(question)
    send = page.get_by_test_id(f"global-task-{asked['id']}").get_by_role(
        "button", name="Send", exact=True
    )
    _desktop_sized_with_a_full_hit_area(send)
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-page-phone-long-token.png"), full_page=True)


_WIDE = pytest.mark.browser_context_args(viewport={"width": 1500, "height": 900})
# The row's fixed columns and gaps: state icon, agent, date, and four 10px gaps.
_ROW_FIXED_PX = 15 + 18 + 58 + 4 * 10


@_WIDE
@pytest.mark.timeout(300)
def test_a_row_with_no_category_gives_the_title_the_room_and_agents_stay_aligned(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    board = _board(base_url, f"room-{uuid.uuid4().hex[:6]}")
    plain = _post(
        base_url,
        f"/v1/projects/{board}/tickets",
        {
            "title": "Write the migration guide for the new storage layout, covering every "
            "step from the first backup through the final cut-over and the rollback plan"
        },
    )
    tagged = _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Rotate the keys"})
    me = str(tagged["requested_by"])
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        str(tagged["id"]),
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "category", "value": "Incidents"}],
        ),
    )
    page.goto(f"{base_url}/inbox")
    plain_id, tagged_id = str(plain["id"]), str(tagged["id"])
    expect(page.get_by_test_id(f"task-row-category-{tagged_id}")).to_have_text(
        "Incidents", timeout=60_000
    )
    expect(page.get_by_test_id(f"task-row-line-{plain_id}")).to_be_visible()

    def box(test_id: str) -> dict[str, float]:
        found = page.get_by_test_id(test_id).bounding_box()
        assert found is not None, test_id
        return found

    # An empty category cell takes no width, so the title gets all but the fixed columns.
    line = box(f"task-row-line-{plain_id}")
    title = box(f"task-row-title-{plain_id}")
    assert title["width"] >= line["width"] - _ROW_FIXED_PX - 2, (title, line)
    # With or without a category, every row's agent and date sit in the same place.
    for cell in ("agent", "when"):
        assert (
            abs(box(f"task-row-{cell}-{plain_id}")["x"] - box(f"task-row-{cell}-{tagged_id}")["x"])
            < 1
        )
    # A category sits just before the agent, at its chip's width.
    chip = box(f"task-row-category-{tagged_id}")
    agent = box(f"task-row-agent-{tagged_id}")
    assert 0 < chip["width"] <= 132, chip
    assert abs(chip["x"] + chip["width"] + 10 - agent["x"]) < 1.5, (chip, agent)
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-page-title-room.png"))


def _seed_needs_you_ask(base_url: str, db_uri: str, question: str) -> str:
    """Files a ticket for this user, raises an agent's ask on it, and returns its title.

    ``question`` may name the user as ``{me}``, as an ask routed to them does.
    """
    suffix = uuid.uuid4().hex[:6]
    title = f"Merge the fix {suffix}"
    board = _board(base_url, f"merge-{suffix}")
    asked = _post(base_url, f"/v1/projects/{board}/tickets", {"title": title})
    me = str(asked["requested_by"])
    ask = Ask(QUESTION, (me,), question.format(me=me))
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        str(asked["id"]),
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "merge"}],
            events=[(ASK_EVENT, ask.payload())],
        ),
    )
    return title


_MERGE_QUESTION = "Nothing has been merged or pushed. @{me} Do you approve merging the branch?"


def _merge_card_text(title: str) -> re.Pattern[str]:
    """A Needs you card's whole text: its title, time, the asking sentence, and Reply.

    The card shows only the sentence that asks, so the lead-up is left to the task.
    """
    # The parts sit in flex items, so their text meets without a space.
    return re.compile(
        rf"^\s*{re.escape(title)}\s*\d{{1,2}}:\d{{2}}\s*[AP]M\s*"
        r"Do you approve merging the branch\?\s*Reply\s*$"
    )


@_DESKTOP
@pytest.mark.timeout(300)
def test_needs_you_drops_a_mention_that_starts_a_sentence(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    title = _seed_needs_you_ask(base_url, db_uri, _MERGE_QUESTION)
    page.goto(f"{base_url}/inbox")
    needs_you = page.get_by_test_id("global-tasks-needs-you")
    card = needs_you.locator('[data-testid^="global-task-"]', has_text=title)
    expect(card).to_have_text(_merge_card_text(title), timeout=60_000)
    if shots := os.environ.get("NEEDS_YOU_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "needs-you-desktop.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_needs_you_drops_a_mention_that_starts_a_sentence(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    title = _seed_needs_you_ask(base_url, db_uri, _MERGE_QUESTION)
    page.goto(f"{base_url}/inbox")
    needs_you = page.get_by_test_id("global-tasks-needs-you")
    card = needs_you.locator('[data-testid^="global-task-"]', has_text=title)
    expect(card).to_have_text(_merge_card_text(title), timeout=60_000)
    if shots := os.environ.get("NEEDS_YOU_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "needs-you-phone.png"))


@_DESKTOP
@pytest.mark.timeout(300)
def test_a_task_with_sub_tasks_shows_its_count_and_opens_them_underneath(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, _db_uri = board_server
    board = _board(base_url, f"subtasks-{uuid.uuid4().hex[:6]}")
    parent = str(
        _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Launch the export"})["id"]
    )
    subs = [
        str(_post(base_url, f"/v1/projects/{board}/tickets", {"title": title})["id"])
        for title in ("Draft the notes", "Cut the build", "Tell support")
    ]
    for sub in subs:
        httpx.put(
            f"{base_url}/v1/projects/{board}/tickets/{parent}/children",
            json={"child_ticket_id": sub, "child_project_id": board},
            timeout=20.0,
        ).raise_for_status()

    page.goto(f"{base_url}/inbox")
    expect(page.get_by_test_id(f"task-row-sub-task-count-{parent}")).to_have_text(
        "0/3", timeout=60_000
    )
    toggle = page.get_by_test_id(f"task-row-sub-tasks-toggle-{parent}")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    for sub in subs:
        expect(page.get_by_test_id(f"global-task-{sub}")).to_be_visible()

    def left(test_id: str) -> float:
        found = page.get_by_test_id(test_id).bounding_box()
        assert found is not None, test_id
        return found["x"]

    # Each sub-task sits one step in from its task, in the same agent column.
    for sub in subs:
        assert abs(left(f"task-row-title-{sub}") - left(f"task-row-title-{parent}") - 22) < 1.5
        assert abs(left(f"task-row-agent-{sub}") - left(f"task-row-agent-{parent}")) < 1


@_PHONE
@pytest.mark.timeout(300)
def test_on_a_phone_the_sub_task_arrow_sits_on_the_state_icons_line(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, _db_uri = board_server
    board = _board(base_url, f"subtask-arrow-{uuid.uuid4().hex[:6]}")
    # Long enough to wrap over several lines at phone width, so the row is tall.
    title = "Prepare the quarterly export, check every column against last quarter and send it on"
    parent = str(_post(base_url, f"/v1/projects/{board}/tickets", {"title": title})["id"])
    sub = str(_post(base_url, f"/v1/projects/{board}/tickets", {"title": "Check columns"})["id"])
    httpx.put(
        f"{base_url}/v1/projects/{board}/tickets/{parent}/children",
        json={"child_ticket_id": sub, "child_project_id": board},
        timeout=20.0,
    ).raise_for_status()

    page.goto(f"{base_url}/inbox")
    toggle = page.get_by_test_id(f"task-row-sub-tasks-toggle-{parent}")
    expect(toggle).to_be_visible(timeout=60_000)
    line = page.get_by_test_id(f"task-row-line-{parent}")
    icon = line.locator("svg[role=img]").first
    title_box = page.get_by_test_id(f"task-row-title-text-{parent}").bounding_box()
    arrow = toggle.bounding_box()
    state = icon.bounding_box()
    assert title_box is not None and arrow is not None and state is not None
    assert title_box["height"] > 2 * state["height"], title_box
    arrow_mid = arrow["y"] + arrow["height"] / 2
    state_mid = state["y"] + state["height"] / 2
    assert abs(arrow_mid - state_mid) < 1.5, (arrow, state)
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-page-phone-sub-task-arrow.png"))


def expect_toolbar_on_one_phone_row(toolbar: Locator, controls: dict[str, str]) -> None:
    """Each control is listed by its accessible name, sits on one row, and has a 44px target.

    *controls* maps a control's accessible name to its test id.
    """
    boxes: dict[str, dict[str, float]] = {}
    for name, testid in controls.items():
        control = toolbar.get_by_role("button", name=name, exact=True)
        expect(control).to_have_count(1)
        expect(control).to_have_attribute("data-testid", testid)
        box = control.bounding_box()
        assert box is not None, name
        boxes[name] = box
    tops = [box["y"] for box in boxes.values()]
    assert max(tops) - min(tops) <= 2, f"the toolbar wraps onto two rows: {boxes}"
    for name, box in boxes.items():
        assert box["width"] >= 44 and box["height"] >= 44, f"{name!r} is {box} on a phone"


@_PHONE
@pytest.mark.timeout(300)
def test_phone_the_tasks_toolbar_fits_one_row_with_44px_controls(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, _db_uri = board_server
    board = _board(base_url, f"toolbar-phone-{uuid.uuid4().hex[:6]}")
    _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Check the toolbar row"})

    page.goto(f"{base_url}/inbox")
    expect(page.get_by_test_id("global-tasks-sort")).to_be_visible(timeout=60_000)
    toolbar = page.get_by_test_id("global-tasks-show").locator("xpath=..")
    expect_toolbar_on_one_phone_row(
        toolbar,
        {
            "Show Mine": "global-tasks-show",
            "Filter": "global-tasks-filter",
            "Sort": "global-tasks-sort",
            "Display": "global-tasks-display",
        },
    )
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-toolbar-phone.png"))


@_DESKTOP
@pytest.mark.timeout(300)
def test_desktop_the_tasks_toolbar_keeps_its_text_labels(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, _db_uri = board_server
    board = _board(base_url, f"toolbar-desktop-{uuid.uuid4().hex[:6]}")
    _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Check the desktop labels"})

    page.goto(f"{base_url}/inbox")
    expect(page.get_by_test_id("global-tasks-sort")).to_be_visible(timeout=60_000)
    for label in ("Filter", "Sort", "Display"):
        expect(page.get_by_role("button", name=label, exact=True)).to_be_visible()
        expect(page.get_by_test_id(f"global-tasks-{label.lower()}")).to_have_text(
            re.compile(label)
        )
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-toolbar-desktop.png"))
