"""A ticket's worker runs no looser than the session that asked for its work."""

from __future__ import annotations

import pytest

from omnigent.factory.role_launch import launch_args_within, permission_mode_rank
from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS

_CLAUDE = PERMISSION_LAUNCH_ARGS["claude-native"]
_CODEX = PERMISSION_LAUNCH_ARGS["codex-native"]


@pytest.mark.parametrize(
    ("harness", "args", "ceiling", "expected"),
    [
        # An Ask chat's work runs in ask, not the role's automatic default.
        ("claude-native", _CLAUDE["auto"], "default", _CLAUDE["default"]),
        ("codex-native", _CODEX["approve-for-me"], "default", _CODEX["ask-for-approval"]),
        # Across harnesses, by what the mode means.
        ("claude-native", _CLAUDE["auto"], "ask-for-approval", _CLAUDE["default"]),
        ("codex-native", _CODEX["approve-for-me"], "plan", _CODEX["read-only"]),
        ("claude-native", _CLAUDE["auto"], "acceptEdits", _CLAUDE["acceptEdits"]),
        # A stricter role mode is kept, and an automatic chat changes nothing.
        ("claude-native", _CLAUDE["plan"], "default", _CLAUDE["plan"]),
        ("claude-native", _CLAUDE["auto"], "auto", _CLAUDE["auto"]),
        ("codex-native", _CODEX["approve-for-me"], "approve-for-me", _CODEX["approve-for-me"]),
        # Args that name no role mode never stay as they are.
        ("claude-native", None, "default", _CLAUDE["default"]),
        ("codex-native", [], "default", _CODEX["ask-for-approval"]),
        ("claude-native", None, "auto", _CLAUDE["default"]),
        # Other harnesses' automatic modes are held to the ceiling too.
        (
            "cursor-native",
            PERMISSION_LAUNCH_ARGS["cursor-native"]["auto-review"],
            "default",
            PERMISSION_LAUNCH_ARGS["cursor-native"]["default"],
        ),
        (
            "devin-native",
            PERMISSION_LAUNCH_ARGS["devin-native"]["smart"],
            "default",
            PERMISSION_LAUNCH_ARGS["devin-native"]["normal"],
        ),
        (
            "genie",
            PERMISSION_LAUNCH_ARGS["genie"]["approve-for-me"],
            "default",
            PERMISSION_LAUNCH_ARGS["genie"]["ask-for-approval"],
        ),
    ],
)
def test_a_worker_runs_no_looser_than_the_session_that_asked(
    harness: str, args: list[str] | None, ceiling: str, expected: list[str]
) -> None:
    assert launch_args_within(harness, args, ceiling) == expected


def test_an_unknown_mode_counts_as_one_that_asks() -> None:
    assert permission_mode_rank("something-new") == permission_mode_rank("default")
    assert permission_mode_rank(None) == permission_mode_rank("default")


def test_a_harness_without_role_modes_keeps_its_args() -> None:
    assert launch_args_within("pi-native", ["--x"], "default") == ["--x"]
