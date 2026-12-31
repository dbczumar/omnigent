"""Tests for the self-serve E2E runner: relay, cleanup, real-browser smoke, and live harness."""

from __future__ import annotations

import io
import json
import pickle
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Locator

from tests.e2e.omni_v2._browser import (
    DESKTOP_VIEWPORT,
    PHONE_VIEWPORT,
    viewport_options,
)
from tests.e2e.omni_v2._cleanup import ThrowawayRegistry, _main
from tests.e2e.omni_v2._key_relay import (
    PLACEHOLDER_KEY,
    KeyRelay,
    ModelKey,
    files_holding_key,
    key_relay,
    read_key_from_stdin,
)
from tests.e2e.omni_v2._stack import HARNESS_AGENT_NAMES, OmniV2Stack

REAL_KEY = "sk-real-" + "x" * 24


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


def test_relay_swaps_placeholder_and_streams_upstream_body() -> None:
    seen: list[dict[str, str]] = []
    with _fake_upstream(seen) as upstream, key_relay(upstream, ModelKey(REAL_KEY)) as relay:
        with httpx.Client(trust_env=False, timeout=10) as client:
            response = client.post(
                f"{relay.url}/v1/messages",
                headers={"x-api-key": PLACEHOLDER_KEY},
                content=b"{}",
            )
            bearer = client.post(
                f"{relay.url}/v1/responses",
                headers={"authorization": f"Bearer {PLACEHOLDER_KEY}"},
                content=b"{}",
            )
    assert response.status_code == 200
    assert response.text == "event: one\nevent: two\n"
    assert bearer.status_code == 200
    assert seen[0]["x-api-key"] == REAL_KEY
    assert seen[1]["authorization"] == f"Bearer {REAL_KEY}"
    assert all(PLACEHOLDER_KEY not in value for call in seen for value in call.values())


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
            api = browser.page.request.get(f"/v1/sessions/{session_id}")
            assert api.status == 200
            assert api.json()["id"] == session_id
            assert browser.page_errors == [], browser.page_errors
    report = stack.last_cleanup_report
    assert report is not None and report.ok
    assert f"sessions:{session_id}" in report.deleted
    assert f"projects:{project_id}" in report.deleted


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
        _wait_for_text_occurrences(browser.page.locator("body"), done, minimum=2, timeout_s=300)
        assert browser.page_errors == [], browser.page_errors
        browser.screenshot("live-answer")


def _wait_for_text_occurrences(
    body: Locator, needle: str, *, minimum: int, timeout_s: float
) -> None:
    """Wait until *needle* shows *minimum* times: once in the prompt, once in the reply."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if body.inner_text().count(needle) >= minimum:
            return
        time.sleep(2.0)
    raise AssertionError(f"{needle!r} never appeared {minimum} times on the page")
