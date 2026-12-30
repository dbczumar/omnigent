"""An agent chat's first message is the server's to deliver once the create returns.

The browser used to hold the first message until the new session's runner reported
its model, then send it itself. Leaving the chat or closing the tab in that window
lost it, and the agent's chat stayed empty. A failed create sent the viewer to
Omni's home with the draft, and an unsent agent draft showed in Omni's composer.

Real server, built web app and a real ``omnigent host`` on the mock LLM.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from playwright.sync_api import Page, Route, expect

from tests._helpers.host import isolated_host

# A real Claude Code host on the mock LLM: an agent's chats run Claude Code.
from tests.e2e_ui.start_session.test_agent_first_chat_defaults import claude_host  # noqa: F401

_DESKTOP = {"width": 1280, "height": 800}
_PHONE = {"width": 390, "height": 844}
_DELIVERY_TIMEOUT_S = 90.0


@pytest.fixture
def online_host(live_server: str, mock_llm_server_url: str, tmp_path: Path) -> Iterator[str]:
    """An ``omnigent host`` daemon on the mock LLM; yields its host id once online."""
    with (
        httpx.Client(base_url=live_server) as client,
        isolated_host(
            tmp_path / "host",
            live_server,
            env={
                "OPENAI_BASE_URL": f"{mock_llm_server_url}/v1",
                "OPENAI_API_KEY": "mock-key",
            },
        ) as host,
    ):
        host.wait_online(client, timeout=90, poll_interval=1)
        yield host.host_id


@pytest.fixture
def agent_name(live_server: str) -> str:
    """A new agent with no chats yet; its new-chat page is ``/?project=<name>``."""
    name = f"First send {uuid.uuid4().hex[:8]}"
    response = httpx.post(f"{live_server}/v1/omni-agents", json={"chosen_name": name}, timeout=30)
    response.raise_for_status()
    return response.json()["name"]


def _agent_page(live_server: str, name: str) -> str:
    return f"{live_server}/?project={quote(name)}"


def _send_first_message(page: Page, text: str) -> str:
    """Send *text* from the agent's new-chat page; the created session's id."""
    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_be_editable(timeout=60_000)
    composer.fill(text)
    submit = page.get_by_test_id("new-chat-landing-submit")
    expect(submit).to_be_enabled(timeout=60_000)
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/v1/sessions"),
        timeout=60_000,
    ) as created:
        submit.click()
    response = created.value
    assert response.ok, response.text()
    return response.json()["id"]


def _wait_for_user_message(live_server: str, session_id: str, text: str) -> None:
    deadline = time.monotonic() + _DELIVERY_TIMEOUT_S
    items: object = None
    while time.monotonic() < deadline:
        response = httpx.get(f"{live_server}/v1/sessions/{session_id}/items", timeout=20)
        if response.status_code == 200:
            items = response.json()
            if text in json.dumps(items):
                return
        time.sleep(1)
    raise AssertionError(f"{text!r} never reached session {session_id}: {items}")


@pytest.mark.sidebar_product_default
def test_leaving_an_agent_chat_during_startup_still_delivers_its_first_message(
    page: Page,
    live_server: str,
    claude_host: subprocess.Popen[str],  # noqa: F811
    agent_name: str,
) -> None:
    page.set_viewport_size(_DESKTOP)
    page.goto(_agent_page(live_server, agent_name))
    text = f"Leave during startup {uuid.uuid4().hex[:6]}"

    session_id = _send_first_message(page, text)
    # Gone before the runner is up: the browser is no longer around to send it.
    page.goto(f"{live_server}/inbox")

    _wait_for_user_message(live_server, session_id, text)


@pytest.mark.sidebar_product_default
def test_closing_the_tab_during_startup_still_delivers_the_first_message(
    page: Page,
    live_server: str,
    claude_host: subprocess.Popen[str],  # noqa: F811
    agent_name: str,
) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(_agent_page(live_server, agent_name))
    text = f"Close during startup {uuid.uuid4().hex[:6]}"

    session_id = _send_first_message(page, text)
    page.close()

    _wait_for_user_message(live_server, session_id, text)


@pytest.mark.sidebar_product_default
@pytest.mark.parametrize("viewport", [_DESKTOP, _PHONE], ids=["desktop", "phone"])
def test_a_failed_create_stays_on_the_agents_chat_with_the_draft_and_error(
    page: Page,
    live_server: str,
    online_host: str,
    agent_name: str,
    viewport: dict[str, int],
) -> None:
    page.set_viewport_size(viewport)

    def refuse(route: Route) -> None:
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(
            status=500,
            content_type="application/json",
            body=json.dumps({"error": {"message": "FE create refused", "code": "internal"}}),
        )

    page.route(re.compile(r".*/v1/sessions$"), refuse)
    page.goto(_agent_page(live_server, agent_name))
    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_be_editable(timeout=60_000)
    composer.fill("A first message whose create fails")
    submit = page.get_by_test_id("new-chat-landing-submit")
    expect(submit).to_be_enabled(timeout=60_000)
    submit.click()

    expect(
        page.get_by_text(re.compile("FE create refused|went wrong|couldn't", re.I)).first
    ).to_be_visible(timeout=30_000)
    # Either spelling of a space in the name: the app's own links write "+".
    name_pattern = r"(?:\+|%20)".join(re.escape(quote(part)) for part in agent_name.split(" "))
    expect(page).to_have_url(re.compile(rf"/\?project={name_pattern}(?:&|$)"))
    expect(page.get_by_test_id("new-chat-landing-input")).to_have_value(
        "A first message whose create fails"
    )


@pytest.mark.sidebar_product_default
def test_an_agents_unsent_draft_stays_out_of_omnis_composer(
    page: Page, live_server: str, agent_name: str
) -> None:
    page.set_viewport_size(_DESKTOP)
    page.goto(_agent_page(live_server, agent_name))
    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_be_editable(timeout=60_000)
    composer.fill("Draft for the agent, never sent")

    page.evaluate(
        "path => { window.history.pushState({}, '', path);"
        " dispatchEvent(new PopStateEvent('popstate')) }",
        "/",
    )

    expect(page).to_have_url(re.compile(r"/$"))
    expect(page.get_by_test_id("new-chat-landing-input")).to_have_value("")
    page.goto(_agent_page(live_server, agent_name))
    expect(page.get_by_test_id("new-chat-landing-input")).to_have_value(
        "Draft for the agent, never sent"
    )


@pytest.mark.sidebar_product_default
def test_picking_a_project_moves_the_draft_out_of_omnis_composer(
    page: Page, live_server: str
) -> None:
    name = f"Draft move {uuid.uuid4().hex[:8]}"
    httpx.post(f"{live_server}/v1/projects", json={"name": name}, timeout=10).raise_for_status()
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/")
    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_be_editable(timeout=60_000)
    composer.fill("Words typed before picking a project")

    page.get_by_role("button", name="Add").click()
    page.get_by_role("menuitem", name=re.compile("Work in a project")).click()
    page.get_by_role("menuitem", name=name).click()

    expect(page).to_have_url(re.compile(r"/\?project="))
    expect(page.get_by_test_id("new-chat-landing-input")).to_have_value(
        "Words typed before picking a project"
    )
    page.evaluate(
        "path => { window.history.pushState({}, '', path);"
        " dispatchEvent(new PopStateEvent('popstate')) }",
        "/",
    )
    expect(page).to_have_url(re.compile(r"/$"))
    expect(page.get_by_test_id("new-chat-landing-input")).to_have_value("")
