"""A harness switch remembers the model, effort and mode a session left; safe modes come back."""

from __future__ import annotations

import json

import pytest

from omnigent.entities import Agent, Conversation
from omnigent.server.routes.sessions.routes_harness_switch import (
    HARNESS_SETTINGS_LABEL_PREFIX,
    _carried_launch_args,
    _settings_left_behind,
    _settings_to_restore,
    _stale_settings_memory,
)
from omnigent.stores.conversation_store import RestoredHarnessSettings

_LAUNCH_MEMORY = "omnigent.claude_native.launch_permission_mode"


def _agent(name: str) -> Agent:
    return Agent(id=f"ag_{name}", created_at=1, name=name, bundle_location=f"builtin://{name}")


_CLAUDE = _agent("claude-native-ui")
_CODEX = _agent("codex-native-ui")


def _conv(
    args: list[str] | None,
    labels: dict[str, str] | None = None,
    *,
    model: str | None = "claude-opus-4-8",
    effort: str | None = "medium",
) -> Conversation:
    return Conversation(
        id="conv_switch",
        created_at=1,
        updated_at=2,
        root_conversation_id="conv_switch",
        agent_id=_CLAUDE.id,
        labels=labels or {},
        model_override=model,
        reasoning_effort=effort,
        terminal_launch_args=args,
    )


def _round_trip(
    left: Conversation, previous: Agent, target: Agent
) -> RestoredHarnessSettings | None:
    """Leave *previous*, then come back to it from *target*."""
    remembered = _settings_left_behind(left, previous)
    back = _conv(None, remembered, model=None, effort=None)
    return _settings_to_restore(back, previous, keep_model_settings=False)


@pytest.mark.parametrize(
    ("args", "labels", "restored_args"),
    [
        (["--permission-mode", "auto"], {}, ["--permission-mode", "auto"]),
        (["--permission-mode", "plan"], {}, ["--permission-mode", "plan"]),
        (["--permission-mode", "acceptEdits"], {}, ["--permission-mode", "acceptEdits"]),
        # The owner turned Auto off live, so the next launch would run in default.
        (["--permission-mode", "auto"], {_LAUNCH_MEMORY: ""}, ["--permission-mode", "default"]),
        # Approval-skipping modes need the owner's grant again after a switch.
        (["--permission-mode", "bypassPermissions"], {_LAUNCH_MEMORY: "bypassPermissions"}, None),
        (["--dangerously-skip-permissions"], {_LAUNCH_MEMORY: "bypassPermissions"}, None),
        (["--permission-mode", "dontAsk"], {_LAUNCH_MEMORY: "dontAsk"}, None),
        (None, {}, None),
    ],
)
def test_claude_code_gets_back_its_model_effort_and_a_safe_mode(
    args: list[str] | None, labels: dict[str, str], restored_args: list[str] | None
) -> None:
    restored = _round_trip(_conv(args, labels), _CLAUDE, _CODEX)

    assert restored == RestoredHarnessSettings(
        model_override="claude-opus-4-8",
        reasoning_effort="medium",
        terminal_launch_args=restored_args,
    )


@pytest.mark.parametrize(
    ("mode_args", "restored_args"),
    [
        (
            ["--sandbox", "read-only", "--ask-for-approval", "on-request"],
            ["--sandbox", "read-only", "--ask-for-approval", "on-request"],
        ),
        (["--sandbox", "danger-full-access", "--ask-for-approval", "never"], None),
    ],
)
def test_codex_gets_back_only_an_approval_asking_mode(
    mode_args: list[str], restored_args: list[str] | None
) -> None:
    restored = _round_trip(_conv(mode_args, model="gpt-5.5", effort="high"), _CODEX, _CLAUDE)

    assert restored == RestoredHarnessSettings(
        model_override="gpt-5.5", reasoning_effort="high", terminal_launch_args=restored_args
    )


def test_a_first_visit_or_unreadable_memory_starts_on_the_harness_defaults() -> None:
    key = f"{HARNESS_SETTINGS_LABEL_PREFIX}{_CLAUDE.name}"

    assert _settings_to_restore(_conv(None), _CLAUDE, keep_model_settings=False) is None
    assert (
        _settings_to_restore(_conv(None, {key: "not json"}), _CLAUDE, keep_model_settings=False)
        is None
    )
    assert (
        _settings_to_restore(_conv(None, {key: "[1]"}), _CLAUDE, keep_model_settings=False) is None
    )


def test_a_tampered_mode_is_never_restored() -> None:
    key = f"{HARNESS_SETTINGS_LABEL_PREFIX}{_CLAUDE.name}"
    labels = {key: json.dumps({"permission_mode": "bypassPermissions"})}

    assert _settings_to_restore(_conv(None, labels), _CLAUDE, keep_model_settings=False) is None


def test_a_same_provider_switch_keeps_the_current_model_and_effort() -> None:
    remembered = _settings_left_behind(_conv(["--permission-mode", "auto"]), _CLAUDE)

    restored = _settings_to_restore(
        _conv(None, remembered, model="claude-sonnet-5", effort="low"),
        _CLAUDE,
        keep_model_settings=True,
    )

    assert restored == RestoredHarnessSettings(terminal_launch_args=["--permission-mode", "auto"])


def test_nothing_to_remember_writes_no_label() -> None:
    assert _settings_left_behind(_conv(None, model=None, effort=None), _CLAUDE) == {}
    assert _settings_left_behind(_conv(["--permission-mode", "auto"]), None) == {}


def test_clearing_everything_drops_the_older_memory() -> None:
    nothing = _settings_left_behind(_conv(None, model=None, effort=None), _CLAUDE)

    assert _stale_settings_memory(_CLAUDE, nothing) == {
        f"{HARNESS_SETTINGS_LABEL_PREFIX}{_CLAUDE.name}"
    }
    kept = _settings_left_behind(_conv(["--permission-mode", "auto"]), _CLAUDE)
    assert _stale_settings_memory(_CLAUDE, kept) == frozenset()
    assert _stale_settings_memory(None, {}) == frozenset()


@pytest.mark.parametrize(
    ("args", "carried"),
    [
        (
            ["--permission-mode", "auto"],
            [
                "--sandbox",
                "workspace-write",
                "--ask-for-approval",
                "on-request",
                "-c",
                'approvals_reviewer="auto_review"',
            ],
        ),
        (["--permission-mode", "default"], None),
        (["--permission-mode", "plan"], None),
        (["--permission-mode", "bypassPermissions"], None),
        (["--permission-mode", "acceptEdits"], None),
    ],
    ids=["auto", "manual", "read-only", "skips-approval", "no-codex-equivalent"],
)
def test_a_first_switch_to_codex_keeps_the_kind_of_mode_the_chat_ran_in(
    args: list[str], carried: list[str] | None
) -> None:
    assert _carried_launch_args(_conv(args), _CLAUDE, _CODEX) == carried


def test_a_first_switch_back_to_claude_code_keeps_codex_approve_for_me_automatic() -> None:
    approve_for_me = [
        "--sandbox",
        "workspace-write",
        "--ask-for-approval",
        "on-request",
        "-c",
        'approvals_reviewer="auto_review"',
    ]

    assert _carried_launch_args(_conv(approve_for_me), _CODEX, _CLAUDE) == [
        "--permission-mode",
        "auto",
    ]
    assert _carried_launch_args(_conv(None), None, _CODEX) is None
