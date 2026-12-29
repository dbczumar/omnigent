"""Whether a mirrored Claude prompt's turn is still open, as host recovery records it."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

import omnigent.harnesses.claude_native.forwarder as forwarder
from omnigent.harnesses.claude_native.bridge import record_hook_event
from tests.harnesses.claude_native.forwarder.test_failure_telemetry import (
    _append_transcript,
    _poll_hooks,
    _poll_transcript,
)


def _prompt(text: str, at: float | None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "type": "user",
        "uuid": str(uuid.uuid4()),
        "message": {"role": "user", "content": text},
    }
    if at is not None:
        record["timestamp"] = (
            datetime.fromtimestamp(at, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    return record


class _Forwarder:
    """One forwarder's polls over a real bridge dir and transcript, recording its posts."""

    def __init__(self, tmp_path: Path, client: httpx.AsyncClient) -> None:
        self.bridge_dir = tmp_path / "bridge"
        self.transcript = tmp_path / "session.jsonl"
        self.transcript.write_text("", encoding="utf-8")
        self.client = client
        self.dedupe = forwarder._ForwardDedupeState()
        self.state = forwarder.TranscriptForwardState(self.transcript, 0, byte_offset=0)
        self.hooks = forwarder.HookForwardState(0, byte_offset=0)
        # Claude stamps milliseconds; the forwarder is up well before its first prompt.
        time.sleep(0.01)

    async def prompt(self, text: str, at: float | None) -> None:
        _append_transcript(self.transcript, _prompt(text, at))
        self.state = await _poll_transcript(self.client, self.bridge_dir, self.state, self.dedupe)

    async def hook(self, name: str) -> None:
        record_hook_event(self.bridge_dir, {"hook_event_name": name})
        self.hooks = await _poll_hooks(
            self.client, self.bridge_dir, self.hooks, self.dedupe, self.state.current_response_id
        )

    def restart(self) -> None:
        self.dedupe = forwarder._ForwardDedupeState()
        time.sleep(0.01)


@pytest.fixture
def posted() -> list[dict[str, Any]]:
    return []


@pytest.fixture
async def claude(tmp_path: Path, posted: list[dict[str, Any]]):
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("type") == "external_conversation_item":
            posted.append(body["data"])
        return httpx.Response(202, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="http://test"
    ) as client:
        yield _Forwarder(tmp_path, client)


def _turn_open(posted: list[dict[str, Any]], text: str) -> object:
    (data,) = [
        item
        for item in posted
        if item["item_data"]["content"] == [{"type": "input_text", "text": text}]
    ]
    return data.get("turn_open", "missing")


@pytest.mark.asyncio
async def test_a_prompt_written_after_the_last_turn_end_is_open(
    claude: _Forwarder, posted: list[dict[str, Any]]
) -> None:
    # Mirrored before its running edge or UserPromptSubmit hook: still its own open turn.
    await claude.prompt("first", time.time())
    await claude.hook("Stop")
    time.sleep(0.01)  # custom-lint: disable=sleep-then-assert -- ticks the clock
    await claude.prompt("second", time.time())

    assert _turn_open(posted, "first") is True
    assert _turn_open(posted, "second") is True


@pytest.mark.parametrize("next_turn_started", [False, True])
@pytest.mark.parametrize("turn_end", ["Stop", "StopFailure", "interrupt"])
@pytest.mark.asyncio
async def test_a_prompt_mirrored_after_its_turn_ended_is_not_open(
    claude: _Forwarder, posted: list[dict[str, Any]], turn_end: str, next_turn_started: bool
) -> None:
    await claude.prompt("first", time.time())
    # The transcript loop lags: the turn ended before its prompt is read.
    written = time.time()
    time.sleep(0.01)
    if turn_end == "interrupt":
        await claude.prompt(forwarder._SUBAGENT_INTERRUPT_PREFIX, time.time())
    else:
        await claude.hook(turn_end)
    if next_turn_started:
        # The next turn's submit is already seen; the late prompt still isn't its.
        await claude.hook("UserPromptSubmit")
    await claude.prompt("late", written)
    time.sleep(0.01)  # custom-lint: disable=sleep-then-assert -- ticks the clock
    await claude.prompt("next", time.time())

    assert _turn_open(posted, "first") is True
    assert _turn_open(posted, "late") is False
    assert _turn_open(posted, "next") is True


@pytest.mark.asyncio
async def test_a_prompt_the_forwarder_cannot_place_is_not_open(
    claude: _Forwarder, posted: list[dict[str, Any]]
) -> None:
    # Written before this forwarder started (its turn ends are unknown), or unstamped.
    await claude.prompt("before start", time.time() - 60)
    claude.restart()
    await claude.prompt("unstamped", None)

    assert _turn_open(posted, "before start") is False
    assert _turn_open(posted, "unstamped") is False
