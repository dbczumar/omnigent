"""Tests for the self-serve E2E runner: relay, cleanup, real-browser smoke, and live harness."""

from __future__ import annotations

import io
import json
import os
import pickle
import secrets
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import expect

from tests.e2e.omni_v2._browser import (
    DESKTOP_VIEWPORT,
    PHONE_VIEWPORT,
    open_browser_session,
    viewport_options,
)
from tests.e2e.omni_v2._cleanup import ThrowawayRegistry, _main
from tests.e2e.omni_v2._fd_key_probe import PROBE_KEY, PROBE_NODE_ID
from tests.e2e.omni_v2._key_relay import (
    KeyRelay,
    ModelKey,
    files_holding_key,
    key_relay,
    read_key_from_fd,
    read_key_from_stdin,
)
from tests.e2e.omni_v2._stack import HARNESS_AGENT_NAMES, REPO_ROOT, OmniV2Stack

REAL_KEY = "sk-real-" + "x" * 24
# Buttons must be at least 44px on phone. Text links are excluded: the API landing page's
# plain links are below 44px, and that page is what runs when the web bundle is not built.
PHONE_TAP_TARGET_SELECTOR = "button, [role='button']"
ASSISTANT_MESSAGE_SELECTOR = '[data-role="assistant"]'
LIVE_REPLY_TIMEOUT_MS = 300_000


# --------------------------------------------------------------------------- key relay


