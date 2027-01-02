"""S8: the host daemon is SIGTERMed and restarted at once while a Claude turn runs.

The host is opted in to session recovery. A deploy or updater SIGTERMs either the
daemon alone, whose runners exit when they see their parent die, or, as
``systemctl restart`` does, every process in the service together. The daemon is
back seconds later. Contract: the cut turn is resumed on the restarted host and
finishes. A turn the user stopped before the restart stays stopped.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from omnigent.server.host_session_recovery import RECOVERY_LOAD_WAIT_MAX_S
from tests._helpers.native_session import create_native_session
from tests.e2e.resilience.lab.driver import SessionDriver, Turn
from tests.e2e.resilience.lab.lab import Lab, message_text
from tests.e2e.resilience.scenarios import _contract as contract

# Recovery waits for the cut runner's liveness stamp to lapse, then for the host's
# next recovery request, before it relaunches the session.
_RESUME_S = contract.GRACE_S + 120.0
# A resume on a host over the overload line is held for up to RECOVERY_LOAD_WAIT_MAX_S,
# which a loaded CI runner can hit. Waits that expect a relaunch use this; the
# negative checks keep the shorter window so they don't sit out the whole hold.
_LOADED_RESUME_S = _RESUME_S + RECOVERY_LOAD_WAIT_MAX_S
# The continuation the server sends when it resumes a cut turn.
_RESUMED = "[System: session resumed]"
# A daemon restart's cut turn resumes within this long of the host being back.
_RESUME_WITHIN_S = 60.0
# Other sessions bound to the same host, so the walk over them is real work on each pass.
_HOST_BACKLOG = 40


@contextlib.contextmanager
def _owner_keeps_reading(lab: Lab, session_id: str) -> Iterator[None]:
    """Read the session list and the session every second, as an owner with it open does.

    Reads settle a session the server finds running with no live runner, so a
    server restarted onto a fresh process, with nothing cached, settles it here.
    """
    client = lab.client
    assert client is not None
    stop = threading.Event()
    errors: list[BaseException] = []

    def _read() -> None:
        while not stop.wait(1.0):
            try:
                client.get("/v1/sessions", params={"visibility": "all"}, timeout=10)
                client.get(f"/v1/sessions/{session_id}", timeout=10)
            except httpx.HTTPError:
                continue
            except Exception as exc:  # surfaced in the test thread below
                errors.append(exc)
                return

    reader = threading.Thread(target=_read, name="owner-reads", daemon=True)
    reader.start()
    try:
        yield
    finally:
        stop.set()
        reader.join(timeout=60)
        assert not reader.is_alive(), "the owner's reads did not stop"
    if errors:
        raise errors[0]


def _wait_resumed(lab: Lab, driver: SessionDriver, times: int = 1) -> int:
    resumed = contract.eventually(
        lambda: count if (count := driver.count_text(_RESUMED, role="user")) >= times else None,
        timeout=_LOADED_RESUME_S,
    )
    snapshot = lab.snapshot(driver.session_id)
    assert resumed, (
        f"the cut turn was not resumed: status={snapshot.get('status')} "
        f"runner_online={snapshot.get('runner_online')}"
    )
    return resumed


def _assert_resumed_and_finished(
    lab: Lab, driver: SessionDriver, turn: Turn, *, resumes: int = 1, round_trip: bool = True
) -> None:
    """The cut turn resumes *resumes* times, replies exactly once, and the session still works."""
    _wait_resumed(lab, driver, resumes)
    driver.wait_done(turn, timeout=contract.RECOVERY_S)
    assert driver.count_text(turn.reply, role="assistant") == 1, "the cut turn replied twice"
    assert driver.count_text(_RESUMED, role="user") == resumes, "the cut turn resumed again"
    if round_trip:
        driver.round_trip(timeout=contract.RECOVERY_S)


# Two resumes can each take a full load hold. Stays under the CI shard's cap, so a
# worst-case run fails here with a traceback, not as a killed job.
@pytest.mark.timeout(2000)
@pytest.mark.parametrize("second_restart", [False, True], ids=["once", "again-mid-resume"])
def test_s8_server_redeploy_then_host_restart_resumes(
    lab_factory: Callable[..., Lab], second_restart: bool
) -> None:
    """A deploy restarts the server; ~10 s later the host restarts and returns late.

    With *second_restart*, the host restarts again once the cut turn has resumed,
    cutting the resumed turn too.
    """
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn = driver.start_tool_turn(60, earlier_steps=2)

    with _owner_keeps_reading(lab, driver.session_id):
        lab.restart_server()
        time.sleep(10.0)
        lab.restart_host(down_s=10.0)
        if second_restart:
            _wait_resumed(lab, driver)
            # A cut resumed turn can draw replies until its process dies, so queue spares.
            lab.script_turn(turn.marker, [{"text": turn.reply}] * 3)
            lab.restart_host(down_s=20.0)
        _assert_resumed_and_finished(lab, driver, turn, resumes=2 if second_restart else 1)


@pytest.mark.timeout(1200)
def test_s8_server_redeploy_while_host_down_resumes(lab_factory: Callable[..., Lab]) -> None:
    """The server restarts while the cut host is down; the host returns after reads settle it."""
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn = driver.start_tool_turn(30, earlier_steps=2)

    def _redeploy_and_let_reads_settle() -> None:
        lab.restart_server()
        time.sleep(15.0)

    with _owner_keeps_reading(lab, driver.session_id):
        lab.restart_host(while_down=_redeploy_and_let_reads_settle)
        _assert_resumed_and_finished(lab, driver, turn)


_RESTARTS = pytest.mark.parametrize(
    ("whole_service", "down_s"),
    [(False, 0.0), (True, 0.0), (True, 25.0)],
    ids=["daemon", "service", "service-slow-start"],
)


@pytest.mark.timeout(1200)
@_RESTARTS
def test_s8_turn_cut_by_host_restart_resumes(
    lab_factory: Callable[..., Lab], whole_service: bool, down_s: float
) -> None:
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    # Like a chain of sleeps: the cut lands in a later step of the turn.
    turn = driver.start_tool_turn(30, earlier_steps=2)

    lab.restart_host(whole_service=whole_service, down_s=down_s)

    _assert_resumed_and_finished(lab, driver, turn)


@pytest.mark.timeout(1200)
@pytest.mark.parametrize("server_first", [False, True], ids=["host-back-first", "server-first"])
def test_s8_turn_cut_by_host_restart_resumes_after_server_restart(
    lab_factory: Callable[..., Lab], server_first: bool
) -> None:
    """A deploy restarts the server around the cut; the owner keeps reading the list."""
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn = driver.start_tool_turn(30, earlier_steps=2)

    if server_first:
        lab.restart_host(while_down=lab.restart_server)
    else:
        lab.restart_host()
        lab.restart_server()

    with _owner_keeps_reading(lab, driver.session_id):
        _assert_resumed_and_finished(lab, driver, turn)


@pytest.mark.timeout(1200)
def test_s8_turn_after_background_command_cut_by_host_restart_resumes(
    lab_factory: Callable[..., Lab],
) -> None:
    """The session's previous turn ended on a background command finishing, not a prompt."""
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.background_command_round_trip()
    turn = driver.start_tool_turn(30, earlier_steps=2)

    lab.restart_host()

    _assert_resumed_and_finished(lab, driver, turn)


