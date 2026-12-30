"""One-shot verdicts for a call answered while its runner was gone."""

from __future__ import annotations

import pytest

from omnigent.server import held_approval_grants as grants


@pytest.fixture(autouse=True)
def _fresh_grants() -> None:
    grants.reset_held_approvals_for_tests()


def _behavior(session_id: str, tool_name: str, tool_input: object) -> str | None:
    verdict = grants.consume_held_approval(session_id, tool_name, tool_input)
    return None if verdict is None else verdict.behavior


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1_000.0]
    monkeypatch.setattr(grants, "held_approval_clock", lambda: now[0])
    return now


def test_identical_call_in_same_session_matches_once() -> None:
    grants.record_held_approval("conv_a", "Bash", {"command": "touch x"}, "allow")

    assert _behavior("conv_a", "Bash", {"command": "touch x"}) == "allow"
    assert _behavior("conv_a", "Bash", {"command": "touch x"}) is None


def test_argument_key_order_does_not_change_identity() -> None:
    grants.record_held_approval("conv_a", "Edit", {"file": "a", "text": "b"}, "allow")

    assert _behavior("conv_a", "Edit", {"text": "b", "file": "a"}) == "allow"


def test_different_arguments_do_not_match() -> None:
    grants.record_held_approval("conv_a", "Bash", {"command": "touch x"}, "allow")

    assert _behavior("conv_a", "Bash", {"command": "touch y"}) is None
    assert _behavior("conv_a", "Bash", {"command": "touch x", "n": 1}) is None
    # The original call still holds its verdict after a near miss.
    assert _behavior("conv_a", "Bash", {"command": "touch x"}) == "allow"


def test_different_tool_does_not_match() -> None:
    grants.record_held_approval("conv_a", "Bash", {"command": "touch x"}, "allow")

    assert _behavior("conv_a", "Write", {"command": "touch x"}) is None


def test_other_session_does_not_match() -> None:
    grants.record_held_approval("conv_a", "Bash", {"command": "touch x"}, "allow")

    assert _behavior("conv_b", "Bash", {"command": "touch x"}) is None
    assert _behavior("conv_a", "Bash", {"command": "touch x"}) == "allow"


def test_denial_is_consumed_like_an_approval() -> None:
    grants.record_held_approval("conv_a", "Bash", {"command": "rm x"}, "deny")

    assert _behavior("conv_a", "Bash", {"command": "rm x"}) == "deny"
    assert _behavior("conv_a", "Bash", {"command": "rm x"}) is None


def test_verdict_expires_after_one_hour(clock: list[float]) -> None:
    grants.record_held_approval("conv_a", "Bash", {"command": "touch x"}, "allow")

    clock[0] += grants.HELD_APPROVAL_TTL_S + 1
    assert _behavior("conv_a", "Bash", {"command": "touch x"}) is None


def test_verdict_is_live_just_before_expiry(clock: list[float]) -> None:
    grants.record_held_approval("conv_a", "Bash", {"command": "touch x"}, "allow")

    clock[0] += grants.HELD_APPROVAL_TTL_S - 1
    assert _behavior("conv_a", "Bash", {"command": "touch x"}) == "allow"


def test_non_object_arguments_count_as_none() -> None:
    grants.record_held_approval("conv_a", "TodoWrite", None, "allow")

    assert _behavior("conv_a", "TodoWrite", {}) == "allow"


def test_denial_carries_the_reason_given() -> None:
    grants.record_held_approval(
        "conv_a", "Bash", {"command": "rm x"}, "deny", message="Not that dir"
    )
    verdict = grants.consume_held_approval("conv_a", "Bash", {"command": "rm x"})
    assert verdict is not None
    assert (verdict.behavior, verdict.message) == ("deny", "Not that dir")


def test_discarded_verdict_is_not_consumed() -> None:
    grants.record_held_approval("conv_a", "Bash", {"command": "touch x"}, "allow")
    grants.discard_held_approval("conv_a", "Bash", {"command": "touch x"})
    assert _behavior("conv_a", "Bash", {"command": "touch x"}) is None
