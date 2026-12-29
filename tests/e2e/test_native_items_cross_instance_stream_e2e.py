"""A Claude Code turn's tool lines reach a live stream held by another server instance.

Two server instances share one database behind an ingress that routes by slice key. The
page's live stream carries a key the ingress sends to instance B. The session runs the real
claude-native transcript forwarder over its own bridge directory and transcript, as the
runner does, and its posts carry no key, so they reach instance A. That's what happens when
several instances serve one deployment without host routing, or when old and new instances
overlap in a rolling restart.

Each item is stored either way; this pins that the page's live stream also shows the prompt
typed in the terminal, once, and every tool line of a multi-call turn, without a reload. Only
the transcript lines come from the test.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import threading
import time
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.cli_auth import OMNIGENT_SLICE_KEY_HEADER
from omnigent.harnesses.claude_native.bridge import prepare_bridge_dir, record_hook_event
from omnigent.harnesses.claude_native.forwarder import forward_claude_transcript_to_session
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
_CALLS = 3


class _StreamReader:
    """Reads one session stream in a thread and records each item it delivers."""

    def __init__(self, base_url: str, path: str, headers: dict[str, str]) -> None:
        self._base_url, self._path, self._headers = base_url, path, headers
        self.status: int | None = None
        self._items: list[dict[str, Any]] = []
        self._inputs: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._opened = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> _StreamReader:
        self._thread.start()
        assert self._opened.wait(30), "the stream never answered"
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=30)

    def items(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._items)

    def inputs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._inputs)

    def _run(self) -> None:
        deadline = time.monotonic() + _STREAM_WINDOW_S
        # Heartbeats arrive every few seconds, so each read returns well within its timeout.
        timeout = httpx.Timeout(30, read=20)
        with httpx.Client(base_url=self._base_url, timeout=timeout, trust_env=False) as client:
            with client.stream("GET", self._path, headers=self._headers) as response:
                self.status = response.status_code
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
                    if frame.get("type") == "response.output_item.done":
                        with self._lock:
                            self._items.append(frame.get("item") or {})
                    elif frame.get("type") == "session.input.consumed":
                        with self._lock:
                            self._inputs.append(frame.get("data") or {})


def _record(kind: str, record_uuid: str, parent: str | None, message: dict[str, Any]) -> str:
    return json.dumps(
        {"type": kind, "uuid": record_uuid, "parentUuid": parent, "message": message}
    )


def _prompt(prefix: str) -> str:
    return f"look around {prefix}"


def _multi_call_turn(prefix: str) -> str:
    """A Claude turn that runs one shell command after another, then answers."""
    lines = [_record("user", f"{prefix}-u0", None, {"role": "user", "content": _prompt(prefix)})]
    parent = f"{prefix}-u0"
    for n in range(_CALLS):
        call = f"toolu_{prefix}_{n}"
        use = {"type": "tool_use", "id": call, "name": "Bash", "input": {"command": f"ls /d{n}"}}
        result = {"type": "tool_result", "tool_use_id": call, "content": f"listing {n}"}
        assistant = {"role": "assistant", "content": [use]}
        lines.append(_record("assistant", f"{prefix}-a{n}", parent, assistant))
        lines.append(
            _record(
                "user", f"{prefix}-r{n}", f"{prefix}-a{n}", {"role": "user", "content": [result]}
            )
        )
        parent = f"{prefix}-r{n}"
    done = {"role": "assistant", "content": [{"type": "text", "text": f"{prefix} done"}]}
    lines.append(_record("assistant", f"{prefix}-a{_CALLS}", parent, done))
    return "\n".join(lines) + "\n"


def test_a_native_turn_reaches_a_stream_on_another_instance(
    tmp_path: Path,
) -> None:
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
    prefix = uuid.uuid4().hex[:8]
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
        bridge = prepare_bridge_dir(session_id, workspace=workspace)
        transcript = bridge / "transcript.jsonl"
        transcript.write_text(_multi_call_turn(prefix), encoding="utf-8")

        page = {OMNIGENT_SLICE_KEY_HEADER: page_key}
        with _StreamReader(ingress.url, f"/v1/sessions/{session_id}/stream", page) as stream:
            assert stream.status == 200

            def streamed(item_type: str) -> list[str]:
                return [
                    str(i.get("call_id")) for i in stream.items() if i.get("type") == item_type
                ]

            async def forward() -> None:
                task = asyncio.create_task(
                    forward_claude_transcript_to_session(
                        base_url=ingress.url,
                        headers={},
                        session_id=session_id,
                        bridge_dir=Path(bridge),
                        agent_name="claude-native-ui",
                        start_at_end=False,
                    )
                )
                try:
                    record_hook_event(
                        bridge,
                        {
                            "hook_event_name": "Stop",
                            "session_id": f"claude-{prefix}",
                            "transcript_path": str(transcript),
                        },
                    )
                    await asyncio.to_thread(
                        poll_until,
                        lambda: len(streamed("function_call_output")) >= _CALLS,
                        timeout_s=45,
                    )
                    # Long enough for a duplicate to show up.
                    await asyncio.sleep(3)
                finally:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task

            asyncio.run(forward())
            calls = streamed("function_call")
            outputs = streamed("function_call_output")
            prompts = [
                block.get("text")
                for receipt in stream.inputs()
                for block in (receipt.get("data") or {}).get("content") or []
                if isinstance(block, dict)
            ]
        events = f"/v1/sessions/{session_id}/events"
        posts = [hop for hop in ingress.hops if hop["method"] == "POST" and hop["path"] == events]
        streams = [hop for hop in ingress.hops if hop["path"].endswith("/stream")]

    expected = [f"toolu_{prefix}_{n}" for n in range(_CALLS)]
    # The forwarder's posts reached instance A, and the page's stream lived on B.
    assert posts, "the forwarder posted nothing"
    assert {hop["replica"] for hop in posts} == {"a"}, json.dumps(posts)
    assert {hop["replica"] for hop in streams} == {"b"}, json.dumps(streams)
    assert prompts == [_prompt(prefix)], prompts
    assert calls == expected, calls
    assert outputs == expected, outputs