@pytest.mark.timeout(1200)
def test_s8_turn_on_relaunched_runner_cut_by_host_restart_resumes(
    lab_factory: Callable[..., Lab],
) -> None:
    """An earlier restart while idle left the turn to a lazily relaunched runner."""
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    lab.restart_host()
    turn = driver.start_tool_turn(30, earlier_steps=2)

    lab.restart_host()

    _assert_resumed_and_finished(lab, driver, turn)


@pytest.mark.timeout(900)
@_RESTARTS
def test_s8_turn_stopped_before_host_restart_stays_stopped(
    lab_factory: Callable[..., Lab], whole_service: bool, down_s: float
) -> None:
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn = driver.start_tool_turn(30)
    assert lab.client is not None
    response = lab.client.post(
        f"/v1/sessions/{driver.session_id}/events",
        json={"type": "stop_session", "data": {}},
        timeout=120,
    )
    assert response.status_code < 400, response.text
    assert contract.eventually(
        lambda: True if lab.snapshot(driver.session_id).get("status") != "running" else None,
        timeout=contract.RECOVERY_S,
    ), "Stop did not take effect"

    lab.restart_host(whole_service=whole_service, down_s=down_s)

    deadline = time.monotonic() + _RESUME_S
    while time.monotonic() < deadline:
        assert not driver.count_text(_RESUMED, role="user"), "a stopped turn was resumed"
        assert not driver.count_text(turn.reply, role="assistant"), "a stopped turn finished"
        time.sleep(5.0)
    driver.round_trip(timeout=contract.RECOVERY_S)


