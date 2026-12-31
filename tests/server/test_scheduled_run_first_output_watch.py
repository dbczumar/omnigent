"""A scheduled run whose session never streams output fails visibly.

The watch measures the time until the session's first output of any kind, and
only counts time the session isn't parked on an approval or input card.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.omni_agents import launch_defaults
from omnigent.server import session_live_state
from omnigent.server.routes._sessions import helpers as session_helpers
from omnigent.server.routes._sessions.common import (
    _EXTERNAL_OUTPUT_REASONING_DELTA_TYPE,
    _EXTERNAL_OUTPUT_TEXT_DELTA_TYPE,
    _EXTERNAL_TOOL_OUTPUT_DELTA_TYPE,
    _LAST_TASK_ERROR_CODE_LABEL_KEY,
    _LAST_TASK_ERROR_MESSAGE_LABEL_KEY,
)
from omnigent.server.scheduled import fire
from omnigent.server.schemas import SessionEventInput
from omnigent.stores.conversation_store import (
    SCHEDULED_TASK_ACTIVITY_LABEL_KEY,
    SCHEDULED_TASK_RUN_LABEL_KEY,
)

RUN_ID = "run_1"
CONV_ID = "conv_1"
OPUS = "claude-opus-5-5"
HOST = "host-a"


class _Conversations:
    """Conversation-store stand-in holding one session's row."""

    def __init__(self, **fields: Any) -> None:
        self.conv = SimpleNamespace(
            **{
                "id": CONV_ID,
                "root_conversation_id": CONV_ID,
                "labels": {SCHEDULED_TASK_RUN_LABEL_KEY: RUN_ID},
                "pending_elicitation_count": None,
                "blocked_on": None,
                "model_override": OPUS,
                "reported_model": None,
                "host_id": HOST,
                "runner_id": "runner_1",
                "project_id": None,
                **fields,
            }
        )

    def get_conversation(self, conversation_id: str, label_keys: Any = None) -> Any:
        return self.conv if conversation_id == CONV_ID else None

    def set_labels(self, conversation_id: str, labels: dict[str, str]) -> None:
        self.conv.labels.update(labels)


class _ScheduledRuns:
    """Scheduled-task-store stand-in for one run, with the conditional ``update_run``."""

    def __init__(self, status: str = "running", fired_at: int | None = None) -> None:
        self.status = status
        self.fired_at = fired_at
        self.error: str | None = None
        self.error_code: str | None = None

    def get_run(self, run_id: str) -> Any:
        return SimpleNamespace(id=run_id, status=self.status, fired_at=self.fired_at)

    def update_run(
        self,
        run_id: str,
        *,
        status: str,
        finished_at: int,
        error: str | None = None,
        error_code: str | None = None,
    ) -> Any:
        if self.status != "running":
            return None
        self.status, self.error, self.error_code = status, error, error_code
        return SimpleNamespace(id=run_id, status=status)


class _RunnerClient:
    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any]]] = []

    async def post(self, url: str, *, json: dict[str, Any], timeout: float) -> Any:
        self.posts.append((url, json))
        return SimpleNamespace(status_code=200)


@pytest.fixture(autouse=True)
def _short_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fire, "FIRST_OUTPUT_TIMEOUT_S", 0.2)
    monkeypatch.setattr(fire, "FIRST_OUTPUT_CHECK_INTERVAL_S", 0.01)
    monkeypatch.setattr(fire, "_resolve_harness", lambda conv, **_: "claude-native")


@pytest.fixture()
def runner(monkeypatch: pytest.MonkeyPatch) -> _RunnerClient:
    client = _RunnerClient()

    async def _client(*_args: Any, **_kwargs: Any) -> _RunnerClient:
        return client

    monkeypatch.setattr(fire, "_get_runner_client", _client)
    return client


@pytest.fixture(autouse=True)
def _forget_skips() -> Any:
    launch_defaults._budget_exhausted.clear()
    launch_defaults._unresponsive.clear()
    launch_defaults.reset_answered_models()
    yield
    launch_defaults._budget_exhausted.clear()
    launch_defaults._unresponsive.clear()
    launch_defaults.reset_answered_models()


def _deps(conversations: _Conversations, runs: _ScheduledRuns, app: Any = None) -> Any:
    return SimpleNamespace(
        conversation_store=conversations,
        scheduled_task_store=runs,
        agent_store=None,
        runner_router=None,
        app=app,
    )


async def _default_model_for(host: str) -> str | None:
    async def rows(_harness: str) -> list[dict[str, Any]]:
        return [
            {"id": "opus", "model": OPUS, "isDefault": True},
            {"id": "sonnet", "model": "claude-sonnet-4-6"},
        ]

    return await launch_defaults.default_model("claude-native", rows, host_id=host)


