"""An agent's own chat and its standing jobs, for the failure watch: when they keep failing.

The rest of the watch looks after the sessions that work an agent's tasks. The owner's own
chat with the agent, and the automations aimed at it, fail outside any task, so nothing on
the board says so. Each pass reads both for the agents it visits:

* the owner's chat with the agent, when its last :data:`CHAT_FAILS_TO_FLAG` turns or more
  failed with the same error and the session still reads as failed;
* each active automation on the agent, when its last :data:`JOB_FAILS_TO_FLAG` finished
  runs or more failed.

Either files one task on the agent's board, flagged Stuck with a question for the owner,
the same flag the watch puts on a task whose worker keeps failing, so it shows under
Needs you. A label on that task names what it is about, so the next pass finds it and
files nothing more. The task is a notice, not work: nothing wakes or starts the board's
roles over it (see :mod:`omnigent.omni_agents.watch_flags`). Once the chat answers or a run
succeeds, or the chat or job is gone, the task is closed as done with one line saying so;
a later failure files a new one.

A turn the runner was cut from (a restart or a lost connection) neither failed nor
answered, so it is passed over.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.factory.stages import CANCELLED, project_stages
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from omnigent.factory.ticket_card_status import _agent_state
from omnigent.omni_agents import agent_block, agent_name
from omnigent.omni_agents.failure_watch import (
    _LASTING_FAILURES,
    _RUNNER_CUT_CODES,
    _SESSION_LABEL_KEYS,
    MARKER_KEY,
    STUCK_LABEL,
    SYSTEM_ACTOR_NAME,
    budget_used_up,
)
from omnigent.omni_agents.hand_offs import message_text
from omnigent.omni_agents.watch_flags import WATCH_FLAG_AGENT_ID, WATCH_FLAG_LABEL
from omnigent.planes.project_records import EventActor, Ticket, TicketChange, factory_settings
from omnigent.runner.launch_failure import classify_native_turn_error, is_budget_exhausted_reply

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project, ScheduledTask, ScheduledTaskRun
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: Failed turns in a row, with the same error, that say the chat has stopped.
CHAT_FAILS_TO_FLAG = 2
#: Failed runs in a row that say a standing job has stopped working.
JOB_FAILS_TO_FLAG = 3
#: On a task this module filed: what it is about, ``chat:<session id>`` or ``job:<task id>``.
OWN_FAILURE_LABEL = WATCH_FLAG_LABEL
#: The marker cycle of this module's flags and lines.
OWN_CYCLE = "own"

#: The owner's chats on the agent read for its thread, most recently active first. A
#: failing chat is updated on every failed turn, so it stays near the top.
_CHAT_SCAN = 60
#: Items of a chat read for its recent turns.
_CHAT_ITEMS_READ = 60
_RUNS_READ = 10
_AUTOMATIONS_READ = 100
#: Open-ticket pages read for this module's tasks the first time a board is visited; after
#: that each task is followed by its id, so a busy board's newer tickets don't hide it.
_TICKET_PAGES = 20
_EVENTS_READ = 50
#: Turn errors that mean the runner went away under the chat, not that the turn failed.
_CUT_CODES = frozenset({*_RUNNER_CUT_CODES, "server_restarted"})
_LABEL_MAX = 200
#: A run's error code, in the person's words.
_RUN_CAUSES = {
    "no_first_output": "no output",
    "budget_exhausted": "its model's budget is used up",
    "timeout": "timed out",
    "turn_failed": "it stopped with an error",
    "source_unreachable": "a source couldn't be reached",
    "check_step_failed": "a step of its check failed",
    "cost_budget_reached": "it reached its cost cap",
}
_BUDGET_CODE = "budget_exhausted"
_CHAT_BUDGET_STEP = "Raise that budget or pick another model for the chat."
_CHAT_STEP = "Open the chat to see the error."
_CHAT_CLOSES = "This closes by itself once the chat answers again."
_JOB_STEP = "Open its runs to see why, then fix or pause it."
_JOB_CLOSES = "This closes by itself once a run succeeds."

#: Flags a ticket Stuck with a question, as :meth:`FailureWatch._flag_stuck` does.
FlagStuck = Callable[..., Awaitable[bool]]

#: What a pass found for a chat or job that isn't failing: it works, or it is gone.
WORKING = "working"
GONE = "gone"
#: Neither: nothing yet to go by, so an open flag stays as it is.
_UNKNOWN = "unknown"


@dataclass(frozen=True)
class OwnFailure:
    """One thing of the agent's own that keeps failing, and what the owner is told."""

    key: str
    #: The flag's sentence, without its full stop.
    sentence: str
    step: str
    closes: str

    @property
    def question(self) -> str:
        return f"{self.sentence}. {self.step} {self.closes}"


