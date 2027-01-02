"""Factory extensions, the runtime's wiring of them, and layered launch defaults."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import pytest

from omnigent.db.db_models import current_workspace_id
from omnigent.entities import Conversation
from omnigent.factory.extensions import FactoryExtension, FactoryExtensionRegistry
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.runtime import FactoryRuntime, SessionTurnEnd
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import EventActor, TicketEvent
from omnigent.runtime.launch_defaults import LaunchDefaults, resolve_launch_defaults
from omnigent.server import session_hooks
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

OWNER = "owner@example.test"


class Recorder(FactoryExtension):
    """Records every hook call as ``(hook, args)``."""

    def __init__(self, suppress: bool = False) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.suppress = suppress

    def on_ticket_created(self, project_id: str, ticket: Any) -> None:
        self.calls.append(("created", (project_id, ticket)))

    def on_ticket_updated(
        self, project_id: str, ticket: Any, changed_fields: frozenset[str]
    ) -> None:
        self.calls.append(("updated", (project_id, ticket, changed_fields)))

    def on_ticket_events(self, project_id: str, events: Sequence[Any]) -> None:
        self.calls.append(("events", (project_id, tuple(events))))

    def on_turn_ended(self, event: Any) -> None:
        self.calls.append(("turn", (event,)))

    def on_runner_disconnected(self, session_id: str, host_id: str | None = None) -> None:
        self.calls.append(("disconnected", (session_id, host_id)))

    def on_host_reconnected(self, host_id: str) -> None:
        self.calls.append(("reconnected", (host_id,)))

    def on_permission_prompt_changed(
        self,
        session_id: str,
        prompt_id: str | None,
        pending: bool,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        self.calls.append(("prompt", (session_id, prompt_id, pending, payload)))

    def should_suppress_coordinator_wake(
        self, project_id: str, ticket_id: str, event_kind: str
    ) -> bool:
        self.calls.append(("suppress", (project_id, ticket_id, event_kind)))
        return self.suppress


class Exploding(FactoryExtension):
    """Raises from every hook it overrides."""

    def on_ticket_created(self, project_id: str, ticket: Any) -> None:
        raise RuntimeError("boom")

    def on_host_reconnected(self, host_id: str) -> None:
        raise RuntimeError("boom")

    def should_suppress_coordinator_wake(
        self, project_id: str, ticket_id: str, event_kind: str
    ) -> bool:
        raise RuntimeError("boom")


# --- Registry ---------------------------------------------------------------


def test_register_is_idempotent_and_ordered() -> None:
    registry = FactoryExtensionRegistry()
    first, second = Recorder(), Recorder()
    registry.register(first)
    registry.register(second)
    registry.register(first)
    assert registry.list_extensions() == (first, second)
    registry.unregister(first)
    registry.unregister(Recorder())  # Unknown extensions are ignored.
    assert registry.list_extensions() == (second,)
    registry.unregister(second)
    assert not registry


def test_every_emit_reaches_its_hook() -> None:
    registry = FactoryExtensionRegistry()
    ext = Recorder()
    registry.register(ext)
    registry.emit_ticket_created("p", "t")
    registry.emit_ticket_updated("p", "t", frozenset({"status"}))
    registry.emit_ticket_events("p", ["e1", "e2"])
    registry.emit_ticket_events("p", [])  # An empty batch tells nobody.
    registry.emit_turn_ended("turn")
    registry.emit_runner_disconnected("s", "h")
    registry.emit_host_reconnected("h")
    registry.emit_permission_prompt_changed("s", "q", True, {"tool": "bash"})
    assert ext.calls == [
        ("created", ("p", "t")),
        ("updated", ("p", "t", frozenset({"status"}))),
        ("events", ("p", ("e1", "e2"))),
        ("turn", ("turn",)),
        ("disconnected", ("s", "h")),
        ("reconnected", ("h",)),
        ("prompt", ("s", "q", True, {"tool": "bash"})),
    ]


def test_base_extension_hooks_are_no_ops() -> None:
    registry = FactoryExtensionRegistry()
    registry.register(FactoryExtension())
    registry.emit_ticket_created("p", "t")
    registry.emit_permission_prompt_changed("s", None, False)
    assert registry.should_suppress_coordinator_wake("p", "t", "comment") is False


def test_a_raising_extension_is_logged_and_skipped(caplog: pytest.LogCaptureFixture) -> None:
    registry = FactoryExtensionRegistry()
    after = Recorder()
    registry.register(Exploding())
    registry.register(after)
    with caplog.at_level(logging.ERROR, logger="omnigent.factory.extensions"):
        registry.emit_ticket_created("p", "t")
        registry.emit_host_reconnected("h")
    assert after.calls == [("created", ("p", "t")), ("reconnected", ("h",))]
    assert [r.message for r in caplog.records] == [
        "Factory extension Exploding failed in on_ticket_created",
        "Factory extension Exploding failed in on_host_reconnected",
    ]


def test_suppress_wake_is_any_and_ignores_raising_extensions() -> None:
    registry = FactoryExtensionRegistry()
    quiet = Recorder()
    registry.register(Exploding())
    registry.register(quiet)
    assert registry.should_suppress_coordinator_wake("p", "t", "comment") is False
    suppressor = Recorder(suppress=True)
    registry.register(suppressor)
    assert registry.should_suppress_coordinator_wake("p", "t", "comment") is True
    assert suppressor.calls == [("suppress", ("p", "t", "comment"))]


# --- Runtime wiring ---------------------------------------------------------


@pytest.fixture
def runtime(db_uri: str) -> Iterator[FactoryRuntime]:
    factory = FactoryRuntime(
        db_uri,
        enabled_for=lambda _owner_id: True,
        may_be_enabled=lambda: True,
        access_provider=SqlProjectShareProvider(db_uri),
    )
    yield factory
    factory.close()


def _enabled_project(db_uri: str) -> str:
    project_id = uuid.uuid4().hex
    SqlAlchemyProjectStore(db_uri).create(project_id, "Board", OWNER)
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project_id, actor_user_id=OWNER, changes={"enabled": True}
    )
    return project_id


def _session(project_id: str | None) -> Conversation:
    session_id = uuid.uuid4().hex
    return Conversation(
        id=session_id,
        root_conversation_id=session_id,
        created_at=0,
        updated_at=0,
        project_id=project_id,
    )


def test_runtime_exposes_its_registry(runtime: FactoryRuntime) -> None:
    ext = Recorder()
    runtime.register_extension(ext)
    assert runtime.extensions.list_extensions() == (ext,)


def test_turn_end_tells_extensions_for_a_factory_session(
    runtime: FactoryRuntime, db_uri: str
) -> None:
    ext = Recorder()
    runtime.register_extension(ext)
    session = _session(_enabled_project(db_uri))
    runtime.turn_end(session, OWNER, "completed")
    assert ext.calls == [("turn", (SessionTurnEnd(session, OWNER, "completed"),))]


@pytest.mark.asyncio
async def test_stored_turn_end_reaches_an_extension_without_other_listeners(
    runtime: FactoryRuntime, db_uri: str
) -> None:
    # No turn callback and no remote sender: the extension alone must join the hooks.
    assert runtime._turn_callbacks == [] and runtime._session_event_sender is None
    ext = Recorder()
    runtime.register_extension(ext)
    conversations = SqlAlchemyConversationStore(db_uri)
    session_id = conversations.create_conversation().id
    conversations.set_conversation_project(session_id, _enabled_project(db_uri))
    conversation = conversations.get_conversation(session_id)
    assert conversation is not None
    await session_hooks.notify_stored_turn_end(
        session_id, "failed", conversations, before_position=conversation.next_position
    )
    assert session_hooks.flush_session_hooks(timeout=5.0)
    turns = [args[0] for hook, args in ext.calls if hook == "turn"]
    assert [
        (turn.conversation.id, turn.status, turn.failure_code, turn.result_summary)
        for turn in turns
    ] == [(session_id, "failed", None, None)]


@pytest.mark.asyncio
async def test_stored_turn_end_threads_failure_code_and_result_summary(
    runtime: FactoryRuntime, db_uri: str
) -> None:
    ext = Recorder()
    runtime.register_extension(ext)
    conversations = SqlAlchemyConversationStore(db_uri)
    session_id = conversations.create_conversation().id
    conversations.set_conversation_project(session_id, _enabled_project(db_uri))
    conversation = conversations.get_conversation(session_id)
    assert conversation is not None
    await session_hooks.notify_stored_turn_end(
        session_id,
        "failed",
        conversations,
        before_position=conversation.next_position,
        failure_code="tool_error",
        result_summary="ran out of budget",
    )
    assert session_hooks.flush_session_hooks(timeout=5.0)
    turns = [args[0] for hook, args in ext.calls if hook == "turn"]
    assert [(t.status, t.failure_code, t.result_summary) for t in turns] == [
        ("failed", "tool_error", "ran out of budget")
    ]


def test_turn_end_passes_failure_code_and_result_summary_to_extensions(
    runtime: FactoryRuntime, db_uri: str
) -> None:
    ext = Recorder()
    runtime.register_extension(ext)
    session = _session(_enabled_project(db_uri))
    runtime.turn_end(session, OWNER, "failed", failure_code="x", result_summary="y")
    assert ext.calls == [
        ("turn", (SessionTurnEnd(session, OWNER, "failed", failure_code="x", result_summary="y"),))
    ]


def test_turn_end_skips_sessions_outside_factory(runtime: FactoryRuntime) -> None:
    ext = Recorder()
    runtime.register_extension(ext)
    runtime.turn_end(_session(None), OWNER, "completed")
    assert ext.calls == []


def test_ticket_events_written_tells_extensions(runtime: FactoryRuntime) -> None:
    ext = Recorder()
    runtime.register_extension(ext)
    event = TicketEvent(
        workspace_id=current_workspace_id(),
        project_id="p",
        ticket_id="t",
        id="e",
        position=3,
        kind="comment",
        actor=EventActor(user_id=OWNER),
        payload={},
        created_at=0,
        notification_state=0,
    )
    runtime.ticket_events_written(event, [event])
    runtime.ticket_events_written(event)
    assert ext.calls == [("events", ("p", (event,)))]


def test_runtime_session_signals_reach_extensions(runtime: FactoryRuntime) -> None:
    ext = Recorder(suppress=True)
    runtime.register_extension(ext)
    runtime.register_extension(Exploding())
    runtime.runner_disconnected("s1")
    runtime.runner_disconnected("s2", host_id="h")
    runtime.host_reconnected("h")
    runtime.permission_prompt_changed("s1", "q", True, {"tool": "bash"})
    runtime.permission_prompt_changed("s1", None, False)
    assert runtime.should_suppress_coordinator_wake("p", "t", "comment") is True
    assert ext.calls == [
        ("disconnected", ("s1", None)),
        ("disconnected", ("s2", "h")),
        ("reconnected", ("h",)),
        ("prompt", ("s1", "q", True, {"tool": "bash"})),
        ("prompt", ("s1", None, False, None)),
        ("suppress", ("p", "t", "comment")),
    ]


# --- Launch defaults --------------------------------------------------------


def test_later_layers_override_and_none_layers_are_skipped() -> None:
    resolved = resolve_launch_defaults(
        LaunchDefaults(model="m-global", permission_mode="default", host_id="h1"),
        None,
        {"host_id": "h2", "workspace": "/w", "use_worktree": True, "base_branch": None},
        LaunchDefaults(base_branch="main"),
    )
    assert resolved == LaunchDefaults(
        model="m-global",
        permission_mode="default",
        host_id="h2",
        workspace="/w",
        use_worktree=True,
        base_branch="main",
    )


def test_no_layers_resolve_to_empty_defaults() -> None:
    assert resolve_launch_defaults() == LaunchDefaults()


def test_mapping_layers_accept_project_config_spellings_and_ignore_unknown_keys() -> None:
    resolved = resolve_launch_defaults(
        {"harness_override": "codex", "model_override": "m1", "effort": "high", "other": 1}
    )
    assert resolved == LaunchDefaults(harness="codex", model="m1", reasoning_effort="high")


def test_a_non_string_mapping_value_is_rejected() -> None:
    with pytest.raises(TypeError, match="'model' must be a string"):
        resolve_launch_defaults({"model": 5})


def test_switching_harness_drops_earlier_model_and_effort() -> None:
    resolved = resolve_launch_defaults(
        LaunchDefaults(harness="claude-sdk", model="m-a", reasoning_effort="high", host_id="h"),
        LaunchDefaults(harness="codex"),
    )
    assert resolved == LaunchDefaults(harness="codex", host_id="h")


def test_switching_harness_keeps_the_overriding_layers_model_and_effort() -> None:
    resolved = resolve_launch_defaults(
        LaunchDefaults(harness="claude-sdk", model="m-a", reasoning_effort="high"),
        {"harness": "codex", "model": "m-b"},
    )
    assert resolved == LaunchDefaults(harness="codex", model="m-b")


def test_restating_the_same_harness_keeps_model_and_effort() -> None:
    resolved = resolve_launch_defaults(
        LaunchDefaults(harness="codex", model="m-a", reasoning_effort="low"),
        LaunchDefaults(harness="codex", permission_mode="default"),
    )
    assert resolved == LaunchDefaults(
        harness="codex", model="m-a", reasoning_effort="low", permission_mode="default"
    )


def test_a_first_harness_keeps_harness_free_model() -> None:
    resolved = resolve_launch_defaults(LaunchDefaults(model="m-a"), {"harness": "codex"})
    assert resolved == LaunchDefaults(harness="codex", model="m-a")
