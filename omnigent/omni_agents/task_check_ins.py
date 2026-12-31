"""Task check-ins: a recorded task's chat hears what's new on it every so often.

When the person asks an Omni Agent for a task that its own workers do, a check-in is made
for it: a scheduled task that fires on :data:`CHECK_IN_RRULE` and wakes the chat that
recorded the task. Each fire posts only what's new since the last one, as one short message
the chat's agent writes from a fenced digest the server builds from the board. A fire with
nothing new delivers nothing. The task's end (its done or Stuck line) deletes the check-in.

The check-in's state lives on the task as execution events, so a repeat never re-reports
what was already said, and the schedule's id is fixed by the task, so creating it twice
makes one schedule and stopping it needs no lookup.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from omnigent.db.db_models import current_workspace_id
from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
from omnigent.factory.instructions import fenced_data
from omnigent.factory.stages import project_stages
from omnigent.factory.sub_tasks import STUCK_LABEL, task_progress
from omnigent.factory.system_actors import TASK_PROGRESS_AGENT_ID
from omnigent.factory.ticket_store import NOTIFICATION_SKIPPED, EventActor, TicketChange
from omnigent.omni_agents.person_time import person_timezone
from omnigent.omni_agents.progress_cards import (
    last_card_done,
    open_asks,
    persons_chat,
    sub_task_title,
)
from omnigent.planes.project_records import factory_settings
from omnigent.server.proactive_agent import request_timezone

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.entities.conversation import Conversation
    from omnigent.entities.scheduled_task import ScheduledTask
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.planes.project_records import Ticket

_logger = logging.getLogger(__name__)

CHECK_IN_RRULE = "FREQ=MINUTELY;INTERVAL=15"
#: The ticket label that names its check-in schedule, so the schedule can be found from the task.
CHECK_IN_LABEL_KEY = "omni-check-in"
#: The payload key of a check-in's state on a task's execution event.
CHECK_IN_STATE_KEY = "omni_check_in"
_NAMESPACE = uuid.UUID("0b7a6c52-4f0e-4a7e-9d3b-6c1f2e8a9d41")
_PROMPT_START = "Omni task check-in: project "
_FALLBACK = "Tell me what's new on this task in one short message."
_NAME_CHARS = 120
#: Task events read back to find the newest check-in state.
_STATE_LOOKBACK = 200
#: Output events read per task or sub-task on each check-in.
_OUTPUT_READ = 50
_FACTS_CHARS = 3000
_FREQ_UNITS = {"MINUTELY": "minute", "HOURLY": "hour", "DAILY": "day"}


def check_in_id(project_id: str, ticket_id: str) -> str:
    """The check-in schedule's id for a task, fixed so two calls make one schedule."""
    return uuid.uuid5(_NAMESPACE, f"{current_workspace_id()}:{project_id}:{ticket_id}").hex


def check_in_interval(rrule: str) -> str:
    """How often a check-in rule fires, in words: "every 15 minutes"."""
    fields = dict(part.split("=", 1) for part in rrule.split(";") if "=" in part)
    unit = _FREQ_UNITS.get(fields.get("FREQ", ""))
    if unit is None:
        return "on its schedule"
    try:
        count = int(fields.get("INTERVAL", "1"))
    except ValueError:
        count = 1
    return f"every {unit}" if count == 1 else f"every {count} {unit}s"


def _prompt(project_id: str, ticket_id: str) -> str:
    return f"{_PROMPT_START}{project_id} ticket {ticket_id}. {_FALLBACK}"


@dataclass(frozen=True)
class _Marker:
    project_id: str
    ticket_id: str


def _marker(prompt: str | None) -> _Marker | None:
    """The project and ticket a check-in's prompt names, or ``None`` for any other task."""
    if not prompt or not prompt.startswith(_PROMPT_START):
        return None
    words = prompt[len(_PROMPT_START) :].split(" ", 3)
    if len(words) < 3 or words[1] != "ticket":
        return None
    return _Marker(project_id=words[0], ticket_id=words[2].rstrip("."))


