"""On a phone, an agent's chat names its agent in the top bar: its icon and name show.

Real server, built web app, at 390x844. The bar also carries the chat's controls and
Tasks with its waiting count; they must leave room for the agent, so the icon and name
are on screen and not covered, not merely in the DOM. Covers Omni and an agent the
user created.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from playwright.sync_api import Page, Route, expect

from omnigent.factory.asks import ASK_EVENT, QUESTION, Ask
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import (
    _BUILD_OUTPUT,
    _REPO_ROOT,
    _build_hello_world_bundle,
    fetch_with_retry,
)

_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)

_TITLE = ".chat-header [data-testid='agent-chat-title']"

#: As many tasks waiting as the bar was seen with, so Tasks carries a two-digit count.
_WAITING = 13

#: A name this short, like Omni's, shows in full; a longer one keeps at least
#: _NAME_MIN_PX before it truncates.
_NAME_IN_FULL = 6
_NAME_MIN_PX = 40

#: Whether each named part of the title is inside the viewport and is what's drawn
#: at its center, so nothing covers it.
_SHOWN = """(selector) => {
    const el = document.querySelector(selector);
    if (el === null) return "missing";
    const box = el.getBoundingClientRect();
    if (box.width < 1 || box.height < 1) return "no size";
    if (box.left < 0 || box.right > window.innerWidth) return `off screen at ${box.left}`;
    const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
    return hit !== null && (el === hit || el.contains(hit)) ? "shown" : "covered";
}"""


#: The bar's controls and their widths, to say what crowds the title out.
_BAR = """() => [...document.querySelectorAll('.chat-header > div > *')].map((el) => {
    const label =
        el.getAttribute('aria-label') ||
        el.getAttribute('data-testid') ||
        `${el.tagName}.${String(el.className).slice(0, 80)}`;
    return `${label}:${Math.round(el.getBoundingClientRect().width)}`;
}).join(' ')"""


@pytest.fixture(scope="module")
def agent_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with agents on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("phone_agent_chat_title_server")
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


def _thread(base_url: str, agent: dict[str, object]) -> str:
    """A session made *agent*'s thread, as opening its chat does."""
    created = post_session_bundle(
        httpx.post, f"{base_url}/v1/sessions", _build_hello_world_bundle(), timeout=30.0
    )
    created.raise_for_status()
    thread_id = str(created.json()["session_id"])
    httpx.patch(
        f"{base_url}/v1/sessions/{thread_id}",
        json={"project_id": agent["project_id"], "labels": {"omni_agent_thread": agent["id"]}},
        timeout=20.0,
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()
    return thread_id


def _omni(base_url: str) -> dict[str, object]:
    agents = httpx.get(f"{base_url}/v1/omni-agents", timeout=20.0).json()["data"]
    return next(agent for agent in agents if agent.get("builtin") == "omni")


def _created(base_url: str) -> dict[str, object]:
    response = httpx.post(
        f"{base_url}/v1/omni-agents", json={"name": "Release notes writer"}, timeout=20.0
    )
    response.raise_for_status()
    return dict(response.json())


def _wait_on_me(base_url: str, db_uri: str, agent: dict[str, object]) -> None:
    """Asks on the agent's board, raised as a worker session raises them, routed to me."""
    project_id = str(agent["project_id"])
    # Its board turns on as opening its chat does.
    httpx.post(
        f"{base_url}/v1/omni-agents/{agent['id']}/activate", timeout=30.0
    ).raise_for_status()
    store = SqlAlchemyProjectTicketStore(db_uri)
    for number in range(_WAITING):
        response = httpx.post(
            f"{base_url}/v1/projects/{project_id}/tickets",
            json={"title": f"Decide step {number}"},
            timeout=20.0,
        )
        response.raise_for_status()
        ticket = response.json()
        me = str(ticket["requested_by"])
        ask = Ask(QUESTION, (me,), f"Go ahead with step {number}?")
        store.edit_ticket(
            project_id,
            str(ticket["id"]),
            actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
            edit=lambda _project, current, _event, ask=ask: TicketChange(
                labels=[*current.labels, {"key": "needs-human", "value": "go ahead"}],
                events=[(ASK_EVENT, ask.payload())],
            ),
        )


def _assert_title_shown(page: Page, base_url: str, thread_id: str, name: str, shot: str) -> None:
    page.goto(f"{base_url}/c/{thread_id}")
    close = page.get_by_role("button", name="Close sidebar")
    menu = page.get_by_test_id("header-conversation-actions")
    expect(close.or_(menu).first).to_be_visible(timeout=60_000)
    if close.is_visible():
        close.click()
    # The bar's controls settle after the session loads; check once they're in.
    expect(menu).to_be_visible(timeout=30_000)
    expect(page.locator(_TITLE)).to_contain_text(name, timeout=30_000)
    expect(page.get_by_test_id("mobile-agent-tasks-waiting")).to_have_text(
        str(_WAITING), timeout=60_000
    )
    # The title is "<icon> <name>" on a phone.
    for part in ("icon", "name"):
        selector = f"{_TITLE} > :nth-child({1 if part == 'icon' else 2})"
        try:
            page.wait_for_function(f"() => ({_SHOWN})({selector!r}) === 'shown'", timeout=10_000)
        except Exception as error:
            state = page.evaluate(f"() => ({_SHOWN})({selector!r})")
            bar = page.evaluate(_BAR)
            raise AssertionError(f"the agent's {part} isn't shown: {state}; bar: {bar}") from error
    name_box = page.locator(f"{_TITLE} > :nth-child(2)")
    expect(name_box).to_have_text(name)
    shown, cut = name_box.evaluate("el => [el.clientWidth, el.scrollWidth > el.clientWidth]")
    if len(name) <= _NAME_IN_FULL:
        assert not cut, f"a short name shows in full; {shown}px shown; bar: {page.evaluate(_BAR)}"
    else:
        assert shown >= _NAME_MIN_PX, (
            f"only {shown}px of the name shows; bar: {page.evaluate(_BAR)}"
        )
    if shots := os.environ.get("PHONE_AGENT_TITLE_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / shot))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_omni_chat_shows_omnis_icon_and_name(
    page: Page, agent_server: tuple[str, str]
) -> None:
    base_url, db_uri = agent_server
    omni = _omni(base_url)
    _wait_on_me(base_url, db_uri, omni)
    _assert_title_shown(page, base_url, _thread(base_url, omni), "Omni", "omni.png")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_created_agent_chat_shows_its_icon_and_name(
    page: Page, agent_server: tuple[str, str]
) -> None:
    base_url, db_uri = agent_server
    agent = _created(base_url)
    _wait_on_me(base_url, db_uri, agent)
    thread_id = _thread(base_url, agent)
    _assert_title_shown(page, base_url, thread_id, "Release notes writer", "created-agent.png")


#: How many of a long name's characters the bar keeps before it truncates, its harness
#: menu having moved into ⋯.
_NAME_MIN_CHARS = 12

#: Width of the name's first *n* characters as drawn, against the width it's given.
_PREFIX_FITS = """([selector, n]) => {
    const el = document.querySelector(selector);
    const text = el.firstChild;
    const range = document.createRange();
    range.setStart(text, 0);
    range.setEnd(text, Math.min(n, text.length));
    return [Math.ceil(range.getBoundingClientRect().width), el.clientWidth];
}"""


@_PHONE
@pytest.mark.timeout(300)
@pytest.mark.parametrize("name", ["Omnigent Pager Watch", "Accessibility"])
def test_phone_long_agent_name_keeps_its_first_characters(
    page: Page, agent_server: tuple[str, str], name: str
) -> None:
    base_url, _db_uri = agent_server
    response = httpx.post(f"{base_url}/v1/omni-agents", json={"name": name}, timeout=20.0)
    response.raise_for_status()
    agent = dict(response.json())
    httpx.post(
        f"{base_url}/v1/omni-agents/{agent['id']}/activate", timeout=30.0
    ).raise_for_status()
    page.goto(f"{base_url}/c/{_thread(base_url, agent)}")
    close = page.get_by_role("button", name="Close sidebar")
    menu = page.get_by_test_id("header-conversation-actions")
    expect(close.or_(menu).first).to_be_visible(timeout=60_000)
    if close.is_visible():
        close.click()
    expect(menu).to_be_visible(timeout=30_000)
    expect(page.locator(_TITLE)).to_contain_text(name, timeout=30_000)
    if shots := os.environ.get("PHONE_AGENT_TITLE_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / f"long-name-{len(name)}.png"))
    # Nothing waiting: Tasks is the icon alone, under the same accessible name.
    tasks = page.get_by_test_id("mobile-agent-tasks-button")
    expect(tasks).to_be_visible(timeout=30_000)
    expect(tasks).to_have_accessible_name("Tasks")
    expect(tasks).to_have_text("")
    selector = f"{_TITLE} > :nth-child(2)"
    expect(page.locator(selector)).to_have_text(name)
    page.wait_for_function(f"() => ({_SHOWN})({selector!r}) === 'shown'", timeout=10_000)
    prefix, given = page.evaluate(f"(args) => ({_PREFIX_FITS})(args)", [selector, _NAME_MIN_CHARS])
    clear = page.evaluate(
        """(selector) => {
            const name = document.querySelector(selector).getBoundingClientRect();
            const pill = document
                .querySelector('[data-mobile-header-group]')
                .getBoundingClientRect();
            return [Math.round(name.right), Math.round(pill.left)];
        }""",
        selector,
    )
    assert clear[0] <= clear[1], (
        f"the name runs under the bar's controls: {clear}; bar: {page.evaluate(_BAR)}"
    )
    assert given >= prefix, (
        f"{given}px of {name!r} shows, {prefix}px needed for {_NAME_MIN_CHARS} characters;"
        f" bar: {page.evaluate(_BAR)}"
    )


def _show_as_claude_code(page: Page, session_id: str) -> None:
    """Shows the browser *session_id* as a Claude Code session on Sonnet 5.

    Only the browser's snapshot read is reshaped; switching goes to the real server.
    """

    def handle(route: Route) -> None:
        request = route.request
        if urlparse(request.url).path != f"/v1/sessions/{session_id}" or request.method != "GET":
            route.continue_()
            return
        response = fetch_with_retry(route)
        payload = response.json()
        payload["labels"] = {
            **payload.get("labels", {}),
            "omnigent.wrapper": "claude-code-native-ui",
        }
        payload["harness"] = "claude"
        payload["llm_model"] = "sonnet"
        payload["model_options"] = [
            {"id": "sonnet", "model": "sonnet", "displayName": "Sonnet 5", "isDefault": True}
        ]
        route.fulfill(
            status=200,
            headers={**response.headers, "content-type": "application/json"},
            body=json.dumps(payload),
        )

    page.route("**/v1/sessions/**", handle)


@_PHONE
@pytest.mark.timeout(300)
def test_phone_agent_chat_switches_harness_from_its_menu(
    page: Page, agent_server: tuple[str, str]
) -> None:
    base_url, _db_uri = agent_server
    response = httpx.post(
        f"{base_url}/v1/omni-agents", json={"name": "Harness Switcher"}, timeout=20.0
    )
    response.raise_for_status()
    agent = dict(response.json())
    httpx.post(
        f"{base_url}/v1/omni-agents/{agent['id']}/activate", timeout=30.0
    ).raise_for_status()
    thread_id = _thread(base_url, agent)
    before = httpx.get(f"{base_url}/v1/sessions/{thread_id}", timeout=20.0).json()["agent_id"]
    _show_as_claude_code(page, thread_id)
    page.goto(f"{base_url}/c/{thread_id}")
    close = page.get_by_role("button", name="Close sidebar")
    menu = page.get_by_test_id("header-conversation-actions")
    expect(close.or_(menu).first).to_be_visible(timeout=60_000)
    if close.is_visible():
        close.click()
    shots = os.environ.get("PHONE_AGENT_TITLE_SCREENSHOT_DIR")
    entry = page.get_by_test_id("header-harness-entry")
    # The bar keeps no harness button of its own: ⋯ carries it.
    expect(page.get_by_test_id("composer-config-gear")).to_be_hidden(timeout=30_000)
    menu.click()
    expect(entry).to_have_text("Claude Code · Sonnet 5", timeout=30_000)
    if shots:
        page.screenshot(path=str(Path(shots) / "menu-harness-entry.png"))
    entry.click()
    expect(page.get_by_test_id("composer-agent-menu")).to_be_visible(timeout=10_000)
    page.get_by_test_id("composer-harness-row").click()
    codex = page.get_by_test_id("composer-harness-codex")
    expect(codex).to_be_enabled(timeout=30_000)
    if shots:
        page.screenshot(path=str(Path(shots) / "harness-choices.png"))
    with page.expect_response(
        lambda r: r.url.endswith(f"/v1/sessions/{thread_id}/switch-harness")
    ) as switched:
        codex.click()
    assert switched.value.ok, switched.value.text()
    expect(page.get_by_test_id("composer-agent-menu")).to_be_hidden(timeout=10_000)
    # The picker's own button is hidden in this bar, so focus goes back to ⋯.
    expect(menu).to_be_focused()
    after = httpx.get(f"{base_url}/v1/sessions/{thread_id}", timeout=20.0).json()["agent_id"]
    assert after != before


@_PHONE
@pytest.mark.timeout(300)
def test_phone_agent_with_no_host_names_it_first_and_keeps_its_harness_in_its_menu(
    page: Page, agent_server: tuple[str, str]
) -> None:
    base_url, _db_uri = agent_server
    name = "Weekly release checker"
    response = httpx.post(f"{base_url}/v1/omni-agents", json={"name": name}, timeout=20.0)
    response.raise_for_status()
    agent = dict(response.json())
    project = httpx.get(f"{base_url}/v1/projects/{agent['project_id']}", timeout=20.0).json()
    page.goto(f"{base_url}/?project={project['name']}")
    close = page.get_by_role("button", name="Close sidebar")
    landing = page.get_by_test_id("agent-landing-no-host")
    expect(close.or_(landing).first).to_be_visible(timeout=60_000)
    if close.is_visible():
        close.click()
    expect(landing).to_contain_text(f"{name} needs a computer to work on", timeout=30_000)
    expect(page.locator(_TITLE)).to_contain_text(name, timeout=30_000)
    shots = os.environ.get("PHONE_AGENT_TITLE_SCREENSHOT_DIR")
    if shots:
        page.screenshot(path=str(Path(shots) / "no-host.png"))
    # The bar keeps no harness button of its own: ⋯ carries it.
    expect(page.get_by_test_id("new-chat-landing-agent-select")).to_be_hidden(timeout=30_000)
    selector = f"{_TITLE} > :nth-child(2)"
    page.wait_for_function(f"() => ({_SHOWN})({selector!r}) === 'shown'", timeout=10_000)
    prefix, given = page.evaluate(f"(args) => ({_PREFIX_FITS})(args)", [selector, _NAME_MIN_CHARS])
    assert given >= prefix, (
        f"{given}px of {name!r} shows, {prefix}px needed for {_NAME_MIN_CHARS} characters;"
        f" bar: {page.evaluate(_BAR)}"
    )
    page.get_by_test_id("header-landing-actions").click()
    entry = page.get_by_test_id("header-harness-entry")
    expect(entry).to_be_visible(timeout=10_000)
    if shots:
        page.screenshot(path=str(Path(shots) / "no-host-menu.png"))
