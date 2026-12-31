"""An agent's sessions start on the host's strongest model at Medium effort.

Omni, a person's agents, their task workers and automation runs all belong to an
agent's project. The first time such a session launches on a host, it's pinned
to the strongest model that host's harness lists, chosen from the list, and to
Medium effort. Sessions outside an agent's project, and anything a person
already picked, are left alone.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.host.frames import (
    HOST_CAPABILITIES,
    HostHelloFrame,
    HostLaunchRunnerFrame,
    HostListWorktreesFrame,
    HostModelOptionsFrame,
    HostStatFrame,
    decode_host_frame,
)
from omnigent.omni_agents import launch_defaults
from omnigent.omni_agents.launch_defaults import (
    BUDGET_MOVED_FROM_LABEL_KEY,
    BUDGET_MOVED_MODEL_LABEL_KEY,
    DEFAULT_AGENT_EFFORT,
    DEFAULTS_APPLIED,
    DEFAULTS_APPLIED_LABEL_KEY,
    DEFAULTS_DEFAULT_PICKED,
    apply_agent_launch_defaults,
    default_model,
    move_legacy_auto_pick,
    move_sessions_off_budget_exhausted_models,
    pick_default_model,
    register_project_reader,
    resolve_launch_defaults,
    strongest_model,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore
from tests.server.routes.test_factory_identity_routes import _NoSocket
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    NATIVE_AGENT_ID,
    client_for,
)
from tests.server.test_factory_ticket_workers import _board, _caller, _settled

MALLORY = "mallory@example.com"

# What a Claude Code host lists when its own default is the lighter model.
CLAUDE_ROWS = [
    {"id": "haiku", "model": "claude-haiku-4-5", "displayName": "Haiku 4.5", "isDefault": True},
    {"id": "sonnet", "model": "claude-sonnet-4-6", "displayName": "Sonnet 4.6"},
    {"id": "opus", "model": "claude-opus-5-5", "displayName": "Opus 5.5"},
]

# What a host lists when the organization's managed picker names its models
# outright: its default Opus, and a newer Opus it hasn't made a default.
MANAGED_ROWS = [
    {"id": "gw.claude-opus-5-5", "model": "gw.claude-opus-5-5", "isDefault": True},
    {"id": "gw.claude-sonnet-5-5", "model": "gw.claude-sonnet-5-5"},
    {"id": "gw.claude-opus-5-6", "model": "gw.claude-opus-5-6"},
    {"id": "gw.claude-sonnet-5-6", "model": "gw.claude-sonnet-5-6"},
]
NEWER_OPUS, DEFAULT_OPUS = "gw.claude-opus-5-6", "gw.claude-opus-5-5"
# Where a budget stop on the default goes: the listed Sonnet, not the newer Opus nothing
# names a default, which may bill to a separate budget.
STANDARD_FALLBACK = "gw.claude-sonnet-5-5"


class TestPickDefaultModel:
    def test_claude_takes_the_default_it_names_over_a_newer_listed_model(self) -> None:
        assert pick_default_model("claude-native", MANAGED_ROWS) == DEFAULT_OPUS

    def test_claude_takes_the_strongest_family_alias(self) -> None:
        newer = {"id": "claude-opus-5-6", "model": "claude-opus-5-6"}
        assert pick_default_model("claude-native", [*CLAUDE_ROWS, newer]) == "opus"

    def test_claude_with_nothing_named_a_default_stays_on_its_own_default(self) -> None:
        assert pick_default_model("claude-native", MANAGED_ROWS[1:]) is None

    def test_a_lightweight_named_default_gives_way_to_a_full_model(self) -> None:
        rows = [
            {"id": "gw.claude-haiku-4-5", "model": "gw.claude-haiku-4-5", "isDefault": True},
            {"id": "gw.claude-sonnet-5-5", "model": "gw.claude-sonnet-5-5"},
            {"id": DEFAULT_OPUS, "model": DEFAULT_OPUS},
        ]
        assert pick_default_model("claude-native", rows) == DEFAULT_OPUS

    def test_a_lightweight_default_stays_when_nothing_full_has_budget_left(self) -> None:
        skip = frozenset({"claude-opus-5-5", "claude-sonnet-4-6"})
        assert pick_default_model("claude-native", CLAUDE_ROWS, skip=skip) == "haiku"

    def test_a_lightweight_default_gives_way_to_a_full_model_with_budget_left(self) -> None:
        rows = [
            {"id": "gw.claude-haiku-4-5", "model": "gw.claude-haiku-4-5", "isDefault": True},
            {"id": NEWER_OPUS, "model": NEWER_OPUS},
            {"id": DEFAULT_OPUS, "model": DEFAULT_OPUS},
        ]
        skip = frozenset({NEWER_OPUS})
        assert pick_default_model("claude-native", rows, skip=skip) == DEFAULT_OPUS

    def test_a_lightweight_default_never_reaches_a_newer_version_nothing_names(self) -> None:
        rows = [
            {"id": "gw.claude-haiku-4-5", "model": "gw.claude-haiku-4-5", "isDefault": True},
            {"id": NEWER_OPUS, "model": NEWER_OPUS},
            {"id": DEFAULT_OPUS, "model": DEFAULT_OPUS},
        ]
        assert pick_default_model("claude-native", rows) == DEFAULT_OPUS

    def test_a_lightweight_default_with_only_a_newer_full_model_takes_it(self) -> None:
        rows = [
            {"id": "haiku", "model": "claude-haiku-4-5", "isDefault": True},
            {"id": NEWER_OPUS, "model": NEWER_OPUS},
        ]
        assert pick_default_model("claude-native", rows) == NEWER_OPUS

    def test_other_harnesses_still_take_the_newest(self) -> None:
        rows = [
            {"id": "gpt-5.4", "model": "gpt-5.4", "isDefault": True},
            {"id": "gpt-5.5", "model": "gpt-5.5"},
        ]
        assert pick_default_model("codex-native", rows) == "gpt-5.5"


class TestBudgetExhaustedSkip:
    @pytest.fixture(autouse=True)
    def _forget(self) -> Any:
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()
        yield
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()

    def test_an_exhausted_newer_model_changes_nothing(self) -> None:
        skip = frozenset({NEWER_OPUS})
        assert pick_default_model("claude-native", MANAGED_ROWS, skip=skip) == DEFAULT_OPUS

    def test_an_exhausted_default_gives_way_to_a_listed_version_not_a_newer_one(self) -> None:
        # The newer Opus nothing names a default may bill to a separate budget.
        skip = frozenset({DEFAULT_OPUS})
        assert pick_default_model("claude-native", MANAGED_ROWS, skip=skip) == STANDARD_FALLBACK

    def test_with_only_newer_versions_left_a_budget_stop_picks_nothing(self) -> None:
        skip = frozenset({DEFAULT_OPUS, STANDARD_FALLBACK})
        assert pick_default_model("claude-native", MANAGED_ROWS, skip=skip) is None

    def test_a_row_without_a_version_leaves_the_listed_versions_eligible(self) -> None:
        # An unnumbered id can't be told older or newer, so it doesn't mark Sonnet 5.5 opt-in.
        rows = [
            *MANAGED_ROWS,
            {"id": "gw.claude-sonnet-latest", "model": "gw.claude-sonnet-latest"},
        ]
        skip = frozenset({DEFAULT_OPUS})
        assert pick_default_model("claude-native", rows, skip=skip) == STANDARD_FALLBACK

    def test_a_family_alias_is_skipped_by_the_model_it_runs(self) -> None:
        skip = frozenset({"claude-opus-5-5"})
        assert pick_default_model("claude-native", CLAUDE_ROWS, skip=skip) == "sonnet"

    def test_nothing_named_a_default_still_stays_on_the_harness_default(self) -> None:
        skip = frozenset({"gw.claude-sonnet-5-6"})
        assert pick_default_model("claude-native", MANAGED_ROWS[1:], skip=skip) is None

    async def test_new_sessions_on_that_host_skip_it_until_it_expires(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = [1000.0]
        monkeypatch.setattr(launch_defaults.time, "monotonic", lambda: now[0])

        async def rows(_harness: str) -> list[dict[str, Any]]:
            return MANAGED_ROWS

        launch_defaults.note_budget_exhausted("host-a", "claude-native", DEFAULT_OPUS.upper())
        assert await default_model("claude-native", rows, host_id="host-a") == STANDARD_FALLBACK
        # Another host has its own budgets.
        assert await default_model("claude-native", rows, host_id="host-b") == DEFAULT_OPUS
        now[0] += launch_defaults.BUDGET_EXHAUSTED_SKIP_S + 1
        assert await default_model("claude-native", rows, host_id="host-a") == DEFAULT_OPUS


class TestUnresponsiveSkip:
    @pytest.fixture(autouse=True)
    def _forget(self) -> Any:
        launch_defaults._unresponsive.clear()
        yield
        launch_defaults._unresponsive.clear()

    async def test_default_model_skips_a_model_that_never_answered_on_that_host(self) -> None:
        async def rows(_harness: str) -> list[dict[str, Any]]:
            return MANAGED_ROWS

        launch_defaults.note_model_unresponsive("host-a", "claude-native", DEFAULT_OPUS.upper())
        assert await default_model("claude-native", rows, host_id="host-a") == STANDARD_FALLBACK
        # Another host has its own record of the model.
        assert await default_model("claude-native", rows, host_id="host-b") == DEFAULT_OPUS

    async def test_the_skip_expires_after_thirty_minutes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = [1000.0]
        monkeypatch.setattr(launch_defaults.time, "monotonic", lambda: now[0])

        async def rows(_harness: str) -> list[dict[str, Any]]:
            return MANAGED_ROWS

        assert launch_defaults.UNRESPONSIVE_SKIP_S == 30 * 60
        launch_defaults.note_model_unresponsive("host-a", "claude-native", DEFAULT_OPUS)
        now[0] += launch_defaults.UNRESPONSIVE_SKIP_S - 1
        assert await default_model("claude-native", rows, host_id="host-a") == STANDARD_FALLBACK
        now[0] += 2
        assert await default_model("claude-native", rows, host_id="host-a") == DEFAULT_OPUS

    async def test_an_unresponsive_model_is_skipped_by_the_pick_it_runs_as(self) -> None:
        async def rows(_harness: str) -> list[dict[str, Any]]:
            return CLAUDE_ROWS

        launch_defaults.note_model_unresponsive("host-a", "claude-native", "claude-opus-5-5")
        assert await default_model("claude-native", rows, host_id="host-a") == "sonnet"

    def test_nothing_is_recorded_without_a_host_harness_or_model(self) -> None:
        launch_defaults.note_model_unresponsive(None, "claude-native", DEFAULT_OPUS)
        launch_defaults.note_model_unresponsive("host-a", None, DEFAULT_OPUS)
        launch_defaults.note_model_unresponsive("host-a", "claude-native", None)
        assert launch_defaults._unresponsive == {}


class TestStrongestModel:
    def test_the_strongest_family_beats_the_harness_default(self) -> None:
        assert strongest_model(CLAUDE_ROWS) == "opus"

    def test_without_opus_a_full_model_still_beats_the_default_haiku(self) -> None:
        # Claude Code runs no Auto mode on Haiku, so a fuller model must win.
        assert strongest_model([CLAUDE_ROWS[0], CLAUDE_ROWS[1]]) == "sonnet"

    def test_a_newer_model_wins_without_naming_it(self) -> None:
        rows = [
            {"id": "claude-opus-5-5", "model": "claude-opus-5-5"},
            {"id": "claude-opus-5-6", "model": "claude-opus-5-6"},
            {"id": "claude-sonnet-5-6", "model": "claude-sonnet-5-6"},
        ]
        assert strongest_model(rows) == "claude-opus-5-6"

    def test_codex_takes_the_newest_full_model_over_a_newer_mini(self) -> None:
        rows = [
            {"id": "gpt-5.4", "model": "gpt-5.4", "isDefault": True},
            {"id": "gpt-5.5", "model": "gpt-5.5"},
            {"id": "gpt-5.6-mini", "model": "gpt-5.6-mini"},
        ]
        assert strongest_model(rows) == "gpt-5.5"

    def test_date_stamps_dont_count_as_versions(self) -> None:
        rows = [
            {"id": "claude-opus-4-5-20251101", "model": "claude-opus-4-5-20251101"},
            {"id": "claude-opus-5-5", "model": "claude-opus-5-5"},
        ]
        assert strongest_model(rows) == "claude-opus-5-5"

    def test_opt_in_fable_only_when_its_all_there_is(self) -> None:
        fable = {"id": "fable", "model": "claude-fable-5-2"}
        assert strongest_model([fable, *CLAUDE_ROWS]) == "opus"
        assert strongest_model([fable]) == "fable"

    def test_a_concrete_row_beats_its_aliases(self) -> None:
        rows = [
            {"id": "default", "model": "claude-opus-5-5"},
            {"id": "opus[1m]", "model": "claude-opus-5-5"},
            {"id": "opus", "model": "claude-opus-5-5"},
        ]
        assert strongest_model(rows) == "opus"

    def test_no_usable_rows(self) -> None:
        assert strongest_model([]) is None
        assert strongest_model([{"model": "no-id"}, "junk", {"id": ""}]) is None


class _Conv:
    def __init__(self, **fields: Any) -> None:
        self.id = "conv"
        self.project_id = "agent"
        self.parent_conversation_id = None
        self.host_id = "host"
        self.model_override = None
        self.reasoning_effort = None
        self.labels: dict[str, str] = {}
        self.__dict__.update(fields)


class _Store:
    """One session, and every write the defaults make to it."""

    def __init__(self, conv: _Conv) -> None:
        self.conv = conv
        self.updates: list[dict[str, Any]] = []

    def get_conversation(self, conversation_id: str) -> _Conv:
        return self.conv

    def update_conversation_with_changes(
        self, conversation_id: str, label_updates: dict[str, str] | None = None, **fields: Any
    ) -> None:
        self.updates.append(fields)
        self.conv.__dict__.update(fields)
        self.conv.labels.update(label_updates or {})

    def set_labels(self, conversation_id: str, updates: dict[str, str]) -> None:
        self.conv.labels.update(updates)


class _Project:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config


@pytest.fixture
def agent_projects() -> Any:
    projects = {"agent": _Project({"omni_agent": {"v": 1}}), "plain": _Project({})}
    register_project_reader(projects.get)
    yield projects
    register_project_reader(None)


async def _rows(_harness: str) -> list[dict[str, Any]]:
    return CLAUDE_ROWS


# A gateway host whose own Claude config defaults to Haiku: it lists Haiku as its
# default, a Sonnet, its organization's default Opus and a newer Opus.
LIGHTWEIGHT_DEFAULT_HOST_ROWS = [
    {
        "id": "gw.claude-haiku-4-5",
        "model": "gw.claude-haiku-4-5",
        "displayName": "Haiku 4.5",
        "isDefault": True,
    },
    {"id": "gw.claude-sonnet-4-6", "model": "gw.claude-sonnet-4-6", "displayName": "Sonnet 4.6"},
    {"id": DEFAULT_OPUS, "model": DEFAULT_OPUS, "displayName": "Opus 5.5"},
    {"id": NEWER_OPUS, "model": NEWER_OPUS, "displayName": "Opus 5.6"},
]


async def _host_with_a_lightweight_default(_harness: str) -> list[dict[str, Any]]:
    return LIGHTWEIGHT_DEFAULT_HOST_ROWS


async def _apply(store: _Store, rows: Any = _rows, **kwargs: Any) -> None:
    await apply_agent_launch_defaults(store.conv, store, "claude-native", rows, **kwargs)  # type: ignore[arg-type]


@pytest.mark.usefixtures("agent_projects")
class TestApplyDefaults:
    async def test_fills_the_model_and_effort_nobody_picked(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        assert store.updates == [{"reasoning_effort": "medium", "model_override": "opus"}]
        assert DEFAULTS_APPLIED_LABEL_KEY in store.conv.labels

    async def test_keeps_what_a_person_picked(self) -> None:
        store = _Store(_Conv(model_override="haiku"))
        await _apply(store)
        assert store.updates == [{"reasoning_effort": "medium"}]

    async def test_a_session_marked_but_left_without_a_model_is_pinned_again(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        store.conv.model_override = store.conv.reasoning_effort = None
        await _apply(store)
        assert (store.conv.model_override, store.conv.reasoning_effort) == ("opus", "medium")

    async def test_a_persons_default_pick_survives_relaunches(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        store.conv.model_override = None
        store.conv.labels[DEFAULTS_APPLIED_LABEL_KEY] = DEFAULTS_DEFAULT_PICKED
        await _apply(store)
        assert store.conv.model_override is None

    async def test_a_switch_whose_host_cant_list_models_yet_leaves_no_applied_pin(self) -> None:
        # The new harness's host lists nothing in time, so nothing is pinned;
        # the next launch must still pin the strongest model, not skip.
        async def cold(_harness: str) -> list[dict[str, Any]]:
            raise TimeoutError

        store = _Store(_Conv())
        await _apply(store)
        store.conv.model_override = store.conv.reasoning_effort = None
        await _apply(store, cold, after_harness_switch=True)
        assert store.conv.model_override is None
        await _apply(store, _host_with_a_lightweight_default)
        assert store.conv.model_override == DEFAULT_OPUS
        assert store.conv.labels[DEFAULTS_APPLIED_LABEL_KEY] == DEFAULTS_APPLIED

    async def test_a_new_agents_chat_on_a_host_that_defaults_to_haiku_starts_on_opus(
        self,
    ) -> None:
        store = _Store(_Conv())
        await _apply(store, _host_with_a_lightweight_default)
        assert (store.conv.model_override, store.conv.reasoning_effort) == (
            DEFAULT_OPUS,
            "medium",
        )
        assert store.conv.labels[DEFAULTS_APPLIED_LABEL_KEY] == DEFAULTS_APPLIED

    async def test_never_marked_without_a_model(self) -> None:
        async def empty(_harness: str) -> list[dict[str, Any]]:
            return []

        store = _Store(_Conv())
        await _apply(store, empty)
        assert store.conv.model_override is None
        assert DEFAULTS_APPLIED_LABEL_KEY not in store.conv.labels

    async def test_a_pick_made_while_the_host_listed_models_wins(self) -> None:
        store = _Store(_Conv())

        async def slow(_harness: str) -> list[dict[str, Any]]:
            store.conv.model_override = "haiku"
            return CLAUDE_ROWS

        await _apply(store, slow)
        assert store.conv.model_override == "haiku"

    async def test_leaves_sessions_outside_an_agent_alone(self) -> None:
        for conv in (
            _Conv(project_id="plain"),
            _Conv(project_id=None),
            _Conv(parent_conversation_id="p"),
        ):
            store = _Store(conv)
            await _apply(store)
            assert store.updates == []

    async def test_a_host_that_cant_list_models_yet_is_asked_again(self) -> None:
        async def cold(_harness: str) -> list[dict[str, Any]]:
            raise TimeoutError

        store = _Store(_Conv())
        await _apply(store, cold)
        assert store.updates == [{"reasoning_effort": DEFAULT_AGENT_EFFORT}]
        assert DEFAULTS_APPLIED_LABEL_KEY not in store.conv.labels
        await _apply(store)
        assert store.conv.model_override == "opus"

    async def test_a_harness_switch_pins_again(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        store.conv.model_override = store.conv.reasoning_effort = None
        await _apply(store, after_harness_switch=True)
        assert (store.conv.model_override, store.conv.reasoning_effort) == ("opus", "medium")

    async def test_an_unusable_model_id_is_not_saved(self) -> None:
        async def bad(_harness: str) -> list[dict[str, Any]]:
            return [{"id": "--dangerously-skip", "model": "claude-opus-9"}, *CLAUDE_ROWS[1:]]

        store = _Store(_Conv())
        await _apply(store, bad)
        assert store.conv.model_override == "opus"

    async def test_marks_the_session_under_the_current_rule(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        assert store.conv.labels[DEFAULTS_APPLIED_LABEL_KEY] == DEFAULTS_APPLIED

    async def test_a_failing_store_never_fails_the_launch(self) -> None:
        store = _Store(_Conv())

        def broken(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("db down")

        store.update_conversation_with_changes = broken  # type: ignore[method-assign]
        await _apply(store)


async def _managed_rows(_harness: str) -> list[dict[str, Any]]:
    return MANAGED_ROWS


def _legacy(**fields: Any) -> _Conv:
    return _Conv(labels={DEFAULTS_APPLIED_LABEL_KEY: "1"}, **fields)


async def _move(store: _Store, rows: Any = _managed_rows) -> str | None:
    return await move_legacy_auto_pick(store.conv, store, "claude-native", rows)  # type: ignore[arg-type]


@pytest.mark.usefixtures("agent_projects")
class TestMoveLegacyAutoPick:
    async def test_the_newest_model_the_earlier_rule_pinned_moves_to_the_default(self) -> None:
        store = _Store(_legacy(model_override=NEWER_OPUS, reasoning_effort="medium"))
        assert await _move(store) == DEFAULT_OPUS
        assert (store.conv.model_override, store.conv.reasoning_effort) == (
            DEFAULT_OPUS,
            "medium",
        )
        assert store.conv.labels[DEFAULTS_APPLIED_LABEL_KEY] == DEFAULTS_APPLIED

    async def test_a_relaunch_moves_it_too(self) -> None:
        store = _Store(_legacy(model_override=NEWER_OPUS, reasoning_effort="medium"))
        await _apply(store, _managed_rows)
        assert store.conv.model_override == DEFAULT_OPUS

    async def test_any_other_model_or_default_stays(self) -> None:
        for kept in ("gw.claude-sonnet-5-5", DEFAULT_OPUS, None):
            store = _Store(_legacy(model_override=kept))
            assert await _move(store) is None
            assert store.conv.model_override == kept
            assert store.conv.labels[DEFAULTS_APPLIED_LABEL_KEY] == DEFAULTS_APPLIED

    async def test_runs_once(self) -> None:
        asked: list[str] = []

        async def rows(harness: str) -> list[dict[str, Any]]:
            asked.append(harness)
            return MANAGED_ROWS

        store = _Store(_legacy(model_override="gw.claude-sonnet-5-5"))
        await _move(store, rows)
        store.conv.model_override = NEWER_OPUS  # A person's later pick.
        assert await _move(store, rows) is None
        await _apply(store, rows)
        assert (asked, store.conv.model_override) == (["claude-native"], NEWER_OPUS)

    async def test_a_host_that_cant_list_models_yet_is_asked_again(self) -> None:
        async def cold(_harness: str) -> list[dict[str, Any]]:
            raise TimeoutError

        store = _Store(_legacy(model_override=NEWER_OPUS))
        assert await _move(store, cold) is None
        assert store.conv.labels[DEFAULTS_APPLIED_LABEL_KEY] == "1"
        assert await _move(store) == DEFAULT_OPUS

    async def test_a_pick_made_while_the_host_listed_models_wins(self) -> None:
        store = _Store(_legacy(model_override=NEWER_OPUS))

        async def slow(_harness: str) -> list[dict[str, Any]]:
            store.conv.model_override = "gw.claude-sonnet-5-6"
            return MANAGED_ROWS

        assert await _move(store, slow) is None
        assert store.conv.model_override == "gw.claude-sonnet-5-6"


async def _sweep(
    stores: list[_Store], exhausted: set[str], rows: Any = _managed_rows
) -> tuple[int, bool]:
    by_id = {}
    for i, store in enumerate(stores):
        store.conv.id = f"conv{i}"
        by_id[store.conv.id] = store

    class _Many:
        def get_conversation(self, conversation_id: str) -> _Conv:
            return by_id[conversation_id].conv

        def update_conversation_with_changes(self, conversation_id: str, **fields: Any) -> None:
            by_id[conversation_id].update_conversation_with_changes(conversation_id, **fields)

        def set_labels(self, conversation_id: str, updates: dict[str, str]) -> None:
            by_id[conversation_id].set_labels(conversation_id, updates)

    return await move_sessions_off_budget_exhausted_models(
        [store.conv for store in stores],  # type: ignore[misc]
        exhausted,
        _Many(),  # type: ignore[arg-type]
        lambda _conv: "claude-native",
        rows,
    )


class TestMoveSessionsOffBudgetExhaustedModels:
    async def test_every_session_on_a_spent_model_moves_and_its_pane_is_told(self) -> None:
        spent = [_Store(_Conv(model_override=NEWER_OPUS)) for _ in range(2)]
        kept = [_Store(_Conv(model_override=m)) for m in ("gw.claude-sonnet-5-6", None)]
        assert await _sweep([*spent, *kept], {NEWER_OPUS.upper()}) == (2, True)
        for store in spent:
            assert store.conv.model_override == DEFAULT_OPUS
            assert store.conv.labels == {
                BUDGET_MOVED_MODEL_LABEL_KEY: DEFAULT_OPUS,
                BUDGET_MOVED_FROM_LABEL_KEY: NEWER_OPUS,
            }
        assert [store.conv.model_override for store in kept] == ["gw.claude-sonnet-5-6", None]
        assert all(not store.conv.labels for store in kept)

    async def test_the_host_is_asked_for_its_models_once(self) -> None:
        asked: list[str] = []

        async def rows(harness: str) -> list[dict[str, Any]]:
            asked.append(harness)
            return MANAGED_ROWS

        stores = [_Store(_Conv(model_override=NEWER_OPUS)) for _ in range(3)]
        assert await _sweep(stores, {NEWER_OPUS}, rows) == (3, True)
        assert asked == ["claude-native"]

    async def test_a_default_that_is_spent_too_gives_way_to_a_model_with_budget(self) -> None:
        store = _Store(_Conv(model_override=NEWER_OPUS))
        assert await _sweep([store], {NEWER_OPUS, DEFAULT_OPUS}) == (1, True)
        assert store.conv.model_override == "gw.claude-sonnet-5-5"

    async def test_with_nothing_left_with_budget_a_session_stays(self) -> None:
        store = _Store(_Conv(model_override=NEWER_OPUS))
        every = {str(row["id"]) for row in MANAGED_ROWS}
        assert await _sweep([store], every) == (0, True)
        assert store.conv.model_override == NEWER_OPUS

    async def test_a_session_refused_on_the_hosts_default_moves_off_it(self) -> None:
        # A refusal that didn't name the model leaves the host unmarked, so the
        # host's default is still the default; the refused session moves anyway.
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()
        store = _Store(_Conv(model_override=DEFAULT_OPUS))
        assert await _sweep([store], {DEFAULT_OPUS}) == (1, True)
        assert store.conv.model_override == STANDARD_FALLBACK

    async def test_a_session_whose_refusal_named_another_model_stays(self) -> None:
        store = _Store(
            _Conv(
                model_override=DEFAULT_OPUS,
                labels={launch_defaults.BUDGET_SPENT_MODEL_LABEL_KEY: "gw.claude-sonnet-5-6"},
            )
        )
        assert await _sweep([store], {DEFAULT_OPUS}) == (0, True)
        assert store.conv.model_override == DEFAULT_OPUS

    async def test_a_refusal_naming_the_model_an_alias_runs_counts_as_its_own(self) -> None:
        store = _Store(
            _Conv(
                model_override="opus",
                labels={launch_defaults.BUDGET_SPENT_MODEL_LABEL_KEY: "claude-opus-5-5"},
            )
        )
        assert await _sweep([store], {"opus"}, _rows) == (1, True)
        assert store.conv.model_override == "sonnet"

    async def test_a_host_that_cant_list_models_moves_nothing(self) -> None:
        async def cold(_harness: str) -> list[dict[str, Any]]:
            raise TimeoutError

        store = _Store(_Conv(model_override=NEWER_OPUS))
        # The host is swept again once it lists its models.
        assert await _sweep([store], {NEWER_OPUS}, cold) == (0, False)
        assert store.conv.model_override == NEWER_OPUS


@contextlib.asynccontextmanager
async def _claude_host(
    app: Any,
    db_uri: str,
    owner: str = ALICE,
    rows: list[dict[str, Any]] | None = None,
    host_id: str | None = None,
) -> AsyncIterator[tuple[str, list[str]]]:
    """A connected host of *owner*'s that lists Claude Code's models and launches runners."""
    host_id = host_id or uuid.uuid4().hex
    app.state.host_store = HostStore(db_uri)
    HostStore(db_uri).upsert_on_connect(host_id, f"{owner}-host", owner)
    hello = HostHelloFrame(
        version="0.1.0-test",
        frame_protocol_version=1,
        name=f"{owner}-host",
        capabilities=HOST_CAPABILITIES,
    )
    conn = app.state.host_registry.register(
        host_id=host_id, ws=_NoSocket(), hello=hello, owner=owner
    )
    launched: list[str] = []

    async def answer() -> None:
        while (queued := await conn.outbound_queue.get()) is not None:
            frame = decode_host_frame(queued.data)
            if isinstance(frame, HostStatFrame):
                pending, reply = conn.pending_stats, {"status": "ok", "exists": True}
                reply |= {"type": "directory", "canonical_path": frame.path, "error": None}
            elif isinstance(frame, HostListWorktreesFrame):
                pending = conn.pending_list_worktrees
                reply = {"status": "failed", "error": "not a git repository"}
            elif isinstance(frame, HostModelOptionsFrame):
                pending = conn.pending_model_options
                models = CLAUDE_ROWS if rows is None else rows
                reply = {"status": "ok", "models": models, "routable_models": []}
            elif isinstance(frame, HostLaunchRunnerFrame):
                launched.append(frame.session_id or "")
                pending, reply = conn.pending_launches, {"status": "launched", "error": None}
            else:
                continue
            future = pending.pop(frame.request_id, None)
            if future is not None and not future.done():
                future.set_result(reply)

    task = asyncio.create_task(answer())
    try:
        yield host_id, launched
    finally:
        conn.outbound_queue.put_nowait(None)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, timeout=1.0)
        task.cancel()


async def _launch(app: Any, db_uri: str, conversation_id: str, host_id: str) -> Any:
    from omnigent.server.routes._sessions.helpers import _launch_runner_on_host

    store = SqlAlchemyConversationStore(db_uri)
    conv = store.get_conversation(conversation_id)
    assert conv is not None
    conn = app.state.host_registry.get(host_id)
    await _launch_runner_on_host(conv, store, app.state.host_registry, conn)
    return store.get_conversation(conversation_id)


async def test_an_agents_task_worker_and_chat_start_on_the_strongest_model_at_medium(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    app, project_id, role_id, _turns = await _board(client_for("factory"), db_uri, agent=True)
    factory = app.state.factory
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri) as (host_id, launched):
        SqlAlchemyProjectIdentityStore(db_uri).update_identity(
            project_id,
            role_id,
            actor_user_id=ALICE,
            session_overrides={"host_id": host_id, "workspace": str(workspace)},
        )
        workers = TicketWorkers(app, factory)
        workers.start()
        try:
            ticket = tickets.create_ticket(
                factory,
                _caller(app, project_id),
                title="Fix the login form",
                labels=[{"key": "assignee", "value": role_id}],
            )
            await _settled(workers)
        finally:
            await workers.stop()
        worker = open_ticket_worker(factory, factory.project(project_id), ticket["id"], role_id)
        assert worker is not None
        if worker.id not in launched:
            worker = await _launch(app, db_uri, worker.id, host_id)
        assert (worker.model_override, worker.reasoning_effort) == ("opus", "medium")

        # A person's chat with the agent, as the app makes it, launches the same way.
        chat = store.create_conversation(
            title="Chat",
            agent_id=worker.agent_id,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        started = await _launch(app, db_uri, chat.id, host_id)
        assert (started.model_override, started.reasoning_effort) == ("opus", "medium")

        # A switch to another provider's harness drops the pin but keeps the
        # runner, so the switch itself re-pins from the host's list.
        from omnigent.server.routes._sessions.helpers import (
            apply_agent_defaults_after_harness_switch,
        )

        store.update_conversation(
            chat.id, _unset_model_override=True, _unset_reasoning_effort=True
        )
        await apply_agent_defaults_after_harness_switch(chat.id, store, app.state.host_registry)
        switched = store.get_conversation(chat.id)
        assert switched is not None
        assert (switched.model_override, switched.reasoning_effort) == ("opus", "medium")

        # Someone picks Haiku by hand: a relaunch keeps it.
        store.update_conversation(chat.id, model_override="haiku", reasoning_effort="low")
        relaunched = await _launch(app, db_uri, chat.id, host_id)
        assert (relaunched.model_override, relaunched.reasoning_effort) == ("haiku", "low")

        # A session outside any agent keeps its harness's own default.
        plain = store.create_conversation(
            title="Plain",
            agent_id=worker.agent_id,
            host_id=host_id,
            workspace=str(workspace),
        )
        untouched = await _launch(app, db_uri, plain.id, host_id)
        assert (untouched.model_override, untouched.reasoning_effort) == (None, None)


async def test_an_agents_chat_stays_on_a_strong_model_when_a_restart_retires_its_pick(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.server.auth import LEVEL_OWNER
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore

    app, project_id, _role_id, _turns = await _board(client_for("factory"), db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri) as (host_id, _launched):
        chat, plain = (
            store.create_conversation(
                title=title,
                agent_id=NATIVE_AGENT_ID,
                host_id=host_id,
                workspace=str(workspace),
                project_id=project,
            )
            for title, project in (("Chat", project_id), ("Plain", None))
        )
        for session in (chat, plain):
            SqlAlchemyPermissionStore(db_uri).grant(ALICE, session.id, LEVEL_OWNER)
        started = await _launch(app, db_uri, chat.id, host_id)
        assert (started.model_override, started.reasoning_effort) == ("opus", "medium")
        store.update_conversation(plain.id, model_override="opus")

    # After the server restarts, the host comes back listing a lighter model as
    # its own default and no longer serving the pick. The relaunched pane falls
    # back to that default and retires the pick it couldn't launch.
    restarted = client_for("factory")
    without_opus = [row for row in CLAUDE_ROWS if row["id"] != "opus"]
    async with _claude_host(restarted._transport.app, db_uri, rows=without_opus, host_id=host_id):
        for session_id in (chat.id, plain.id):
            reset = await restarted.post(
                f"/v1/sessions/{session_id}/model-override/reset",
                json={"expected_model_override": "opus"},
            )
            assert reset.status_code == 200, reset.text
            assert reset.json() == {"reset": True}

    moved = store.get_conversation(chat.id)
    assert moved is not None
    # The strongest model left, not the host's Haiku default; the next message
    # hands it to the pane that relaunched on Haiku.
    assert (moved.model_override, moved.reasoning_effort) == ("sonnet", "medium")
    assert moved.labels[BUDGET_MOVED_MODEL_LABEL_KEY] == "sonnet"
    # A session outside any agent takes its harness's own default.
    reset_plain = store.get_conversation(plain.id)
    assert reset_plain is not None
    assert reset_plain.model_override is None


async def test_a_chat_that_lost_its_pin_is_pinned_again_but_a_default_pick_stays(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.server.auth import LEVEL_OWNER
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore

    app, project_id, _role_id, _turns = await _board(client_for("factory"), db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=LIGHTWEIGHT_DEFAULT_HOST_ROWS) as (host_id, _):
        chat = store.create_conversation(
            title="Chat",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        SqlAlchemyPermissionStore(db_uri).grant(ALICE, chat.id, LEVEL_OWNER)
        started = await _launch(app, db_uri, chat.id, host_id)
        assert (started.model_override, started.reasoning_effort) == (DEFAULT_OPUS, "medium")

        # Something other than a person drops the pin but leaves the mark:
        # the next launch pins again instead of starting on the host's Haiku.
        store.update_conversation(chat.id, _unset_model_override=True)
        relaunched = await _launch(app, db_uri, chat.id, host_id)
        assert relaunched.model_override == DEFAULT_OPUS
        assert relaunched.labels[DEFAULTS_APPLIED_LABEL_KEY] == DEFAULTS_APPLIED

        # A person picks Default (the session PATCH's label, without the live
        # model switch this fake host can't run): relaunches keep it. A silent
        # startup write isn't a pick and records nothing.
        from omnigent.server.routes.sessions.routes_core import _agent_default_pick_label

        assert _agent_default_pick_label(relaunched, True, silent=True) == {}
        store.update_conversation_with_changes(
            chat.id,
            _unset_model_override=True,
            label_updates=_agent_default_pick_label(relaunched, True, silent=False),
        )
        kept = await _launch(app, db_uri, chat.id, host_id)
        assert kept.model_override is None
        assert kept.labels[DEFAULTS_APPLIED_LABEL_KEY] == DEFAULTS_DEFAULT_PICKED


async def test_the_composer_reads_the_model_and_effort_the_first_launch_pins(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults"
        alice = {"X-Forwarded-Email": ALICE}
        shown = (await client.get(url, params={"project_id": project_id}, headers=alice)).json()
        assert shown == {"model": "opus", "effort": "medium"}

        chat = store.create_conversation(
            title="Chat",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        started = await _launch(app, db_uri, chat.id, host_id)
        assert (started.model_override, started.reasoning_effort) == (
            shown["model"],
            shown["effort"],
        )

        unknown = await client.get(url, params={"project_id": "not-a-project"}, headers=alice)
        assert unknown.status_code == 404


async def test_only_a_caller_who_can_read_the_agent_sees_its_launch_defaults(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    params = {"project_id": project_id}
    async with _claude_host(app, db_uri, owner=MALLORY) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults"
        refused = await client.get(url, params=params, headers={"X-Forwarded-Email": MALLORY})
        assert refused.status_code == 404
        assert (
            refused.json()
            == (
                await client.get(
                    url,
                    params={"project_id": "not-a-project"},
                    headers={"X-Forwarded-Email": MALLORY},
                )
            ).json()
        )
    async with _claude_host(app, db_uri) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults"
        owner = await client.get(url, params=params, headers={"X-Forwarded-Email": ALICE})
        assert owner.json() == {"model": "opus", "effort": "medium"}


async def test_a_plain_chat_reads_the_strongest_model_at_medium_on_its_own_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, _project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    async with _claude_host(app, db_uri) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/claude-native/chat-defaults"
        shown = await client.get(url, headers={"X-Forwarded-Email": ALICE})
        assert shown.status_code == 200, shown.text
        assert shown.json() == {"model": "opus", "effort": "medium"}
        refused = await client.get(url, headers={"X-Forwarded-Email": MALLORY})
        assert refused.status_code == 403


@pytest.mark.parametrize(
    ("harness", "rows"),
    [
        pytest.param(
            "codex-native",
            [
                {"id": "gpt-5.5", "model": "gpt-5.5"},
                {
                    "id": "gpt-5.2",
                    "model": "gpt-5.2",
                    "isDefault": True,
                    "configuredDefault": True,
                },
            ],
            id="codex-config-default",
        ),
        pytest.param(
            "codex-native",
            [
                {"id": "gpt-5.5", "model": "gpt-5.5", "configuredHiddenDefault": "gpt-5.1"},
                {"id": "gpt-5.2", "model": "gpt-5.2", "configuredHiddenDefault": "gpt-5.1"},
            ],
            id="codex-hidden-pin",
        ),
        pytest.param(
            "claude-native",
            [
                {"id": "opus", "model": "claude-opus-4-1"},
                {
                    "id": "haiku",
                    "model": "claude-haiku-4-5",
                    "isDefault": True,
                    "configuredDefault": True,
                },
            ],
            id="claude-settings-pin",
        ),
    ],
)
async def test_a_plain_chat_keeps_a_default_the_user_configured(
    client_for: Any,  # noqa: F811
    db_uri: str,
    harness: str,
    rows: list[dict[str, Any]],
) -> None:
    client = client_for("factory")
    app, _project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    async with _claude_host(app, db_uri, rows=rows) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/{harness}/chat-defaults"
        shown = await client.get(url, headers={"X-Forwarded-Email": ALICE})
        assert shown.status_code == 200, shown.text
        # Nothing to pin: the chat shows and runs the CLI's own Default.
        assert shown.json() == {"model": None, "effort": None}


@pytest.mark.parametrize(
    ("harness", "rows", "expected"),
    [
        pytest.param(
            "claude-native",
            [
                {"id": "opus", "model": "claude-opus-4-1"},
                {"id": "haiku", "model": "claude-haiku-4-5", "isDefault": True},
            ],
            "opus",
            id="claude-built-in-default",
        ),
        pytest.param(
            "codex-native",
            [{"id": "gpt-5.5", "model": "gpt-5.5"}, {"id": "gpt-5.2", "model": "gpt-5.2"}],
            "gpt-5.5",
            id="codex-none-marked",
        ),
    ],
)
async def test_a_plain_chat_starts_stronger_than_a_default_nobody_configured(
    client_for: Any,  # noqa: F811
    db_uri: str,
    harness: str,
    rows: list[dict[str, Any]],
    expected: str,
) -> None:
    client = client_for("factory")
    app, _project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    async with _claude_host(app, db_uri, rows=rows) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/{harness}/chat-defaults"
        shown = await client.get(url, headers={"X-Forwarded-Email": ALICE})
        assert shown.json() == {"model": expected, "effort": "medium"}


async def test_an_agent_on_a_managed_picker_starts_on_its_default_and_old_pins_move(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.server.routes._sessions.helpers import move_agent_legacy_auto_pick

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
        alice = {"X-Forwarded-Email": ALICE}
        for url, params in (
            (
                f"/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults",
                {"project_id": project_id},
            ),
            (f"/v1/hosts/{host_id}/harnesses/claude-native/chat-defaults", {}),
        ):
            shown = (await client.get(url, params=params, headers=alice)).json()
            assert shown == {"model": DEFAULT_OPUS, "effort": "medium"}

        def chat(model: str | None) -> str:
            conv = store.create_conversation(
                title="Chat",
                agent_id=NATIVE_AGENT_ID,
                host_id=host_id,
                workspace=str(workspace),
                project_id=project_id,
            )
            store.update_conversation_with_changes(
                conv.id,
                model_override=model,
                reasoning_effort="medium",
                label_updates={DEFAULTS_APPLIED_LABEL_KEY: "1"},
            )
            return conv.id

        started = await _launch(
            app,
            db_uri,
            store.create_conversation(
                title="New",
                agent_id=NATIVE_AGENT_ID,
                host_id=host_id,
                workspace=str(workspace),
                project_id=project_id,
            ).id,
            host_id,
        )
        assert (started.model_override, started.reasoning_effort) == (DEFAULT_OPUS, "medium")

        # Sessions the earlier rule pinned to the newer Opus move on their next
        # message, or their next launch; a model a person picked stays.
        sent, relaunched, picked = chat(NEWER_OPUS), chat(NEWER_OPUS), chat("gw.claude-sonnet-5-6")
        for session_id in (sent, picked):
            conv = store.get_conversation(session_id)
            assert conv is not None
            await move_agent_legacy_auto_pick(conv, store, app.state.host_registry)
        # A host that can't list its models delays a session's messages once.
        from omnigent.server.routes._sessions import helpers

        assert {sent, picked} <= helpers._LEGACY_AUTO_PICK_TRIED
        moved = await _launch(app, db_uri, relaunched, host_id)
        assert moved.model_override == DEFAULT_OPUS
        models = {
            session_id: getattr(store.get_conversation(session_id), "model_override", None)
            for session_id in (sent, picked)
        }
        assert models == {sent: DEFAULT_OPUS, picked: "gw.claude-sonnet-5-6"}


_BUDGET_ERROR = {
    "omnigent.last_task_error_code": "native_turn_error",
    "omnigent.last_task_error_message": "API Error: 403 Budget has reached its limit.",
}


async def test_only_a_session_its_own_refusal_stopped_moves_when_its_host_connects(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.server.routes._sessions.helpers import (
        budget_moved_model,
        clear_budget_moved_model,
        move_host_sessions_off_budget_exhausted_models,
        repin_budget_exhausted_session,
    )

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    other_host = uuid.uuid4().hex
    HostStore(db_uri).upsert_on_connect(other_host, "other-host", ALICE)

    def session(host_id: str, model: str, labels: dict[str, str] | None = None) -> str:
        conv = store.create_conversation(
            title="Chat",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        store.update_conversation_with_changes(
            conv.id, model_override=model, label_updates=labels or None
        )
        return conv.id

    async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
        failed = session(host_id, NEWER_OPUS, _BUDGET_ERROR)
        # A fresh pick of the refused model was never refused itself, so it stays.
        picked = session(host_id, NEWER_OPUS)
        # Another host's refusal doesn't reach this host's sessions.
        session(other_host, "gw.claude-sonnet-5-6", _BUDGET_ERROR)
        sonnet = session(host_id, "gw.claude-sonnet-5-6")
        kept = session(host_id, "gw.claude-sonnet-5-5")
        sweep = (host_id, store, app.state.host_registry)

        assert await move_host_sessions_off_budget_exhausted_models(*sweep) == 1
        assert await move_host_sessions_off_budget_exhausted_models(*sweep) == 0
        models = {
            session_id: getattr(store.get_conversation(session_id), "model_override", None)
            for session_id in (failed, picked, sonnet, kept)
        }
        assert models == {
            failed: DEFAULT_OPUS,
            picked: NEWER_OPUS,
            sonnet: "gw.claude-sonnet-5-6",
            kept: "gw.claude-sonnet-5-5",
        }

        # The failed session's next message hands its pane the new model, and
        # the error still shown from the model it left neither moves it again
        # nor marks the new model spent.
        conv = store.get_conversation(failed)
        assert conv is not None
        assert conv.labels[BUDGET_MOVED_FROM_LABEL_KEY] == NEWER_OPUS
        assert budget_moved_model(conv) == DEFAULT_OPUS
        assert await repin_budget_exhausted_session(conv, store, app.state.host_registry) is None
        await clear_budget_moved_model(failed, store)
        conv = store.get_conversation(failed)
        assert conv is not None
        assert budget_moved_model(conv) is None

        # Another of the owner's hosts connects later: its session on the same
        # model wasn't refused, so it keeps its model.
        async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (late_host, _late):
            late = session(late_host, NEWER_OPUS)
            assert (
                await move_host_sessions_off_budget_exhausted_models(
                    late_host, store, app.state.host_registry
                )
                == 0
            )
            assert getattr(store.get_conversation(late), "model_override", None) == NEWER_OPUS


async def test_a_restarted_host_picks_a_working_default_when_its_default_ran_out_of_budget(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    """A restart forgets the in-process record; the persisted failure still steers picks."""
    from omnigent.server.routes._sessions.helpers import (
        _LAST_TASK_ERROR_AT_LABEL_KEY,
        move_host_sessions_off_budget_exhausted_models,
    )

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)

    async def model_options(harness: str) -> list[dict[str, str]]:
        return MANAGED_ROWS

    async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
        conv = store.create_conversation(
            title="Run",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        # The host's default model ran out of budget in a run before the restart.
        store.update_conversation_with_changes(
            conv.id,
            model_override=DEFAULT_OPUS,
            label_updates={
                **_BUDGET_ERROR,
                _LAST_TASK_ERROR_AT_LABEL_KEY: str(int(time.time())),
                # The refusal named the model for certain.
                launch_defaults.BUDGET_SPENT_MODEL_LABEL_KEY: DEFAULT_OPUS,
            },
        )
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()
        sweep = (host_id, store, app.state.host_registry)
        assert await move_host_sessions_off_budget_exhausted_models(*sweep) == 1

        assert (
            await default_model("claude-native", model_options, host_id=host_id)
            == STANDARD_FALLBACK
        )


def test_a_budget_failure_expires_on_its_own_clock_not_on_the_reconnect() -> None:
    """A failure hours old keeps only the rest of its window, however late it is noted."""
    from omnigent.omni_agents import launch_defaults as ld

    clock = [1000.0]
    original = ld.time.monotonic
    ld.time.monotonic = lambda: clock[0]  # type: ignore[assignment]
    ld._budget_exhausted.clear()
    ld._agent_spent.clear()
    try:
        host = uuid.uuid4().hex
        ld.note_budget_exhausted(
            host, "claude-native", "old-model", failed_ago_s=ld.BUDGET_EXHAUSTED_SKIP_S - 60
        )
        assert ld.is_budget_exhausted(host, "claude-native", "old-model")
        clock[0] += 61
        assert not ld.is_budget_exhausted(host, "claude-native", "old-model")
    finally:
        ld.time.monotonic = original  # type: ignore[assignment]
        ld._budget_exhausted.clear()
        ld._agent_spent.clear()


def test_only_budget_failures_inside_the_skip_window_are_noted_on_connect() -> None:
    """An old failure already expired, so a reconnect must not restart its six hours."""
    import time
    from types import SimpleNamespace

    from omnigent.server.routes._sessions.helpers import (
        _LAST_TASK_ERROR_AT_LABEL_KEY,
        _note_persisted_budget_exhaustion,
    )

    launch_defaults._budget_exhausted.clear()
    launch_defaults._agent_spent.clear()
    host = uuid.uuid4().hex

    def failed(model: str, at: float, *, certain: bool = True) -> Any:
        spent = {launch_defaults.BUDGET_SPENT_MODEL_LABEL_KEY: model} if certain else {}
        return SimpleNamespace(
            id=f"session-{model}",
            labels={_LAST_TASK_ERROR_AT_LABEL_KEY: str(int(at)), **spent},
            model_override=model,
            harness_override="claude-native",
            agent_id=None,
        )

    now = time.time()
    stale = failed("stale-model", now - launch_defaults.BUDGET_EXHAUSTED_SKIP_S - 60)
    recent = failed("recent-model", now - 60)
    # A refusal that didn't name its model is never noted host-wide.
    uncertain = failed("uncertain-model", now - 60, certain=False)
    # Another session answered on this one after its refusal, before the restart.
    answered = failed("answered-model", now - 120)
    store = SimpleNamespace(get_conversation=lambda _id: None)
    _note_persisted_budget_exhaustion(
        store,
        host,
        [stale, recent, uncertain, answered],
        None,
        [(now - 60, "answered-model"), (now - 600, "recent-model")],
    )
    try:
        assert launch_defaults.budget_exhausted_models(host, "claude-native") == frozenset(
            {"recent-model"}
        )
    finally:
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()


async def test_a_session_whose_turn_ran_out_of_budget_moves_before_its_next_message(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.server.routes._sessions.helpers import repin_budget_exhausted_session

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
        conv = store.create_conversation(
            title="Chat",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        store.update_conversation_with_changes(
            conv.id, model_override=NEWER_OPUS, label_updates=_BUDGET_ERROR
        )
        fresh = store.get_conversation(conv.id)
        assert fresh is not None
        assert (
            await repin_budget_exhausted_session(fresh, store, app.state.host_registry)
            == DEFAULT_OPUS
        )
        moved = store.get_conversation(conv.id)
        assert moved is not None
        assert moved.model_override == DEFAULT_OPUS
        # This message carries the switch itself, so nothing is left pending.
        assert BUDGET_MOVED_MODEL_LABEL_KEY not in moved.labels


async def test_a_session_the_gateway_refused_one_model_moves_and_its_host_passes_that_model_over(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.server.routes._sessions.helpers import repin_budget_exhausted_session

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    refused = {
        "omnigent.last_task_error_code": "claude_sdk_auth_failed",
        "omnigent.last_task_error_message": (
            f"API Error: 403 {DEFAULT_OPUS} is not available for this profile"
        ),
    }
    try:
        async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
            conv = store.create_conversation(
                title="Chat",
                agent_id=NATIVE_AGENT_ID,
                host_id=host_id,
                workspace=str(workspace),
                project_id=project_id,
            )
            store.update_conversation_with_changes(
                conv.id, model_override=DEFAULT_OPUS, label_updates=refused
            )
            fresh = store.get_conversation(conv.id)
            assert fresh is not None
            moved_to = await repin_budget_exhausted_session(fresh, store, app.state.host_registry)
            assert moved_to == STANDARD_FALLBACK
            assert launch_defaults.is_budget_exhausted(host_id, "claude-native", DEFAULT_OPUS)
    finally:
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()


async def test_a_recorded_model_refusal_passes_that_model_over_for_new_picks(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    """A refusal is noted when it's recorded, so a new pick on the host skips the model."""
    from omnigent.server.routes._sessions.helpers import _persist_session_status_error_labels
    from omnigent.server.schemas import ErrorDetail

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    try:
        async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
            conv = store.create_conversation(
                title="Chat",
                agent_id=NATIVE_AGENT_ID,
                host_id=host_id,
                workspace=str(workspace),
                project_id=project_id,
            )
            refusal = ErrorDetail(
                code="model_refused",
                message=f"{DEFAULT_OPUS.split('.')[-1]} isn't available for this profile.",
            )
            await _persist_session_status_error_labels(conv.id, refusal, store)
            skip = launch_defaults.skipped_models(host_id, "claude-native")
            assert (
                pick_default_model("claude-native", MANAGED_ROWS, skip=skip) == STANDARD_FALLBACK
            )
    finally:
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()