def chip(task: ScheduledTask) -> dict[str, Any]:
    """The check-in as the chat's automation chip reads it, like a created automation."""
    return {
        "id": task.id,
        "name": task.name,
        "rrule": task.rrule,
        "timezone": task.timezone,
        "owner_user_id": task.user_id,
        "session_mode": task.session_mode,
    }


def _actor(project: Project) -> EventActor:
    return EventActor(user_id=project.user_id, agent_id=TASK_PROGRESS_AGENT_ID)


def _set_label(
    factory: FactoryRuntime, project: Project, ticket: Ticket, value: str | None
) -> None:
    """Set or clear the check-in label on the ticket as locked, so no other label is lost."""

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        labels = [label for label in locked.labels if label.get("key") != CHECK_IN_LABEL_KEY]
        if value is not None:
            labels.append({"key": CHECK_IN_LABEL_KEY, "value": value})
        return TicketChange(labels=labels)

    factory.tickets.edit_ticket(project.id, ticket.id, actor=_actor(project), edit=edit)


def _in_sandbox(host_store: Any | None, host_id: str | None) -> bool:
    # A run can only continue a sandbox session its own automation started, as Omni's daily
    # check-in notes; a sandboxed chat gets no check-in.
    if host_id is None or host_store is None:
        return False
    host = host_store.get_host(host_id)
    return host is not None and host.sandbox_provider is not None


def ensure(
    factory: FactoryRuntime,
    project: Project,
    ticket_id: str,
    chat: Conversation,
    *,
    host_store: Any | None = None,
) -> tuple[ScheduledTask, bool] | None:
    """The task's check-in, made if it isn't yet: ``(schedule, created)``, or ``None``.

    ``None`` when the chat isn't the person's own, the task is gone, or the schedule can't
    be made. Never raises: the hand-off it belongs to is recorded either way.
    """
    try:
        store = factory.scheduled_task_store
        if store is None or chat.agent_id is None or not persons_chat(factory, project, chat):
            return None
        ticket = factory.tickets.get_ticket(project.id, ticket_id)
        if ticket is None or ticket.number is None or _in_sandbox(host_store, chat.host_id):
            return None
        task_id = check_in_id(project.id, ticket.id)
        existing = store.get(task_id)
        if existing is not None:
            return None if existing.state == "deleted" else (existing, False)
        # Labeled first, so a schedule never exists without the label that names it.
        _set_label(factory, project, ticket, task_id)
        task = store.create(
            scheduled_task_id=task_id,
            name=f'Check in on "{ticket.title[:_NAME_CHARS]}"',
            prompt=_prompt(project.id, ticket.id),
            rrule=CHECK_IN_RRULE,
            user_id=project.user_id,
            agent_id=chat.agent_id,
            timezone=person_timezone(factory, chat) or request_timezone(None),
            overlap_mode="skip",
            session_mode="continue",
            session_id=chat.id,
            host_id=chat.host_id,
        )
        return task, True
    except Exception:  # The hand-off is recorded either way.
        _logger.warning("Couldn't set up a task's check-in", exc_info=True)
        return None


def _remove(
    factory: FactoryRuntime, task_id: str, project: Project | None, ticket: Ticket | None
) -> None:
    """Delete the check-in schedule *task_id* and, while the ticket exists, its label."""
    store = factory.scheduled_task_store
    if store is not None:
        existing = store.get(task_id)
        if existing is not None and existing.state != "deleted":
            store.delete(task_id)
    if project is not None and ticket is not None:
        _set_label(factory, project, ticket, None)


def stop(factory: FactoryRuntime, project: Project, ticket: Ticket) -> None:
    """Delete the task's check-in and its label; idempotent, and it never raises."""
    try:
        _remove(factory, check_in_id(project.id, ticket.id), project, ticket)
    except Exception:  # Ending the task still gets its line.
        _logger.warning("Couldn't stop a task's check-in", exc_info=True)