@dataclass(frozen=True)
class _Turn:
    #: ``None`` for a turn that answered; the error's code otherwise, ``""`` when the turn
    #: ended with nothing written and no error recorded. :data:`_CUT_CODES` for a turn the
    #: runner was cut from.
    code: str | None
    message: str = ""


def _turns(items: Sequence[Any]) -> list[_Turn]:
    """The chat's whole turns in *items* (newest first), newest first.

    A turn starts at a person's message. Its error item, or a reply that is the budget's
    plain line, makes it failed; any other reply makes it answered.
    """
    turns: list[_Turn] = []
    error: tuple[str, str] | None = None
    last_reply: str | None = None
    for item in items:
        role = getattr(item.data, "role", None)
        if item.type == "error" and getattr(item.data, "level", None) != "info":
            code = str(getattr(item.data, "code", "") or "")
            message = str(getattr(item.data, "message", "") or "")
            if error is None:
                error = (
                    code if code in _CUT_CODES else classify_native_turn_error(code, message),
                    message,
                )
        elif item.type == "message" and role == "assistant":
            if last_reply is None:
                last_reply = message_text(item)
        elif item.type == "message" and role == "user":
            if error is not None:
                turns.append(_Turn(*error))
            elif last_reply is not None and is_budget_exhausted_reply(last_reply):
                turns.append(_Turn(_BUDGET_CODE, last_reply))
            elif last_reply is not None:
                turns.append(_Turn(None))
            else:
                turns.append(_Turn(""))
            error, last_reply = None, None
    return turns


def failing_turns(session: Conversation, items: Sequence[Any]) -> tuple[str, str, int]:
    """The error the chat's latest turns failed with, its message, and how many in a row.

    *items* are newest first. The newest turn's error comes from the session's own record
    when the turn wrote none. Turns the runner was cut from are passed over; one that wrote
    nothing at all, or failed otherwise, ends the run. ``("", "", 0)`` when the newest turn
    answered.
    """
    turns = _turns(items)
    if turns and not turns[0].code and turns[0].code is not None:
        label_code = session.labels.get("omnigent.last_task_error_code") or ""
        label_message = session.labels.get("omnigent.last_task_error_message") or ""
        if label_code in _CUT_CODES:
            turns[0] = _Turn(label_code)
        elif label_code:
            turns[0] = _Turn(classify_native_turn_error(label_code, label_message), label_message)
    turns = [turn for turn in turns if turn.code not in _CUT_CODES]
    if not turns or not turns[0].code:
        return "", "", 0
    code, message = turns[0].code, turns[0].message
    count = 0
    for turn in turns:
        if turn.code != code:
            break
        count += 1
    return code, message, count


def chat_failed(session: Conversation, now: float) -> bool:
    """Whether *session* reads as failed, before any of its items is read."""
    return _agent_state(session, int(now)) in ("error", "failed")