def _escape_in_claude(lab: Lab) -> None:
    """Press Esc in the session's Claude terminal and wait until Claude shows the interrupt.

    The lab runs one session, so its bridge holds the only terminal.
    """
    records = list(lab._host_tmp.glob("omnigent-*/claude-native/*/tmux.json"))
    assert len(records) == 1, f"expected one Claude terminal, found {records}"
    tmux = json.loads(records[0].read_text())
    command = ["tmux", "-S", tmux["socket_path"]]
    target = ["-t", tmux["tmux_target"]]
    subprocess.run([*command, "send-keys", *target, "Escape"], check=True, timeout=30.0)

    def _pane() -> str:
        return subprocess.run(
            [*command, "capture-pane", "-p", *target],
            capture_output=True,
            text=True,
            check=True,
            timeout=30.0,
        ).stdout

    assert contract.eventually(
        lambda: True if "Interrupted" in _pane() else None, timeout=contract.RECOVERY_S
    ), f"Claude did not show the interrupt:\n{_pane()}"


@pytest.mark.timeout(900)
@_RESTARTS
def test_s8_turn_stopped_with_escape_before_host_restart_stays_stopped(
    lab_factory: Callable[..., Lab], whole_service: bool, down_s: float
) -> None:
    """A turn the person stopped with Esc in Claude's own terminal is not resumed later.

    Unlike the server's Stop, Esc reaches only Claude, so the server learns of it
    from the transcript and hooks alone.
    """
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn = driver.start_tool_turn(30)
    _escape_in_claude(lab)
    assert contract.eventually(
        lambda: True if lab.snapshot(driver.session_id).get("status") == "idle" else None,
        timeout=contract.RECOVERY_S,
    ), "the session did not settle after Esc"
    # A person's restart comes long after their Esc, so Claude's record of it is saved.
    assert contract.eventually(
        lambda: driver.count_text("[Request interrupted by user", role="user") or None,
        timeout=contract.RECOVERY_S,
    ), "Claude's interrupt record never reached the server"

    with _owner_keeps_reading(lab, driver.session_id):
        lab.restart_host(whole_service=whole_service, down_s=down_s)
        deadline = time.monotonic() + _RESUME_S
        while time.monotonic() < deadline:
            assert not driver.count_text(_RESUMED, role="user"), "a stopped turn was resumed"
            assert not driver.count_text(turn.reply, role="assistant"), "a stopped turn finished"
            time.sleep(5.0)
    driver.round_trip(timeout=contract.RECOVERY_S)


@pytest.mark.timeout(1200)
@pytest.mark.parametrize(
    ("whole_service", "with_server"),
    [(False, False), (True, False), (True, True)],
    ids=["daemon", "service", "service-and-server"],
)
def test_s8_question_pending_across_host_restart_is_still_asked(
    lab_factory: Callable[..., Lab], whole_service: bool, with_server: bool
) -> None:
    """A question card waiting on the user outlives the restart, or is asked again.

    It never vanishes with the session left idle. Answered, the turn finishes once.
    """
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn, _ = driver.start_question_turn()

    with _owner_keeps_reading(lab, driver.session_id):
        lab.restart_host(
            whole_service=whole_service, while_down=lab.restart_server if with_server else None
        )
        # Past the window in which a cut runner is settled, so a card that is
        # dropped then has had its chance to vanish.
        time.sleep(contract.GRACE_S + 30.0)
        pending = contract.eventually(
            lambda: driver.pending_question(turn), timeout=_LOADED_RESUME_S
        )
        snapshot = lab.snapshot(driver.session_id)
        assert pending, (
            f"the question was neither kept nor asked again: status={snapshot.get('status')} "
            f"runner_online={snapshot.get('runner_online')}"
        )
        question = pending["params"]["ask_user_question"]["questions"][0]["question"]
        driver.answer(str(pending["elicitation_id"]), question, "Red").raise_for_status()
        driver.wait_done(turn, timeout=contract.RECOVERY_S)
        assert driver.count_text(turn.reply, role="assistant") == 1, "the turn replied twice"
        assert driver.pending_question(turn) is None, "the answered question is still pending"
    # Claude resends the re-ask prompt with every later turn, and its longer match
    # token would keep routing them to the spent re-ask queue.
    lab.model.reset()
    driver.round_trip(timeout=contract.RECOVERY_S)


