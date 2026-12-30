"""``switch_conversation_harness`` rebinds a session in place, keeping its id and items."""

from __future__ import annotations

from omnigent._wrapper_labels import UI_MODE_LABEL_KEY, WRAPPER_LABEL_KEY
from omnigent.entities import MessageData, NewConversationItem
from omnigent.stores.conversation_store import (
    FORK_CARRY_HISTORY_LABEL_KEY,
    FORK_SOURCE_EXTERNAL_SESSION_LABEL_KEY,
    FORK_SOURCE_LABEL_KEY,
    STARTUP_FAILURE_LABEL_PREFIX,
    RestoredHarnessSettings,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_CLAUDE_AGENT = "11111111111111111111111111111111"
_CODEX_AGENT = "22222222222222222222222222222222"
_PERMISSION_LABEL = "omnigent.claude_native.permission_mode"
_STARTUP_FAILURE_LABEL = f"{STARTUP_FAILURE_LABEL_PREFIX}reason"


def _claude_session(
    store: SqlAlchemyConversationStore, extra_labels: dict[str, str] | None = None
) -> str:
    conv = store.create_conversation(
        agent_id=_CLAUDE_AGENT,
        terminal_launch_args=["--permission-mode", "auto"],
        model_override="claude-opus-4-8",
        reasoning_effort="high",
        labels={
            UI_MODE_LABEL_KEY: "terminal",
            WRAPPER_LABEL_KEY: "claude-code-native-ui",
            FORK_SOURCE_EXTERNAL_SESSION_LABEL_KEY: "old-source",
            _PERMISSION_LABEL: "auto",
            _STARTUP_FAILURE_LABEL: "claude exited",
            "user.note": "kept",
            **(extra_labels or {}),
        },
    )
    store.set_external_session_id(conv.id, "claude-session-uuid")
    store.update_conversation(conv.id, reported_model="claude-opus-4-8[1m]")
    store.append(
        conv.id,
        [
            NewConversationItem(
                type="message",
                response_id="resp_1",
                data=MessageData(
                    role="user", content=[{"type": "input_text", "text": "remember TANGERINE"}]
                ),
            )
        ],
    )
    return conv.id


def test_switch_rebinds_in_place_and_clears_the_old_harness_state(
    conversation_store: SqlAlchemyConversationStore,
) -> None:
    session_id = _claude_session(conversation_store)

    updated = conversation_store.switch_conversation_harness(
        session_id,
        target_agent_id=_CODEX_AGENT,
        copy_model_settings=False,
        carry_history_into_native=True,
        presentation_labels={UI_MODE_LABEL_KEY: "terminal", WRAPPER_LABEL_KEY: "codex-native-ui"},
        dropped_label_keys=frozenset({_PERMISSION_LABEL}),
    )

    assert updated.id == session_id
    assert updated.agent_id == _CODEX_AGENT
    assert updated.external_session_id is None
    assert not updated.terminal_launch_args
    # Model ids are provider-bound, so a cross-provider switch resets them.
    assert updated.model_override is None
    assert updated.reasoning_effort is None
    # The old harness's report never names the new harness's model.
    assert updated.reported_model is None
    assert updated.labels[WRAPPER_LABEL_KEY] == "codex-native-ui"
    assert updated.labels[FORK_CARRY_HISTORY_LABEL_KEY] == "1"
    assert _PERMISSION_LABEL not in updated.labels
    assert FORK_SOURCE_EXTERNAL_SESSION_LABEL_KEY not in updated.labels
    assert _STARTUP_FAILURE_LABEL not in updated.labels
    assert updated.labels["user.note"] == "kept"
    items = conversation_store.list_items(session_id).data
    assert [item.response_id for item in items] == ["resp_1"]


def test_same_provider_switch_keeps_model_settings_and_can_clear_carry(
    conversation_store: SqlAlchemyConversationStore,
) -> None:
    session_id = _claude_session(conversation_store, {FORK_CARRY_HISTORY_LABEL_KEY: "1"})

    updated = conversation_store.switch_conversation_harness(
        session_id,
        target_agent_id=_CODEX_AGENT,
        copy_model_settings=True,
        carry_history_into_native=False,
        presentation_labels={},
    )

    assert updated.agent_id == _CODEX_AGENT
    assert updated.model_override == "claude-opus-4-8"
    assert updated.reasoning_effort == "high"
    assert updated.reported_model is None
    assert FORK_CARRY_HISTORY_LABEL_KEY not in updated.labels
    assert WRAPPER_LABEL_KEY not in updated.labels


def test_switch_back_applies_the_settings_the_session_had_on_that_harness(
    conversation_store: SqlAlchemyConversationStore,
) -> None:
    session_id = _claude_session(conversation_store)
    conversation_store.switch_conversation_harness(
        session_id,
        target_agent_id=_CODEX_AGENT,
        copy_model_settings=False,
        carry_history_into_native=True,
        presentation_labels={},
    )

    updated = conversation_store.switch_conversation_harness(
        session_id,
        target_agent_id=_CLAUDE_AGENT,
        copy_model_settings=False,
        carry_history_into_native=True,
        presentation_labels={},
        restored_settings=RestoredHarnessSettings(
            model_override="claude-opus-4-8",
            reasoning_effort="medium",
            terminal_launch_args=["--permission-mode", "auto"],
        ),
    )

    assert updated.agent_id == _CLAUDE_AGENT
    assert updated.model_override == "claude-opus-4-8"
    assert updated.reasoning_effort == "medium"
    assert updated.terminal_launch_args == ["--permission-mode", "auto"]
    assert updated.external_session_id is None
    assert updated.reported_model is None


def test_relaunch_forgets_only_the_native_session_and_keeps_the_harness_state(
    conversation_store: SqlAlchemyConversationStore,
) -> None:
    session_id = _claude_session(conversation_store)

    updated = conversation_store.relaunch_conversation_harness(session_id)

    assert updated.agent_id == _CLAUDE_AGENT
    assert updated.external_session_id is None
    assert updated.labels[FORK_CARRY_HISTORY_LABEL_KEY] == "1"
    # The same harness keeps its settings, its reported model and its labels.
    assert updated.model_override == "claude-opus-4-8"
    assert updated.reasoning_effort == "high"
    assert updated.reported_model == "claude-opus-4-8[1m]"
    assert updated.terminal_launch_args == ["--permission-mode", "auto"]
    # The fork source is the old chat's transcript, which the relaunch's carry-history
    # rebuild replaces, so its labels go with the Claude session they named.
    assert FORK_SOURCE_EXTERNAL_SESSION_LABEL_KEY not in updated.labels
    assert updated.labels[_PERMISSION_LABEL] == "auto"
    assert updated.labels[_STARTUP_FAILURE_LABEL] == "claude exited"
    assert updated.labels[WRAPPER_LABEL_KEY] == "claude-code-native-ui"
    assert updated.labels["user.note"] == "kept"


def test_relaunch_drops_the_fork_source_labels_and_nothing_else(
    conversation_store: SqlAlchemyConversationStore,
) -> None:
    session_id = _claude_session(
        conversation_store,
        {FORK_SOURCE_LABEL_KEY: "old-fork-parent"},
    )

    updated = conversation_store.relaunch_conversation_harness(session_id)

    assert FORK_SOURCE_LABEL_KEY not in updated.labels
    assert FORK_SOURCE_EXTERNAL_SESSION_LABEL_KEY not in updated.labels
    assert updated.labels["user.note"] == "kept"
    assert updated.labels[FORK_CARRY_HISTORY_LABEL_KEY] == "1"