async def test_a_session_out_of_budget_on_the_model_it_fell_back_to_moves_again(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.server.routes._sessions.helpers import repin_budget_exhausted_session

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
        conv = store.create_conversation(
            title="Chat",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        # Moved off the default earlier; its turn on the model it moved to was refused too.
        store.update_conversation_with_changes(
            conv.id,
            model_override=NEWER_OPUS,
            label_updates={
                **_BUDGET_ERROR,
                BUDGET_MOVED_FROM_LABEL_KEY: DEFAULT_OPUS,
                launch_defaults.BUDGET_SPENT_MODEL_LABEL_KEY: NEWER_OPUS,
            },
        )
        fresh = store.get_conversation(conv.id)
        assert fresh is not None
        assert (
            await repin_budget_exhausted_session(fresh, store, app.state.host_registry)
            == DEFAULT_OPUS
        )
        moved = store.get_conversation(conv.id)
        assert moved is not None
        assert moved.model_override == DEFAULT_OPUS


@pytest.mark.parametrize("pane_switched", [True, False], ids=["pane-on-new-model", "move-pending"])
async def test_a_moved_session_refused_again_on_its_new_model_moves_on_its_restart(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    pane_switched: bool,
) -> None:
    """A refusal that doesn't say which model ran out still ends the old move's record.

    Once the pane runs the model the session moved to, a refusal came from there, so the
    restart moves it on instead of reading the error as the model it left. While the
    pane still runs the old model, the error is that model's, and the session stays.
    """
    from omnigent.server.routes._sessions.helpers import repin_budget_exhausted_session

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
        conv = store.create_conversation(
            title="Chat",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        store.update_conversation_with_changes(
            conv.id,
            model_override=NEWER_OPUS,
            label_updates={
                **_BUDGET_ERROR,
                BUDGET_MOVED_FROM_LABEL_KEY: DEFAULT_OPUS,
                **({} if pane_switched else {BUDGET_MOVED_MODEL_LABEL_KEY: NEWER_OPUS}),
            },
        )
        refused = store.get_conversation(conv.id)
        assert refused is not None
        # A refusal that names no model may be about the session's own.
        assert await asyncio.to_thread(
            launch_defaults.note_budget_refusal, refused, store, "claude-native", None
        )
        fresh = store.get_conversation(conv.id)
        assert fresh is not None
        moved_to = await repin_budget_exhausted_session(fresh, store, app.state.host_registry)
        after = store.get_conversation(conv.id)
        assert after is not None
        if pane_switched:
            assert BUDGET_MOVED_FROM_LABEL_KEY not in fresh.labels
            assert (moved_to, after.model_override) == (DEFAULT_OPUS, DEFAULT_OPUS)
        else:
            assert fresh.labels[BUDGET_MOVED_FROM_LABEL_KEY] == DEFAULT_OPUS
            assert (moved_to, after.model_override) == (None, NEWER_OPUS)


def _on(model: str | None, **labels: str) -> _Conv:
    return _Conv(model_override=model, labels=dict(labels))


def _refusal_naming(model: str | None) -> str:
    return f"API Error: 403 Budget has reached its limit for {model}"


async def _fall_back(
    store: _Store, rows: Any = _managed_rows, refusal: str | None = None
) -> str | None:
    return await launch_defaults.fall_back_from_exhausted_budget(
        store.conv,
        store,  # type: ignore[arg-type]
        "claude-native",
        rows,
        _refusal_naming(store.conv.model_override) if refusal is None else refusal,
    )


class TestBudgetFallback:
    @pytest.fixture(autouse=True)
    def _forget(self) -> Any:
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()
        yield
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()

    async def test_a_session_out_of_budget_moves_once_and_its_next_message_switches(
        self,
    ) -> None:
        store = _Store(_on(DEFAULT_OPUS))
        assert await _fall_back(store) == STANDARD_FALLBACK
        assert store.conv.model_override == STANDARD_FALLBACK
        assert store.conv.labels[launch_defaults.BUDGET_FALLBACK_LABEL_KEY] == DEFAULT_OPUS
        assert store.conv.labels[launch_defaults.BUDGET_FALLBACK_TARGET_LABEL_KEY] == (
            STANDARD_FALLBACK
        )
        assert launch_defaults.is_budget_exhausted("host", "claude-native", DEFAULT_OPUS)
        assert not launch_defaults.is_budget_exhausted("host", "codex-native", DEFAULT_OPUS)
        # The pane still runs the old model until the next message hands it the new one.
        assert store.conv.labels[BUDGET_MOVED_MODEL_LABEL_KEY] == STANDARD_FALLBACK
        assert store.conv.labels[BUDGET_MOVED_FROM_LABEL_KEY] == DEFAULT_OPUS

        # The fallback model out of budget too: the person picks next.
        assert await _fall_back(store) is None
        assert store.conv.model_override == STANDARD_FALLBACK
        assert launch_defaults.is_budget_exhausted("host", "claude-native", STANDARD_FALLBACK)

    async def test_a_persons_pick_out_of_budget_moves_too(self) -> None:
        store = _Store(_on("gw.claude-sonnet-5-5"))
        assert await _fall_back(store) == DEFAULT_OPUS

    async def test_a_session_on_the_harness_default_has_no_model_to_skip(self) -> None:
        store = _Store(_on(None))
        assert await _fall_back(store) is None
        assert store.updates == []
        assert launch_defaults.budget_exhausted_models("host", "claude-native") == frozenset()

    async def test_a_pick_made_meanwhile_wins(self) -> None:
        store = _Store(_on(DEFAULT_OPUS))
        stale = _on(DEFAULT_OPUS)
        store.conv.model_override = "gw.claude-sonnet-5-5"
        moved = await launch_defaults.fall_back_from_exhausted_budget(
            stale,
            store,  # type: ignore[arg-type]
            "claude-native",
            _managed_rows,
        )
        assert moved is None
        assert store.conv.model_override == "gw.claude-sonnet-5-5"
        assert BUDGET_MOVED_MODEL_LABEL_KEY not in store.conv.labels

    async def test_a_pick_made_after_the_fallback_drops_its_pending_switch(self) -> None:
        from omnigent.server.routes._sessions.helpers import budget_moved_model

        store = _Store(_on(DEFAULT_OPUS))
        assert await _fall_back(store) == STANDARD_FALLBACK
        assert budget_moved_model(store.conv) == STANDARD_FALLBACK  # type: ignore[arg-type]
        store.conv.model_override = NEWER_OPUS
        assert budget_moved_model(store.conv) is None  # type: ignore[arg-type]

    async def test_two_refusals_reported_together_move_the_session_once(self) -> None:
        import asyncio

        store = _Store(_on(DEFAULT_OPUS))
        moved = await asyncio.gather(_fall_back(store), _fall_back(store))
        assert moved.count(STANDARD_FALLBACK) == 1 and moved.count(None) == 1
        assert len(store.updates) == 1

    async def test_no_other_model_listed_leaves_the_session(self) -> None:
        async def only_default(_harness: str) -> list[dict[str, Any]]:
            return MANAGED_ROWS[:1]

        store = _Store(_on(DEFAULT_OPUS))
        assert await _fall_back(store, only_default) is None
        assert store.updates == []

    async def test_a_failing_host_never_raises(self) -> None:
        async def broken(_harness: str) -> list[dict[str, Any]]:
            raise RuntimeError("host went away")

        store = _Store(_on(DEFAULT_OPUS))
        assert await _fall_back(store, broken) is None
        assert launch_defaults.is_budget_exhausted("host", "claude-native", DEFAULT_OPUS)


_BUDGET_API_ERROR = (
    'API Error: 403 Budget "example" (00000000-0000-0000-0000-000000000000) '
    "has reached its limit of $1000"
)


async def test_a_budget_refusal_moves_the_chat_and_leaves_the_next_turn_to_the_person(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.server import startup_inputs
    from omnigent.server.auth import LEVEL_OWNER
    from omnigent.server.routes.sessions import session_stream
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore

    launch_defaults._budget_exhausted.clear()
    launch_defaults._agent_spent.clear()
    published: list[dict[str, Any]] = []
    monkeypatch.setattr(session_stream, "publish", lambda _sid, event: published.append(event))
    # Nothing may start a turn for the person: they choose Retry on the new model.
    delivered: list[str] = []

    async def record_delivery(_app: Any, _inputs: Any, conv: Any, text: str, **_: Any) -> None:
        delivered.append(text)

    monkeypatch.setattr(startup_inputs, "deliver_turn", record_delivery)

    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
        conv = store.create_conversation(
            title="Chat",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        store.update_conversation_with_changes(conv.id, model_override=DEFAULT_OPUS)
        SqlAlchemyPermissionStore(db_uri).grant(ALICE, conv.id, LEVEL_OWNER)
        alice = {"X-Forwarded-Email": ALICE}

        async def refuse(response_id: str) -> dict[str, Any]:
            item = await client.post(
                f"/v1/sessions/{conv.id}/events",
                headers=alice,
                json={
                    "type": "external_conversation_item",
                    "data": {
                        "item_type": "message",
                        "response_id": response_id,
                        "source_id": f"src_{response_id}",
                        "item_data": {
                            "role": "assistant",
                            "agent": "claude-code-native-ui",
                            "content": [{"type": "output_text", "text": _BUDGET_API_ERROR}],
                        },
                    },
                },
            )
            assert item.status_code == 202, item.text
            status = await client.post(
                f"/v1/sessions/{conv.id}/events",
                headers=alice,
                json={
                    "type": "external_session_status",
                    "data": {"status": "failed", "response_id": response_id},
                },
            )
            assert status.status_code == 202, status.text
            await asyncio.sleep(0)
            failed = [event for event in published if event.get("status") == "failed"]
            return failed[-1]["error"]

        error = await refuse("resp_first")
        line = (
            "claude-opus-5-5's budget is used up, so this chat switched to "
            "claude-sonnet-5-5. Retry to keep going on it."
        )
        assert (error["code"], error["message"], error["title"]) == (
            "budget_exhausted",
            line,
            line,
        )
        moved = store.get_conversation(conv.id)
        assert moved is not None and moved.model_override == STANDARD_FALLBACK
        assert moved.labels[BUDGET_MOVED_MODEL_LABEL_KEY] == STANDARD_FALLBACK
        # The gateway's raw text never reaches the chat.
        texts = [
            block.get("text")
            for item in store.list_items(conv.id, limit=50, type="message").data
            for block in (item.data.content if hasattr(item.data, "content") else [])
            if isinstance(block, dict)
        ]
        assert _BUDGET_API_ERROR not in texts
        assert "claude-opus-5-5's budget is used up." in texts
        await asyncio.sleep(0.05)
        assert delivered == []
        people = [
            item
            for item in store.list_items(conv.id, limit=50, type="message").data
            if getattr(item.data, "role", None) == "user"
        ]
        assert people == []

        # The fallback model refused too: it says so plainly and stays put.
        error = await refuse("resp_second")
        assert error["message"] == (
            "claude-sonnet-5-5's budget is used up. Pick another model to keep going."
        )
        assert delivered == []
        again = store.get_conversation(conv.id)
        assert again is not None and again.model_override == STANDARD_FALLBACK
    launch_defaults._budget_exhausted.clear()
    launch_defaults._agent_spent.clear()


# A host whose "opus" alias runs a newer Opus that may not answer, beside the
# concrete Opus the agent's chat is answering on elsewhere.
ALIAS_TO_NEWER_OPUS_ROWS = [
    {"id": "opus", "model": "claude-opus-5-6", "displayName": "Opus 5.6"},
    {"id": "sonnet", "model": "claude-sonnet-5-5", "displayName": "Sonnet 5.5"},
    {"id": "claude-opus-5-5", "model": "claude-opus-5-5", "displayName": "Opus 5.5"},
]


@pytest.mark.usefixtures("agent_projects")
class TestAgentSavedModelAndEffort:
    """An owner's saved model and effort are the agent's defaults; nothing saved keeps the pick."""

    async def test_a_saved_model_and_effort_win_over_the_strongest_pick(
        self, agent_projects: dict[str, _Project]
    ) -> None:
        agent_projects["agent"].config.update(model="sonnet", effort="low")
        store = _Store(_Conv())
        await _apply(store)
        assert store.updates == [{"reasoning_effort": "low", "model_override": "sonnet"}]

    async def test_a_saved_model_the_host_no_longer_lists_falls_back_to_the_pick(
        self, agent_projects: dict[str, _Project]
    ) -> None:
        agent_projects["agent"].config.update(model="retired-model", effort="low")
        store = _Store(_Conv())
        await _apply(store)
        # The saved effort went with the saved model, so the pick runs at Medium.
        assert (store.conv.model_override, store.conv.reasoning_effort) == ("opus", "medium")

    async def test_a_saved_effort_alone_applies_to_the_strongest_pick(
        self, agent_projects: dict[str, _Project]
    ) -> None:
        agent_projects["agent"].config.update(effort="low")
        store = _Store(_Conv())
        await _apply(store)
        assert (store.conv.model_override, store.conv.reasoning_effort) == ("opus", "low")

    async def test_a_saved_model_waits_while_the_host_lists_nothing_yet(
        self, agent_projects: dict[str, _Project]
    ) -> None:
        agent_projects["agent"].config.update(model="sonnet")

        async def cold(_harness: str) -> list[dict[str, Any]]:
            return []

        # Unlisted, it may be another harness's model; the usual retry pins it later.
        assert await default_model("claude-native", cold, saved="sonnet") is None

    async def test_a_saved_effort_the_harness_lacks_falls_back_to_medium(
        self, agent_projects: dict[str, _Project]
    ) -> None:
        agent_projects["agent"].config.update(effort="not-a-level")
        store = _Store(_Conv())
        await _apply(store)
        assert store.conv.reasoning_effort == DEFAULT_AGENT_EFFORT

    async def test_a_model_the_person_picked_beats_the_saved_one(
        self, agent_projects: dict[str, _Project]
    ) -> None:
        agent_projects["agent"].config.update(model="sonnet")
        store = _Store(_Conv(model_override="haiku"))
        await _apply(store)
        assert store.conv.model_override == "haiku"

    async def test_nothing_saved_keeps_the_strongest_model_at_medium(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        assert (store.conv.model_override, store.conv.reasoning_effort) == ("opus", "medium")


async def _alias_to_newer_opus(_harness: str) -> list[dict[str, Any]]:
    return ALIAS_TO_NEWER_OPUS_ROWS


@pytest.fixture
def no_answered_models() -> Any:
    launch_defaults.reset_answered_models()
    yield
    launch_defaults.reset_answered_models()


@pytest.mark.usefixtures("agent_projects", "no_answered_models")
class TestAnsweredModel:
    async def test_a_run_starts_on_the_model_the_agents_chat_answers_on(self) -> None:
        launch_defaults.note_model_answered("agent", "claude-opus-5-5")
        run = _Store(_Conv(id="run"))
        await _apply(run, _alias_to_newer_opus)
        assert run.conv.model_override == "claude-opus-5-5"
        assert run.conv.reasoning_effort == "medium"

    async def test_without_an_answer_the_usual_pick_stands(self) -> None:
        run = _Store(_Conv(id="run"))
        await _apply(run, _alias_to_newer_opus)
        assert run.conv.model_override == "opus"

    async def test_a_model_the_host_doesnt_list_falls_back_to_the_usual_pick(self) -> None:
        launch_defaults.note_model_answered("agent", "claude-opus-4-1")
        run = _Store(_Conv(id="run"))
        await _apply(run, _alias_to_newer_opus)
        assert run.conv.model_override == "opus"

    async def test_an_answer_in_another_agent_doesnt_carry_over(self) -> None:
        launch_defaults.note_model_answered("other-agent", "claude-opus-5-5")
        run = _Store(_Conv(id="run"))
        await _apply(run, _alias_to_newer_opus)
        assert run.conv.model_override == "opus"

    async def test_an_answered_model_out_of_budget_is_passed_over(self) -> None:
        launch_defaults.note_model_answered("agent", "claude-opus-5-5")
        launch_defaults.note_budget_exhausted("host", "claude-native", "claude-opus-5-5")
        try:
            run = _Store(_Conv(id="run"))
            await _apply(run, _alias_to_newer_opus)
            assert run.conv.model_override == "opus"
        finally:
            launch_defaults._budget_exhausted.clear()
            launch_defaults._agent_spent.clear()

    async def test_an_alias_row_that_runs_the_answered_model_counts(self) -> None:
        launch_defaults.note_model_answered("agent", "claude-opus-5-5")
        run = _Store(_Conv(id="run"))
        await _apply(run)  # CLAUDE_ROWS: "opus" runs claude-opus-5-5
        assert run.conv.model_override == "opus"

    async def test_an_old_answer_expires(self, monkeypatch: pytest.MonkeyPatch) -> None:
        launch_defaults.note_model_answered("agent", "claude-opus-5-5")
        later = launch_defaults.time.monotonic() + launch_defaults.ANSWERED_MODEL_TTL_S + 1
        monkeypatch.setattr(launch_defaults.time, "monotonic", lambda: later)
        assert launch_defaults.answered_model("agent") is None

    async def test_a_persons_pick_on_a_run_stays(self) -> None:
        launch_defaults.note_model_answered("agent", "claude-opus-5-5")
        run = _Store(_Conv(id="run", model_override="sonnet"))
        await _apply(run, _alias_to_newer_opus)
        assert run.conv.model_override == "sonnet"


class _Item:
    def __init__(self, item_id: str, role: str, text: str, *, is_meta: bool = False) -> None:
        from omnigent.entities.conversation import MessageData

        self.id = item_id
        self.data = MessageData.model_construct(
            role=role, content=[{"type": "output_text", "text": text}], is_meta=is_meta
        )


class _TranscriptStore(_Store):
    """A session and its messages, newest last."""

    def __init__(self, conv: _Conv, items: list[_Item]) -> None:
        super().__init__(conv)
        self.items = items

    def list_items(self, conversation_id: str, **_kw: Any) -> Any:
        class _Page:
            data = list(reversed(self.items))

        return _Page()


def _answered(store: _TranscriptStore) -> str | None:
    launch_defaults.note_answered_turn(store, store.conv.id)  # type: ignore[arg-type]
    return launch_defaults.answered_model("agent")


@pytest.mark.usefixtures("agent_projects", "no_answered_models")
class TestNoteAnsweredTurn:
    def test_a_reply_records_the_model_the_harness_reported(self) -> None:
        store = _TranscriptStore(
            _Conv(model_override="opus", reported_model="claude-opus-5-5[1m]"),
            [_Item("u1", "user", "Hi"), _Item("a1", "assistant", "OK")],
        )
        assert _answered(store) == "claude-opus-5-5"

    def test_without_a_report_the_pick_is_recorded(self) -> None:
        store = _TranscriptStore(
            _Conv(model_override="gw.claude-opus-5-5", reported_model=None),
            [_Item("a1", "assistant", "OK")],
        )
        assert _answered(store) == "claude-opus-5-5"

    def test_a_turn_with_no_reply_records_nothing(self) -> None:
        store = _TranscriptStore(
            _Conv(reported_model="claude-opus-5-6"),
            [_Item("a0", "assistant", "Earlier"), _Item("u1", "user", "Hi")],
        )
        assert _answered(store) is None

    def test_an_api_error_in_place_of_a_reply_records_nothing(self) -> None:
        store = _TranscriptStore(
            _Conv(reported_model="claude-opus-5-6"),
            [_Item("u1", "user", "Hi"), _Item("a1", "assistant", "API Error: 404 not found")],
        )
        assert _answered(store) is None

    def test_a_model_switch_after_the_reply_isnt_credited_with_it(self) -> None:
        store = _TranscriptStore(
            _Conv(reported_model="claude-opus-5-5"),
            [_Item("u1", "user", "Hi"), _Item("a1", "assistant", "OK")],
        )
        assert _answered(store) == "claude-opus-5-5"
        store.conv.reported_model = "claude-opus-5-6"
        assert _answered(store) == "claude-opus-5-5"

    def test_a_session_outside_an_agent_records_nothing(self) -> None:
        store = _TranscriptStore(
            _Conv(project_id="plain", reported_model="claude-opus-5-5"),
            [_Item("a1", "assistant", "OK")],
        )
        launch_defaults.note_answered_turn(store, "conv")  # type: ignore[arg-type]
        assert launch_defaults.answered_model("plain") is None


@pytest.mark.usefixtures("agent_projects", "no_answered_models")
async def test_a_prefixed_row_runs_the_model_the_chat_answered_on() -> None:
    launch_defaults.note_model_answered("agent", "claude-opus-5-5")
    run = _Store(_Conv(id="run"))
    await _apply(run, _host_with_a_lightweight_default)
    assert run.conv.model_override == DEFAULT_OPUS


@pytest.mark.parametrize(
    ("failure_source", "from_runner", "skipped"),
    [
        ("claude_unserved_model", True, True),
        ("claude_hook", True, False),
        # A person can't steer the host's launches by posting the same report.
        ("claude_unserved_model", False, False),
    ],
)
async def test_a_turn_failed_on_an_unserved_model_skips_it_on_the_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    failure_source: str,
    from_runner: bool,
    skipped: bool,
) -> None:
    from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
    from omnigent.server.auth import LEVEL_OWNER
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore

    launch_defaults._unresponsive.clear()
    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    token = "unserved-model-runner-token"
    try:
        async with _claude_host(app, db_uri, rows=MANAGED_ROWS) as (host_id, _launched):
            conv = store.create_conversation(
                title="Chat",
                agent_id=NATIVE_AGENT_ID,
                host_id=host_id,
                workspace=str(workspace),
                project_id=project_id,
                runner_id=token_bound_runner_id(token),
            )
            store.update_conversation_with_changes(conv.id, model_override="opus")
            SqlAlchemyPermissionStore(db_uri).grant(ALICE, conv.id, LEVEL_OWNER)
            headers = {"X-Forwarded-Email": ALICE}
            if from_runner:
                headers[RUNNER_TUNNEL_TOKEN_HEADER] = token
            status = await client.post(
                f"/v1/sessions/{conv.id}/events",
                headers=headers,
                json={
                    "type": "external_session_status",
                    "data": {
                        "status": "failed",
                        "failure_detail": "The model isn't available.",
                        "failure_context": {
                            "failure_source": failure_source,
                            "native_model": NEWER_OPUS,
                        },
                    },
                },
            )
            assert status.status_code == 202, status.text
            skip = launch_defaults.skipped_models(host_id, "claude-native")
            assert skip == ({NEWER_OPUS.lower()} if skipped else frozenset())
    finally:
        launch_defaults._unresponsive.clear()


# A gateway host as the app's: its default Opus, a Sonnet, a newer Opus, and two
# other vendors' models whose family the ranking can only guess.
OTHER_VENDOR_ROWS = [
    *MANAGED_ROWS,
    {"id": "gw.kimi-k3", "model": "gw.kimi-k3", "displayName": "Kimi K3"},
    {"id": "gw.gpt-6-2-astra", "model": "gw.gpt-6-2-astra", "displayName": "Astra 6.2"},
]


async def _other_vendor_rows(_harness: str) -> list[dict[str, Any]]:
    return OTHER_VENDOR_ROWS


class TestBudgetRefusalAttribution:
    ROUTE = "team_prod.default.claude-opus-5-5"

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            # A budget other than the route's own, or none named: not certain.
            ("API Error: 403 Budget 'team-prod-experimental' has reached its limit", False),
            ("API Error: 403 Budget has reached its limit.", False),
            # The route's catalog, or its catalog and schema, is the route's budget.
            ('API Error: 403 Budget "team_prod" (0000) has reached its limit', True),
            ("API Error: 403 Budget team-prod-default has reached its limit", True),
        ],
    )
    def test_a_named_budget_is_certain_only_when_it_is_the_routes_own(
        self, text: str, expected: bool
    ) -> None:
        assert launch_defaults.attribute_budget_refusal(text, self.ROUTE) == (
            self.ROUTE,
            expected,
        )

    def test_a_named_model_is_the_one_refused(self) -> None:
        text = 'Budget "x" has reached its limit for team_prod.default.claude-sonnet-5-6'
        assert launch_defaults.attribute_budget_refusal(text, self.ROUTE) == (
            "team_prod.default.claude-sonnet-5-6",
            True,
        )
        # The session's own spelling of the same model is kept.
        assert launch_defaults.attribute_budget_refusal(
            "Budget has reached its limit for claude-opus-5-5", self.ROUTE
        ) == (self.ROUTE, True)

    def test_a_tool_name_is_not_a_model(self) -> None:
        text = "claude-code: API Error: 403 Budget has reached its limit (claude-cli)"
        assert launch_defaults.attribute_budget_refusal(text, self.ROUTE) == (self.ROUTE, False)

    def test_another_catalogs_route_of_the_same_model_is_another_model(self) -> None:
        text = "Budget has reached its limit for other_team.default.claude-opus-5-5"
        assert launch_defaults.attribute_budget_refusal(text, self.ROUTE) == (
            "other_team.default.claude-opus-5-5",
            True,
        )

    def test_a_bare_model_id_can_not_tie_a_budget_to_it(self) -> None:
        text = "Budget 'team_prod' has reached its limit"
        assert launch_defaults.attribute_budget_refusal(text, "claude-opus-5-5") == (
            "claude-opus-5-5",
            False,
        )


@pytest.mark.usefixtures("agent_projects", "no_answered_models")
class TestUncertainBudgetRefusal:
    @pytest.fixture(autouse=True)
    def _forget(self) -> Any:
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()
        yield
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()

    async def test_a_refusal_of_another_budget_moves_only_its_own_session(self) -> None:
        refused = _Store(_on(DEFAULT_OPUS))
        text = "API Error: 403 Budget 'shared-experimental' has reached its limit of $1000"
        assert await _fall_back(refused, refusal=text) == STANDARD_FALLBACK
        assert launch_defaults.BUDGET_SPENT_MODEL_LABEL_KEY not in refused.conv.labels
        # The host doesn't pass the model over: a new session with no pick starts on it.
        assert not launch_defaults.is_budget_exhausted("host", "claude-native", DEFAULT_OPUS)
        fresh = _Store(_Conv(id="fresh"))
        await _apply(fresh, _managed_rows)
        assert (fresh.conv.model_override, fresh.conv.reasoning_effort) == (
            DEFAULT_OPUS,
            "medium",
        )

    async def test_a_refusal_naming_another_model_leaves_the_session_on_its_own(self) -> None:
        store = _Store(_on(DEFAULT_OPUS))
        refusal = _refusal_naming("gw.claude-sonnet-5-5")
        assert await _fall_back(store, refusal=refusal) is None
        assert store.conv.model_override == DEFAULT_OPUS
        assert not launch_defaults.is_budget_exhausted("host", "claude-native", DEFAULT_OPUS)
        assert launch_defaults.is_budget_exhausted("host", "claude-native", "gw.claude-sonnet-5-5")

    async def test_a_refusal_naming_the_model_an_alias_runs_moves_the_session(self) -> None:
        store = _Store(_on("opus"))
        assert await _fall_back(store, _rows, _refusal_naming("claude-opus-5-5")) == "sonnet"
        assert launch_defaults.is_budget_exhausted("host", "claude-native", "opus")

    def test_a_refusal_before_the_pane_switches_marks_the_model_it_moved_off(self) -> None:
        moving = _on(
            STANDARD_FALLBACK,
            **{
                BUDGET_MOVED_FROM_LABEL_KEY: DEFAULT_OPUS,
                BUDGET_MOVED_MODEL_LABEL_KEY: STANDARD_FALLBACK,
            },
        )
        text = "API Error: 403 Budget 'shared-experimental' has reached its limit of $1000"
        launch_defaults.note_budget_refusal(moving, None, "claude-native", text)
        assert launch_defaults.agent_spent_models("agent") == frozenset({DEFAULT_OPUS})

    def test_an_answer_clears_only_its_own_catalogs_route(self) -> None:
        launch_defaults.note_budget_exhausted(
            "host", "claude-native", "team_a.default.claude-opus-5-5"
        )
        launch_defaults.note_budget_exhausted(
            "host", "claude-native", "team_b.default.claude-opus-5-5"
        )
        assert launch_defaults.clear_budget_exhausted(
            "host", ["TEAM_A.default.claude-opus-5-5[1m]"]
        )
        assert launch_defaults.budget_exhausted_models("host", "claude-native") == frozenset(
            {"team_b.default.claude-opus-5-5"}
        )

    async def test_a_certain_refusal_is_kept_on_the_session_for_a_restart(self) -> None:
        store = _Store(_on(DEFAULT_OPUS))
        assert await _fall_back(store) == STANDARD_FALLBACK
        assert store.conv.labels[launch_defaults.BUDGET_SPENT_MODEL_LABEL_KEY] == DEFAULT_OPUS


@pytest.mark.usefixtures("agent_projects", "no_answered_models")
class TestClaudeStartsOnClaude:
    @pytest.fixture(autouse=True)
    def _forget(self) -> Any:
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()
        yield
        launch_defaults._budget_exhausted.clear()
        launch_defaults._agent_spent.clear()

    def test_a_spent_default_falls_back_to_a_claude_model_with_budget(self) -> None:
        assert pick_default_model("claude-native", OTHER_VENDOR_ROWS) == DEFAULT_OPUS
        skip = frozenset({DEFAULT_OPUS})
        assert (
            pick_default_model("claude-native", OTHER_VENDOR_ROWS, skip=skip) == STANDARD_FALLBACK
        )
        # Only newer versions nothing names a default are left in Claude, so another
        # vendor's model runs.
        skip = frozenset({DEFAULT_OPUS, STANDARD_FALLBACK})
        assert (
            pick_default_model("claude-native", OTHER_VENDOR_ROWS, skip=skip) == "gw.gpt-6-2-astra"
        )

    def test_another_vendor_runs_only_when_no_claude_model_has_budget(self) -> None:
        skip = frozenset(str(row["id"]) for row in MANAGED_ROWS)
        assert (
            pick_default_model("claude-native", OTHER_VENDOR_ROWS, skip=skip) == "gw.gpt-6-2-astra"
        )

    async def test_an_answer_on_another_vendor_doesnt_start_a_claude_session_there(self) -> None:
        launch_defaults.note_model_answered("agent", "gw.kimi-k3")
        run = _Store(_Conv(id="run"))
        await _apply(run, _other_vendor_rows)
        assert (run.conv.model_override, run.conv.reasoning_effort) == (DEFAULT_OPUS, "medium")

    async def test_an_answer_on_a_model_clears_its_budget_mark_on_the_host(self) -> None:
        launch_defaults.note_budget_exhausted("host", "claude-native", DEFAULT_OPUS)
        spent = _Store(_Conv(id="spent"))
        await _apply(spent, _other_vendor_rows)
        assert spent.conv.model_override == STANDARD_FALLBACK

        # Any session's answer on it proves the budget, not only an agent's.
        answered = _TranscriptStore(
            _Conv(
                project_id="plain", model_override=DEFAULT_OPUS, reported_model="claude-opus-5-5"
            ),
            [_Item("u1", "user", "Hi"), _Item("a1", "assistant", "OK")],
        )
        launch_defaults.note_answered_turn(answered, "conv")  # type: ignore[arg-type]
        assert not launch_defaults.is_budget_exhausted("host", "claude-native", DEFAULT_OPUS)
        at, _, model = answered.conv.labels[launch_defaults.BUDGET_ANSWERED_LABEL_KEY].partition(
            " "
        )
        assert model == DEFAULT_OPUS
        assert int(at) > 0
        fresh = _Store(_Conv(id="fresh"))
        await _apply(fresh, _other_vendor_rows)
        assert (fresh.conv.model_override, fresh.conv.reasoning_effort) == (DEFAULT_OPUS, "medium")


class _SwitchStore(_Store):
    def delete_label(self, conversation_id: str, key: str) -> None:
        self.conv.labels.pop(key, None)


class TestPaneModelSwitch:
    ASTRA = "team_prod.default.gpt-6-2-astra"
    OPUS = "team_prod.default.claude-opus-5-5"

    def _moved(self, reported_model: str | None = "gpt-6-2-astra") -> _SwitchStore:
        return _SwitchStore(
            _Conv(
                model_override=self.ASTRA,
                reported_model=reported_model,
                labels={
                    BUDGET_MOVED_FROM_LABEL_KEY: self.OPUS,
                    BUDGET_MOVED_MODEL_LABEL_KEY: self.ASTRA,
                },
            )
        )

    def _switch(self, store: _SwitchStore, model: str) -> None:
        from omnigent.server.routes._sessions.helpers import _follow_pane_model_switch

        _follow_pane_model_switch("conv", store.conv, model, store)  # type: ignore[arg-type]

    def test_a_switch_back_to_the_model_moved_off_restores_it(self) -> None:
        store = self._moved()
        self._switch(store, "claude-opus-5-5")
        assert store.conv.model_override == self.OPUS
        # The next message doesn't hand the pane the moved model again.
        assert BUDGET_MOVED_MODEL_LABEL_KEY not in store.conv.labels

    def test_a_switch_to_a_third_model_is_spelled_as_the_hosts_rows(self) -> None:
        store = self._moved()
        self._switch(store, "claude-sonnet-5-6")
        assert store.conv.model_override == "team_prod.default.claude-sonnet-5-6"

    def test_a_pane_on_its_request_or_a_first_report_changes_nothing(self) -> None:
        store = self._moved()
        self._switch(store, "gpt-6-2-astra")
        assert store.conv.model_override == self.ASTRA
        assert store.conv.labels[BUDGET_MOVED_MODEL_LABEL_KEY] == self.ASTRA
        launched = self._moved(reported_model=None)
        self._switch(launched, "claude-opus-5-5")
        assert launched.conv.model_override == self.ASTRA


def _options(rows: list[dict[str, Any]]) -> Any:
    async def model_options(_harness: str) -> list[dict[str, Any]]:
        return rows

    return model_options


PLAIN_ROUTE = {"id": "gw.claude-sonnet-5-5", "model": "gw.claude-sonnet-5-5"}
CONTEXT_ROUTE = {"id": "gw.claude-sonnet-5-5[1m]", "model": "gw.claude-sonnet-5-5[1m]"}
# A native Claude Code host that lists its models by alias.
ALIAS_ROWS = [
    {"id": "opus", "model": "claude-opus-4-7", "isDefault": True},
    {"id": "sonnet", "model": "claude-sonnet-4-6"},
]


class TestSavedModelUnderAnotherSpelling:
    """A saved model the host lists under another spelling still starts the agent's chats."""

    async def test_a_saved_bare_id_starts_on_the_gateway_route_the_host_lists(self) -> None:
        assert (
            await default_model("claude-native", _managed_rows, saved="claude-sonnet-5-5")
            == "gw.claude-sonnet-5-5"
        )

    @pytest.mark.parametrize(
        "rows",
        [[PLAIN_ROUTE, CONTEXT_ROUTE], [CONTEXT_ROUTE, PLAIN_ROUTE]],
        ids=["plain-first", "context-first"],
    )
    async def test_a_bare_saved_model_takes_the_plain_route_in_any_order(
        self, rows: list[dict[str, Any]]
    ) -> None:
        assert (
            await default_model("claude-native", _options(rows), saved="claude-sonnet-5-5")
            == "gw.claude-sonnet-5-5"
        )

    @pytest.mark.parametrize(
        "rows",
        [[PLAIN_ROUTE, CONTEXT_ROUTE], [CONTEXT_ROUTE, PLAIN_ROUTE]],
        ids=["plain-first", "context-first"],
    )
    async def test_a_context_saved_model_takes_the_context_route_in_any_order(
        self, rows: list[dict[str, Any]]
    ) -> None:
        assert (
            await default_model("claude-native", _options(rows), saved="claude-sonnet-5-5[1m]")
            == "gw.claude-sonnet-5-5[1m]"
        )

    async def test_a_context_saved_model_falls_back_to_a_plain_route(
        self,
    ) -> None:
        assert (
            await default_model("claude-native", _managed_rows, saved="gw.claude-sonnet-5-5[1m]")
            == "gw.claude-sonnet-5-5"
        )

    async def test_an_alias_listed_under_its_own_name_keeps_its_saved_effort(
        self,
    ) -> None:
        assert await resolve_launch_defaults(
            "agent",
            "claude-native",
            _options(ALIAS_ROWS),
            host_id=None,
            saved=("claude-sonnet-4-6", "high"),
        ) == ("claude-sonnet-4-6", "high")

    async def test_the_saved_effort_goes_with_the_saved_model_under_another_spelling(
        self,
    ) -> None:
        assert await resolve_launch_defaults(
            "agent",
            "claude-native",
            _managed_rows,
            host_id=None,
            saved=("claude-sonnet-5-5", "low"),
        ) == ("gw.claude-sonnet-5-5", "low")

    async def test_a_legacy_pin_moves_to_the_host_default_not_the_saved_model(
        self, agent_projects: dict[str, _Project]
    ) -> None:
        agent_projects["agent"].config.update(model="claude-sonnet-5-5")
        store = _Store(_legacy(model_override=NEWER_OPUS, reasoning_effort="medium"))
        assert await _move(store) == DEFAULT_OPUS
        assert store.conv.model_override == DEFAULT_OPUS