def _bind_backlog(lab: Lab, count: int) -> None:
    """Bind *count* unlaunched sessions to the lab host, as a host's older history is."""
    assert lab.client is not None
    for _ in range(count):
        create_native_session(
            lab.client,
            lab.proxies.client.url,
            harness="claude",
            metadata={"workspace": str(lab.workspace), "host_id": lab.host_id},
        )


@contextlib.contextmanager
def _watch_status(lab: Lab, session_id: str) -> Iterator[list[tuple[float, dict[str, Any]]]]:
    """Sample the session's server snapshot about twice a second, as the UI's reads do."""
    samples: list[tuple[float, dict[str, Any]]] = []
    stop = threading.Event()

    def _poll() -> None:
        while not stop.is_set():
            with contextlib.suppress(httpx.HTTPError):
                samples.append((time.monotonic(), lab.snapshot(session_id)))
            stop.wait(0.5)

    poller = threading.Thread(target=_poll, name="status-samples", daemon=True)
    poller.start()
    try:
        yield samples
    finally:
        stop.set()
        poller.join(timeout=60)


def _last_work_item(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The newest item the transcript shows as work, skipping hidden continuations."""
    work = [
        item
        for item in items
        if item.get("type") in {"message", "function_call", "function_call_output"}
        and not item.get("is_meta")
    ]
    return work[-1] if work else None


@pytest.mark.timeout(1200)
def test_turn_cut_by_a_daemon_restart_resumes_within_a_minute(
    lab_factory: Callable[..., Lab],
) -> None:
    """A daemon restart cuts a turn; the turn resumes on a new runner within a minute.

    The server reads show no failure between the cut and the finish, the resume note
    stays hidden, and the finished turn ends on its reply, not an unanswered tool call.
    """
    lab = lab_factory(recover_interrupted_sessions=True)
    _bind_backlog(lab, _HOST_BACKLOG)
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn = driver.start_tool_turn(30, earlier_steps=2)
    old_runner = lab.snapshot(driver.session_id).get("runner_id")

    with (
        _watch_status(lab, driver.session_id) as samples,
        _owner_keeps_reading(lab, driver.session_id),
    ):
        cut_at = time.monotonic()
        lab.restart_host()
        host_back = time.monotonic()
        resumed_at: float | None = None
        deadline = host_back + _RESUME_WITHIN_S
        while resumed_at is None and time.monotonic() < deadline:
            snapshot = lab.snapshot(driver.session_id)
            if (
                snapshot.get("runner_online")
                and snapshot.get("runner_id") not in (None, old_runner)
                and snapshot.get("status") != "failed"
            ):
                resumed_at = time.monotonic()
            else:
                time.sleep(0.5)
        last = lab.snapshot(driver.session_id)
        assert resumed_at is not None, (
            f"the cut turn was not back on a new runner within {_RESUME_WITHIN_S:g} s of the "
            f"host: status={last.get('status')} runner_online={last.get('runner_online')}"
        )
        driver.wait_done(turn, timeout=contract.RECOVERY_S)

    failed = [at for at, snap in samples if at >= cut_at and snap.get("status") == "failed"]
    assert not failed, "the session read as failed while its turn was being resumed"
    assert driver.count_text(turn.reply, role="assistant") == 1, "the cut turn replied twice"
    notices = [item for item in lab.items(driver.session_id) if _RESUMED in message_text(item)]
    assert len(notices) == 1, "the cut turn was not resumed exactly once"
    assert notices[0].get("is_meta"), "the resume note is shown to the person"
    last_work = _last_work_item(lab.items(driver.session_id))
    assert last_work is not None and last_work.get("role") == "assistant", (
        "the resumed turn ends on an unanswered tool call, not its reply"
    )
    assert turn.reply in message_text(last_work), "the resumed turn did not reply"
    driver.round_trip(timeout=contract.RECOVERY_S)
