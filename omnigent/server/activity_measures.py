"""Measure events: tickets filed, finished and reopened, asks of people, and prompts.

These go to the activity observer (see :mod:`omnigent.server.activity_logging`) as
logs with only ids, counts, enumerated values and timestamps in ``attributes``, and no
``request``, ``body`` or ``conversation``, so an observer can store them as they are.
A ticket's events are read from the events its write committed, and a prompt's from
the elicitation publish path, so every writer and harness reports them the same way.
Both can run off the event loop; the log is then handed to the loop, as the observer
expects.

:class:`MeasureLogObserver` is an observer that writes only these, one JSON line each,
to the Python log; the Databricks Apps deploy installs it, and ``omnigent server`` does
when :data:`MEASURE_LOG_ENV` is set. A stage edit that moves many
tickets at once records no per-ticket event, so its finishes and reopens aren't counted.
Nor are writes that tell no ticket listener: the board scan clearing an ask when its pull
request merges, tickets an automation files, the asks the failure watch raises with the
label alone, and the budget heads-up closing itself. An agent that changes the text of
its open ask raises it again. Prompts are tracked per server process, so a request
re-published after a restart counts again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from omnigent.server.activity_logging import Attribute, has_server_activity_observer, log_activity

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange
    from omnigent.planes.project_records import TicketEvent
    from omnigent.server.activity_logging import ActivityLog

TICKET_FILED = "ticket.filed"
TICKET_FINISHED = "ticket.finished"
TICKET_REOPENED = "ticket.reopened"
ASK_RAISED = "ticket.ask_raised"
ASK_ANSWERED = "ticket.ask_answered"
PROMPT_RAISED = "session.prompt_raised"
PROMPT_RESOLVED = "session.prompt_resolved"
#: A late write in a person's chat turn refused, or let through because they asked for it.
INLINE_JOB_GUARD = "session.inline_job_guard"

MEASURES = frozenset(
    {
        TICKET_FILED,
        TICKET_FINISHED,
        TICKET_REOPENED,
        ASK_RAISED,
        ASK_ANSWERED,
        PROMPT_RAISED,
        PROMPT_RESOLVED,
        INLINE_JOB_GUARD,
    }
)
#: The logger :class:`MeasureLogObserver` writes to.
MEASURE_LOGGER = "omnigent.measures"
#: Set to ``1`` or ``true`` for ``omnigent server`` to write measures to its log.
MEASURE_LOG_ENV = "OMNIGENT_MEASURE_LOG"

_OUTCOMES = frozenset({"done", "cancelled"})
_SIGN_OFFS = frozenset({"product-ok", "risk-ok", "owner-ok", "push-ok", "approved"})
_ASK_REASONS = _SIGN_OFFS | {"question"}
_CLEARED_BY = _SIGN_OFFS | {"comment", "merge"}
#: ``omnigent.factory.asks.ASK_REWORDED_PAYLOAD_KEY``, read without loading the Factory.
ASK_REWORDED_PAYLOAD_KEY = "reworded"
_PROMPT_ACTIONS = frozenset({"accept", "decline", "cancel"})
_PROMPT_MODES = frozenset({"form", "url"})
#: Open prompts remembered so a re-published request isn't counted again.
PROMPTS_TRACKED_MAX = 10_000

Measure = tuple[str, dict[str, Attribute]]


def _enum(value: object, allowed: frozenset[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _ticket_attributes(event: TicketEvent) -> dict[str, Attribute]:
    actor = event.actor
    if actor.session_id is not None or actor.agent_id is not None:
        kind = "agent"
    elif actor.user_id is not None:
        kind = "person"
    else:
        kind = "system"
    return {
        "project_id": event.project_id,
        "ticket_id": event.ticket_id,
        "event_id": event.id,
        "actor": kind,
        "agent_id": actor.agent_id,
        "actor_session_id": actor.session_id,
        "at": event.created_at,
    }


def _completes(stage: object) -> bool | None:
    if not isinstance(stage, Mapping):
        return None
    flag = stage.get("is_complete")
    return flag if isinstance(flag, bool) else None


def ticket_measures(events: Sequence[TicketEvent]) -> list[Measure]:
    """The measure events one ticket write's committed *events* record, in order.

    An ask answered in a write that records it on more than one event counts once.
    """
    measures: list[Measure] = []
    answered = False
    # Each event of an answer may carry how it was answered, or only that it was.
    cleared_by = next(
        (event.payload["cleared_by"] for event in events if "cleared_by" in event.payload),
        None,
    )
    for event in events:
        payload = event.payload
        base = _ticket_attributes(event)
        if event.kind == "created":
            measures.append((TICKET_FILED, base))
        elif event.kind == "ask" and payload.get(ASK_REWORDED_PAYLOAD_KEY) is not True:
            responders = payload.get("responders")
            measures.append(
                (
                    ASK_RAISED,
                    {
                        **base,
                        "reason": _enum(payload.get("reason"), _ASK_REASONS) or "question",
                        "responders": len(responders) if isinstance(responders, list) else 0,
                    },
                )
            )
        if event.kind in ("updated", "comment") and not answered:
            if "cleared_by" in payload or payload.get("cleared_needs_human") is True:
                answered = True
                measures.append(
                    (ASK_ANSWERED, {**base, "cleared_by": _enum(cleared_by, _CLEARED_BY)})
                )
        if event.kind != "updated":
            continue
        moved_to = payload.get("stage")
        now_complete = _completes(moved_to)
        before = _completes(payload.get("previous_stage"))
        if not isinstance(moved_to, Mapping) or now_complete is None or now_complete == before:
            continue
        stage = {"stage_id": str(moved_to.get("id"))}
        if now_complete:
            outcome = _enum(moved_to.get("outcome"), _OUTCOMES) or "done"
            measures.append((TICKET_FINISHED, {**base, **stage, "outcome": outcome}))
        elif before is True:
            measures.append((TICKET_REOPENED, {**base, **stage}))
    return measures


class PromptMeasures:
    """Turn the elicitation publish path's events into raised and resolved prompts.

    A request is counted once per id: re-publishing it, or a copy mirrored onto an
    ancestor session's stream, isn't counted again, and only a request it counted
    is reported resolved.
    """

    def __init__(self, *, tracked_max: int = PROMPTS_TRACKED_MAX) -> None:
        self._lock = threading.Lock()
        self._open: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._tracked_max = tracked_max

    def measure(self, conversation_id: str, event: Mapping[str, Any]) -> Measure | None:
        """The measure *event* records on *conversation_id*, or ``None``."""
        elicitation_id = event.get("elicitation_id")
        if not isinstance(elicitation_id, str) or not elicitation_id:
            return None
        key = (conversation_id, elicitation_id)
        now = time.time()
        base: dict[str, Attribute] = {
            "session_id": conversation_id,
            "elicitation_id": elicitation_id,
            "at": int(now),
        }
        event_type = event.get("type")
        if event_type == "response.elicitation_request":
            params = event.get("params")
            params = params if isinstance(params, Mapping) else {}
            if params.get("target_session_id") not in (None, conversation_id):
                return None
            with self._lock:
                if key in self._open:
                    return None
                self._open[key] = now
                while len(self._open) > self._tracked_max:
                    self._open.popitem(last=False)
            return PROMPT_RAISED, {**base, "mode": _enum(params.get("mode"), _PROMPT_MODES)}
        if event_type == "response.elicitation_resolved":
            with self._lock:
                raised_at = self._open.pop(key, None)
            if raised_at is None:
                return None
            action = _enum(event.get("action"), _PROMPT_ACTIONS)
            # Several paths resolve an answered prompt without its verdict; only an
            # unanswered one says so.
            answered = action is not None or event.get("reason") != "unanswered"
            return PROMPT_RESOLVED, {
                **base,
                "action": action,
                "answered": answered,
                "wait_ms": max(0, int((now - raised_at) * 1000)),
            }
        return None


class _LoopHandoff:
    """Log on the event loop the measures were installed from, from any thread."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def __call__(self, measures: Sequence[Measure]) -> None:
        if not measures:
            return
        try:
            on_loop = asyncio.get_running_loop() is self._loop
        except RuntimeError:
            on_loop = False
        if on_loop:
            _log(measures)
            return
        with contextlib.suppress(RuntimeError):  # The loop closed; the server is stopping.
            self._loop.call_soon_threadsafe(_log, measures)


