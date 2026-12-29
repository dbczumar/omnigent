"""E2E: a new chat defaults to the online host running the server's commit.

Two fake hosts connect over the real host tunnel. The one that sorts first by
name reports no build commit, like a host built without git metadata; the other
reports the commit the server runs. The landing composer must pick the second,
so the build preference, not the name order, decides the default. That holds
even when the second host's build is unknown at first, as right after a server
restart, and it reports its commit only once it reconnects.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

import httpx
from playwright.sync_api import Page, expect
from websockets.sync.client import ClientConnection, connect

from omnigent.build_commit import running_build_commit
from omnigent.host.frames import (
    HostListDirResultFrame,
    HostListWorktreesResultFrame,
    HostStatResultFrame,
    HostHelloFrame,
    encode_host_frame,
)
from omnigent.runner.transports.ws_tunnel.frames import (
    PingFrame,
    PongFrame,
    decode_frame,
    encode_frame,
)

# Sorts before the host on the server's build, so name order alone picks it.
_BEHIND_HOST = "aaa-behind-host-e2e"
_CURRENT_HOST = "zzz-current-host-e2e"


def _serve(ws: ClientConnection) -> None:
    """Answer the landing page's filesystem probes and the tunnel's pings."""
    for raw in ws:
        if not isinstance(raw, str):
            continue
        try:
            payload = json.loads(raw)
        except ValueError:
            continue
        kind = payload.get("kind") if isinstance(payload, dict) else None
        request_id = str(payload.get("request_id", "")) if isinstance(payload, dict) else ""
        if kind == "host.stat":
            ws.send(
                encode_host_frame(
                    HostStatResultFrame(
                        request_id=request_id,
                        status="ok",
                        exists=True,
                        type="directory",
                        canonical_path=payload.get("path", "~"),
                    )
                )
            )
        elif kind == "host.list_dir":
            ws.send(
                encode_host_frame(
                    HostListDirResultFrame(request_id=request_id, status="ok", entries=[])
                )
            )
        elif kind == "host.list_worktrees":
            ws.send(
                encode_host_frame(
                    HostListWorktreesResultFrame(
                        request_id=request_id, status="failed", error="not a git repository"
                    )
                )
            )
        elif isinstance(kind, str) and kind.startswith("host."):
            continue
        else:
            try:
                frame = decode_frame(raw)
            except ValueError:
                continue
            if isinstance(frame, PingFrame):
                ws.send(encode_frame(PongFrame(ts=frame.ts)))


@contextmanager
def _fake_host(
    base_url: str, name: str, build_commit: str | None, host_id: str | None = None
) -> Iterator[str]:
    """Connect a fake host that reports *build_commit*; yield its REST host id."""
    host_id = host_id or uuid.uuid4().hex
    ws_url = base_url.replace("http://", "ws://") + f"/v1/hosts/{host_id}/tunnel"
    with connect(ws_url) as ws:
        ws.send(
            encode_host_frame(
                HostHelloFrame(
                    version="0.0.0",
                    frame_protocol_version=1,
                    name=name,
                    runners=[],
                    build_commit=build_commit,
                )
            )
        )
        server = threading.Thread(target=_serve, args=(ws,), daemon=True)
        server.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            hosts = httpx.get(f"{base_url}/v1/hosts", trust_env=False).json()["hosts"]
            match = next((h for h in hosts if h["name"] == name and h["status"] == "online"), None)
            reported = build_commit is None or (match or {}).get("on_server_build") is not None
            if match is not None and reported:
                yield match["host_id"]
                return
            time.sleep(0.1)
        raise AssertionError(f"fake host {name} never came online")


def test_new_chat_defaults_to_the_host_on_the_server_build(page: Page, live_server: str) -> None:
    """With two online hosts, the composer starts on the one running the server's commit."""
    server_commit = running_build_commit()
    assert server_commit is not None, "the e2e server runs from a git checkout"
    with ExitStack() as hosts:
        hosts.enter_context(_fake_host(live_server, _BEHIND_HOST, None))
        hosts.enter_context(_fake_host(live_server, _CURRENT_HOST, server_commit))
        listed = {
            h["name"]: h["on_server_build"]
            for h in httpx.get(f"{live_server}/v1/hosts", trust_env=False).json()["hosts"]
        }
        assert listed[_CURRENT_HOST] is True
        assert listed[_BEHIND_HOST] is None

        page.goto(f"{live_server}/")
        expect(page.get_by_test_id("new-chat-landing-host-chip")).to_have_accessible_name(
            f"Host: {_CURRENT_HOST}, Online", timeout=30_000
        )


def test_new_chat_moves_to_the_host_on_the_server_build_once_it_reports(
    page: Page, live_server: str
) -> None:
    """An automatic pick made while builds were unknown moves once the build host reports."""
    server_commit = running_build_commit()
    assert server_commit is not None, "the e2e server runs from a git checkout"
    current_id = uuid.uuid4().hex
    with _fake_host(live_server, _BEHIND_HOST, None):
        chip = page.get_by_test_id("new-chat-landing-host-chip")
        with _fake_host(live_server, _CURRENT_HOST, None, current_id):
            page.goto(f"{live_server}/")
            expect(chip).to_have_accessible_name(f"Host: {_BEHIND_HOST}, Online", timeout=30_000)
        with _fake_host(live_server, _CURRENT_HOST, server_commit, current_id):
            expect(chip).to_have_accessible_name(f"Host: {_CURRENT_HOST}, Online", timeout=90_000)


def test_new_chat_finds_the_server_build_host_without_a_host_push(
    page: Page, live_server: str
) -> None:
    """The move happens even when this page never hears the host's reconnect.

    A reconnect is pushed only to update streams on the replica holding the
    host's tunnel. Here the page's update stream gets no frames at all, as on
    a page whose stream sits on another replica, so only the dialog's own
    refetch can see the host report the server's commit.
    """
    page.route_web_socket(re.compile(r".*/v1/sessions/updates.*"), lambda _ws: None)
    server_commit = running_build_commit()
    assert server_commit is not None, "the e2e server runs from a git checkout"
    current_id = uuid.uuid4().hex
    with _fake_host(live_server, _BEHIND_HOST, None):
        chip = page.get_by_test_id("new-chat-landing-host-chip")
        with _fake_host(live_server, _CURRENT_HOST, None, current_id):
            page.goto(f"{live_server}/")
            expect(chip).to_have_accessible_name(f"Host: {_BEHIND_HOST}, Online", timeout=30_000)
        with _fake_host(live_server, _CURRENT_HOST, server_commit, current_id):
            # Well under the 60s fallback poll, so the push-free path is what's tested.
            expect(chip).to_have_accessible_name(f"Host: {_CURRENT_HOST}, Online", timeout=30_000)