@contextmanager
def _fake_upstream(seen: list[dict[str, str]]) -> Iterator[str]:
    """A loopback model endpoint that records credentials and streams two chunks."""

    class Upstream(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            self.rfile.read(length)
            seen.append(
                {
                    "authorization": self.headers.get("authorization", ""),
                    "x-api-key": self.headers.get("x-api-key", ""),
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for part in (b"event: one\n", b"event: two\n"):
                self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_model_key_never_shows_its_value() -> None:
    key = ModelKey(REAL_KEY)
    assert REAL_KEY not in repr(key)
    assert REAL_KEY not in str(key)
    assert REAL_KEY not in f"{key}"
    assert key.reveal() == REAL_KEY
    with pytest.raises(TypeError):
        pickle.dumps(key)


def test_model_key_rejects_blank_values() -> None:
    with pytest.raises(ValueError):
        ModelKey("   \n")


def test_read_key_from_stdin_strips_newline_and_refuses_terminal() -> None:
    assert read_key_from_stdin(io.StringIO(f"{REAL_KEY}\n")).reveal() == REAL_KEY

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    with pytest.raises(ValueError, match="terminal"):
        read_key_from_stdin(Terminal("ignored\n"))


def test_read_key_from_fd_reads_a_pipe_and_closes_it() -> None:
    read_end, write_end = os.pipe()
    os.write(write_end, f"{REAL_KEY}\n".encode())
    os.close(write_end)
    assert read_key_from_fd(read_end).reveal() == REAL_KEY
    with pytest.raises(OSError):
        os.fstat(read_end)


def test_relay_swaps_placeholder_and_streams_upstream_body() -> None:
    seen: list[dict[str, str]] = []
    with _fake_upstream(seen) as upstream, key_relay(upstream, ModelKey(REAL_KEY)) as relay:
        with httpx.Client(trust_env=False, timeout=10) as client:
            response = client.post(
                f"{relay.url}/v1/messages",
                headers={"x-api-key": relay.placeholder},
                content=b"{}",
            )
            bearer = client.post(
                f"{relay.url}/v1/responses",
                headers={"authorization": f"Bearer {relay.placeholder}"},
                content=b"{}",
            )
    assert response.status_code == 200
    assert response.text == "event: one\nevent: two\n"
    assert bearer.status_code == 200
    assert seen[0]["x-api-key"] == REAL_KEY
    assert seen[1]["authorization"] == f"Bearer {REAL_KEY}"
    assert all(relay.placeholder not in value for call in seen for value in call.values())
    assert relay.forwarded_requests == 2


def test_relay_placeholder_is_unique_per_run() -> None:
    first = KeyRelay(url="http://127.0.0.1:1", _key=ModelKey(REAL_KEY))
    second = KeyRelay(url="http://127.0.0.1:1", _key=ModelKey(REAL_KEY))
    assert first.placeholder != second.placeholder
    assert len(first.placeholder) >= 32
    assert REAL_KEY not in first.placeholder


def test_relay_rejects_missing_or_wrong_credential_without_calling_upstream() -> None:
    seen: list[dict[str, str]] = []
    with _fake_upstream(seen) as upstream, key_relay(upstream, ModelKey(REAL_KEY)) as relay:
        with httpx.Client(trust_env=False, timeout=10) as client:
            anonymous = client.post(f"{relay.url}/v1/messages", content=b"{}")
            wrong = client.post(
                f"{relay.url}/v1/messages",
                headers={"x-api-key": "guessed-key"},
                content=b"{}",
            )
    assert anonymous.status_code == 401
    assert wrong.status_code == 401
    assert seen == []
    assert relay.forwarded_requests == 0


def test_relay_refuses_plaintext_non_loopback_upstream() -> None:
    with pytest.raises(ValueError, match="https or a loopback"):
        with key_relay("http://models.example.com", ModelKey(REAL_KEY)):
            pass


def test_files_holding_key_reports_only_files_containing_the_key(tmp_path: Path) -> None:
    relay = KeyRelay(url="http://127.0.0.1:1", _key=ModelKey(REAL_KEY))
    (tmp_path / "clean.log").write_text("nothing secret here")
    leaked = tmp_path / "nested" / "config.json"
    leaked.parent.mkdir()
    leaked.write_text(json.dumps({"token": REAL_KEY}))
    assert files_holding_key(relay, tmp_path) == [leaked]


# ------------------------------------------------------------------------------ cleanup


def _fake_control_plane(
    calls: list[tuple[str, str]],
    *,
    sessions: list[dict[str, str]] | None = None,
    projects: list[dict[str, str]] | None = None,
    agents: list[dict[str, str]] | None = None,
    fail_delete: frozenset[str] = frozenset(),
) -> httpx.MockTransport:
    listings = {
        "/v1/sessions": sessions or [],
        "/v1/projects": projects or [],
        "/v1/agents": agents or [],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "DELETE":
            if request.url.path in fail_delete:
                return httpx.Response(500)
            return httpx.Response(204)
        return httpx.Response(200, json={"data": listings.get(request.url.path, [])})

    return httpx.MockTransport(handle)


def _fake_omni_control_plane(
    calls: list[tuple[str, str]],
    *,
    active: list[dict[str, str]] | None = None,
    deleted: list[dict[str, str]] | None = None,
    purge_statuses: dict[str, list[int]] | None = None,
) -> httpx.MockTransport:
    """Omni Agent listings and purge. Each purge returns its queued statuses in order, then 204."""
    listings = {
        "/v1/omni-agents": list(active or []),
        "/v1/omni-agents/deleted": list(deleted or []),
    }
    queued = {agent_id: list(statuses) for agent_id, statuses in (purge_statuses or {}).items()}

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        parts = request.url.path.split("/")
        if request.method == "POST" and request.url.path.endswith("/purge"):
            statuses = queued.get(parts[3]) or []
            return httpx.Response(statuses.pop(0) if statuses else 204)
        if request.method == "GET":
            return httpx.Response(
                200, json={"object": "list", "data": listings.get(request.url.path, [])}
            )
        return httpx.Response(405)

    return httpx.MockTransport(handle)


def _omni_cleanup_registry(
    calls: list[tuple[str, str]],
    *,
    active: list[dict[str, str]] | None = None,
    deleted: list[dict[str, str]] | None = None,
    purge_statuses: dict[str, list[int]] | None = None,
) -> ThrowawayRegistry:
    return ThrowawayRegistry(
        base_url="http://test",
        run_prefix="e2e-v2-eeeeeeee",
        transport=_fake_omni_control_plane(
            calls, active=active, deleted=deleted, purge_statuses=purge_statuses
        ),
    )


def test_omni_agent_cleanup_purges_directly_and_reports_deleted() -> None:
    calls: list[tuple[str, str]] = []
    registry = _omni_cleanup_registry(calls)
    registry.track_omni_agent("oa1")
    report = registry.cleanup()
    assert report.deleted == ["omni_agents:oa1"]
    assert report.ok
    assert registry.omni_agent_ids == []
    assert ("POST", "/v1/omni-agents/oa1/purge") in calls
    assert not [call for call in calls if call[0] == "DELETE"]


def test_omni_agent_purge_404_is_idempotent_success() -> None:
    calls: list[tuple[str, str]] = []
    registry = _omni_cleanup_registry(calls, purge_statuses={"oa1": [404]})
    registry.track_omni_agent("oa1")
    report = registry.cleanup()
    assert report.deleted == ["omni_agents:oa1"]
    assert report.failed == []
    assert registry.omni_agent_ids == []


def test_omni_agent_purge_500_stays_tracked_then_succeeds_on_retry() -> None:
    calls: list[tuple[str, str]] = []
    registry = _omni_cleanup_registry(calls, purge_statuses={"oa1": [500]})
    registry.track_omni_agent("oa1")
    first = registry.cleanup()
    assert first.failed == ["omni_agents:oa1"]
    assert first.deleted == []
    assert registry.omni_agent_ids == ["oa1"]
    second = registry.cleanup()
    assert second.deleted == ["omni_agents:oa1"]
    assert second.ok
    assert registry.omni_agent_ids == []
    purges = [call for call in calls if call == ("POST", "/v1/omni-agents/oa1/purge")]
    assert len(purges) == 2


def test_prefix_sweep_purges_active_and_soft_deleted_omni_agents() -> None:
    calls: list[tuple[str, str]] = []
    registry = _omni_cleanup_registry(
        calls,
        active=[
            {"id": "active-leak", "name": "e2e-v2-eeeeeeee-live"},
            {"id": "active-other", "name": "someone else's agent"},
        ],
        deleted=[
            {"id": "deleted-leak", "name": "e2e-v2-eeeeeeee-gone"},
            {"id": "deleted-other", "name": "e2e-v2-ffffffff-not-mine"},
        ],
    )
    report = registry.cleanup()
    assert ("GET", "/v1/omni-agents") in calls
    assert ("GET", "/v1/omni-agents/deleted") in calls
    purged = {path for method, path in calls if method == "POST"}
    assert purged == {"/v1/omni-agents/active-leak/purge", "/v1/omni-agents/deleted-leak/purge"}
    assert report.swept == ["omni_agents:active-leak", "omni_agents:deleted-leak"]
    assert report.ok


def test_registry_deletes_tracked_resources_even_after_an_exception() -> None:
    calls: list[tuple[str, str]] = []
    registry = ThrowawayRegistry(
        base_url="http://test",
        run_prefix="e2e-v2-aaaaaaaa",
        transport=_fake_control_plane(calls),
    )
    with pytest.raises(RuntimeError, match="test body failed"):
        with registry:
            registry.track_session("s1")
            registry.track_project("p1")
            registry.track_agent("a1")
            raise RuntimeError("test body failed")
    deleted = {path for method, path in calls if method == "DELETE"}
    assert deleted == {"/v1/sessions/s1", "/v1/projects/p1", "/v1/agents/a1"}
    assert registry.session_ids == [] and registry.project_ids == []


def test_registry_sweeps_only_resources_carrying_the_run_prefix() -> None:
    calls: list[tuple[str, str]] = []
    registry = ThrowawayRegistry(
        base_url="http://test",
        run_prefix="e2e-v2-bbbbbbbb",
        transport=_fake_control_plane(
            calls,
            sessions=[
                {"id": "leak-s", "title": "e2e-v2-bbbbbbbb-session"},
                {"id": "mine-not", "title": "someone else's session"},
            ],
            projects=[{"id": "leak-p", "name": "e2e-v2-bbbbbbbb-proj"}],
            agents=[{"id": "other-a", "name": "e2e-v2-cccccccc-agent"}],
        ),
    )
    report = registry.cleanup()
    deleted = {path for method, path in calls if method == "DELETE"}
    assert deleted == {"/v1/sessions/leak-s", "/v1/projects/leak-p"}
    assert report.swept == ["sessions:leak-s", "projects:leak-p"]
    assert report.ok


def test_cleanup_is_idempotent_and_keeps_failed_deletes_tracked() -> None:
    calls: list[tuple[str, str]] = []
    registry = ThrowawayRegistry(
        base_url="http://test",
        run_prefix="e2e-v2-dddddddd",
        transport=_fake_control_plane(calls, fail_delete=frozenset({"/v1/sessions/stuck"})),
    )
    registry.track_session("stuck")
    registry.track_session("gone")
    first = registry.cleanup()
    assert first.failed == ["sessions:stuck"]
    assert first.deleted == ["sessions:gone"]
    assert registry.session_ids == ["stuck"]
    second = registry.cleanup()
    assert second.failed == ["sessions:stuck"]


def test_cleanup_cli_rejects_prefixes_outside_the_run_namespace() -> None:
    with pytest.raises(SystemExit):
        _main(
            [
                "--base-url",
                "http://127.0.0.1:1",
                "--prefix",
                "production",
                "--email",
                "x@example.com",
            ]
        )


def test_viewports_match_the_design_targets() -> None:
    assert DESKTOP_VIEWPORT == {"width": 1440, "height": 900}
    assert PHONE_VIEWPORT == {"width": 390, "height": 844}
    phone = viewport_options("phone")
    assert phone["is_mobile"] is True and phone["has_touch"] is True
    assert "is_mobile" not in viewport_options("desktop")


def test_pytest_reads_key_from_fd_under_default_capture() -> None:
    """Pipe the key to fd 3 the way run_real_e2e.sh does, without -s, and read it in pytest.

    Pytest's default ``--capture=fd`` redirects fd 0 to /dev/null, so a key read from
    stdin would be lost. Fd 3 must survive the capture.
    """
    argv = [
        "/bin/sh",
        "-c",
        'exec 3<&0 && exec "$@"',
        "sh",
        sys.executable,
        "-m",
        "pytest",
        PROBE_NODE_ID,
        "-q",
        "-p",
        "no:cacheprovider",
        "--llm-api-key-fd",
        "3",
    ]
    result = subprocess.run(
        argv,
        input=f"{PROBE_KEY}\n",
        text=True,
        capture_output=True,
        cwd=REPO_ROOT,
        timeout=600,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "1 passed" in result.stdout, output


# --------------------------------------------------------------------- real-browser smoke


@pytest.mark.parametrize(
    ("viewport", "expected_width"),
    [("desktop", DESKTOP_VIEWPORT["width"]), ("phone", PHONE_VIEWPORT["width"])],
)
def test_real_server_real_browser_smoke(
    tmp_path: Path,
    viewport: str,
    expected_width: int,
    _web_ui_ready: None,
) -> None:
    """Real server, real Chromium, real throwaway resources, cleaned up on exit."""
    with OmniV2Stack(tmp_path / "stack") as stack:
        session_id = stack.create_session(HARNESS_AGENT_NAMES["claude"], title_suffix=viewport)
        project_id = stack.create_project(f"smoke-{viewport}")
        with stack.open_browser(viewport=viewport) as browser:  # type: ignore[arg-type]
            response = browser.page.goto("/")
            assert response is not None and response.status == 200
            browser.page.wait_for_load_state("load")
            assert browser.page.locator("body").inner_text().strip()
            assert browser.page.evaluate("window.innerWidth") == expected_width
            if viewport == "phone" and browser.page.locator(PHONE_TAP_TARGET_SELECTOR).count():
                browser.assert_min_tap_targets(PHONE_TAP_TARGET_SELECTOR)
            api = browser.page.request.get(f"/v1/sessions/{session_id}")
            assert api.status == 200
            assert api.json()["id"] == session_id
            assert browser.page_errors == [], browser.page_errors
    report = stack.last_cleanup_report
    assert report is not None and report.ok
    assert f"sessions:{session_id}" in report.deleted
    assert f"projects:{project_id}" in report.deleted


# ------------------------------------------------------------------- tap target rule


def test_assert_min_tap_targets_rejects_30px_and_accepts_48px() -> None:
    box = "box-sizing:border-box;padding:0;border:0"
    small = f'<button style="{box};width:30px;height:30px">x</button>'
    large = f'<button style="{box};width:48px;height:48px">y</button>'
    hidden = '<button hidden style="width:10px;height:10px">z</button>'
    with open_browser_session("http://127.0.0.1:1", viewport="desktop") as session:
        session.page.set_content(small)
        with pytest.raises(AssertionError, match="under 44px"):
            session.assert_min_tap_targets("button")

        session.page.set_content(large + hidden)
        measured = session.assert_min_tap_targets("button")
    assert [(width, height) for _, width, height in measured] == [(48, 48)]


# -------------------------------------------------------------------------- live harness


@pytest.mark.live
def test_live_harness_answers_a_prompt_sent_through_the_browser(
    omni_v2_live_stack: OmniV2Stack, tmp_path: Path
) -> None:
    stack = omni_v2_live_stack
    assert stack.gateway is not None
    session_id = stack.create_session(
        HARNESS_AGENT_NAMES[stack.gateway.harness], title_suffix="live"
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    stack.attach_runner(session_id, workspace)
    done = f"omni-v2-{secrets.token_hex(4)}-done"
    with stack.open_browser(viewport="desktop") as browser:
        browser.page.goto(f"/sessions/{session_id}")
        composer = browser.page.get_by_role("textbox").last
        composer.fill(f"Reply with exactly this token and nothing else: {done}")
        composer.press("Enter")
        reply = browser.page.locator(ASSISTANT_MESSAGE_SELECTOR).filter(has_text=done)
        expect(reply.first).to_contain_text(done, timeout=LIVE_REPLY_TIMEOUT_MS)
        assert browser.page_errors == [], browser.page_errors
        browser.screenshot("live-answer")
    assert stack.relay is not None
    assert stack.relay.forwarded_requests >= 1, "no model call went through the key relay"
