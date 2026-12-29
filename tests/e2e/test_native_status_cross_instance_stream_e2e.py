"""A native turn's status edges reach a live stream held by another server instance.

Two server instances share one database behind an ingress that routes by slice key. The
page's live stream carries a key the ingress sends to instance B; the runner's status posts
carry none, so they reach instance A. The page must still show Working when the turn starts
and drop it when the turn ends, within about one store-tail interval of each post.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

import httpx
import pytest

from omnigent.cli_auth import OMNIGENT_SLICE_KEY_HEADER
from omnigent.runtime.session_stream_tail import TAIL_INTERVAL_S
from tests._helpers.native_session import create_native_session
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests.e2e.test_session_message_cross_replica_e2e import (
    _REPO,
    _SHARDED_SERVER,
    SliceKeyIngress,
)

pytestmark = [pytest.mark.timeout(240), pytest.mark.min_runner_version("0.25.0")]

_STREAM_WINDOW_S = 60.0
# One tail read plus the quiet window B gives its own edges, with room for a slow box.
_REACH_WITHIN_S = TAIL_INTERVAL_S * 4 + 2


class _StatusReader:
    """Reads one session stream in a thread and records each status it delivers."""

    def __init__(self, base_url: str, path: str, headers: dict[str, str]) -> None:
        self._base_url, self._path, self._headers = base_url, path, headers
        self.status_code: int | None = None
        self._statuses: list[tuple[float, str]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._opened = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> _StatusReader:
        self._thread.start()
        assert self._opened.wait(30), "the stream never answered"
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=30)

    def statuses_since(self, since: float) -> list[str]:
        with self._lock:
            return [status for at, status in self._statuses if at >= since]

    def _run(self) -> None:
        deadline = time.monotonic() + _STREAM_WINDOW_S
        timeout = httpx.Timeout(30, read=20)
        with httpx.Client(base_url=self._base_url, timeout=timeout, trust_env=False) as client:
            with client.stream("GET", self._path, headers=self._headers) as response:
                self.status_code = response.status_code
                self._opened.set()
                if response.status_code != 200:
                    return
                for line in response.iter_lines():
                    if self._stop.is_set() or time.monotonic() > deadline:
                        return
                    if not line.startswith("data:"):
                        continue
                    try:
                        frame = json.loads(line[len("data:") :].strip())
                    except ValueError:
                        continue
                    if frame.get("type") == "session.status":
                        with self._lock:
                            self._statuses.append((time.monotonic(), str(frame.get("status"))))


def test_a_status_edge_reaches_a_stream_on_another_instance(tmp_path: Path) -> None:
    allowed = {"PATH", "LANG", "TMPDIR", "OMNIGENT_HARNESS_TMP_PARENT"}
    base_env = {k: v for k, v in os.environ.items() if k in allowed}
    server_env = {
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_AUTH_PROVIDER": "header",
        "OMNIGENT_LOCAL_SINGLE_USER": "1",
        "OMNIGENT_CONFIG_HOME": str(tmp_path / "config"),
    }
    page_key = uuid.uuid4().hex
    with ExitStack() as resources:
        token = secrets.token_urlsafe(32)
        instance_a = resources.enter_context(
            server_runner(
                tmp_path / "a",
                server_cwd=_REPO,
                server_bootstrap=_SHARDED_SERVER,
                server_env=server_env,
                base_env=base_env,
                binding_token=token,
            )
        )
        instance_b = resources.enter_context(
            server_runner(
                tmp_path / "b",
                server_cwd=_REPO,
                server_bootstrap=_SHARDED_SERVER,
                server_env=server_env,
                base_env=base_env,
                binding_token=token,
                database_uri=instance_a.database_uri,
                artifact_location=instance_a.artifact_location,
            )
        )
        ingress = resources.enter_context(
            SliceKeyIngress(
                {"a": instance_a.base_url, "b": instance_b.base_url},
                default="a",
                owners={page_key: "b"},
                log=tmp_path / "ingress.jsonl",
            )
        )
        client = resources.enter_context(
            httpx.Client(
                headers={"x-omnigent-background-session-titles": "off"},
                timeout=60,
                trust_env=False,
            )
        )
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        session_id = str(
            create_native_session(
                client, ingress.url, harness="claude", metadata={"workspace": str(workspace)}
            )["session_id"]
        )
        events = f"/v1/sessions/{session_id}/events"
        page = {OMNIGENT_SLICE_KEY_HEADER: page_key}
        reached: dict[str, float] = {}
        with _StatusReader(ingress.url, f"/v1/sessions/{session_id}/stream", page) as stream:
            assert stream.status_code == 200
            # Let B's tail place itself before the turn starts.
            time.sleep(TAIL_INTERVAL_S * 2)
            for status in ("running", "idle"):
                posted = time.monotonic()
                response = client.post(
                    f"{ingress.url}{events}",
                    json={"type": "external_session_status", "data": {"status": status}},
                )
                assert response.status_code < 300, response.text
                poll_until(
                    lambda status=status, posted=posted: status in stream.statuses_since(posted),
                    timeout_s=_REACH_WITHIN_S,
                )
                reached[status] = time.monotonic() - posted
        posts = [hop for hop in ingress.hops if hop["method"] == "POST" and hop["path"] == events]
        streams = [hop for hop in ingress.hops if hop["path"].endswith("/stream")]

    # The status posts reached instance A, and the page's stream lived on B.
    assert {hop["replica"] for hop in posts} == {"a"}, json.dumps(posts)
    assert {hop["replica"] for hop in streams} == {"b"}, json.dumps(streams)
    assert set(reached) == {"running", "idle"}, reached