async def test_a_silent_run_fails_with_no_first_output_and_its_model_is_skipped(
    runner: _RunnerClient,
) -> None:
    conversations, runs = _Conversations(), _ScheduledRuns()

    await fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID)

    assert runs.status == "failed"
    assert runs.error_code == "no_first_output"
    assert runs.error is not None
    assert runs.error.startswith(f"{OPUS} didn't respond within ")
    # The session shows the same failure, and its turn is stopped on the runner.
    assert conversations.conv.labels[_LAST_TASK_ERROR_CODE_LABEL_KEY] == "no_first_output"
    assert OPUS in conversations.conv.labels[_LAST_TASK_ERROR_MESSAGE_LABEL_KEY]
    assert runner.posts == [(f"/v1/sessions/{CONV_ID}/events", {"type": "interrupt"})]
    # The next launch on that host picks another model; another host keeps this one.
    assert await _default_model_for(HOST) == "sonnet"
    assert await _default_model_for("host-b") == "opus"


@pytest.mark.parametrize("known_by", ["agent", "host"])
async def test_a_silent_run_on_a_model_out_of_budget_fails_naming_the_budget(
    runner: _RunnerClient, known_by: str
) -> None:
    """A model out of budget can leave a run's turn retrying with no output: say so."""
    conversations, runs = _Conversations(project_id="agent-1"), _ScheduledRuns()
    if known_by == "agent":
        # The agent's chat was refused on the model, by a refusal that named no model.
        refused = SimpleNamespace(
            id="chat", project_id="agent-1", host_id=HOST, model_override=OPUS, labels={}
        )
        launch_defaults.note_budget_refusal(refused, None, "claude-native", "403 Budge…")
    else:
        launch_defaults.note_budget_exhausted(HOST, "claude-native", OPUS)

    await fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID)

    assert (runs.status, runs.error_code) == ("failed", "budget_exhausted")
    assert runs.error == f"{OPUS}'s budget is used up. Pick another model to keep going."
    assert conversations.conv.labels[_LAST_TASK_ERROR_CODE_LABEL_KEY] == "budget_exhausted"


@pytest.mark.parametrize("why", ["marked_before_the_run", "only_the_old_model_reported"])
async def test_a_silent_run_is_not_blamed_on_a_budget_that_does_not_explain_it(
    runner: _RunnerClient, why: str
) -> None:
    fired_at = int(time.time()) - 10
    if why == "marked_before_the_run":
        conversations = _Conversations()
        launch_defaults.note_budget_exhausted(HOST, "claude-native", OPUS, failed_ago_s=100)
    else:
        # The pane still reports the spent model it is moving off; the pick is fine.
        conversations = _Conversations(model_override="claude-sonnet-5-5", reported_model=OPUS)
        launch_defaults.note_budget_exhausted(HOST, "claude-native", OPUS)
    runs = _ScheduledRuns(fired_at=fired_at)

    await fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID)

    assert (runs.status, runs.error_code) == ("failed", "no_first_output")


async def test_a_run_that_finishes_as_the_watch_fires_is_left_alone(
    runner: _RunnerClient,
) -> None:
    class _FinishesFirst(_ScheduledRuns):
        def update_run(self, run_id: str, **_fields: Any) -> Any:
            self.status = "succeeded"
            return None

    conversations, runs = _Conversations(), _FinishesFirst()

    await fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID)

    assert runs.status == "succeeded"
    assert runner.posts == []
    assert _LAST_TASK_ERROR_CODE_LABEL_KEY not in conversations.conv.labels
    assert launch_defaults._unresponsive == {}


async def test_a_silent_run_is_stopped_through_the_servers_stop_handler(
    runner: _RunnerClient,
) -> None:
    stops: list[tuple[str, dict[str, Any]]] = []

    async def session_interrupt(context: Any, session_id: str, **kwargs: Any) -> Any:
        stops.append((session_id, kwargs))
        return {}

    app = SimpleNamespace(
        state=SimpleNamespace(session_interrupt=session_interrupt, permission_store=None)
    )
    conversations, runs = _Conversations(), _ScheduledRuns()

    await fire._watch_first_output(_deps(conversations, runs, app), 0, RUN_ID, CONV_ID)

    assert runs.status == "failed"
    # The handler also clears open tabs' spinners, so the runner isn't posted to directly.
    assert runner.posts == []
    assert stops == [
        (CONV_ID, {"require_confirmed_stop": True, "interrupt_target": conversations.conv})
    ]


async def test_a_run_on_a_session_with_no_model_names_its_model_generically(
    runner: _RunnerClient,
) -> None:
    conversations = _Conversations()
    conversations.conv.model_override = None
    runs = _ScheduledRuns()

    await fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID)

    assert runs.error is not None and runs.error.startswith("its model didn't respond")
    # No model was chosen, so there is none to skip on the host.
    assert launch_defaults._unresponsive == {}