@dataclass
class _State:
    done: set[str] = field(default_factory=set)
    outputs: set[str] = field(default_factory=set)
    asks: set[str] = field(default_factory=set)

    def digest(self) -> str:
        parts = [
            "|".join(sorted(self.done)),
            "|".join(sorted(self.outputs)),
            "|".join(sorted(self.asks)),
        ]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _stored_state(factory: FactoryRuntime, project_id: str, ticket_id: str) -> _State | None:
    page = factory.tickets.list_events(
        project_id, ticket_id, limit=_STATE_LOOKBACK, newest_first=True
    )
    for event in page.items:
        payload = event.payload if isinstance(event.payload, dict) else {}
        state = payload.get(CHECK_IN_STATE_KEY)
        if isinstance(state, dict):
            return _State(
                done=set(map(str, state.get("done", []))),
                outputs=set(map(str, state.get("outputs", []))),
                asks=set(map(str, state.get("asks", []))),
            )
    return None


def _output_fact(project_id: str, payload: dict[str, Any]) -> tuple[str, str | None]:
    """A new output as a label and its link, a file's link being its content."""
    from omnigent.factory.files import content_path

    file_id = payload.get("file_id")
    if payload.get("type") == "file" and isinstance(file_id, str):
        name = payload.get("filename") or "file"
        return str(name), content_path(project_id, file_id)
    url = payload.get("url")
    label = payload.get("title") or payload.get("type") or "output"
    return str(label), url if isinstance(url, str) else None


@dataclass(frozen=True)
class _Plan:
    """What a fire does: stop the check-in, deliver nothing, or deliver *body*."""

    action: str  # "ended", "not_check_in", "nothing_new" or "post"
    chat_id: str | None = None
    body: str = ""
    state: _State | None = None
    stable_id: str = ""


