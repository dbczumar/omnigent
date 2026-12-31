"""E2E: a send whose POST dies offline is held and resent, not shown as failed.

A phone can drop off the network while the server holds its send POST, here while
the session's runner relaunches on its host. The browser sees the POST fail, so the
send waits in the conversation's queue under a "Reconnecting" notice and is resent
under the same stable id. The server delivers it once: the reconnect recovers the
delivered turn, and nothing stale is left. A send the server never takes gives up
after its outage budget and names the cause. Desktop Chromium at a phone profile
stands in for the native WebView, and a TCP relay between it and the server stands
in for the phone's network.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from playwright.sync_api import Locator, Page, expect

from tests._helpers.host import isolated_host
from tests._helpers.polling import poll_until
from tests.e2e.resilience.lab.events import EventLog
from tests.e2e.resilience.lab.proxy import FaultProxy, LoopThread, client_link
from tests.e2e_ui.conftest import _register_extra_agent, configure_mock_llm

_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844},
    is_mobile=True,
    has_touch=True,
)

_COMPOSER = 'textarea[aria-label="Message the agent"]'
_USER_BUBBLE = '[data-testid="message-bubble"][data-role="user"]'
_ASSISTANT_BUBBLE = '[data-testid="message-bubble"][data-role="assistant"]'
_HELD_TITLE = "Reconnecting to the server"
_HELD_CHIP = "Waiting for server"
_GAVE_UP_TITLE = "Message not sent"
_GAVE_UP_CAUSE = "Couldn't reach the server, so your message wasn't sent."

_PROMPT = "offline-send-sentinel summarize the overnight alerts"
_REPLY = "overnight-alert-summary-reply"

_LAUNCH_LINE = re.compile(r"Launched runner (\S+) for workspace .*?\(pid=(\d+)\)")


def _launches(host_log: Path) -> list[tuple[str, int]]:
    """Every runner the host daemon launched, in order, as ``(runner_id, pid)``."""
    return [
        (runner_id, int(pid))
        for runner_id, pid in _LAUNCH_LINE.findall(host_log.read_text(errors="replace"))
    ]


def _runner_online(client: httpx.Client, runner_id: str) -> bool:
    """Return the server's ``online`` verdict for a runner tunnel."""
    response = client.get(f"/v1/runners/{runner_id}/status", timeout=5.0)
    return response.status_code == 200 and response.json().get("online") is True


def _stored_user_turns(client: httpx.Client, session_id: str, text: str) -> int:
    """How many user messages the server stored with *text*, however the page shows them."""
    items = client.get(f"/v1/sessions/{session_id}/items", params={"limit": 100}).json()["data"]
    return sum(
        1
        for item in items
        if item.get("role") == "user"
        and any(text in part.get("text", "") for part in item.get("content", []))
    )