def chat_failure(
    name: str, session: Conversation, items: Sequence[Any], now: float
) -> OwnFailure | None:
    """The flag for *name*'s chat *session*, when it has stopped, else ``None``."""
    if not chat_failed(session, now):
        return None
    code, message, count = failing_turns(session, items)
    if count < CHAT_FAILS_TO_FLAG:
        return None
    if code == _BUDGET_CODE:
        cause = budget_used_up(message) or "its model's budget is used up"
        step = _CHAT_BUDGET_STEP
    else:
        lasting = _LASTING_FAILURES.get(code)
        cause = (
            f"its turns keep failing with a {lasting}"
            if lasting and lasting.startswith("model error")
            else f"its last {count} turns failed ({lasting or code.replace('_', ' ')})"
        )
        step = _CHAT_STEP
    return OwnFailure(
        key=f"chat:{session.id}",
        sentence=f"{name}'s chat has stopped: {cause}",
        step=step,
        closes=_CHAT_CLOSES,
    )


def _finished(runs: Sequence[ScheduledTaskRun]) -> list[ScheduledTaskRun]:
    return [run for run in runs if run.status in ("succeeded", "failed")]


def job_failure(
    name: str, task: ScheduledTask, runs: Sequence[ScheduledTaskRun]
) -> OwnFailure | None:
    """The flag for *task*, newest *runs* first, when its latest runs keep failing."""
    from omnigent.omni_agents.automations import is_sweep

    finished = _finished(runs)
    count = 0
    for run in finished:
        if run.status != "failed":
            break
        count += 1
    if count < JOB_FAILS_TO_FLAG:
        return None
    code = finished[0].error_code or ""
    cause = _RUN_CAUSES.get(code) or (code.replace("_", " ") if code else "an error")
    job = "scheduled sweep" if is_sweep(task) else f'scheduled job "{task.name}"'
    return OwnFailure(
        key=f"job:{task.id}",
        sentence=f"{name}'s {job} has failed {count} runs in a row ({cause})",
        step=_JOB_STEP,
        closes=_JOB_CLOSES,
    )


