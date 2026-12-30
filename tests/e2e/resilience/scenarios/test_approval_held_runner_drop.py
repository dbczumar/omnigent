"""A turn parked on an approval prompt keeps its session when its runner drops.

The runner process is SIGKILLed while its host stays up, as a host restart does
to its runners. Until a person answers, the prompt must stay on its card, and the
session must not fail, be marked stuck, or notify anyone. Stopping the held
session must clear the card and leave the session idle rather than held.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from tests.e2e.resilience.lab.driver import SessionDriver, Turn
from tests.e2e.resilience.lab.lab import Lab
from tests.e2e.resilience.lab.report import ScenarioReport
from tests.e2e.resilience.scenarios import _contract as contract

#: Past the runner's disconnect grace, so a loss that fails the turn has done so.
_SETTLE_S = contract.GRACE_S + 10.0


def _wait_status(
    lab: Lab, session_id: str, predicate: Callable[[dict[str, Any]], bool], timeout: float
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    snapshot: dict[str, Any] = {}
    while time.monotonic() < deadline:
        snapshot = lab.snapshot(session_id)
        if predicate(snapshot):
            return snapshot
        time.sleep(0.5)
    return snapshot


def _runner_gone(snapshot: dict[str, Any]) -> bool:
    return snapshot.get("runner_online") is False


def _start_held_session(lab_factory: Callable[..., Lab]) -> tuple[Lab, SessionDriver, Turn]:
    lab = lab_factory()
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn, _elicitation_id = driver.start_approval_turn()
    return lab, driver, turn


def _drop_runner(lab: Lab, session_id: str, report: ScenarioReport) -> None:
    lab.kill_runner()
    # The host is still up; only its runner process went away.
    dropped = _wait_status(lab, session_id, _runner_gone, timeout=30.0)
    report.check(
        "runner_dropped",
        _runner_gone(dropped),
        f"runner still attached: runner_online={dropped.get('runner_online')!r}",
    )


@pytest.mark.timeout(600)
def test_pending_approval_survives_runner_drop(lab_factory: Callable[..., Lab]) -> None:
    report = ScenarioReport("Approval pending when the runner drops", {})
    lab, driver, turn = _start_held_session(lab_factory)
    with contract.observe(lab, driver, report) as watcher:
        _drop_runner(lab, driver.session_id, report)
        # Outlast the re-park grace and the disconnect grace.
        time.sleep(_SETTLE_S)
        after = lab.snapshot(driver.session_id)
        report.check(
            "not_failed_while_waiting_on_person",
            after.get("status") != "failed",
            f"status={after.get('status')!r} error={after.get('error')!r}",
        )
        report.check(
            "approval_card_survives_grace",
            driver.pending_approval(turn) is not None,
            "the approval card was cleared while its runner was gone",
        )
        contract.check_no_failure(report, watcher, 0.0, float("inf"))
    report.require()


@pytest.mark.timeout(600)
def test_stopping_held_session_ends_it_cleanly(lab_factory: Callable[..., Lab]) -> None:
    report = ScenarioReport("Stopping a session held on a prompt", {})
    lab, driver, turn = _start_held_session(lab_factory)
    with contract.observe(lab, driver, report) as watcher:
        _drop_runner(lab, driver.session_id, report)
        time.sleep(_SETTLE_S)
        assert lab.client is not None
        response = lab.client.post(
            f"/v1/sessions/{driver.session_id}/events", json={"type": "stop_session"}
        )
        report.check("stop_accepted", response.status_code < 400, f"HTTP {response.status_code}")
        cleared = _wait_status(
            lab,
            driver.session_id,
            lambda _s: driver.pending_approval(turn) is None,
            timeout=60.0,
        )
        report.check(
            "approval_card_cleared",
            driver.pending_approval(turn) is None,
            f"card still pending: {cleared.get('pending_elicitations')!r}",
        )
        settled = _wait_status(
            lab,
            driver.session_id,
            lambda s: s.get("status") in ("idle", "failed"),
            timeout=60.0,
        )
        report.check(
            "stopped_session_settles_idle",
            settled.get("status") == "idle",
            f"status={settled.get('status')!r} error={settled.get('error')!r}",
        )
        contract.check_no_failure(report, watcher, 0.0, float("inf"))
    report.require()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Answering a held prompt does not resume its tool yet; the resume path is a later change"
    ),
)
@pytest.mark.timeout(600)
def test_approve_completes_tool_once(lab_factory: Callable[..., Lab]) -> None:
    report = ScenarioReport("Approve after the runner drops", {})
    lab, driver, turn = _start_held_session(lab_factory)
    _drop_runner(lab, driver.session_id, report)
    time.sleep(_SETTLE_S)
    prompt = driver.pending_approval(turn)
    prompt_id = str((prompt or {}).get("elicitation_id", ""))
    assert lab.client is not None
    response = lab.client.post(
        f"/v1/sessions/{driver.session_id}/elicitations/{prompt_id}/resolve",
        json={"action": "accept"},
    )
    report.check("answer_accepted", response.status_code < 400, f"HTTP {response.status_code}")
    try:
        driver.wait_done(turn, timeout=120.0)
        finished = turn.done.exists()
    except TimeoutError:
        finished = False
    report.check("approved_tool_completes_once", finished, "the approved tool call never ran")
    report.require()