class _LaunchHold:
    """SIGSTOP every runner the host launches after ``skip`` launches, until released."""

    def __init__(self, host_log: Path, *, skip: int) -> None:
        self._host_log = host_log
        self._skip = skip
        self._released = threading.Event()
        self.held: dict[str, int] = {}
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._released.is_set():
            for runner_id, pid in _launches(self._host_log)[self._skip :]:
                if runner_id not in self.held:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGSTOP)
                    self.held[runner_id] = pid
            time.sleep(0.02)

    def release(self) -> None:
        """Stop holding new launches and let every held runner continue."""
        self._released.set()
        self._thread.join(timeout=5.0)
        for pid in self.held.values():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGCONT)

    def kill(self) -> None:
        """Release and end every runner this hold stopped, for teardown."""
        self.release()
        for pid in self.held.values():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def _send_while_relaunch_is_held(
    page: Page,
    client: httpx.Client,
    host,
    network: FaultProxy,
    tmp_path: Path,
    agent_id: str,
    holds: list[_LaunchHold],
) -> str:
    """Open a session, stop its runner, and send while the relaunch is held before it connects."""
    workspace = tmp_path / "project"
    workspace.mkdir()
    created = client.post(
        "/v1/sessions",
        json={"agent_id": agent_id, "host_id": host.host_id, "workspace": str(workspace)},
        timeout=90.0,
    )
    created.raise_for_status()
    session_id = created.json()["id"]

    poll_until(lambda: _launches(host.log_path), timeout_s=30)
    (first_runner, _first_pid), *_ = _launches(host.log_path)
    poll_until(lambda: _runner_online(client, first_runner), timeout_s=45)

    page.goto(f"{network.url}/c/{session_id}")
    composer = page.locator(_COMPOSER)
    expect(composer).to_be_visible(timeout=30_000)

    expect(page.get_by_test_id("error-pill")).to_have_count(0)
    # Hold every relaunch from here on, so the first runner is the only one that connects.
    holds.append(_LaunchHold(host.log_path, skip=len(_launches(host.log_path))))
    # The public Stop protocol marks the runner exit as intentional.
    stopped = client.post(
        f"/v1/sessions/{session_id}/events",
        json={"type": "stop_session", "data": {}},
        timeout=30.0,
    )
    stopped.raise_for_status()
    poll_until(lambda: not _runner_online(client, first_runner), timeout_s=30)
    expect(page.get_by_test_id("error-pill")).to_have_count(0)

    composer.tap()
    composer.fill(_PROMPT)
    page.get_by_role("button", name="Send", exact=True).tap()

    # The relaunch for this send is held, so the server is still holding its POST.
    hold = holds[-1]
    poll_until(lambda: hold.held, timeout_s=30, interval_s=0.05)
    held_runner = next(iter(hold.held))
    assert not _runner_online(client, held_runner), (
        f"fault injection lost the race: runner {held_runner} connected before SIGSTOP"
    )
    return session_id


def _expect_held_not_failed(page: Page) -> None:
    """While the send waits it reads as a reconnecting notice and a queued chip, not a failure."""
    card = page.get_by_test_id("error-pill")
    expect(card).to_be_visible(timeout=15_000)
    expect(card).to_have_attribute("data-level", "info")
    expect(page.get_by_test_id("error-headline")).to_have_text(_HELD_TITLE)
    expect(page.locator('[data-testid="error-pill"][data-level="error"]')).to_have_count(0)
    expect(page.get_by_test_id("composer-queued-strip")).to_contain_text(_HELD_CHIP)


def _expect_nothing_stale(page: Page, composer: Locator) -> None:
    """Once delivered, no failure card, held chip, or duplicate bubble remains."""
    expect(page.get_by_test_id("error-pill")).to_have_count(0)
    expect(page.get_by_test_id("composer-queued-strip")).to_have_count(0)
    expect(page.locator(_USER_BUBBLE).filter(has_text=_PROMPT)).to_have_count(1)
    expect(composer).to_have_value("")


def _proxy_for(live_server: str, loop: LoopThread, name: str) -> FaultProxy:
    return FaultProxy(
        name,
        ("127.0.0.1", urlsplit(live_server).port or 80),
        loop=loop,
        events=EventLog(),
        classify=client_link,
    )