class OwnFailureWatch:
    """Flag an agent's own chat or standing job that keeps failing, once, and lift it after.

    :param flag: The watch's own Stuck flag, so this flag reads and routes like its others.
    """

    def __init__(
        self,
        factory: FactoryRuntime,
        conversations: ConversationStore,
        flag: FlagStuck,
        clock: Callable[[], float],
    ) -> None:
        self._factory = factory
        self._conversations = conversations
        self._flag = flag
        self._clock = clock
        #: Per board read once: its open tasks of this module's, by key, as ticket ids.
        self._filed: dict[str, dict[str, str]] = {}

    async def check(self, project: Project) -> None:
        """One look at *project*'s own chat and standing jobs, when it is an agent's."""
        if agent_block(project.config) is None:
            return
        name = agent_name(project.name, project.config)
        found: dict[str, OwnFailure | str] = {}
        jobs_read = False
        try:
            found.update(await self._chats(project, name))
        except Exception:
            _logger.warning("Failure watch couldn't read an agent's chat", exc_info=True)
        try:
            found.update(await self._jobs(project, name))
            jobs_read = True
        except Exception:
            _logger.warning("Failure watch couldn't read an agent's jobs", exc_info=True)
        flagged = await self._open_flags(project)
        for key, ticket in flagged.items():
            if key.startswith("chat:") and key not in found:
                # A chat the recent ones didn't include is read on its own.
                try:
                    found[key] = await self._chat(name, key.removeprefix("chat:"))
                except Exception:
                    _logger.warning("Failure watch couldn't read a flagged chat", exc_info=True)
                    continue
            elif key.startswith("job:") and key not in found:
                if not jobs_read:
                    continue
                # Deleted, paused or no longer the agent's: nothing is left to wait for.
                found[key] = GONE
            now = found.get(key)
            if isinstance(now, OwnFailure):
                await self._reflag(project, ticket, now)
            elif now in (WORKING, GONE):
                await self._close(project, ticket, key, name, gone=now == GONE)
        for key, failure in found.items():
            if isinstance(failure, OwnFailure) and key not in flagged:
                await self._raise(project, failure)

    async def _chat(self, name: str, session_id: str) -> OwnFailure | str:
        session = await asyncio.to_thread(
            self._conversations.get_conversation, session_id, label_keys=_SESSION_LABEL_KEYS
        )
        if session is None or session.archived:
            return GONE
        return await self._chat_state(name, session, self._clock())

    async def _chat_state(self, name: str, session: Conversation, now: float) -> OwnFailure | str:
        # A chat that doesn't read as failed costs no read of its items.
        if not chat_failed(session, now):
            return WORKING
        items = await asyncio.to_thread(
            self._conversations.list_items, session.id, limit=_CHAT_ITEMS_READ, order="desc"
        )
        return chat_failure(name, session, items.data, now) or WORKING

    async def _chats(self, project: Project, name: str) -> dict[str, OwnFailure | str]:
        from omnigent.server.omni_agents import THREAD_LABEL_KEY

        if not project.user_id or not project.name:
            return {}
        page = await asyncio.to_thread(
            self._conversations.list_conversations,
            limit=_CHAT_SCAN,
            kind="default",
            owned_by=project.user_id,
            project=project.name,
            sort_by="updated_at",
            order="desc",
        )
        ids = [session.id for session in page.data if session.project_id == project.id]
        if not ids:
            return {}
        sessions = await asyncio.to_thread(
            self._conversations.get_conversations,
            ids,
            label_keys=(*_SESSION_LABEL_KEYS, THREAD_LABEL_KEY),
        )
        found: dict[str, OwnFailure | str] = {}
        now = self._clock()
        for session in sessions.values():
            if session.archived or session.labels.get(THREAD_LABEL_KEY) != project.id:
                continue
            found[f"chat:{session.id}"] = await self._chat_state(name, session, now)
        return found

    async def _jobs(self, project: Project, name: str) -> dict[str, OwnFailure | str]:
        store = getattr(self._factory, "scheduled_task_store", None)
        if store is None:
            return {}
        tasks, _ = await asyncio.to_thread(
            store.list_for_project, project.id, limit=_AUTOMATIONS_READ
        )
        found: dict[str, OwnFailure | str] = {}
        for task in tasks:
            if task.kind != "automation" or task.state != "active":
                continue
            runs, _ = await asyncio.to_thread(store.list_runs, task.id, limit=_RUNS_READ)
            if not _finished(runs):
                # Nothing finished to go by yet: neither failing nor working.
                found[f"job:{task.id}"] = _UNKNOWN
                continue
            found[f"job:{task.id}"] = job_failure(name, task, runs) or WORKING
        return found

    async def _open_flags(self, project: Project) -> dict[str, Ticket]:
        """This module's open tasks on the board, by what each is about."""
        settings = await asyncio.to_thread(factory_settings, project.config)
        open_stages = {
            stage.id for stage in project_stages(settings).stages if not stage.is_complete
        }
        filed = self._filed.get(project.id)
        if filed is None:
            filed = await self._scan_flags(project, sorted(open_stages))
            self._filed[project.id] = filed
        flagged: dict[str, Ticket] = {}
        for key, ticket_id in list(filed.items()):
            ticket = await asyncio.to_thread(
                self._factory.tickets.get_ticket, project.id, ticket_id
            )
            if ticket is None or ticket.stage_id not in open_stages or _flag_key(ticket) != key:
                del filed[key]
                continue
            flagged[key] = ticket
        return flagged

    async def _scan_flags(self, project: Project, stages: Sequence[str]) -> dict[str, str]:
        filed: dict[str, str] = {}
        after = None
        for _ in range(_TICKET_PAGES):
            page = await asyncio.to_thread(
                self._factory.tickets.scan_ticket_page, project.id, stages, after=after
            )
            for ticket in page.items:
                if key := _flag_key(ticket):
                    filed.setdefault(key, ticket.id)
            after = page.next_cursor
            if after is None:
                break
        return filed

    def _actor(self, project: Project) -> EventActor:
        return EventActor(user_id=project.user_id, agent_id=WATCH_FLAG_AGENT_ID)

    async def _raise(self, project: Project, failure: OwnFailure) -> None:
        settings = await asyncio.to_thread(factory_settings, project.config)
        initial = project_stages(settings).initial.id
        ticket, events, _ = await asyncio.to_thread(
            self._factory.tickets.create_ticket_recording,
            project.id,
            title=failure.sentence[:_LABEL_MAX],
            description=failure.question,
            actor=self._actor(project),
            stage_id=initial,
            labels=[{"key": OWN_FAILURE_LABEL, "value": failure.key[:_LABEL_MAX]}],
            requested_by=project.user_id,
        )
        self._filed.setdefault(project.id, {})[failure.key[:_LABEL_MAX]] = ticket.id
        self._factory.ticket_events_written(ticket, events)
        await self._flag_ticket(project, ticket, failure)

    async def _flag_ticket(self, project: Project, ticket: Ticket, failure: OwnFailure) -> None:
        await self._flag(
            project,
            ticket,
            self._actor(project),
            reason=failure.sentence,
            question=failure.question,
            marker={"kind": "stuck", "cycle": OWN_CYCLE, "flag": failure.key},
        )

    async def _reflag(self, project: Project, ticket: Ticket, failure: OwnFailure) -> None:
        """Flag a filed task whose flag never landed; one a person cleared stays clear."""
        if any(label.get("key") in (STUCK_LABEL, NEEDS_HUMAN_LABEL) for label in ticket.labels):
            return
        events = await asyncio.to_thread(
            self._factory.tickets.list_events, project.id, ticket.id, limit=_EVENTS_READ
        )
        if any(_own_marker(event, "stuck") for event in events.items):
            return
        await self._flag_ticket(project, ticket, failure)

    async def _close(
        self, project: Project, ticket: Ticket, key: str, name: str, *, gone: bool
    ) -> None:
        settings = await asyncio.to_thread(factory_settings, project.config)
        done = next(
            (stage for stage in project_stages(settings).end_stages if stage.outcome != CANCELLED),
            None,
        )
        if done is None:
            return
        chat = key.startswith("chat:")
        if gone:
            text = (
                f"{name}'s chat is no longer watched: it was archived or deleted."
                if chat
                else f"{name}'s scheduled job is no longer watched: it was paused or deleted."
            )
        else:
            text = (
                f"{name}'s chat is answering again."
                if chat
                else f"{name}'s scheduled job is running again."
            )

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if locked.stage_id == done.id:
                return TicketChange()
            labels = [
                label
                for label in locked.labels
                if label.get("key") not in (STUCK_LABEL, NEEDS_HUMAN_LABEL)
            ]
            return TicketChange(
                stage_id=done.id,
                labels=labels,
                payload={
                    "text": text,
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": "own_back", "cycle": OWN_CYCLE, "flag": key},
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket,
            project.id,
            ticket.id,
            actor=self._actor(project),
            edit=edit,
        )
        self._filed.get(project.id, {}).pop(key, None)
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])


def _flag_key(ticket: Ticket) -> str:
    return next(
        (
            str(label.get("value") or "")
            for label in ticket.labels
            if label.get("key") == OWN_FAILURE_LABEL
        ),
        "",
    )


def _own_marker(event: Any, kind: str) -> bool:
    marker = (getattr(event, "payload", None) or {}).get(MARKER_KEY)
    return (
        isinstance(marker, dict)
        and marker.get("kind") == kind
        and marker.get("cycle") == OWN_CYCLE
    )