def _log(measures: Sequence[Measure]) -> None:
    for name, attributes in measures:
        session_id = attributes.get("session_id")
        log_activity(
            name,
            session_id=session_id if isinstance(session_id, str) else None,
            **{key: value for key, value in attributes.items() if key != "session_id"},
        )


def observe_inline_job_guard(session_id: str, outcome: str, tool: str) -> None:
    """Report the inline-job guard refusing a write, or a person's override letting it run.

    Called on the event loop, as the observer expects.
    """
    if has_server_activity_observer():
        _log(
            [
                (
                    INLINE_JOB_GUARD,
                    {
                        "session_id": session_id,
                        "outcome": outcome,
                        "tool": tool,
                        "at": time.time(),
                    },
                )
            ]
        )


_prompts: PromptMeasures | None = None
_handoff: _LoopHandoff | None = None


def observe_prompt(conversation_id: str, event: Mapping[str, Any]) -> None:
    """Report a prompt request or resolution from the elicitation publish path."""
    prompts, handoff = _prompts, _handoff
    if prompts is None or handoff is None or not has_server_activity_observer():
        return
    measured = prompts.measure(conversation_id, event)
    if measured is not None:
        handoff([measured])


def install_activity_measures(factory: FactoryRuntime | None) -> Callable[[], None]:
    """Start reporting measures from the running loop; returns a function that stops it."""
    global _prompts, _handoff
    handoff = _LoopHandoff(asyncio.get_running_loop())
    _prompts, _handoff = PromptMeasures(), handoff

    def on_ticket_write(change: TicketActivityChange) -> None:
        if has_server_activity_observer() and change.events:
            handoff(ticket_measures(change.events))

    remove = factory.on_ticket_events(on_ticket_write) if factory is not None else None

    def uninstall() -> None:
        global _prompts, _handoff
        if remove is not None:
            remove()
        if _handoff is handoff:
            _prompts, _handoff = None, None

    return uninstall


class MeasureLogObserver:
    """An activity observer that writes each measure as one JSON line to the Python log.

    Other activity carries request bodies and session content, so it isn't written.
    """

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._logger = logger or logging.getLogger(MEASURE_LOGGER)

    def handle(self, activity: ActivityLog) -> None:
        """Write *activity* when it's a measure."""
        if activity.name not in MEASURES:
            return
        record: dict[str, Attribute] = {
            "measure": activity.name,
            "session_id": activity.session_id,
        }
        record.update(activity.attributes)
        self._logger.info("measure %s", json.dumps(record, sort_keys=True, separators=(",", ":")))


def measure_log_observer_from_env() -> MeasureLogObserver | None:
    """A :class:`MeasureLogObserver` when :data:`MEASURE_LOG_ENV` is on, else ``None``."""
    value = os.environ.get(MEASURE_LOG_ENV, "").strip().lower()
    return MeasureLogObserver() if value in ("1", "true", "yes") else None