@_PHONE
@pytest.mark.timeout(300)
def test_held_send_clears_once_reconnect_recovers_the_delivered_send(
    page: Page,
    live_server: str,
    mock_llm_server_url: str,
    tmp_path: Path,
) -> None:
    """A send held through an outage is delivered once, with no stale state after reconnect."""
    configure_mock_llm(
        mock_llm_server_url,
        [{"text": _REPLY}],
        key="offline-send-failure-card",
        match=_PROMPT,
    )
    loop = LoopThread("offline-send-failure-card")
    network: FaultProxy | None = None
    holds: list[_LaunchHold] = []
    try:
        loop.start()
        network = _proxy_for(live_server, loop, "browser")
        network.start()
        with (
            httpx.Client(base_url=live_server) as client,
            isolated_host(
                tmp_path / "host",
                live_server,
                env={
                    # Spawn runners directly, so a relaunch can be held before it connects.
                    "OMNIGENT_RUNNER_ZYGOTE": "0",
                    "OPENAI_BASE_URL": f"{mock_llm_server_url}/v1",
                    "OPENAI_API_KEY": "mock-key",
                },
            ) as host,
        ):
            host.wait_online(client, timeout=45)
            agent_id = _register_extra_agent(
                live_server, "offline-send-agent", "You are a terse smoke-test assistant."
            )
            assert agent_id is not None
            session_id = _send_while_relaunch_is_held(
                page, client, host, network, tmp_path, agent_id, holds
            )
            hold = holds[-1]

            # The phone drops off the network: its connections reset and new ones fail.
            with network.refuse():
                assert network.reset() > 0, "the browser had no live connection to cut"
                _expect_held_not_failed(page)
                # Resends keep failing for a few retry intervals; the notice must stay a notice.
                time.sleep(8)
                _expect_held_not_failed(page)
                hold.release()
                # The server delivers the message and the reply while the phone is away.
                poll_until(
                    lambda: _REPLY in client.get(f"/v1/sessions/{session_id}/items").text,
                    timeout_s=60,
                )

            # The reconnect resends the held send under its stable id; the server takes it once.
            expect(page.locator(_USER_BUBBLE).filter(has_text=_PROMPT)).to_be_visible(
                timeout=30_000
            )
            expect(page.locator(_ASSISTANT_BUBBLE).filter(has_text=_REPLY)).to_be_visible(
                timeout=30_000
            )
            _expect_nothing_stale(page, page.locator(_COMPOSER))
            poll_until(lambda: _stored_user_turns(client, session_id, _PROMPT) == 1, timeout_s=30)
            assert _stored_user_turns(client, session_id, _PROMPT) == 1
    finally:
        for hold in holds:
            hold.kill()
        if network is not None:
            network.stop()
        loop.stop()


@_PHONE
# The outage budget runs three minutes from the first held resend, so the test waits it out.
@pytest.mark.timeout(540)
def test_held_send_gives_up_naming_the_outage_when_the_server_stays_unreachable(
    page: Page,
    live_server: str,
    mock_llm_server_url: str,
    tmp_path: Path,
) -> None:
    """A held send the server never takes stops resending and names the outage for Retry."""
    configure_mock_llm(
        mock_llm_server_url,
        [{"text": _REPLY}],
        key="offline-send-failure-card-giveup",
        match=_PROMPT,
    )
    loop = LoopThread("offline-send-failure-card-giveup")
    network: FaultProxy | None = None
    holds: list[_LaunchHold] = []
    try:
        loop.start()
        network = _proxy_for(live_server, loop, "browser")
        network.start()
        with (
            httpx.Client(base_url=live_server) as client,
            isolated_host(
                tmp_path / "host",
                live_server,
                env={
                    "OMNIGENT_RUNNER_ZYGOTE": "0",
                    "OPENAI_BASE_URL": f"{mock_llm_server_url}/v1",
                    "OPENAI_API_KEY": "mock-key",
                },
            ) as host,
        ):
            host.wait_online(client, timeout=45)
            agent_id = _register_extra_agent(
                live_server, "offline-send-agent", "You are a terse smoke-test assistant."
            )
            assert agent_id is not None
            _send_while_relaunch_is_held(page, client, host, network, tmp_path, agent_id, holds)

            # The runner stays held, so each resend meets an unreachable server until the budget.
            with network.refuse():
                assert network.reset() > 0, "the browser had no live connection to cut"
                _expect_held_not_failed(page)
                expect(page.get_by_test_id("error-headline")).to_have_text(
                    _GAVE_UP_TITLE, timeout=240_000
                )

            card = page.get_by_test_id("error-pill")
            expect(card).to_have_attribute("data-level", "error")
            expect(page.get_by_test_id("composer-queued-strip")).to_contain_text("Not sent.")
            expect(
                page.get_by_role("button", name="Retry sending this message", exact=True)
            ).to_be_visible()
            page.get_by_test_id("error-headline").click()
            expect(card).to_contain_text(_GAVE_UP_CAUSE)
    finally:
        for hold in holds:
            hold.kill()
        network.stop()
        loop.stop()