@pytest.mark.parametrize(
    ("publish", "event_type", "body"),
    [
        (
            session_helpers._publish_external_output_text_delta,
            _EXTERNAL_OUTPUT_TEXT_DELTA_TYPE,
            {"delta": "Hello"},
        ),
        (
            session_helpers._publish_external_output_reasoning_delta,
            _EXTERNAL_OUTPUT_REASONING_DELTA_TYPE,
            {"delta": "Let me think"},
        ),
        (
            session_helpers._publish_external_tool_output_delta,
            _EXTERNAL_TOOL_OUTPUT_DELTA_TYPE,
            {"call_id": "call_1", "delta": "ok"},
        ),
    ],
)
async def test_a_run_whose_session_streamed_output_is_left_running(
    publish: Callable[[str, SessionEventInput], None],
    event_type: str,
    body: dict[str, Any],
    runner: _RunnerClient,
) -> None:
    conversations, runs = _Conversations(), _ScheduledRuns()
    session_live_state.configure(conversations, runs)  # type: ignore[arg-type]
    try:
        publish(CONV_ID, SessionEventInput(type=event_type, data=body))
        # The writer is ordered: once a barrier runs, the latch has landed.
        session_live_state.submit("test_barrier", lambda: None).result(timeout=10)
    finally:
        session_live_state.configure(None)

    assert conversations.conv.labels[SCHEDULED_TASK_ACTIVITY_LABEL_KEY] == RUN_ID
    await asyncio.wait_for(
        fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID),
        timeout=5,
    )
    assert runs.status == "running"
    assert runner.posts == []


async def test_output_noted_within_the_window_is_not_written_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversations, runs = _Conversations(), _ScheduledRuns()
    now = [1000.0]
    monkeypatch.setattr(session_live_state.time, "monotonic", lambda: now[0])
    session_live_state.configure(conversations, runs)  # type: ignore[arg-type]

    def _barrier() -> None:
        session_live_state.submit("test_barrier", lambda: None).result(timeout=10)

    try:
        session_live_state.note_scheduled_run_output(CONV_ID)
        _barrier()
        assert conversations.conv.labels[SCHEDULED_TASK_ACTIVITY_LABEL_KEY] == RUN_ID

        conversations.conv.labels.pop(SCHEDULED_TASK_ACTIVITY_LABEL_KEY)
        now[0] += 5
        session_live_state.note_scheduled_run_output(CONV_ID)
        _barrier()
        assert SCHEDULED_TASK_ACTIVITY_LABEL_KEY not in conversations.conv.labels

        now[0] += session_live_state._OUTPUT_NOTE_INTERVAL_S
        session_live_state.note_scheduled_run_output(CONV_ID)
        _barrier()
        assert conversations.conv.labels[SCHEDULED_TASK_ACTIVITY_LABEL_KEY] == RUN_ID
    finally:
        session_live_state.configure(None)


@pytest.mark.parametrize(
    "parked",
    [
        {"pending_elicitation_count": 1},
        {"blocked_on": "approval"},
    ],
)
async def test_time_parked_on_an_approval_card_does_not_count(
    parked: dict[str, Any], runner: _RunnerClient
) -> None:
    conversations, runs = _Conversations(), _ScheduledRuns()
    for field, value in parked.items():
        setattr(conversations.conv, field, value)
    watch = asyncio.ensure_future(
        fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID)
    )
    # Parked for well past the timeout: nothing fails.
    await asyncio.sleep(fire.FIRST_OUTPUT_TIMEOUT_S * 2)
    assert runs.status == "running"
    assert not watch.done()

    # Once the card is answered, the clock runs and the run fails.
    conversations.conv.pending_elicitation_count = None
    conversations.conv.blocked_on = None
    await asyncio.wait_for(watch, timeout=5)
    assert runs.status == "failed"
    assert runs.error_code == "no_first_output"


async def test_the_watch_stops_at_once_when_its_run_is_no_longer_running(
    runner: _RunnerClient,
) -> None:
    conversations, runs = _Conversations(), _ScheduledRuns(status="failed")

    await fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID)

    assert runner.posts == []
    assert _LAST_TASK_ERROR_CODE_LABEL_KEY not in conversations.conv.labels


async def test_the_watch_stops_when_a_later_run_has_taken_the_session(
    runner: _RunnerClient,
) -> None:
    conversations, runs = _Conversations(), _ScheduledRuns()
    conversations.conv.labels[SCHEDULED_TASK_RUN_LABEL_KEY] = "run_2"

    await fire._watch_first_output(_deps(conversations, runs), 0, RUN_ID, CONV_ID)

    assert runs.status == "running"
    assert runner.posts == []


async def test_starting_the_watch_runs_it_in_the_background(runner: _RunnerClient) -> None:
    conversations, runs = _Conversations(), _ScheduledRuns()
    deps = _deps(conversations, runs)
    # Only the deps are passed; the watch reads its session from the store itself.
    fire._start_first_output_watch(deps, RUN_ID, CONV_ID)
    pending = set(fire._FIRST_OUTPUT_WATCHES)
    assert pending
    await asyncio.wait_for(asyncio.gather(*pending), timeout=5)

    assert runs.status == "failed"
    assert runs.error_code == "no_first_output"