def _plan(
    factory: FactoryRuntime, task: ScheduledTask, marker: _Marker
) -> tuple[_Plan, Project | None, Ticket | None]:
    """What the fire does for *task*, which the marker's prompt names as a check-in.

    A schedule is a check-in only when its id, owner and chat are the ones its task makes;
    any other is someone else's automation, and comes back ``not_check_in``. Once it is one,
    the task's end (gone, complete, Stuck, or no outcome chat) ends it.
    """
    from omnigent.omni_agents.task_outcomes import outcome_chat

    if task.id != check_in_id(marker.project_id, marker.ticket_id):
        return _Plan("not_check_in"), None, None
    project = factory.project(marker.project_id, refresh_gate=False)
    if project is None:
        return _Plan("ended"), None, None
    if task.user_id != project.user_id:
        return _Plan("not_check_in"), project, None
    ticket = factory.tickets.get_ticket(project.id, marker.ticket_id)
    if ticket is None or ticket.number is None:
        return _Plan("ended"), project, ticket
    stage = project_stages(factory_settings(project.config)).get(ticket.stage_id)
    if (stage is not None and stage.is_complete) or any(
        label.get("key") == STUCK_LABEL for label in ticket.labels
    ):
        return _Plan("ended"), project, ticket
    found = outcome_chat(factory, project, ticket)
    if found is None or found[1] is not None:
        return _Plan("ended"), project, ticket
    chat_id = found[0]
    if chat_id != task.session_id:
        return _Plan("not_check_in"), project, ticket
    store = factory.conversation_store
    _, sub_tasks = task_progress(factory, project, ticket)
    stored = _stored_state(factory, project.id, ticket.id) or _State()
    known_done = set(stored.done)
    if store is not None:
        known_done |= set(last_card_done(store, chat_id, ticket.id) or ())
    counted = [sub_task for sub_task in sub_tasks if sub_task.counted]
    done = [sub_task for sub_task in counted if sub_task.status == "done"]
    new_done = [sub_task for sub_task in done if sub_task.ref.ticket_id not in known_done]
    readable = [ticket] + [
        sub_task.ticket
        for sub_task in counted
        if sub_task.ticket is not None and sub_task.editable and not sub_task.hidden
    ]
    outputs: list[tuple[str, str, str | None]] = []
    for readable_ticket in readable:
        page = factory.tickets.list_events_of_kind(
            project.id, readable_ticket.id, "output", limit=_OUTPUT_READ
        )
        for event in page.items:
            if event.id not in stored.outputs:
                payload = event.payload if isinstance(event.payload, dict) else {}
                label, link = _output_fact(project.id, payload)
                outputs.append((event.id, label, link))
    asks = open_asks(factory, project, ticket)
    new_asks = [ask for ask in asks if ask["key"] not in stored.asks]
    if not (new_done or outputs or new_asks):
        return _Plan("nothing_new"), project, ticket
    next_step = next((sub_task_title(s) for s in counted if s.status != "done"), None)
    state = _State(
        done=known_done | {sub_task.ref.ticket_id for sub_task in done},
        outputs=stored.outputs | {event_id for event_id, _, _ in outputs},
        asks=stored.asks | {ask["key"] for ask in asks},
    )
    facts = [f"Task: T-{ticket.number} {ticket.title}"]
    facts += [f"Finished: {sub_task_title(sub_task)}" for sub_task in new_done]
    for _, label, link in outputs:
        facts.append(f"Found: {label}" + (f" (link: {link})" if link else ""))
    for ask in new_asks:
        facts.append(f"New question: {ask['title']}: {ask.get('question') or ''}")
    if next_step:
        facts.append(f"Next: {next_step}")
    facts.append(f"Questions waiting: {len(asks)}")
    if asks:
        facts.append(f"Waiting on you link: /c/{chat_id}?task=T-{ticket.number}")
    digest = fenced_data(
        "CHECK_IN", "Task and what is new", "\n".join(facts), max_chars=_FACTS_CHARS
    )
    text = (
        f"{_header()}\n"
        f"Check-in on T-{ticket.number}.\n\n"
        f"{digest}\n\n"
        "Write one short message to the person from these facts only: what finished, what was "
        "found (link each file by its name to its link), what's next, and how many questions "
        'wait (link "Waiting on you" to its link). Call no tools, and write nothing else.'
    )
    stable_id = hashlib.sha256(f"task-check-in:{ticket.id}:{state.digest()}".encode()).hexdigest()[
        :32
    ]
    return (
        _Plan("post", chat_id=chat_id, body=text, state=state, stable_id=stable_id),
        project,
        ticket,
    )


def _header() -> str:
    from omnigent.omni_agents.failure_watch import watch_notice_header

    return watch_notice_header("Task check-in")


def _save_state(
    factory: FactoryRuntime, project: Project, ticket: Ticket, state: _State, summary: str
) -> None:
    seed = f"task-check-in-state:{ticket.id}:{state.digest()}"
    factory.tickets.append_event(
        project.id,
        ticket.id,
        kind="execution",
        payload={
            "text": summary,
            CHECK_IN_STATE_KEY: {
                "done": sorted(state.done),
                "outputs": sorted(state.outputs),
                "asks": sorted(state.asks),
            },
        },
        actor=_actor(project),
        notification_state=NOTIFICATION_SKIPPED,
        event_id=uuid.uuid5(uuid.NAMESPACE_URL, f"omnigent:{seed}").hex,
    )


def _still_live(factory: FactoryRuntime, task_id: str, project_id: str, ticket_id: str) -> bool:
    """Whether the check-in is still wanted, re-read just before a wake is delivered."""
    store = factory.scheduled_task_store
    existing = store.get(task_id) if store is not None else None
    if existing is None or existing.state == "deleted":
        return False
    project = factory.project(project_id, refresh_gate=False)
    ticket = factory.tickets.get_ticket(project_id, ticket_id)
    if project is None or ticket is None:
        return False
    stage = project_stages(factory_settings(project.config)).get(ticket.stage_id)
    return not (stage is not None and stage.is_complete)


