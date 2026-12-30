"""A turn parked on an approval prompt keeps its session when its runner drops.

The runner process is SIGKILLed while its host stays up, as a host restart does
to its runners. Until a person answers, the prompt must stay on its card, and the
session must not fail, be marked stuck, or notify anyone. Stopping the held
session must clear the card and leave the session idle rather than held.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import pytest

from omnigent.native.elicitation_reattach import PRE_RESOLVED_ELICITATION_TTL_S
from tests.e2e.resilience.lab.driver import SessionDriver, Turn
from tests.e2e.resilience.lab.lab import Lab, wait_for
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


def _start_held_session(
    lab_factory: Callable[..., Lab], *, resumed_calls: tuple[str, ...] = ()
) -> tuple[Lab, SessionDriver, Turn, str]:
    lab = lab_factory()
    driver = SessionDriver.create(lab, "claude")
    driver.round_trip()
    turn, elicitation_id = driver.start_approval_turn(resumed_calls=resumed_calls)
    return lab, driver, turn, elicitation_id


def _answer(driver: SessionDriver, elicitation_id: str, action: str) -> None:
    """Answer one prompt through the client link, as the card's Approve or Deny does."""
    assert driver.lab.client is not None
    response = driver.lab.client.post(
        f"/v1/sessions/{driver.session_id}/elicitations/{elicitation_id}/resolve",
        json={"action": action},
    )
    assert response.status_code < 400, f"HTTP {response.status_code}: {response.text}"


def _runs(driver: SessionDriver, turn: Turn) -> list[str]:
    """Tags of the calls that ran in the turn's workspace, in order."""
    ran = driver.lab.workspace / f"ran-{turn.marker}.txt"
    if not ran.exists():
        return []
    return [line.strip() for line in ran.read_text().splitlines() if line.strip()]


def _prompts_other_than(driver: SessionDriver, turn: Turn, known_id: str) -> list[str]:
    """Ids of pending prompts for *turn* other than *known_id*, read from the server."""
    snapshot = driver.lab.snapshot(driver.session_id)
    ids = []
    for pending in snapshot.get("pending_elicitations") or []:
        if turn.marker in json.dumps(pending.get("params", {})):
            pending_id = str(pending.get("elicitation_id", ""))
            if pending_id != known_id:
                ids.append(pending_id)
    return ids


def _watch_until_done(
    driver: SessionDriver, turn: Turn, known_id: str, timeout: float
) -> list[str]:
    """Wait for the turn to finish, collecting every prompt that shows up besides *known_id*."""
    seen: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        seen.extend(i for i in _prompts_other_than(driver, turn, known_id) if i not in seen)
        try:
            driver.wait_done(turn, timeout=1.0)
            return seen
        except TimeoutError:
            continue
    return seen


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
    lab, driver, turn, _prompt_id = _start_held_session(lab_factory)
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
    lab, driver, turn, _prompt_id = _start_held_session(lab_factory)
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


@pytest.mark.timeout(900)
def test_approve_completes_tool_once(lab_factory: Callable[..., Lab]) -> None:
    report = ScenarioReport("Approve after the runner drops", {})
    lab, driver, turn, prompt_id = _start_held_session(lab_factory, resumed_calls=("first",))
    _drop_runner(lab, driver.session_id, report)
    time.sleep(_SETTLE_S)
    _answer(driver, prompt_id, "accept")
    extra_cards = _watch_until_done(driver, turn, prompt_id, timeout=240.0)
    report.check(
        "approved_turn_completes",
        driver.count_text(turn.reply, role="assistant") > 0,
        "the turn never finished after the approval",
    )
    report.check(
        "approved_tool_runs_once",
        _runs(driver, turn) == ["first"],
        f"tool runs: {_runs(driver, turn)!r}",
    )
    report.check(
        "no_second_approval_card",
        not extra_cards,
        f"prompts shown after the approval: {extra_cards!r}",
    )
    report.require()


@pytest.mark.timeout(900)
def test_different_call_after_approve_still_prompts(lab_factory: Callable[..., Lab]) -> None:
    report = ScenarioReport("A different call after Approve", {})
    lab, driver, turn, prompt_id = _start_held_session(
        lab_factory, resumed_calls=("first", "other")
    )
    _drop_runner(lab, driver.session_id, report)
    time.sleep(_SETTLE_S)
    _answer(driver, prompt_id, "accept")
    new_prompts = wait_for(
        lambda: _prompts_other_than(driver, turn, prompt_id) or None,
        timeout=240.0,
        what="a prompt for the different call",
    )
    report.check(
        "different_call_prompts",
        bool(new_prompts),
        "the different call ran without a prompt",
    )
    report.check(
        "only_approved_call_ran",
        _runs(driver, turn) == ["first"],
        f"tool runs before the second answer: {_runs(driver, turn)!r}",
    )
    _answer(driver, new_prompts[0], "accept")
    driver.wait_done(turn, timeout=240.0)
    report.check(
        "both_calls_ran_once",
        _runs(driver, turn) == ["first", "other"],
        f"tool runs: {_runs(driver, turn)!r}",
    )
    report.require()


@pytest.mark.timeout(900)
def test_deny_after_drop_refuses_the_call(lab_factory: Callable[..., Lab]) -> None:
    report = ScenarioReport("Deny after the runner drops", {})
    lab, driver, turn, prompt_id = _start_held_session(lab_factory, resumed_calls=("first",))
    _drop_runner(lab, driver.session_id, report)
    time.sleep(_SETTLE_S)
    _answer(driver, prompt_id, "decline")
    extra_cards = _watch_until_done(driver, turn, prompt_id, timeout=240.0)
    report.check(
        "denied_turn_completes",
        driver.count_text(turn.reply, role="assistant") > 0,
        "the worker did not continue after the denial",
    )
    report.check(
        "denied_tool_never_runs",
        _runs(driver, turn) == [],
        f"tool runs: {_runs(driver, turn)!r}",
    )
    report.check(
        "no_second_approval_card",
        not extra_cards,
        f"prompts shown after the denial: {extra_cards!r}",
    )
    report.require()


@pytest.mark.timeout(1500)
def test_approve_after_tombstone_ttl_still_works(lab_factory: Callable[..., Lab]) -> None:
    report = ScenarioReport("Approve after a long hold", {})
    lab, driver, turn, prompt_id = _start_held_session(lab_factory, resumed_calls=("first",))
    _drop_runner(lab, driver.session_id, report)
    # Longer than the pre-resolution tombstone lives; the answer must not depend on it.
    time.sleep(PRE_RESOLVED_ELICITATION_TTL_S + 30.0)
    after = lab.snapshot(driver.session_id)
    report.check(
        "held_past_tombstone_ttl",
        after.get("status") != "failed",
        f"status={after.get('status')!r} error={after.get('error')!r}",
    )
    _answer(driver, prompt_id, "accept")
    extra_cards = _watch_until_done(driver, turn, prompt_id, timeout=240.0)
    report.check(
        "approved_tool_runs_once",
        _runs(driver, turn) == ["first"],
        f"tool runs: {_runs(driver, turn)!r}",
    )
    report.check(
        "no_second_approval_card",
        not extra_cards,
        f"prompts shown after the approval: {extra_cards!r}",
    )
    report.require()
