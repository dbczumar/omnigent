"""Hooks that let higher layers observe Factory without Factory importing them.

Factory owns the writes; an extension only listens. Each hook defaults to a no-op,
so an extension overrides just the events it cares about. The registry calls every
extension on the writer's thread, so a hook must be quick, and it isolates each
call: a raising extension is logged and never fails the write or the others.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

_logger = logging.getLogger(__name__)


class FactoryExtension:
    """Base class for Factory observers; every hook is a no-op until overridden."""

    def on_ticket_created(self, project_id: str, ticket: Any) -> None:
        """A ticket was created in *project_id*."""

    def on_ticket_updated(
        self, project_id: str, ticket: Any, changed_fields: frozenset[str]
    ) -> None:
        """A ticket's *changed_fields* were written."""

    def on_ticket_events(self, project_id: str, events: Sequence[Any]) -> None:
        """A committed ticket write recorded *events*."""

    def on_turn_ended(self, event: Any) -> None:
        """A Factory session's turn ended."""

    def on_runner_disconnected(self, session_id: str, host_id: str | None = None) -> None:
        """The runner serving *session_id* went away."""

    def on_host_reconnected(self, host_id: str) -> None:
        """A host came back after a disconnect."""

    def on_permission_prompt_changed(
        self,
        session_id: str,
        prompt_id: str | None,
        pending: bool,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        """A permission prompt on *session_id* opened (``pending``) or was answered."""

    def should_suppress_coordinator_wake(
        self, project_id: str, ticket_id: str, event_kind: str
    ) -> bool:
        """Whether this ticket event must not wake the project's coordinator."""
        del project_id, ticket_id, event_kind
        return False


class FactoryExtensionRegistry:
    """The extensions one Factory runtime tells about its events. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._extensions: tuple[FactoryExtension, ...] = ()

    def register(self, ext: FactoryExtension) -> None:
        """Add *ext*; registering the same extension twice keeps one entry."""
        with self._lock:
            if not any(existing is ext for existing in self._extensions):
                self._extensions = (*self._extensions, ext)

    def unregister(self, ext: FactoryExtension) -> None:
        """Remove *ext*; an unknown extension is ignored."""
        with self._lock:
            self._extensions = tuple(e for e in self._extensions if e is not ext)

    def list_extensions(self) -> tuple[FactoryExtension, ...]:
        """The registered extensions, in registration order."""
        return self._extensions

    def __bool__(self) -> bool:
        return bool(self._extensions)

    def _each(self, hook: str, call: Callable[[FactoryExtension], object]) -> None:
        for ext in self._extensions:
            try:
                call(ext)
            except Exception:
                _logger.exception("Factory extension %s failed in %s", type(ext).__name__, hook)

    def emit_ticket_created(self, project_id: str, ticket: Any) -> None:
        self._each("on_ticket_created", lambda ext: ext.on_ticket_created(project_id, ticket))

    def emit_ticket_updated(
        self, project_id: str, ticket: Any, changed_fields: frozenset[str]
    ) -> None:
        fields = frozenset(changed_fields)
        self._each(
            "on_ticket_updated", lambda ext: ext.on_ticket_updated(project_id, ticket, fields)
        )

    def emit_ticket_events(self, project_id: str, events: Sequence[Any]) -> None:
        if not events:
            return
        batch = tuple(events)
        self._each("on_ticket_events", lambda ext: ext.on_ticket_events(project_id, batch))

    def emit_turn_ended(self, event: Any) -> None:
        self._each("on_turn_ended", lambda ext: ext.on_turn_ended(event))

    def emit_runner_disconnected(self, session_id: str, host_id: str | None = None) -> None:
        self._each(
            "on_runner_disconnected",
            lambda ext: ext.on_runner_disconnected(session_id, host_id),
        )

    def emit_host_reconnected(self, host_id: str) -> None:
        self._each("on_host_reconnected", lambda ext: ext.on_host_reconnected(host_id))

    def emit_permission_prompt_changed(
        self,
        session_id: str,
        prompt_id: str | None,
        pending: bool,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        self._each(
            "on_permission_prompt_changed",
            lambda ext: ext.on_permission_prompt_changed(session_id, prompt_id, pending, payload),
        )

    def should_suppress_coordinator_wake(
        self, project_id: str, ticket_id: str, event_kind: str
    ) -> bool:
        """Whether any extension suppresses this wake; a raising extension doesn't."""
        for ext in self._extensions:
            try:
                if ext.should_suppress_coordinator_wake(project_id, ticket_id, event_kind):
                    return True
            except Exception:
                _logger.exception(
                    "Factory extension %s failed in should_suppress_coordinator_wake",
                    type(ext).__name__,
                )
        return False