def _saved_in_chat(factory: FactoryRuntime, plan: _Plan) -> bool:
    from omnigent.server.startup_inputs import factory_input_saved

    return factory_input_saved(factory.conversation_store, plan.chat_id, plan.stable_id)


async def fire(app_state: Any, task: ScheduledTask, recorder: Any) -> bool:
    """Run a check-in fire; ``False`` when *task* isn't a check-in, so the fire goes on.

    Otherwise the fire ends here: it is skipped when the task ended or nothing is new, and
    delivers one wake to the chat when something is.
    """
    marker = _marker(task.prompt)
    if marker is None:
        return False
    factory = getattr(app_state, "factory", None)
    if factory is None:
        await recorder.finish(
            "skipped", error="Task check-ins are off.", error_code="check_in_off"
        )
        return True
    try:
        plan, project, ticket = await asyncio.to_thread(_plan, factory, task, marker)
    except Exception:  # The next fire plans it again.
        _logger.warning("Couldn't plan a task's check-in", exc_info=True)
        await recorder.finish(
            "failed", error="The check-in couldn't be planned.", error_code="check_in_error"
        )
        return True
    if plan.action == "not_check_in":
        return False
    ended_error = "The task has ended, so its check-in is off."
    if plan.action == "ended":
        await asyncio.to_thread(_remove, factory, task.id, project, ticket)
        await recorder.finish("skipped", error=ended_error, error_code="task_ended")
        return True
    if plan.action == "nothing_new":
        await recorder.finish(
            "skipped", error="Nothing new on the task.", error_code="nothing_new"
        )
        return True
    delivery = getattr(app_state, "turn_delivery", None)
    if delivery is None or project is None or ticket is None:
        await recorder.finish(
            "skipped", error="No chat can take the check-in.", error_code="check_in_undelivered"
        )
        return True
    from omnigent.planes.api import TurnDeliveryRequest
    from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
    from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY

    request = TurnDeliveryRequest(
        workspace_id=current_workspace_id(),
        project_id=project.id,
        user_id=project.user_id,
        stable_id=plan.stable_id,
        text=plan.body,
        automatic=FAILURE_WATCH_ORIGIN,
        label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
    )
    # The task may have ended while it was planned: its end must not be followed by a wake.
    if not await asyncio.to_thread(_still_live, factory, task.id, project.id, ticket.id):
        await asyncio.to_thread(_remove, factory, task.id, project, ticket)
        await recorder.finish("skipped", error=ended_error, error_code="task_ended")
        return True
    try:
        started = await delivery.deliver(plan.chat_id, request)
    except Exception:  # The next fire tries again.
        _logger.warning("Couldn't deliver a task's check-in", exc_info=True)
        await recorder.finish(
            "failed", error="The check-in wasn't delivered.", error_code="check_in_undelivered"
        )
        return True
    # A turn held for the chat's host comes back as None once it's saved there, so the chat
    # has it: only a turn that isn't saved is retried by the next fire.
    if not started and not await asyncio.to_thread(_saved_in_chat, factory, plan):
        await recorder.finish(
            "skipped", error="The chat held the check-in.", error_code="check_in_held"
        )
        return True
    assert plan.state is not None
    try:
        await asyncio.to_thread(
            _save_state,
            factory,
            project,
            ticket,
            plan.state,
            f"Checked in on T-{ticket.number}.",
        )
    except Exception:  # The wake is out; the state's miss is shown on the run.
        _logger.warning("Couldn't save a task's check-in state", exc_info=True)
        await recorder.finish(
            "failed",
            conversation_id=plan.chat_id,
            error="The check-in's state wasn't saved.",
            error_code="check_in_error",
        )
        return True
    await recorder.finish("succeeded", conversation_id=plan.chat_id)
    return True
