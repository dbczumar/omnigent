"""A new agent's first message is delivered when its host or runner dies while the chat starts.

A host that restarts (an update, say) takes the chat's starting runner with it. The
first message then failed for good with "The runner is unreachable. Reconnect the
host", although the host was back seconds later.

Real server, built web app and a real ``omnigent host`` running Claude Code on the
mock LLM, stopped and started again as an update would.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.start_session.test_agent_first_chat_defaults import start_claude_host

_DESKTOP = {"width": 1280, "height": 800}
_RESTART_GAP_S = 3.0
# Measured from the host being back: the runner relaunches, then the message goes out.
_DELIVERY_AFTER_RETURN_S = 60.0
_WAITING_LINE = "Waiting for your host to come back"
# The waiting line can be brief, so the page records whether it ever showed.
_WATCH_WAITING_LINE = """(line) => {
  window.__sawWaitingLine = false;
  const check = () => {
    if (document.body.innerText.includes(line)) window.__sawWaitingLine = true;
  };
  new MutationObserver(check).observe(document.body, {
    childList: true, subtree: true, characterData: true,
  });
  check();
}"""


def _stop(proc: subprocess.Popen[str]) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def _items(live_server: str, session_id: str) -> list[dict[str, Any]]:
    response = httpx.get(f"{live_server}/v1/sessions/{session_id}/items", timeout=20)
    response.raise_for_status()
    return response.json()["data"]


def _startup_failures(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        item
        for item in items
        if item.get("type") == "error" and item.get("code") == "startup_input_failed"
    ]


def _delivered(items: list[dict[str, Any]], text: str) -> bool:
    """Whether the agent took the message: its saved copy became a transcript item."""
    return any(
        item.get("type") == "message"
        and item.get("role") == "user"
        and item.get("status") == "completed"
        and text in json.dumps(item.get("content"))
        for item in items
    )


@pytest.mark.sidebar_product_default
def test_first_message_reaches_the_agent_after_its_host_restarts(
    page: Page, live_server: str, mock_llm_server_url: str, tmp_path: Path
) -> None:
    host = start_claude_host(live_server, mock_llm_server_url, tmp_path)
    try:
        name = f"Host restart {uuid.uuid4().hex[:8]}"
        created = httpx.post(
            f"{live_server}/v1/omni-agents", json={"chosen_name": name}, timeout=30
        )
        created.raise_for_status()

        page.set_viewport_size(_DESKTOP)
        page.goto(f"{live_server}/?project={quote(created.json()['name'])}")
        composer = page.get_by_test_id("new-chat-landing-input")
        expect(composer).to_be_editable(timeout=60_000)
        text = f"Say hello {uuid.uuid4().hex[:6]}"
        composer.fill(text)
        submit = page.get_by_test_id("new-chat-landing-submit")
        expect(submit).to_be_enabled(timeout=60_000)
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/v1/sessions"),
            timeout=60_000,
        ) as session_created:
            submit.click()
        assert session_created.value.ok, session_created.value.text()
        session_id = session_created.value.json()["id"]

        page.evaluate(_WATCH_WAITING_LINE, _WAITING_LINE)
        # The chat is starting on the host when the host goes away and comes back.
        _stop(host)
        time.sleep(_RESTART_GAP_S)
        host = start_claude_host(live_server, mock_llm_server_url, tmp_path, log_name="host2.log")
        back_at = time.monotonic()

        items: list[dict[str, Any]] = []
        while time.monotonic() - back_at < _DELIVERY_AFTER_RETURN_S:
            items = _items(live_server, session_id)
            assert not _startup_failures(items), f"the first message failed: {items}"
            if _delivered(items, text):
                break
            time.sleep(1)
        else:
            raise AssertionError(f"{text!r} never reached the agent in {session_id}: {items}")
        expect(page.get_by_text(re.compile("Reconnect the host"))).to_have_count(0)
        assert page.evaluate("window.__sawWaitingLine"), (
            "the chat never said it waits for the host"
        )
    finally:
        _stop(host)


def _runner_pid(host_log: Path, timeout_s: float = 60.0) -> int:
    """The pid of the first runner the host started, from its log."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if match := re.search(r"Runner started: \S+ \(pid=(\d+)\)", host_log.read_text()):
            return int(match.group(1))
        time.sleep(0.1)
    raise AssertionError(f"the host never started a runner: {host_log.read_text()}")


def _session(live_server: str, session_id: str) -> dict[str, Any]:
    response = httpx.get(f"{live_server}/v1/sessions/{session_id}", timeout=20)
    response.raise_for_status()
    return response.json()


@pytest.mark.sidebar_product_default
def test_first_message_reaches_the_agent_after_its_runner_dies(
    page: Page, live_server: str, mock_llm_server_url: str, tmp_path: Path
) -> None:
    host = start_claude_host(live_server, mock_llm_server_url, tmp_path)
    try:
        name = f"Runner lost {uuid.uuid4().hex[:8]}"
        created = httpx.post(
            f"{live_server}/v1/omni-agents", json={"chosen_name": name}, timeout=30
        )
        created.raise_for_status()

        page.set_viewport_size(_DESKTOP)
        page.goto(f"{live_server}/?project={quote(created.json()['name'])}")
        composer = page.get_by_test_id("new-chat-landing-input")
        expect(composer).to_be_editable(timeout=60_000)
        text = f"Say hello {uuid.uuid4().hex[:6]}"
        composer.fill(text)
        submit = page.get_by_test_id("new-chat-landing-submit")
        expect(submit).to_be_enabled(timeout=60_000)
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/v1/sessions"),
            timeout=60_000,
        ) as session_created:
            submit.click()
        assert session_created.value.ok, session_created.value.text()
        session_id = session_created.value.json()["id"]

        # The host stays connected; only the chat's runner dies while the chat starts.
        os.kill(_runner_pid(tmp_path / "host.log"), signal.SIGKILL)
        lost_at = time.monotonic()

        items: list[dict[str, Any]] = []
        while time.monotonic() - lost_at < _DELIVERY_AFTER_RETURN_S:
            items = _items(live_server, session_id)
            assert not _startup_failures(items), f"the first message failed: {items}"
            if _delivered(items, text):
                break
            time.sleep(1)
        else:
            raise AssertionError(f"{text!r} never reached the agent in {session_id}: {items}")
        session = _session(live_server, session_id)
        assert session["status"] != "failed", session
        expect(page.get_by_text(re.compile("Reconnect the host"))).to_have_count(0)
    finally:
        _stop(host)
