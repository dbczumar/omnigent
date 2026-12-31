"""Keep an agent board's workers alive, and never let one fail silently.

Every pass looks at each in-flight ticket on an agent's board: a ticket past its first
stage, not finished, assigned to a role. An agent's task stays in its first stage while
its worker runs, so there a ticket counts once a worker was started on it. It finds the
ticket's worker session and sorts it into one of four states:

* ok: running or idle, with recent progress on the ticket;
* prompt: waiting on a permission prompt, which only a person can answer;
* dead: missing, archived, closed, failed, disconnected or running on a lost runner;
* stalled: idle with no progress on the ticket for twice the stage's stall threshold,
  so the board scan's own reminder at one threshold has already gone unanswered.

A prompt gets one activity line, so the person who can answer sees why work paused.
A dead or stalled worker is restarted, at most :data:`MAX_RESTARTS` times (Urgent work
:data:`URGENT_MAX_RESTARTS`) and :data:`RESTART_COOLDOWN_S` apart. A worker with no live
session is started again through the per-ticket worker path. Otherwise the project's coordinator
(the router, usually the Lead) is asked to restart it with its own authority. When the
worker is the coordinator itself, the request goes to that session, which resumes it.
If the worker still isn't healthy after the last try, the ticket gets a ``stuck`` label
and ``needs-human``, once.

A board's coordinator and back office are checked on every pass too, with open work on the
board, since a quiet board writes no ticket to wake them. One that isn't running is started
again, and that's said on the board's oldest open ticket, or flagged there if it can't be.

A waiting ticket (a ``waiting`` or ``needs-human`` label) is never restarted for silence.
Its wait ends on its own first: a timed wait when its time passes, or the ticket it waits
on when that is done. A worker found dead during the wait is recorded and restarted once
the wait ends. The ``needs-human`` wait only ends when a person clears it.

Each restart, recovery or flag is one activity event whose payload carries a marker,
and the attempt count is read back from those markers. That keeps the state on the
ticket, where every replica and the person reading the log see the same thing.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import logging
import math
import os
import re
import socket
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from omnigent.entities import Conversation, Project
from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
from omnigent.factory.asks import ASK_EVENT, ASK_REWORDED_PAYLOAD_KEY, needs_human
from omnigent.factory.assignees import Roles, project_roles
from omnigent.factory.background import OwnedProjects, background_scope, project_owner_scope
from omnigent.factory.instructions import WRAPPER_TAGS, defuse_tags, fenced_data
from omnigent.factory.recovery_asks import (
    RESTARTS_DIDNT_HELP,
    STILL_DOWN_ASK_LABEL,
    router_is_down,
)
from omnigent.factory.runtime import IDENTITY_START_TIMEOUT_SECONDS, FactoryRuntime
from omnigent.factory.stages import Stages, project_stages
from omnigent.factory.stall import (
    HANDED_OFF_LABEL,
    NEEDS_HUMAN_LABEL,
    WAITING_LABEL,
    assignee_role,
    genuine_activity,
    held_for_go,
    parse_wait,
    stall_rules,
    system_event,
    wait_branch,
    wait_deploy,
    wait_ticket_number,
)
from omnigent.factory.system_actors import FAILURE_WATCH_AGENT_ID
from omnigent.factory.ticket_card_status import _agent_state
from omnigent.factory.ticket_workers import (
    STRANDED_AFTER_SECONDS,
    TICKET_WORKER_LABEL_KEY,
    NoConnectedHostForRole,
    first_worker_at,
    open_ticket_worker,
    role_placed_at_start,
    ticket_worker_id,
    ticket_workers_on,
    worker_set_aside,
    worker_still_on,
)
from omnigent.factory.waits import WAIT_CLEARED_KEY, clear_wait_if_ended
from omnigent.factory.worker_repos import waits_for_repository
from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents import agent_block
from omnigent.omni_agents import budget as omni_budget
from omnigent.omni_agents.guidance import BUDGET_PAUSED_NOTE
from omnigent.omni_agents.hand_off_check_in import CHECK_IN_WHAT, due_check_in
from omnigent.omni_agents.hand_off_delivery import (
    DELIVERY_NOTE_KIND,
    delivery_state,
    note_delivery,
)
from omnigent.omni_agents.hand_off_link import asking_of, sync_hand_off
from omnigent.omni_agents.hand_offs import (
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_STALL_SECONDS,
    HAND_OFF_THREAD_LABEL,
    OWN_WORK_NO_HOST_REASON,
    OWN_WORK_QUIET_SECONDS,
    OWN_WORK_RETRY_SECONDS,
    STUCK_VIA_LABEL,
    TAKEN_OVER_AT_LABEL,
    URGENT_ASK_LABEL,
    hand_off_declined,
    hand_off_failure_reason,
    hand_off_held,
    hand_off_progress,
    hand_off_sent_at,
    hand_off_stall_reason,
    hand_off_still_stalled_reason,
    is_role_unstarted_reason,
    own_work_quiet_reason,
    own_work_stall_reason,
    role_unstarted_reason,
    worker_last_active,
    worker_started,
)
from omnigent.omni_agents.launch_defaults import refused_budget, undo_budget_fallback
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.omni_agents.task_outcomes import post_paused, task_chat_or
from omnigent.omni_agents.wakes import is_urgent_ticket
from omnigent.omni_agents.watch_flags import is_watch_flag
from omnigent.planes.api import TurnDelivery, TurnDeliveryRequest
from omnigent.planes.project_records import (
    BACK_OFFICE_IDENTITY_UUID,
    LEAD_IDENTITY_UUID,
    EventActor,
    Ticket,
    TicketChange,
    TicketEvent,
    factory_settings,
    identity_key,
)
from omnigent.runner.launch_failure import classify_native_turn_error, is_budget_exhausted_reply
from omnigent.stores.conversation_store import (
    PROJECT_IDENTITY_LABEL_KEY,
    RUNNER_LIVENESS_TTL_S,
    STARTUP_LABEL,
    ConversationStore,
    runner_seen_is_fresh,
)
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY, is_session_closed
from omnigent.util.uuid import parse_uuid as parse_id

if TYPE_CHECKING:
    from omnigent.omni_agents.budget import Budget, BudgetWatch

_logger = logging.getLogger(__name__)

STUCK_LABEL = "stuck"
MAX_RESTARTS = 3
#: Urgent work gets one restart before a person is asked, not the full set.
URGENT_MAX_RESTARTS = 1
RESTART_COOLDOWN_S = 5 * 60
#: A board's coordinator or back office revived this many times within the window is flagged.
BOARD_REVIVES_PER_WINDOW = 3
#: The Stuck cause of a board role no connected host can run; its flag doesn't give up the role.
NO_HOST_CAUSE = "no_host"
BOARD_REVIVE_WINDOW_S = 60 * 60
#: A board role whose runner was cut this long after its last start, as a host restart for a
#: deploy cuts it, is resumed without counting toward the cap: it wasn't failing on its own.
#: Only so many such resumes in a window go uncounted, so a host that keeps dropping is flagged.
BOARD_CUT_AFTER_S = 10 * 60
#: How recently a board role must have written in its own session to count as still at work
#: when its runner's signals say it stopped: a stale heartbeat mid-turn isn't a stop.
BOARD_BUSY_WITHIN_S = 10 * 60
#: An idle coordinator with a ticket assigned to it untouched in the first stage this long
#: is stalled, since a new ticket wakes it at once: it's woken, and started again if the
#: wake moves nothing.
LEAD_BACKLOG_S = 60
#: A coordinator woken for its waiting tickets that neither runs nor touches them this long
#: after is started fresh, since the turn it was sent never ran. Longer than one pass.
LEAD_WAKE_GRACE_S = 2 * 60
#: A ticket the coordinator was woken for is named in another wake only after this long, so
#: one it leaves waiting on purpose isn't raised on every pass.
LEAD_REWAKE_S = 60 * 60
_LEAD_GAVE_UP_CAUSE = "doesn't take the tickets assigned to it, even when started again"
_LEAD_GAVE_UP_REASON = f"the coordinator {_LEAD_GAVE_UP_CAUSE}"
#: A worker counts as stalled after this many stall thresholds without progress.
STALL_FACTOR = 2
_CHECK_SECONDS = 60
#: How long an assigned ticket may wait for its first worker before it's flagged Stuck: a
#: pass short of the hand-off stall window, so the flag is up within that window.
UNSTARTED_FLAG_SECONDS = HAND_OFF_STALL_SECONDS - _CHECK_SECONDS
#: How often the projects with a hand-off that hasn't started are looked at again.
_HOT_CHECK_SECONDS = 15
#: A hand-off not taken up this long after it was sent is sent again.
HAND_OFF_RETRY_SECONDS = 20
#: At most this many projects are watched closely at once; the regular pass covers the rest.
_HOT_PROJECTS_MAX = 256
#: Which pass is running, written on each hand-off flag so a late note shows its cause.
_PASS: contextvars.ContextVar[str] = contextvars.ContextVar(
    "omni_failure_watch_pass", default="regular"
)
#: This server process, hashed, since each replica keeps its own quick-pass list.
_REPLICA = hashlib.sha256(f"{socket.gethostname()}:{os.getpid()}".encode()).hexdigest()[:12]
_PROJECTS_PER_PASS = 16
_TICKET_PAGES_PER_PROJECT = 2
_EVENTS_READ = 50
#: The oldest open tasks whose lines are read for a board role's revives: its lines go on the
#: oldest task not already flagged.
_REVIVE_TICKETS_READ = 5
#: Newest session items read for the worker's own activity; a run of a person's or this
#: watch's messages longer than this reads as no activity, which errs toward a stall.
_SESSION_ITEMS_READ = 20
#: Item types only the worker's own turn writes.
_WORKER_ITEM_TYPES = frozenset(
    {"function_call", "function_call_output", "native_tool", "reasoning"}
)
SYSTEM_ACTOR_NAME = "failure-watch"
#: How many paused lines the watch remembers writing; the chat's own dedupe backs it.
_PAUSED_TOLD_MAX = 10_000
#: How far back a task's activity is read for its latest delivery line.
_DELIVERY_LINE_LOOKBACK = 20
_TAKEN_SUFFIX = " took the request."
#: The payload key whose value marks an event as this watcher's.
MARKER_KEY = "failure_watch"
_LAST_TASK_ERROR_CODE_LABEL_KEY = "omnigent.last_task_error_code"
_LAST_TASK_ERROR_MESSAGE_LABEL_KEY = "omnigent.last_task_error_message"
_LAST_TASK_ERROR_AT_LABEL_KEY = "omnigent.last_task_error_at"
_SESSION_LABEL_KEYS = (
    CLOSED_LABEL_KEY,
    LATEST_ACTIVITY_ERROR_LABEL_KEY,
    PROJECT_IDENTITY_LABEL_KEY,
    _LAST_TASK_ERROR_CODE_LABEL_KEY,
    _LAST_TASK_ERROR_MESSAGE_LABEL_KEY,
    _LAST_TASK_ERROR_AT_LABEL_KEY,
)
#: Turn errors that mean the runner went away under the session, not that its work failed.
_RUNNER_CUT_CODES = frozenset({"runner_disconnected", "runner_interrupted"})
#: Turn errors a restart only meets again, in the person's words.
_LASTING_FAILURES = {
    "budget_exhausted": "model error (budget)",
    "model_endpoint_disabled": "model error (model unavailable)",
    "context_length_exceeded": "model error (conversation too long)",
    "output_limit_exceeded": "model error (output limit)",
    "content_policy_refusal": "model error (request refused)",
    "client_update_required": "the agent's client needs an update",
    "codex_provider_auth_failed": "model error (sign-in)",
}
#: The children a task's roll-up reads, first in order.
_ROLL_UP_CHILDREN = 20

Health = Literal["ok", "prompt", "dead", "stalled"]
#: Restarts the ticket's worker through the per-ticket worker path: (project id, ticket id).
Reconcile = Callable[[str, str], Awaitable[Any]]
#: Moves a failed ticket worker to another healthy host: (project, ticket, role id, worker,
#: restarted on its host, hosts this cycle already moved it off). Returns (new session id,
#: old host id, new host id), or ``None`` to keep today's restart.
ReplaceWorker = Callable[
    [Project, Ticket, str, Conversation, bool, Collection[str]],
    Awaitable[tuple[str, str | None, str] | None],
]
#: Sends a session's saved inputs on, starting its runner if it's gone: (session id).
ResumeInputs = Callable[[str], Awaitable[Any]]
#: Starts or resumes a board role's session: (project, identity id), and with ``replacing``
#: a session id, retires that one so a new session starts. Returns the session id, or
#: ``None`` when none was started.
StartRole = Callable[..., Awaitable[str | None]]


@dataclass(frozen=True)
class Assessment:
    health: Health
    reason: str = ""


def assess_worker(
    session: Conversation | None,
    *,
    now: float,
    last_progress: float,
    stall_seconds: float,
) -> Assessment:
    """Sort a ticket's worker *session* into ok, prompt, dead or stalled."""
    if session is None:
        return Assessment("dead", "it has no live session")
    if is_session_closed(session.labels, session.title, conversation_id=session.id):
        return Assessment("dead", "its session was closed")
    state = _agent_state(session, int(now))
    if state == "waiting for approval":
        return Assessment("prompt", "it is waiting on a permission prompt")
    if state == "archived":
        return Assessment("dead", "its session was archived")
    if state in ("error", "failed"):
        return Assessment("dead", "its session failed")
    if state == "disconnected":
        return Assessment("dead", "its session disconnected")
    if state == "unknown" and session.live_status == "running":
        return Assessment("dead", "its runner stopped answering mid-turn")
    if state != "running" and now - last_progress >= stall_seconds:
        minutes = int((now - last_progress) // 60)
        return Assessment("stalled", f"it has made no progress for {minutes} min")
    return Assessment("ok")


@dataclass(frozen=True)
class Cycle:
    """This watcher's history on a ticket since the last recovery or Stuck flag.

    :param key: Identifies the cycle in event ids, so a later cycle writes fresh events.
    :param tries: Restarts made in this cycle.
    :param last_try_at: When the latest of them was recorded, in epoch seconds.
    :param last_try_position: That event's position, which orders it against progress.
    :param prompt_session: The session the newest prompt line named, if it's still current.
    :param after_lasting_failure: The previous cycle ended on a flag for a failure a restart
        wouldn't fix, which a person has since cleared to have it tried again.
    :param moved_from: Hosts this cycle moved the worker off, so a move doesn't go back there.
    """

    key: str
    tries: int = 0
    last_try_at: int = 0
    last_try_position: int = -1
    prompt_session: str | None = None
    after_lasting_failure: bool = False
    moved_from: tuple[str, ...] = ()


@dataclass(frozen=True)
class _StillDown:
    """A ticket flagged Stuck this pass because its restarts ran out, for its coordinator."""

    ticket: Ticket
    cycle: str
    cause: str
    coordinator: str


#: What the coordinator is asked to do with tasks whose workers stayed down. The person isn't
#: asked: a worker's failure is the board's to handle, and a person can't fix a session.
STILL_DOWN_STEPS = (
    "They're flagged Stuck and wait on you, not the person. For each, decide: if the cause "
    "is dealt with or a fresh worker may get past it, remove its stuck label, and it's "
    "started again with its restarts. If it can't succeed, move it to its cancelled stage "
    "with a one-line final update saying why, in plain words. Ask the person only for a "
    "decision they can make; never ask them to check a session or remove a label."
)


def read_cycle(events: Sequence[TicketEvent]) -> Cycle:
    """The current cycle from a ticket's events, newest first or not.

    Every restart line carries its cycle's key. A cycle with no restart yet is keyed by
    the ticket's next event position, so it never reuses an earlier cycle's event ids
    even when that cycle's lines have scrolled out of the events read.
    """
    ordered = sorted(events, key=lambda event: event.position, reverse=True)
    tries = 0
    last_try_at = 0
    last_try_position = -1
    key = None
    prompt_session = None
    genuine_since = False
    after_lasting_failure = False
    moved_from: list[str] = []
    for event in ordered:
        marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
        if not isinstance(marker, dict):
            if event.actor.session_id is not None or event.actor.agent_id is None:
                genuine_since = True
            continue
        kind = marker.get("kind")
        if kind in ("recovered", "stuck"):
            after_lasting_failure = kind == "stuck" and bool(marker.get("cause"))
            break
        if kind == "urgent_asked" and key is None and isinstance(marker.get("cycle"), str):
            # The ask is written before the cycle's first restart: keep its key for that.
            key = marker.get("cycle")
        if kind == "restart":
            tries += 1
            last_try_at = max(last_try_at, event.created_at)
            last_try_position = max(last_try_position, event.position)
            key = marker.get("cycle") if isinstance(marker.get("cycle"), str) else key
        elif kind == "moved" and isinstance(marker.get("from_host"), str):
            moved_from.append(marker["from_host"])
        elif kind == PROMPT_PAST_KIND:
            genuine_since = True
        elif kind == "prompt" and prompt_session is None and not genuine_since:
            prompt_session = marker.get("session_id")
    if key is None:
        key = f"at{ordered[0].position + 1 if ordered else 0}"
    return Cycle(
        key,
        tries,
        last_try_at,
        last_try_position,
        prompt_session,
        after_lasting_failure,
        tuple(moved_from),
    )


def lasting_failure(session: Conversation | None, *, now: float) -> str | None:
    """Why *session* failed, when a restart would only fail the same way.

    Only a session that failed counts: a closed or archived one keeps its last turn's error,
    but a fresh worker started in its place doesn't carry, say, an overlong conversation.
    """
    if session is None or _agent_state(session, int(now)) not in ("error", "failed"):
        return None
    if is_session_closed(session.labels, session.title, conversation_id=session.id):
        return None
    code = session.labels.get(_LAST_TASK_ERROR_CODE_LABEL_KEY)
    message = session.labels.get(_LAST_TASK_ERROR_MESSAGE_LABEL_KEY)
    if not code or not message:
        return None
    return _LASTING_FAILURES.get(classify_native_turn_error(code, message))


def runner_cut_at(session: Conversation | None) -> int | None:
    """When *session*'s runner went away under it, in epoch seconds, or ``None`` if it didn't.

    Such a session can't take a prompt: only starting its role again brings a runner back.
    """
    if session is None or session.archived:
        return None
    if session.labels.get(_LAST_TASK_ERROR_CODE_LABEL_KEY) not in _RUNNER_CUT_CODES:
        return None
    try:
        return int(session.labels.get(_LAST_TASK_ERROR_AT_LABEL_KEY) or 0) or None
    except ValueError:
        return None


#: A budget's name is cut to this, so the question about it keeps its next step.
_BUDGET_NAME_MAX = 40


def budget_used_up(message: str) -> str | None:
    """Which budget a refused turn's *message* ran out, in the person's words.

    ``None`` when the session already moved to another model, so the next turn goes on it.
    """
    unnamed = "its model's budget is used up"
    if is_budget_exhausted_reply(message):
        line = message.split(". ", 1)[0]
        if line.startswith("This model"):
            return unnamed
        subject = line.removesuffix("'s budget is used up")
        if len(subject) > _BUDGET_NAME_MAX:
            line = subject[: _BUDGET_NAME_MAX - 1] + "…'s budget is used up"
        return line
    if "budget is used up, so this chat switched to " in message:
        return None
    name = refused_budget(message)
    if name and len(name) > _BUDGET_NAME_MAX:
        name = name[: _BUDGET_NAME_MAX - 1] + "…"
    return f'its budget "{name}" is used up' if name else unnamed


#: What a person does about a board role stopped by a used-up budget.
_BUDGET_STEP = "Raise that budget or pick another model for it, then remove the stuck label."

#: A person's reply that has stopped work tried again, e.g. "retry" or "the budget is back".
_RETRY_REPLY = re.compile(
    r"\b(?:re-?try|try (?:it )?again|re-?start|start (?:it )?again|"
    r"(?:budget|limit)(?:'s| is| has come) back)\b",
    re.IGNORECASE,
)
#: Words that make such a reply something other than a go-ahead, e.g. "don't retry yet".
_NOT_A_RETRY = re.compile(r"\b(?:don'?t|do not|not yet|cancel)\b", re.IGNORECASE)
#: How the watch's Stuck reason starts for a failure a restart wouldn't fix.
_STOPPED_REASON = "Work on it stopped: "
#: Stuck after a person's retry, until the restarted worker runs: a restart alone isn't
#: recovery, and a worker that fails again is flagged and asked about afresh.
_RETRYING_REASON = "Retrying, not running yet: "


#: The start of the error a runner fails to start with when no host of the person's can run
#: the role's harness; the Stuck line says so plainly instead of reviving it on a timer.
_NO_HARNESS_HOST_PREFIX = "No online host of yours has "
_RUNNER_FAILED_TO_START = "runner_failed_to_start"


def runner_start_failure(session: Conversation | None) -> str | None:
    """The error *session*'s runner failed to start with, or ``None`` when it didn't fail so.

    A brief sent to such a session fails at once, so it's started afresh, not prompted.
    """
    if session is None or session.labels.get(_LAST_TASK_ERROR_CODE_LABEL_KEY) != (
        _RUNNER_FAILED_TO_START
    ):
        return None
    message = (session.labels.get(_LAST_TASK_ERROR_MESSAGE_LABEL_KEY) or "").strip()
    return message or "its runner didn't start"


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def _their_reason(agent: str, theirs: Ticket, reason: str) -> str:
    """A task's Stuck reason for its sub-task *theirs* on *agent*'s board, stuck for *reason*.

    The task's own line says it's stuck, and both boards number from T-1, so the sub-task is
    named by its agent and doesn't say "is stuck" again.
    """
    reference = f"{agent}'s {_reference(theirs)}"
    own = "Work on it "
    if reason.startswith(own):
        return f"Work on {reference} {reason[len(own) :]}"
    return f"waiting on {reference}: {_lower_first(reason)}"


def _sub_task_reason(reference: str, reason: str) -> str:
    """A task's Stuck reason for its sub-task *reference* stuck for *reason*."""
    own = "Work on it "
    if reason.startswith(own):
        return f"Work on {reference} {reason[len(own) :]}"
    return f"{reference} is stuck: {_lower_first(reason)}"


def has_label(ticket: Ticket, key: str) -> bool:
    return any(label.get("key") == key for label in ticket.labels)


def label_value(ticket: Ticket, key: str) -> str | None:
    return next(
        (label.get("value") or None for label in ticket.labels if label.get("key") == key), None
    )


def _event_id(ticket: Ticket, cycle: Cycle, what: str) -> str:
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"omnigent:failure-watch:{ticket.id}:{cycle.key}:{what}"
    ).hex


def _stable_id(ticket: Ticket, cycle: Cycle, attempt: int, what: str = "") -> str:
    seed = f"failure-watch-v1:{ticket.project_id}:{ticket.id}:{cycle.key}:{attempt}"
    if what:
        seed = f"{seed}:{what}"
    return hashlib.sha256(seed.encode()).hexdigest()[:32]


#: How many of a project's newest sessions are read for a role's other open sessions.
_ROLE_SESSION_SCAN = 50


def role_sessions(conversations: Any, project: Project, identity_id: str) -> list[Conversation]:
    """The role's open sessions in *project*, most recently active first."""
    if not project.user_id or not project.name:
        return []
    page = conversations.list_conversations(
        limit=_ROLE_SESSION_SCAN,
        kind="default",
        owned_by=project.user_id,
        project=project.name,
        sort_by="updated_at",
        order="desc",
    )
    return [
        session
        for session in page.data
        if session.project_id == project.id
        and (session.labels or {}).get(PROJECT_IDENTITY_LABEL_KEY) == identity_id
        # A ticket's own worker carries the role's label too, but isn't the role's session.
        and TICKET_WORKER_LABEL_KEY not in (session.labels or {})
        and session.parent_conversation_id is None
        and not session.archived
        and not is_session_closed(session.labels, session.title, conversation_id=session.id)
    ]


def _worker_item(item: Any) -> bool:
    """An item the worker wrote itself: its tool calls, their output, reasoning and replies.

    A person's message, and the prompt this watch sends on a restart, aren't the worker's
    progress, so a silent worker stays silent however often it is nudged.
    """
    if item.type in _WORKER_ITEM_TYPES:
        return True
    return item.type == "message" and getattr(item.data, "role", None) == "assistant"


def _minutes(waited: float) -> int:
    return max(int(waited // 60), 1)


def watch_notice_header(what: str, waited: float | None = None) -> str:
    """A notice's ``[System: …]`` first line, which chats show as a quiet status line.

    The rest of the notice is for the agent: chats hide it, so the person never sees the
    instructions or the fenced task data as if they had typed them.
    """
    after = "" if waited is None else f" after {_minutes(waited)} min"
    return f"[System: {what}{after}]"


#: How the early ask's own labels start, so taking it back leaves anyone else's alone.
_URGENT_ASK_REASON = "urgent, and "
_URGENT_ASK_QUESTION = "Urgent work on "


def _without_urgent_ask(labels: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """*labels* without an Urgent task's early ask, keeping a question someone else asked."""

    def ours(label: dict[str, Any]) -> bool:
        key, value = label.get("key"), str(label.get("value") or "")
        return (
            key == URGENT_ASK_LABEL
            or (key == STUCK_LABEL and value.startswith(_URGENT_ASK_REASON))
            or (key == NEEDS_HUMAN_LABEL and value.startswith(_URGENT_ASK_QUESTION))
        )

    return [label for label in labels if not ours(label)]


#: The restart limit's flag exactly as the watch writes it, so lifting it leaves a person's
#: own flag alone, and the question older builds asked with it, which a pass now takes back.
_RESTARTS_DIDNT_HELP = RESTARTS_DIDNT_HELP
_STILL_DOWN_QUESTION = (
    r"The worker on {reference} is still down after \d+ restarts?\. Check its session, then "
    r"remove the stuck label to let it be retried\."
)


def _restart_flag_label(ticket: Ticket, label: dict[str, Any]) -> bool:
    key, value = label.get("key"), str(label.get("value") or "")
    if key == STUCK_LABEL:
        return _RESTARTS_DIDNT_HELP.fullmatch(value) is not None
    if key == STILL_DOWN_ASK_LABEL:
        return True
    question = _STILL_DOWN_QUESTION.format(reference=re.escape(_reference(ticket)))
    return key == NEEDS_HUMAN_LABEL and re.fullmatch(question, value) is not None


def _restart_flagged(ticket: Ticket) -> bool:
    """*ticket* carries the Stuck flag the watch sets once its restarts ran out."""
    return (
        not has_label(ticket, URGENT_ASK_LABEL)
        and label_value(ticket, STUCK_VIA_LABEL) is None
        and any(
            label.get("key") == STUCK_LABEL and _restart_flag_label(ticket, label)
            for label in ticket.labels
        )
    )


def _restart_flag_event(events: Sequence[TicketEvent]) -> TicketEvent | None:
    """The watch's restart-limit flag line, when it's the newest Stuck or recovered line."""
    for event in sorted(events, key=lambda event: event.position, reverse=True):
        marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
        if isinstance(marker, dict) and marker.get("kind") in ("recovered", "stuck"):
            return event if marker.get("kind") == "stuck" and "tries" in marker else None
    return None


def _flag_cycle(flag: TicketEvent) -> str:
    return str(flag.payload[MARKER_KEY].get("cycle") or "")


def _still_down_handled(ticket: Ticket, events: Sequence[TicketEvent], flag: TicketEvent) -> bool:
    """Whether *flag* went to a person, or its coordinator was told about it."""
    if has_label(ticket, STILL_DOWN_ASK_LABEL):
        return True
    for event in events:
        marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
        if (
            event.position > flag.position
            and isinstance(marker, dict)
            and marker.get("kind") == "still_down_told"
        ):
            return True
    return False


def _asks_old_question(ticket: Ticket) -> bool:
    """*ticket* carries the question older builds asked a person with the restart flag."""
    return any(
        label.get("key") == NEEDS_HUMAN_LABEL and _restart_flag_label(ticket, label)
        for label in ticket.labels
    )


def _restart_limit(ticket: Ticket) -> int:
    return (
        URGENT_MAX_RESTARTS if is_urgent_ticket(ticket.labels, ticket.priority) else MAX_RESTARTS
    )


#: What a revived coordinator or back office is told, since it starts with no context.
REVIVED_BRIEF = (
    f"{watch_notice_header('Session started again')}\n"
    "Your session wasn't running, so it was started again. Nothing is lost: the board is "
    "the record. List the open tickets with ticket_list, read the ones waiting on you, and "
    "carry on."
)


def _reference(ticket: Ticket) -> str:
    return f"T-{ticket.number}" if ticket.number else f"ticket {ticket.id}"


def lead_backlog_brief(tickets: Sequence[Ticket]) -> str:
    """The turn that wakes a coordinator for the *tickets* assigned to it and left waiting."""
    named = ", ".join(
        f"{_reference(t)} “{' '.join(defuse_tags(t.title, WRAPPER_TAGS).split())[:120]}”"
        for t in tickets[:10]
    )
    more = f" and {len(tickets) - 10} more" if len(tickets) > 10 else ""
    return (
        f"{watch_notice_header('Tickets waiting on you')}\n"
        f"These tickets are assigned to you and haven't started: {named}{more}. "
        "Hand each one, now, to whoever does that work, as your guidance says, or say on "
        "the ticket why it waits."
    )


def _lead_handed_to_person(tickets: Sequence[Ticket]) -> bool:
    """Whether a ticket carries the question that the coordinator never takes its tickets."""
    return any(
        (label_value(ticket, STUCK_LABEL) or "").startswith(_LEAD_GAVE_UP_REASON)
        for ticket in tickets
    )


def _never_placed(session: Conversation | None, now: float) -> bool:
    """Whether a board role's *session* has no host or runner past its start's wait.

    Where the start that made it names its host, it reads idle but nothing runs it.
    """
    return (
        session is not None
        and not session.archived
        and session.host_id is None
        and session.runner_id is None
        and now - session.created_at >= IDENTITY_START_TIMEOUT_SECONDS
    )


def _assignee_is(ticket: Ticket, identity_id: str) -> bool:
    role = assignee_role(ticket.labels)
    return bool(role) and identity_key(role) == identity_key(identity_id)


def _anchor_ticket(tickets: Sequence[Ticket]) -> Ticket:
    """The task a board role's line or flag goes on: the oldest not already flagged.

    Falls back to the oldest of all when every open task is flagged, so the line still lands.
    """
    unflagged = [
        ticket
        for ticket in tickets
        if not has_label(ticket, STUCK_LABEL) and not has_label(ticket, NEEDS_HUMAN_LABEL)
    ]
    return min(unflagged or tickets, key=lambda ticket: ticket.created_at)


class FailureWatch:
    """Restart or surface dead, stalled and prompt-stuck workers on agent boards."""

    def __init__(
        self,
        factory: FactoryRuntime,
        conversations: ConversationStore,
        delivery: TurnDelivery,
        *,
        reconcile: Reconcile | None = None,
        retry_start: Callable[[str, str], bool] | None = None,
        start_under_way_for: Callable[[str, str], float | None] | None = None,
        replace_worker: ReplaceWorker | None = None,
        resume_inputs: ResumeInputs | None = None,
        owner_scope: Callable[[str | None], AbstractContextManager[object]] | None = None,
        owned_projects: OwnedProjects | None = None,
        budget: BudgetWatch | None = None,
        start_role: StartRole | None = None,
        repin_budget_stopped: Callable[[str], Awaitable[object]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._factory = factory
        # Moves a session whose last turn ran out of budget onto a model with budget.
        self._repin_budget_stopped = repin_budget_stopped
        self._budget = budget
        self._conversations = conversations
        self._delivery = delivery
        self._reconcile = reconcile
        self._replace_worker = replace_worker
        self._resume_inputs = resume_inputs
        self._start_role = start_role
        self._retry_start = retry_start
        self._start_under_way_for = start_under_way_for
        #: When each first-stage ticket no worker picked up was last started again.
        self._unstarted_retried_at: dict[tuple[str, str], float] = {}
        # When each board role was last revived and the session it got, by (project, identity).
        self._revived: dict[tuple[str, str], tuple[float, str | None]] = {}
        self._revive_times: dict[tuple[str, str], list[float]] = {}
        # When each board role was last revived, counted or not. A cut older than that is one a
        # revive already answered, so it counts.
        self._last_revive_at: dict[tuple[str, str], float] = {}
        self._uncounted_times: dict[tuple[str, str], list[float]] = {}
        # Board roles that keep stopping: flagged once, and not revived until seen live.
        self._gave_up: set[tuple[str, str]] = set()
        # Board roles no connected host can run: asked about once, until one can start again.
        self._no_host_asked: set[tuple[str, str]] = set()
        # Each coordinator woken for its waiting tickets: when, its session then, and the
        # tickets, by (project, identity); and when each ticket was last
        # named in a wake.
        self._lead_woken: dict[tuple[str, str], tuple[float, str, frozenset[str]]] = {}
        self._lead_named_at: dict[tuple[str, str], float] = {}
        # Coordinators handed to a person for leaving their tickets, until the flag is cleared.
        self._lead_gave_up: set[tuple[str, str]] = set()
        #: Coordinators whose restart started nothing, as when no connected host can run
        #: them: when, and the session left in place, which keeps its flag until it works.
        self._lead_unreplaced: dict[tuple[str, str], tuple[float, str]] = {}
        # Board roles whose revives and flag were read back from their tickets since start.
        self._revives_loaded: set[tuple[str, str]] = set()
        # Each board's open tasks and first stage as of this pass, for a board role's one flag.
        self._board_open: dict[str, tuple[str, list[Ticket]]] = {}
        #: This pass's tickets whose restarts ran out, by board, told to its coordinator
        #: together at the end of the board's pass.
        self._still_down: dict[str, list[_StillDown]] = {}
        self._owner_scope = owner_scope
        self._owned_projects = owned_projects
        self._clock = clock
        self._project_after: tuple[int, str] | None = None
        # The tasks whose paused line this watch has written, by month and limit.
        self._paused_told: set[tuple[str, str]] = set()
        # The hand-offs whose "took the request" line this watch has written.
        self._took_told: set[str] = set()
        # Projects with a hand-off that hasn't started, until when to look at them closely.
        # The regular pass reaches a project only every few minutes once there are many.
        self._hot: dict[tuple[int, str], float] = {}
        # Why a project last left the quick pass early, read back on its next hand-off flag.
        self._hot_dropped: dict[tuple[int, str], str] = {}
        # Projects where a session has just stopped on a permission prompt, which the next
        # pass looks at before its rotation: that can take many minutes to reach them.
        self._prompted: dict[tuple[int, str], None] = {}
        self._task: asyncio.Task[None] | None = None
        self._hot_task: asyncio.Task[None] | None = None
        from omnigent.omni_agents.own_failures import OwnFailureWatch

        # An agent's own chat and standing jobs, which fail outside any task.
        self._own_failures = OwnFailureWatch(factory, conversations, self._flag_stuck, clock)

    def note_hand_off(self, workspace: int, project_id: str) -> None:
        """Look at *project_id*'s hand-offs every few seconds until they've started."""
        key = (workspace, project_id)
        self._hot.pop(key, None)
        if len(self._hot) >= _HOT_PROJECTS_MAX:
            evicted = next(iter(self._hot))
            self._hot.pop(evicted)
            self._note_dropped(evicted, "evicted")
        self._hot[key] = self._clock() + HAND_OFF_STALL_SECONDS + _CHECK_SECONDS

    def note_prompt(self, workspace: int, project_id: str) -> None:
        """Look at *project_id* on the next pass: one of its sessions waits on a prompt."""
        key = (workspace, project_id)
        self._prompted.pop(key, None)
        if len(self._prompted) >= _HOT_PROJECTS_MAX:
            evicted = next(iter(self._prompted))
            self._prompted.pop(evicted)
            self._note_dropped(evicted, "prompt evicted")
        self._prompted[key] = None

    def _note_dropped(self, key: tuple[int, str], reason: str) -> None:
        self._hot_dropped.pop(key, None)
        if len(self._hot_dropped) >= _HOT_PROJECTS_MAX:
            self._hot_dropped.pop(next(iter(self._hot_dropped)))
        self._hot_dropped[key] = f"{reason} at {int(self._clock())}"

    def _watch_trace(self, workspace: int, project_id: str) -> dict[str, Any]:
        key = (workspace, project_id)
        return {
            "pass": _PASS.get(),
            "replica": _REPLICA,
            "dropped": self._hot_dropped.get(key),
        }

    def start(self) -> None:
        async def run() -> None:
            while True:
                await asyncio.sleep(_CHECK_SECONDS)
                try:
                    await self.check_once()
                except Exception:
                    _logger.exception("Failure watch pass failed")

        async def run_hot() -> None:
            while True:
                await asyncio.sleep(_HOT_CHECK_SECONDS)
                try:
                    await self.check_hot_once()
                except Exception:
                    _logger.exception("Failure watch hand-off pass failed")

        self._task = asyncio.create_task(run(), name="omni-failure-watch")
        self._hot_task = asyncio.create_task(run_hot(), name="omni-failure-watch-hand-offs")

    async def stop(self) -> None:
        for task in (self._task, self._hot_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    async def check_hot_once(self) -> None:
        """Look again at the hand-offs of projects that have one not yet started."""
        if not self._factory.background_enabled():
            return
        now = self._clock()
        for key, until in list(self._hot.items()):
            if until <= now:
                self._hot.pop(key, None)
        if not self._hot:
            return
        token = _PASS.set("quick")
        try:
            await self._check_hot(dict(self._hot))
        finally:
            _PASS.reset(token)

    async def _check_hot(self, deadlines: dict[tuple[int, str], float]) -> None:
        keys = list(deadlines)
        owned = (
            set(await self._owned_projects([project_id for _, project_id in keys]))
            if self._owned_projects is not None
            else None
        )
        for workspace, project_id in keys:
            if owned is not None and project_id not in owned:
                self._note_dropped((workspace, project_id), "not owned here")
                continue
            # Its hand-offs that still wait put it back.
            self._hot.pop((workspace, project_id), None)
            dropped = self._hot_dropped.get((workspace, project_id))
            try:
                with background_scope(workspace):
                    project = await asyncio.to_thread(
                        self._factory.project, project_id, refresh_gate=False
                    )
                    if project is None or not _watched(project):
                        continue
                    scope = await project_owner_scope(self._factory, project, self._owner_scope)
                    with scope:
                        if await asyncio.to_thread(self._factory.project_active, project):
                            await self._hand_offs(workspace, project)
                if self._hot_dropped.get((workspace, project_id)) == dropped:
                    # A clean look: a later flag shouldn't blame an old error.
                    self._hot_dropped.pop((workspace, project_id), None)
            except Exception as error:
                # A failed look keeps it on the quick pass, or its next note waits minutes.
                self._hot.setdefault((workspace, project_id), deadlines[(workspace, project_id)])
                self._note_dropped((workspace, project_id), f"error {type(error).__name__}")
                _logger.warning("Failure watch skipped a project's hand-offs", exc_info=True)

    async def check_once(self) -> None:
        """One bounded pass over the projects after the saved cursor."""
        if not self._factory.background_enabled():
            return
        tickets = self._factory.tickets
        prompted = list(self._prompted)
        self._prompted.clear()
        checked = await self._check_projects(prompted)
        for _ in range(_PROJECTS_PER_PASS // 4):
            keys = await asyncio.to_thread(tickets.scan_project_keys, self._project_after)
            batch = keys[:4]
            # Only the replica that owns a project can reach its sessions to restart them.
            owned = (
                set(await self._owned_projects([project_id for _, project_id in batch]))
                if self._owned_projects is not None
                else None
            )
            for workspace, project_id in batch:
                if not self._factory.background_enabled():
                    return
                self._project_after = (workspace, project_id)
                if owned is not None and project_id not in owned:
                    continue
                if (workspace, project_id) in checked:
                    continue
                try:
                    with background_scope(workspace):
                        await self._project(workspace, project_id)
                except Exception:
                    _logger.warning("Failure watch skipped a project", exc_info=True)
            if len(keys) <= 4:
                self._project_after = None
                return

    async def _check_projects(self, keys: list[tuple[int, str]]) -> set[tuple[int, str]]:
        """Look once at each of *keys* this replica owns, outside the rotation; return those."""
        checked: set[tuple[int, str]] = set()
        if not keys:
            return checked
        owned = (
            set(await self._owned_projects([project_id for _, project_id in keys]))
            if self._owned_projects is not None
            else None
        )
        for workspace, project_id in keys:
            if not self._factory.background_enabled():
                return checked
            if owned is not None and project_id not in owned:
                self._note_dropped((workspace, project_id), "prompt not owned here")
                continue
            checked.add((workspace, project_id))
            try:
                with background_scope(workspace):
                    await self._project(workspace, project_id)
            except Exception:
                _logger.warning("Failure watch skipped a prompted project", exc_info=True)
        return checked

    async def _project(self, workspace: int, project_id: str) -> None:
        project = await asyncio.to_thread(self._factory.project, project_id, refresh_gate=False)
        if project is None or not _watched(project):
            return
        # What a pass gathers is sent at its end; one that broke off leaves its tickets for
        # the next pass to find again, so nothing stale is sent.
        self._still_down.pop(project.id, None)
        scope = await project_owner_scope(self._factory, project, self._owner_scope)
        with scope:
            if not await asyncio.to_thread(self._factory.project_active, project):
                return
            await self._hand_offs(workspace, project)
            try:
                await self._own_failures.check(project)
            except Exception:
                _logger.warning("Failure watch skipped an agent's own chat", exc_info=True)
            # An agent at its monthly limit keeps its work paused; a new month resumes it.
            if (
                self._budget is not None
                and agent_block(project.config) is not None
                and await self._budget.check_project(project)
            ):
                return
            settings = await asyncio.to_thread(factory_settings, project.config)
            stages = project_stages(settings)
            board = stages.stages
            rules = stall_rules(project.config, board)
            in_flight = [stage.id for stage in board[1:] if not stage.is_complete]
            # An agent's router is what starts its new tasks, so tasks it hasn't started yet
            # keep its roles up too; elsewhere the first stage is a backlog that waits.
            role_stages = (
                [stage.id for stage in board if not stage.is_complete]
                if agent_block(project.config) is not None
                else in_flight
            )
            if not role_stages:
                return
            roles = await asyncio.to_thread(project_roles, self._factory.identities, project)
            self._board_open.pop(project.id, None)
            try:
                roles = await self._keep_board_roles(
                    workspace, project, roles, role_stages, initial=stages.initial.id
                )
            except Exception:
                # A failed check of the board's roles must not cost the board's tickets.
                _logger.warning("Failure watch could not check a board's roles", exc_info=True)
            initial = stages.initial.id
            # An agent's first stage is where its tasks are worked, not a backlog.
            scanned = (
                [initial, *in_flight]
                if ticket_workers_on(project.config) and initial not in in_flight
                else in_flight
            )
            if not rules.enabled or not scanned:
                return
            after = None
            for _ in range(_TICKET_PAGES_PER_PROJECT):
                page = await asyncio.to_thread(
                    self._factory.tickets.scan_ticket_page, project.id, scanned, after=after
                )
                for ticket in page.items:
                    # A wait that has ended is cleared here, so its worker is checked as usual.
                    if has_label(ticket, WAITING_LABEL):
                        ticket = await self._end_wait(project, stages, ticket)
                    if _may_retry_on_reply(ticket):
                        try:
                            await self._retry_on_reply(project, roles, ticket)
                        except Exception:
                            _logger.warning("Failure watch couldn't read a reply", exc_info=True)
                        continue
                    role = assignee_role(ticket.labels)
                    unworked = (
                        not role
                        # A task handed to another agent has no worker here: that agent owns it.
                        or label_value(ticket, HANDED_OFF_LABEL) is not None
                        or role in roles.retired
                        or role not in roles.names
                    )
                    if _retrying(ticket) and (
                        unworked
                        or (
                            ticket.stage_id == initial
                            and not await asyncio.to_thread(
                                worker_still_on, self._factory, project, ticket.id, role
                            )
                        )
                    ):
                        # No worker here will run it, so the retry has nothing to wait for.
                        await self._lift_retrying(
                            project,
                            ticket,
                            EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID),
                            read_cycle(
                                (
                                    await asyncio.to_thread(
                                        self._factory.tickets.list_events,
                                        project.id,
                                        ticket.id,
                                        newest_first=True,
                                        limit=_EVENTS_READ,
                                    )
                                ).items
                            ).key,
                            "No longer retrying: no worker here picks it up.",
                        )
                        continue
                    # A worker that can't run is the usual checks' to restart, flag or not.
                    stranded = False
                    if (
                        not unworked
                        and ticket.stage_id == initial
                        and ticket_workers_on(project.config)
                        # The back office's own work is started and flagged by its own check,
                        # and the coordinator's tickets have no worker of their own.
                        and not _own_work(ticket)
                        and role != roles.router
                        and identity_key(role) != LEAD_IDENTITY_UUID
                    ):
                        try:
                            state = await self._unstarted(workspace, project, roles, ticket, role)
                        except Exception:
                            _logger.warning(
                                "Failure watch skipped an unstarted ticket", exc_info=True
                            )
                            continue
                        if state == "off":
                            continue
                        # Only under our own flag: a person's or placement's keeps it put.
                        stranded = state == "stranded" and (
                            not has_label(ticket, STUCK_LABEL)
                            or _unpicked_flag(ticket) is not None
                        )
                    elif _unpicked_flag(ticket) is not None:
                        # Moved on, or no longer its role's: no one is left to pick it up.
                        try:
                            ticket = await self._lift_unpicked(
                                workspace,
                                project,
                                ticket,
                                "Work on it has started."
                                if ticket.stage_id != initial
                                else _UNPICKED_LIFTED,
                            )
                        except Exception:
                            _logger.warning(
                                "Failure watch couldn't lift a not-picked-up flag", exc_info=True
                            )
                            continue
                    if unworked or (
                        has_label(ticket, STUCK_LABEL)
                        and not has_label(ticket, URGENT_ASK_LABEL)
                        # Read on, only so the flag lifts once its worker is back.
                        and not _restart_flagged(ticket)
                        and not _retrying(ticket)
                        and not stranded
                    ):
                        continue
                    # A first-stage ticket nobody started has no worker to keep up yet.
                    if ticket.stage_id == initial and not await asyncio.to_thread(
                        worker_still_on, self._factory, project, ticket.id, role
                    ):
                        continue
                    # A stage that opted out of stall reminders opts out of stall restarts.
                    stall_seconds = (
                        rules.minutes_for(ticket.stage_id) * 60 * STALL_FACTOR
                        if ticket.stage_id in rules.watched
                        else math.inf
                    )
                    try:
                        await self._ticket(workspace, project, roles, ticket, role, stall_seconds)
                    except Exception:
                        _logger.warning("Failure watch skipped a ticket", exc_info=True)
                after = page.next_cursor
                if after is None:
                    break
            await self._tell_still_down(workspace, project)

    async def _retry_on_reply(self, project: Project, roles: Roles, ticket: Ticket) -> None:
        """Try stopped work again once a person replies to its flag with a go-ahead."""
        events = await asyncio.to_thread(
            self._factory.tickets.list_events,
            project.id,
            ticket.id,
            newest_first=True,
            limit=_EVENTS_READ,
        )
        flag = _retryable_flag(events.items)
        if flag is not None and _retry_replied(events.items, flag):
            await self.retry_stopped_work(project, ticket, roles=roles)

    async def retry_stopped_work(
        self, project: Project, ticket: Ticket, *, roles: Roles | None = None
    ) -> bool:
        """Lift the flag on a task whose worker a lasting failure stopped, such as a used-up
        model budget, so the next pass starts it again with one restart.

        After a budget stop, a worker the budget fallback moved goes back on the model it
        moved off, whose budget the person says is back; a refusal there may fall back again.
        A person's Retry, or a reply saying so, lands here.

        :returns: Whether a flag was lifted.
        """
        if not _may_retry_on_reply(ticket):
            return False
        events = await asyncio.to_thread(
            self._factory.tickets.list_events,
            project.id,
            ticket.id,
            newest_first=True,
            limit=_EVENTS_READ,
        )
        flag = _retryable_flag(events.items)
        if flag is None:
            return False
        expected = label_value(ticket, STUCK_LABEL)

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Under the lock: a flag changed since it was read is someone else's to settle.
            if expected is None or label_value(locked, STUCK_LABEL) != expected:
                return TicketChange()
            cause = expected.removeprefix(_STOPPED_REASON)
            return TicketChange(
                labels=[
                    *(
                        label
                        for label in locked.labels
                        if label.get("key") not in (STUCK_LABEL, NEEDS_HUMAN_LABEL)
                    ),
                    {"key": STUCK_LABEL, "value": f"{_RETRYING_REASON}{cause}"[:200]},
                ],
                payload={
                    "text": "Trying it again, as asked.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": "retry", "flag": flag.position},
                },
            )

        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is None or not written[1]:
            return False
        self._factory.ticket_events_written(written[0], written[1])
        if flag.payload[MARKER_KEY].get("cause") != _LASTING_FAILURES["budget_exhausted"]:
            return True
        if roles is None:
            roles = await asyncio.to_thread(project_roles, self._factory.identities, project)
        role = assignee_role(ticket.labels)
        worker = await self._worker(project, ticket, role, roles) if role else None
        if worker is not None:
            try:
                moved = await asyncio.to_thread(
                    undo_budget_fallback, self._conversations, worker.id
                )
            except Exception:
                _logger.warning("Couldn't move a retried worker back", exc_info=True)
                moved = None
            if moved is None:
                await self._repin_worker(worker.id)
        return True

    async def _repin_worker(self, session_id: str) -> None:
        """Move a worker still pinned to a model out of budget onto one with budget."""
        if self._repin_budget_stopped is None:
            return
        try:
            await self._repin_budget_stopped(session_id)
        except Exception:
            _logger.warning("Couldn't move a worker off a model out of budget", exc_info=True)

    async def _end_wait(self, project: Project, stages: Stages, ticket: Ticket) -> Ticket:
        """*ticket* with its wait cleared when the wait is over, else as it was.

        The notification path ends most waits as their ticket finishes; this pass covers a
        wait whose time passed or whose ticket finished while no push ran.
        """
        try:
            written = await asyncio.to_thread(
                clear_wait_if_ended, self._factory, project, ticket, stages
            )
        except Exception:
            _logger.warning("Failure watch skipped a wait", exc_info=True)
            return ticket
        return written[0] if written is not None else ticket

    async def _hand_offs(self, workspace: int, project: Project) -> None:
        """Flag the tasks this agent's chat recorded that nobody has started.

        That's a task handed to another agent that hasn't taken a turn on it, or one kept
        for this agent's own workers that no worker has started; a missing worker for one
        is started again first. A late start clears the flag. Each flag also tells the chat
        that recorded the task, so it raises it with the person instead of waiting to be
        asked.
        """
        settings = await asyncio.to_thread(factory_settings, project.config)
        board = project_stages(settings).stages
        # A held hand-off is sent here when a resume missed it, stall rules or not.
        flags_stalls = stall_rules(project.config, board).enabled
        open_stages = [stage.id for stage in board if not stage.is_complete]
        initial = board[0].id
        # Work the agent's spend limit holds back is paused, not stalled.
        budget = await asyncio.to_thread(omni_budget.read_budget, self._factory, project)
        after = None
        for _ in range(_TICKET_PAGES_PER_PROJECT):
            if not open_stages:
                return
            page = await asyncio.to_thread(
                self._factory.tickets.scan_ticket_page, project.id, open_stages, after=after
            )
            for ticket in page.items:
                try:
                    if (agent := label_value(ticket, HANDED_OFF_LABEL)) and hand_off_held(ticket):
                        await self._held_hand_off(workspace, project, ticket, agent, open_stages)
                    elif not flags_stalls:
                        continue
                    elif label_value(ticket, HANDED_OFF_LABEL) is not None:
                        await self._hand_off(workspace, project, ticket, open_stages)
                    elif await self._sub_tasks(project, ticket):
                        continue
                    elif _own_work(ticket):
                        await self._own_work(
                            workspace, project, ticket, open_stages, initial, budget
                        )
                except Exception as error:
                    if (
                        label_value(ticket, HANDED_OFF_LABEL) is not None
                        and self._clock() - hand_off_sent_at(ticket)
                        < 2 * HAND_OFF_STALL_SECONDS + _CHECK_SECONDS
                    ):
                        # Looked at again soon while a note may be due; later, or for good
                        # errors, the regular pass tries it.
                        self.note_hand_off(workspace, project.id)
                        self._note_dropped(
                            (workspace, project.id), f"error {type(error).__name__}"
                        )
                    _logger.warning("Failure watch skipped a hand-off", exc_info=True)
            after = page.next_cursor
            if after is None:
                return

    async def _hand_off(
        self, workspace: int, project: Project, ticket: Ticket, open_stages: list[str]
    ) -> None:
        agent = label_value(ticket, HANDED_OFF_LABEL) or "The agent"
        thread_id = label_value(ticket, HAND_OFF_THREAD_LABEL)
        waited = self._clock() - hand_off_sent_at(ticket)
        if thread_id is None or hand_off_held(ticket):
            return
        if waited < HAND_OFF_RETRY_SECONDS:
            self.note_hand_off(workspace, project.id)
            return
        started, acknowledged = await asyncio.to_thread(
            hand_off_progress, self._conversations, ticket
        )
        # The receiving agent's ticket, once linked, is what this ticket follows: its stage,
        # asks and completion are copied over, and the link is made from the acknowledgement.
        receiver, closed = await asyncio.to_thread(
            sync_hand_off, self._factory, project, ticket, acknowledged
        )
        if closed:
            # The receiver finished it, so there's nothing left for this pass to flag.
            return
        if receiver is not None:
            # The agent filed its own ticket for it, so it has started, replied in chat or not.
            started = True
        if label_value(ticket, STUCK_VIA_LABEL) is not None:
            # The agent's own stuck work is its own coordinator's to handle: the chat's ticket
            # follows only its questions, its completion and a failure it raises itself.
            await self._roll_up(project, ticket, None, f"{agent} is handling it.")
            return
        flag_prefix = hand_off_stall_reason(agent, 0).rsplit(" after ", 1)[0]
        still_prefix = hand_off_still_stalled_reason(agent, 0).rsplit(" after ", 1)[0]
        failed_prefix = hand_off_failure_reason(agent, "").rsplit(":", 1)[0]
        stuck = label_value(ticket, STUCK_LABEL)
        ours = stuck is not None and stuck.startswith((flag_prefix, still_prefix, failed_prefix))
        if stuck is not None and not ours:
            return
        declined = None
        if started is True and receiver is None and acknowledged is None:
            due, declined = await self._declined(ticket, thread_id)
            if declined is None and due is not None:
                # Its turn ended without taking it, which is settled within a minute: looked
                # at every few seconds till then, with nothing said or cleared meanwhile.
                self.note_hand_off(workspace, project.id)
                return
        if declined is not None:
            # A turn that only said it can't take it isn't a start; the chat hears why now.
            started = False
        if started is True and not ours:
            # A request noted queued when sent says so once its thread takes it; a Stuck
            # flag coming off says it started instead.
            await self._note_taken(project, ticket, agent)

        def applies(locked: Ticket) -> bool:
            return (
                locked.stage_id in open_stages
                and label_value(locked, HANDED_OFF_LABEL) is not None
            )

        reference = _reference(ticket)
        cause = declined or (
            lasting_failure(await self._session(thread_id), now=self._clock())
            if started is False
            else None
        )
        if cause is not None:
            # Sending it again meets the same error: say what it is now, not after the wait.
            await self._flag_hand_off_failed(workspace, project, ticket, agent, cause, applies)
            return
        if started is False and stuck is not None and stuck.startswith(flag_prefix):
            # The second note is due a window after the first; the regular pass can reach
            # this project minutes late.
            self.note_hand_off(workspace, project.id)
        # Once flagged Stuck, the chat that handed it off decides whether to send it again.
        # An unreadable thread isn't sent again every few seconds; the regular pass tries it.
        if started is not True and not ours and self._resume_inputs is not None:
            if started is False:
                # Until it starts, this project is looked at every few seconds.
                self.note_hand_off(workspace, project.id)
            await self._resume_thread(thread_id)
            await self._note_delivery(project, ticket, agent, thread_id)
        # The receiving agent's chat answers at its limit; the work it filed for that is
        # what waits. A thread that never answered is a stall, whatever the budget.
        held = (
            await asyncio.to_thread(self._held_by_limit, ticket, agent, thread_id, acknowledged)
            if started is True and not has_label(ticket, NEEDS_HUMAN_LABEL)
            else None
        )
        if held is not None:
            await self._budget_paused(
                workspace,
                project,
                ticket,
                agent=held[0],
                budget=held[1],
                flag_prefix=(flag_prefix, still_prefix, failed_prefix),
                applies=applies,
            )
            return
        if started is True and receiver is not None and not ours:
            await self._check_in(workspace, project, ticket, receiver, agent, reference)
        if waited < HAND_OFF_STALL_SECONDS:
            return
        if started is None:
            # The thread can't be read: never a false flag.
            return
        if (
            started is False
            and stuck is not None
            and stuck.startswith(flag_prefix)
            and waited >= 2 * HAND_OFF_STALL_SECONDS
        ):
            # Sent again or not, it still hasn't started: the chat hears once more, so the
            # hand-off doesn't sit flagged with nobody acting on it.
            await self._start_flag(
                workspace,
                project,
                ticket,
                started=False,
                flag_prefix=still_prefix,
                reason=hand_off_still_stalled_reason(agent, waited),
                replaces=(flag_prefix,),
                applies=applies,
                started_text=f"{agent} has started it.",
                marker=("hand_off_started", "hand_off_still_stalled"),
                notice=(
                    f"{watch_notice_header('Hand-off not started', waited)}\n"
                    f"{agent} still hasn't started {reference} {_minutes(waited)} min after "
                    "this chat handed it over.\n\n{details}\n\nDon't send it again. If it needs "
                    f"no access only {agent} has, take it on with `omni_task_record` and "
                    f"`take_over` {ticket.id}, tell {agent}'s thread {thread_id} with "
                    "`sys_session_message` that it's no longer needed, and tell the person in "
                    f"one line, such as \"{agent} still hadn't started it, so I've taken it back "
                    "and will tell you who's on it.\" "
                    f"Otherwise tell them in one line that it's waiting on {agent}. Ask only if "
                    "every option needs something only they can give."
                ),
                seed="omni-hand-off-still-stalled",
            )
            return
        # Flag a hand-off that hasn't started, clear our flag once it has; else nothing changed.
        if started != ours:
            return
        await self._start_flag(
            workspace,
            project,
            ticket,
            started=started,
            flag_prefix=flag_prefix,
            reason=hand_off_stall_reason(agent, waited),
            replaces=(failed_prefix, still_prefix) if started else (),
            applies=applies,
            started_text=f"{agent} has started it.",
            marker=("hand_off_started", "hand_off_stalled"),
            notice=(
                f"{watch_notice_header('Hand-off not started', waited)}\n"
                f"{agent} hasn't started {reference} {_minutes(waited)} min after this chat "
                "handed it over, so it's flagged Stuck.\n\n{details}\n\nThe chat already shows "
                f"the person that {reference} is stuck and why. Don't ask them what to do. "
                f"Either send it once more to {agent}'s thread {thread_id} with "
                f"`sys_session_message`, naming {reference} and hand-off reference "
                f"{project.id}:{ticket.id}, or, if it needs no access only {agent} has, take it "
                f"on with `omni_task_record` and `take_over` {ticket.id}, then tell that thread "
                "it's no longer needed. Then tell the person in one line what you did, such as "
                f"\"{agent} hadn't started it, so I've sent it again.\" or \"{agent} didn't "
                "start it, so I've taken it back and will tell you who's on it.\" Ask only if "
                "every option needs something "
                "only they can give."
            ),
            seed="omni-hand-off-stalled",
        )

    async def _declined(self, ticket: Ticket, thread_id: str) -> tuple[float | None, str | None]:
        """Whether *ticket*'s agent's turn ended without taking it, as ``hand_off_declined``."""
        session = await self._session(thread_id)
        if session is None:
            return None, None
        return await asyncio.to_thread(
            hand_off_declined,
            self._conversations,
            ticket.id,
            thread_id,
            label_value(ticket, HAND_OFF_CHAT_LABEL),
            idle=_agent_state(session, int(self._clock())) == "idle",
            now=self._clock(),
        )

    async def _check_in(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        receiver: Ticket,
        agent: str,
        reference: str,
    ) -> None:
        """Tell the chat where a started hand-off stands once its agent has gone quiet."""
        if has_label(ticket, NEEDS_HUMAN_LABEL):
            # Waiting on the person, whose question the chat already shows.
            return

        def halted() -> bool:
            # A question on it or a sub-task is already on the chat's row, and a receiver its
            # own watch flagged Stuck isn't "still on it".
            return (
                self._open_stuck(receiver) is not None
                or asking_of(self._factory, receiver) is not None
            )

        if await asyncio.to_thread(halted):
            return
        their = f"T-{receiver.number}" if receiver.number else reference
        due = await asyncio.to_thread(
            due_check_in,
            self._factory,
            self._conversations,
            ticket,
            receiver,
            agent=agent,
            reference=their,
            now=self._clock(),
        )
        if due is None:
            return
        await self._notify_chat(
            workspace,
            project,
            ticket,
            f"{watch_notice_header(CHECK_IN_WHAT, due.quiet_seconds)}\n{due.body}",
            due.stable,
        )

    async def _flag_hand_off_failed(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        agent: str,
        cause: str,
        applies: Callable[[Ticket], bool],
    ) -> None:
        """Flag hand-off *ticket* Stuck as ours, as *agent* can't take it, and tell its chat."""
        flag_prefix = hand_off_stall_reason(agent, 0).rsplit(" after ", 1)[0]
        still_prefix = hand_off_still_stalled_reason(agent, 0).rsplit(" after ", 1)[0]
        failed_prefix = hand_off_failure_reason(agent, "").rsplit(":", 1)[0]
        reference = _reference(ticket)
        thread_id = label_value(ticket, HAND_OFF_THREAD_LABEL)
        await self._start_flag(
            workspace,
            project,
            ticket,
            started=False,
            flag_prefix=failed_prefix,
            reason=hand_off_failure_reason(agent, cause),
            replaces=(flag_prefix, still_prefix, failed_prefix),
            applies=applies,
            started_text=f"{agent} has started it.",
            marker=("hand_off_started", "hand_off_failed"),
            notice=(
                f"{watch_notice_header('Hand-off failed')}\n"
                f"{agent} couldn't start {reference}: {cause}. It's flagged Stuck.\n\n"
                "{details}\n\nThe chat already shows the person that "
                f"{reference} is stuck and why. Don't ask them what to do: if it needs no access "
                f"only {agent} has, take it on with `omni_task_record` and `take_over` "
                f"{ticket.id}, and tell {agent}'s thread {thread_id} with `sys_session_message` "
                "that it's no longer needed, if it can be reached. Then tell them in one line, "
                f"such as \"{agent} can't run it, so I've taken it back and will tell you who's "
                'on it." If it does need such '
                f"access, tell them in one line that it's waiting until {agent} can run again, "
                "and why. Ask only if every option needs something only they can give."
            ),
            seed="omni-hand-off-failed",
        )

    async def flag_hand_off_failed(
        self, project: Project, ticket_id: str, agent: str, cause: str
    ) -> None:
        """Flag a held hand-off that couldn't be sent once its limit let it go.

        Flagged as this watch's own, so the chat is told and a later start clears it.
        """
        from omnigent.db.db_models import current_workspace_id

        try:
            ticket = await asyncio.to_thread(
                self._factory.tickets.get_ticket, project.id, ticket_id
            )
            if ticket is None:
                return
            settings = await asyncio.to_thread(factory_settings, project.config)
            open_stages = {
                stage.id for stage in project_stages(settings).stages if not stage.is_complete
            }

            def applies(locked: Ticket) -> bool:
                return (
                    locked.stage_id in open_stages
                    and label_value(locked, HANDED_OFF_LABEL) is not None
                    and not hand_off_held(locked)
                )

            await self._flag_hand_off_failed(
                current_workspace_id(), project, ticket, agent, cause, applies
            )
        except Exception:
            _logger.warning("Couldn't flag held hand-off %s Stuck", ticket_id, exc_info=True)

    async def _held_hand_off(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        agent: str,
        open_stages: list[str],
    ) -> None:
        """Keep a hand-off this agent's limit holds paused, or send it once the limit allows.

        It was never sent, so it can't stall; sending it is what resuming does, and this
        pass sends one a resume missed.
        """
        budget = await asyncio.to_thread(omni_budget.read_budget, self._factory, project)
        if budget is not None and budget.at_limit:
            await self._budget_paused(
                workspace,
                project,
                ticket,
                agent=project,
                budget=budget,
                flag_prefix=(
                    hand_off_stall_reason(agent, 0).rsplit(" after ", 1)[0],
                    hand_off_failure_reason(agent, "").rsplit(":", 1)[0],
                ),
                applies=lambda locked: locked.stage_id in open_stages and hand_off_held(locked),
            )
            return
        if self._budget is not None:
            await self._budget.release_hand_off(project, ticket.id)

    async def _sub_tasks(self, project: Project, ticket: Ticket) -> bool:
        """Flag *ticket* Stuck while a sub-task of it is, and clear that flag once none is.

        A stuck sub-task otherwise leaves the task it belongs to reading In progress.

        :returns: Whether *ticket* carries that flag now, so nothing else is said about it.
        """
        via = label_value(ticket, STUCK_VIA_LABEL)
        if via is None and has_label(ticket, STUCK_LABEL):
            return False
        family = await asyncio.to_thread(self._factory.tickets.get_family, project.id, ticket.id)
        children = family.children[:_ROLL_UP_CHILDREN] if family is not None else []
        if not children and via is None:
            return False
        for ref in children:
            child = await asyncio.to_thread(
                self._factory.tickets.get_ticket, ref.project_id, ref.ticket_id
            )
            reason = (
                await asyncio.to_thread(self._open_stuck, child) if child is not None else None
            )
            if child is None or reason is None:
                continue
            if label_value(child, STUCK_VIA_LABEL) is None:
                board = (
                    await asyncio.to_thread(
                        self._factory.project, child.project_id, refresh_gate=False
                    )
                    if child.project_id != project.id
                    else None
                )
                reason = (
                    _their_reason(board.name, child, reason)
                    if board is not None
                    else _sub_task_reason(_reference(child), reason)
                )
            await self._roll_up(project, ticket, f"{child.project_id}:{child.id}", reason)
            return True
        if via is not None:
            await self._roll_up(project, ticket, None, "Its sub-tasks are moving again.")
        return False

    def _open_stuck(self, ticket: Ticket) -> str | None:
        """*ticket*'s Stuck reason while it's still open: closing it doesn't drop the label."""
        reason = label_value(ticket, STUCK_LABEL)
        if reason is None:
            return None
        board = self._factory.project(ticket.project_id, refresh_gate=False)
        stage = (
            project_stages(factory_settings(board.config)).get(ticket.stage_id) if board else None
        )
        return reason if stage is not None and not stage.is_complete else None

    def _ticket_at(self, via: str) -> Ticket | None:
        project_id, _, ticket_id = via.partition(":")
        return self._factory.tickets.get_ticket(project_id, ticket_id) if ticket_id else None

    async def _roll_up(self, project: Project, ticket: Ticket, via: str | None, text: str) -> None:
        """Flag *ticket* Stuck for the stuck work at *via*, or with ``None`` clear that flag.

        *text* is the flag's reason, or the line that says it's clear. The flag's own event
        tells the chat that recorded the task, unless a sub-task's line already has.
        """
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Under the ticket's lock, so concurrent passes write it once.
            if via is None:
                if label_value(locked, STUCK_VIA_LABEL) is None:
                    return TicketChange()
                return TicketChange(
                    labels=[
                        label
                        for label in locked.labels
                        if label.get("key") not in (STUCK_LABEL, STUCK_VIA_LABEL)
                    ],
                    payload={
                        "text": text,
                        "system_actor": SYSTEM_ACTOR_NAME,
                        MARKER_KEY: {"kind": "roll_up_cleared"},
                    },
                )
            current = label_value(locked, STUCK_VIA_LABEL)
            if has_label(locked, STUCK_LABEL) and (
                current is None
                or (current == via and label_value(locked, STUCK_LABEL) == text[:200])
            ):
                # Its own flag stays; one for the same stuck work is already there.
                return TicketChange()
            return TicketChange(
                labels=[
                    *(
                        label
                        for label in locked.labels
                        if label.get("key") not in (STUCK_LABEL, STUCK_VIA_LABEL)
                    ),
                    {"key": STUCK_LABEL, "value": text[:200]},
                    {"key": STUCK_VIA_LABEL, "value": via},
                ],
                payload={
                    "text": f"Flagged Stuck: {text}.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": "roll_up", "via": via},
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _note_delivery(
        self, project: Project, ticket: Ticket, agent: str, thread_id: str
    ) -> None:
        """Say on the task where the request is after sending it again."""
        try:
            state = await asyncio.to_thread(
                delivery_state, self._conversations, ticket.id, thread_id
            )
            await asyncio.to_thread(
                note_delivery,
                self._factory,
                project,
                ticket.id,
                f"Sent again to {agent}'s thread: {state}.",
                actor_name=SYSTEM_ACTOR_NAME,
                marker_key=MARKER_KEY,
                agent_id=FAILURE_WATCH_AGENT_ID,
            )
        except Exception:
            _logger.warning("Failure watch could not note a hand-off's delivery", exc_info=True)

    def _last_delivery_line(self, project: Project, ticket: Ticket) -> str | None:
        events = self._factory.tickets.list_events(
            project.id, ticket.id, limit=_DELIVERY_LINE_LOOKBACK, newest_first=True
        ).items
        for event in events:
            marker = event.payload.get(MARKER_KEY)
            if isinstance(marker, dict) and marker.get("kind") == DELIVERY_NOTE_KIND:
                text = event.payload.get("text")
                return text if isinstance(text, str) else None
        return None

    async def _note_taken(self, project: Project, ticket: Ticket, agent: str) -> None:
        """Follow a delivery line that left the request waiting with one saying it's taken."""
        if ticket.id in self._took_told:
            return
        try:
            last = await asyncio.to_thread(self._last_delivery_line, project, ticket)
            if last is not None and not last.endswith(_TAKEN_SUFFIX):
                await asyncio.to_thread(
                    note_delivery,
                    self._factory,
                    project,
                    ticket.id,
                    f"{agent}'s thread{_TAKEN_SUFFIX}",
                    actor_name=SYSTEM_ACTOR_NAME,
                    marker_key=MARKER_KEY,
                    agent_id=FAILURE_WATCH_AGENT_ID,
                )
        except Exception:
            _logger.warning("Failure watch could not note a hand-off's start", exc_info=True)
            return
        if len(self._took_told) >= _PAUSED_TOLD_MAX:
            self._took_told.clear()
        self._took_told.add(ticket.id)

    async def _resume_thread(self, thread_id: str) -> None:
        """Send a hand-off thread's saved request on, starting its runner if it's gone.

        One saved while the thread's host was away isn't sent when the host returns, and a
        runner that exited never asks for it. A closed thread, or one whose start failed,
        is left for the person.
        """
        assert self._resume_inputs is not None
        thread = await asyncio.to_thread(
            self._conversations.get_conversation,
            thread_id,
            label_keys=(CLOSED_LABEL_KEY, STARTUP_LABEL),
        )
        if (
            thread is None
            or thread.archived
            or thread.labels.get(STARTUP_LABEL) == "failed"
            or is_session_closed(thread.labels, thread.title, conversation_id=thread.id)
        ):
            return
        try:
            await self._resume_inputs(thread_id)
        except Exception:
            _logger.warning("Failure watch could not resume a hand-off's thread", exc_info=True)

    async def _own_work(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        open_stages: list[str],
        initial: str,
        budget: Budget | None,
    ) -> None:
        """Start, flag or clear a task the chat kept for this agent's own workers."""
        since = ticket.created_at
        taken_over_at = label_value(ticket, TAKEN_OVER_AT_LABEL)
        if taken_over_at is not None and taken_over_at.isdigit():
            # A hand-off taken over is new to its workers from then, not from when it was filed.
            since = max(since, int(taken_over_at))
        waited = self._clock() - since
        # Not started because the person said not to start it yet.
        if waited < OWN_WORK_RETRY_SECONDS or held_for_go(ticket.labels):
            return
        unstarted_prefix = own_work_stall_reason(0).rsplit(" after ", 1)[0]
        quiet_prefix = own_work_quiet_reason(0).rsplit(" ", 3)[0]
        stuck = label_value(ticket, STUCK_LABEL)
        ours = stuck is not None and stuck.startswith(
            (unstarted_prefix, quiet_prefix, OWN_WORK_NO_HOST_REASON)
        )
        if stuck is not None and not ours:
            return
        if budget is not None and omni_budget.paused_reason(
            ticket, done=False, waiting=has_label(ticket, NEEDS_HUMAN_LABEL), budget=budget
        ):
            # No worker may start, so starting one again or flagging it would only mislead.
            await self._budget_paused(
                workspace,
                project,
                ticket,
                agent=project,
                budget=budget,
                # A stop at the limit is the limit holding its turns, not a stall.
                flag_prefix=(unstarted_prefix, quiet_prefix, OWN_WORK_NO_HOST_REASON),
                applies=lambda locked: locked.stage_id in open_stages and _own_work(locked),
            )
            return
        # Seconds since a worker that started last wrote, while the task hasn't moved.
        quiet: float | None = None
        # A worker that never got a host can't run, so the wait for it to start is over.
        hostless = False
        if ticket.stage_id != initial:
            # The back office moved it on: it's under way.
            started: bool | None = True
        else:
            role = assignee_role(ticket.labels)
            worker = await asyncio.to_thread(
                open_ticket_worker, self._factory, project, ticket.id, role
            )
            if worker is None:
                closed = await asyncio.to_thread(
                    ticket_worker_id, self._factory, project, ticket.id, role
                )
                # A worker that wrote and was closed did start; one that never did didn't.
                if closed is not None and await asyncio.to_thread(
                    worker_started, self._conversations, closed
                ):
                    return
                if closed is None and waits_for_repository(ticket.labels):
                    # No worker yet because it waits on the person to name its repo.
                    return
                started = False
            else:
                started = await asyncio.to_thread(worker_started, self._conversations, worker.id)
                if started and await self._may_go_quiet(project, ticket, worker):
                    # A worker that died mid-call writes nothing more, and the task sits.
                    last = await asyncio.to_thread(
                        worker_last_active, self._conversations, worker.id
                    )
                    if last is None:
                        # Unreadable: leave the task as it is until a pass can read it.
                        return
                    if self._clock() - last >= OWN_WORK_QUIET_SECONDS:
                        quiet = self._clock() - last
            if started is False:
                # No worker, or one with no output yet: a failed start is only logged, so
                # try again. A live worker is kept; one that never got a host is replaced.
                if self._reconcile is not None:
                    try:
                        await self._reconcile(project.id, ticket.id)
                    except Exception:
                        _logger.warning(
                            "Failure watch could not start a task's worker", exc_info=True
                        )
                # Read after the reconcile: a stranded worker it replaced starts afresh.
                current = await asyncio.to_thread(
                    open_ticket_worker, self._factory, project, ticket.id, role
                )
                hostless = (
                    current is not None
                    and current.host_id is None
                    and current.runner_id is None
                    and self._clock() - current.created_at >= STRANDED_AFTER_SECONDS
                )
        if started is False and waited >= HAND_OFF_STALL_SECONDS:
            # A task held until the person's go is timed from its first worker, made then.
            first = await asyncio.to_thread(first_worker_at, self._factory, project, ticket.id)
            if first is not None:
                waited = min(waited, self._clock() - first)
        if started is None or (not started and not hostless and waited < HAND_OFF_STALL_SECONDS):
            return
        moving = started and quiet is None
        if moving != ours:
            return
        unstarted_flag = stuck is not None and stuck.startswith(
            (unstarted_prefix, OWN_WORK_NO_HOST_REASON)
        )
        reference = _reference(ticket)
        if quiet is not None:
            header = watch_notice_header("Task stopped")
            reason = own_work_quiet_reason(quiet)
            what = (
                f"Work on {reference} stopped {_minutes(quiet)} min ago and the task hasn't moved"
            )
            done = (
                "The app hasn't restarted it. A comment on it with "
                "`omnigent_factory__ticket_comment` wakes its worker: add one naming the next "
                "step, so its worker picks it up."
            )
        elif hostless:
            header = watch_notice_header("Task not started", waited)
            reason = OWN_WORK_NO_HOST_REASON
            what = f"Work on {reference} can't start: no host is available to run it"
            done = "It starts once one of the person's hosts connects."
        else:
            header = watch_notice_header("Task not started", waited)
            reason = own_work_stall_reason(waited)
            what = (
                f"Work on {reference} hasn't started {_minutes(waited)} min after you "
                "recorded it here"
            )
            done = "The app has tried to start it again."
        await self._start_flag(
            workspace,
            project,
            ticket,
            started=moving,
            flag_prefix=(
                OWN_WORK_NO_HOST_REASON
                if stuck is not None and stuck.startswith(OWN_WORK_NO_HOST_REASON)
                else unstarted_prefix
                if unstarted_flag
                else quiet_prefix
            ),
            reason=reason,
            applies=lambda locked: locked.stage_id in open_stages and _own_work(locked),
            started_text="Work on it has started."
            if unstarted_flag
            else "Work on it is moving again.",
            marker=("own_work_started", "own_work_stalled"),
            notice=(
                f"{header}\n"
                f"{what}, so the task is marked Stuck.\n\n{{details}}\n\n{done} Don't ask the "
                "person what to do, don't do it here as well, and never record it again while "
                "it's open. Tell them now, warmly and in one line, what's happening. "
                "Call it a task; don't mention workers, sessions or the back office."
            ),
            seed="omni-own-work-stalled",
        )

    async def _unstarted(
        self, workspace: int, project: Project, roles: Roles, ticket: Ticket, role: str
    ) -> str:
        """Flag a first-stage ticket Stuck while its role hasn't picked it up, and start it again.

        Its start is only tried on a ticket write, and a failed one is only logged, so a
        ticket whose worker never started would sit with nothing said. The flag goes up first;
        the start is then tried again in the background, never waited on, since one can wait on
        its host for an hour. The next pass reads what it did, and lifts the flag once a worker
        is on the ticket.

        :returns: ``"off"`` with no worker on the ticket, for the usual checks to skip it;
            ``"stranded"`` with one that can't run, for their restart; else ``"on"``.
        """
        key = (project.id, ticket.id)
        on = await asyncio.to_thread(worker_still_on, self._factory, project, ticket.id, role)
        worker = (
            await asyncio.to_thread(open_ticket_worker, self._factory, project, ticket.id, role)
            if on
            else None
        )
        # A worker that never got a host can't run, and one set aside to be replaced or moved
        # runs no more, so neither has picked it up.
        stranded = on and (
            (
                worker is not None
                and worker.host_id is None
                and worker.runner_id is None
                and self._clock() - worker.created_at >= STRANDED_AFTER_SECONDS
            )
            or await asyncio.to_thread(worker_set_aside, self._factory, project, ticket.id, role)
        )
        on_state = "stranded" if stranded else "on" if on else "off"
        # A live worker that never wrote and isn't at work lost its first turn, and nothing
        # else gives it another, so it hasn't picked the ticket up either. A dead one is the
        # usual checks' to restart.
        now = self._clock()
        idle = (
            on
            and not stranded
            and worker is not None
            and now - worker.created_at >= _CHECK_SECONDS
            and assess_worker(worker, now=now, last_progress=now, stall_seconds=math.inf).health
            == "ok"
            and _agent_state(worker, int(now)) not in ("running", "waiting")
            and await asyncio.to_thread(worker_started, self._conversations, worker.id) is False
        )
        stuck = label_value(ticket, STUCK_LABEL)
        ours = stuck is not None and is_role_unstarted_reason(stuck)
        name = roles.names.get(role) or "Its role"
        if ours and stuck is not None and not stuck.startswith(f"{name}{_ROLE_UNSTARTED_LEAD}"):
            # Flagged for a role it has left: this role's wait starts afresh.
            ticket = await self._lift_unpicked(workspace, project, ticket, _UNPICKED_LIFTED)
            stuck = label_value(ticket, STUCK_LABEL)
            ours = stuck is not None and is_role_unstarted_reason(stuck)
        if (
            held_for_go(ticket.labels)
            # Only until a worker starts: one that has is watched as any other.
            or (waits_for_repository(ticket.labels) and not on)
            or (
                not on
                and await asyncio.to_thread(
                    ticket_worker_id, self._factory, project, ticket.id, role
                )
            )
        ):
            # Not to be started yet, or a worker was here and its part ended.
            self._unstarted_retried_at.pop(key, None)
            if ours:
                await self._lift_unpicked(workspace, project, ticket, _UNPICKED_LIFTED)
            return on_state
        if stuck is not None and not ours:
            # Unplaced, or flagged by a person or another check: that flag says why.
            self._unstarted_retried_at.pop(key, None)
            return on_state
        if on and not stranded and not idle:
            self._unstarted_retried_at.pop(key, None)
            if ours:
                await self._lift_unpicked(workspace, project, ticket)
            return on_state
        waited = self._clock() - await asyncio.to_thread(self._ready_since, project, ticket, role)
        under_way = (
            self._start_under_way_for(project.id, ticket.id)
            if self._start_under_way_for is not None
            else None
        )
        if (
            stuck is None
            and waited >= UNSTARTED_FLAG_SECONDS
            # A start under way may yet work, unless it has itself run that long.
            and (under_way is None or under_way >= UNSTARTED_FLAG_SECONDS)
        ):
            reason = role_unstarted_reason(name, waited)
            flagged = await self._start_flag(
                workspace,
                project,
                ticket,
                started=False,
                flag_prefix=reason,
                reason=reason,
                applies=lambda locked: (
                    locked.stage_id == ticket.stage_id
                    and assignee_role(locked.labels) == role
                    and not held_for_go(locked.labels)
                    and not _own_work(locked)
                ),
                started_text="Work on it has started.",
                marker=("role_picked_up", "role_not_picked_up"),
                notice=(
                    f"{watch_notice_header('Task not started', waited)}\n"
                    f"No one has picked up {_reference(ticket)} {_minutes(waited)} min after it "
                    "was assigned, so the task is marked Stuck.\n\n{details}\n\nThe app is "
                    "trying to start it again. Don't do it here as well. Tell the person now, "
                    "warmly and in one line, what's happening."
                ),
                seed="omni-role-not-picked-up",
            )
            if flagged and not idle:
                # The flag's write starts the worker too, so it's this window's try; it keeps
                # an idle one as it is.
                self._unstarted_retried_at[key] = self._clock()
        # The write's own start gets a pass first, then a try every stall window. A worker
        # that can't run is the usual checks' to restart.
        last = self._unstarted_retried_at.get(key)
        if idle and worker is not None:
            # Starting it again keeps the worker it has, so the worker is given its turn.
            if last is None or self._clock() - last >= HAND_OFF_STALL_SECONDS:
                self._unstarted_retried_at[key] = self._clock()
                await self._kick_idle_worker(workspace, project, ticket, worker)
            return on_state
        if (
            not stranded
            and under_way is None
            and self._retry_start is not None
            and waited >= _CHECK_SECONDS
            and (last is None or self._clock() - last >= HAND_OFF_STALL_SECONDS)
            and self._retry_start(project.id, ticket.id)
        ):
            self._unstarted_retried_at[key] = self._clock()
        return on_state

    async def _kick_idle_worker(
        self, workspace: int, project: Project, ticket: Ticket, worker: Conversation
    ) -> None:
        """Give a worker that never began its ticket a turn to begin it, and say so on it."""
        reference = _reference(ticket)
        title = defuse_tags(ticket.title or "Untitled", WRAPPER_TAGS)
        window = int(self._clock() // HAND_OFF_STALL_SECONDS)
        try:
            await self._delivery.deliver(
                worker.id,
                TurnDeliveryRequest(
                    workspace_id=workspace,
                    project_id=project.id,
                    user_id=project.user_id,
                    stable_id=hashlib.sha256(
                        f"failure-watch-idle-worker-v1:{project.id}:{ticket.id}:{worker.id}:"
                        f"{window}".encode()
                    ).hexdigest()[:32],
                    text=(
                        f"{watch_notice_header('Task not started')}\n"
                        f"You were started on {reference} but haven't begun it. Read its "
                        f"activity log and do it now.\n\n"
                        f"{fenced_data('IDLE_WORKER', 'Ticket title', title)}"
                    ),
                    automatic=FAILURE_WATCH_ORIGIN,
                    label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
                ),
            )
        except Exception:
            _logger.warning("Failure watch could not give an idle worker its turn", exc_info=True)
            return
        await self._record(
            ticket,
            Cycle("unstarted"),
            f"idle-worker:{worker.id}:{window}",
            "Its worker hadn't begun, so it was given its turn again.",
            EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID),
            marker={"kind": "idle_worker_kicked", "session_id": worker.id},
        )

    async def _lift_unpicked(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        text: str = "Work on it has started.",
    ) -> Ticket:
        """Lift *ticket*'s not-picked-up flag, saying *text*; returns the ticket after."""
        stuck = _unpicked_flag(ticket)
        if stuck is None:
            return ticket
        await self._start_flag(
            workspace,
            project,
            ticket,
            started=True,
            flag_prefix=stuck,
            reason=stuck,
            applies=lambda _locked: True,
            started_text=text,
            marker=("role_picked_up", "role_not_picked_up"),
            notice="",
            seed="omni-role-picked-up",
        )
        current = await asyncio.to_thread(self._factory.tickets.get_ticket, project.id, ticket.id)
        return current if current is not None else ticket

    def _ready_since(self, project: Project, ticket: Ticket, role: str) -> float:
        """When *ticket* last became *role*'s to start: filed, assigned to it, or let go.

        Read from its label edits, newest first: the edit after the latest one that left it
        another role's or held. An edit's labels are the ticket's whole labels after it.
        """
        events = self._factory.tickets.list_events(
            project.id, ticket.id, newest_first=True, limit=_EVENTS_READ
        ).items
        since: float = ticket.created_at
        newer: TicketEvent | None = None
        for event in events:
            changes = event.payload.get("changes") if isinstance(event.payload, dict) else None
            labels = changes.get("labels") if isinstance(changes, dict) else None
            if not isinstance(labels, list):
                continue
            if assignee_role(labels) != role or held_for_go(labels):
                return float(newer.created_at) if newer is not None else since
            newer = event
        # Its oldest edit read may itself have assigned it; counting from it never flags early.
        return max(since, float(newer.created_at)) if newer is not None else since

    async def _may_go_quiet(self, project: Project, ticket: Ticket, worker: Any) -> bool:
        """Whether a quiet worker means its task stopped, not that it's busy or waiting.

        A long tool call writes nothing until it returns, but its runner stays fresh; a
        worker that filed the work as children waits on them.
        """
        if _waits_on_someone(ticket):
            return False
        if _agent_state(worker, int(self._clock())) in ("running", "waiting for approval"):
            return False
        family = await asyncio.to_thread(self._factory.tickets.get_family, project.id, ticket.id)
        return family is None or not family.children

    def _held_by_limit(
        self, ticket: Ticket, agent_name: str, thread_id: str, acknowledged: str | None
    ) -> tuple[Project, Budget] | None:
        """The agent a hand-off went to and its budget, when its limit holds the work.

        That's when the agent is at its limit and the limit pauses the task its thread filed
        for the hand-off: the one its acknowledgement names (*acknowledged*, such as
        ``"T-6"``), else any it filed since the hand-off was sent.
        """
        thread = self._conversations.get_conversation(thread_id)
        if thread is None or not thread.project_id:
            return None
        agent = self._factory.project(thread.project_id, refresh_gate=False)
        # The labels are board-writable: only the agent the hand-off names counts.
        if agent is None or agent.name != agent_name:
            return None
        budget = omni_budget.read_budget(self._factory, agent)
        if budget is None or not budget.at_limit:
            return None
        if (ticket.id, budget.key) in self._paused_told:
            return agent, budget
        named = int(acknowledged[2:]) if acknowledged else None
        if named is not None:
            found = self._factory.tickets.get_ticket_by_number(agent.id, named)
            stage = (
                project_stages(factory_settings(agent.config)).get(found.stage_id)
                if found is not None
                else None
            )
            candidates = [found] if found is not None and stage and not stage.is_complete else []
        else:
            candidates = omni_budget._open_tickets(self._factory, agent)
        held = any(
            label_value(filed, HAND_OFF_CHAT_LABEL) == thread_id
            and filed.created_at >= ticket.created_at
            and omni_budget.paused_reason(
                filed,
                done=False,
                waiting=has_label(filed, NEEDS_HUMAN_LABEL),
                budget=budget,
            )
            for filed in candidates
        )
        return (agent, budget) if held else None

    async def _budget_paused(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        *,
        agent: Project,
        budget: Budget,
        flag_prefix: str | tuple[str, ...],
        applies: Callable[[Ticket], bool],
    ) -> None:
        """Take off our not-started flag from a task *agent*'s limit holds, and say so once.

        The chat that recorded it gets one line naming the limit and the choices instead
        of a stall notice, since sending it again would only meet the same limit.
        """
        told = (ticket.id, budget.key)
        stuck = label_value(ticket, STUCK_LABEL)
        if told in self._paused_told and (stuck is None or not stuck.startswith(flag_prefix)):
            return
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            current = label_value(locked, STUCK_LABEL)
            if not applies(locked) or current is None or not current.startswith(flag_prefix):
                return TicketChange()
            return TicketChange(
                labels=[label for label in locked.labels if label.get("key") != STUCK_LABEL],
                payload={
                    "text": f"Not stuck: paused because {agent.name} reached its spend limit.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": "budget_paused"},
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])
        await asyncio.to_thread(
            post_paused, self._factory, project, ticket, agent=agent, budget=budget
        )
        if written is not None and written[1]:
            # The stall note asked the chat to offer doing the task itself, which would
            # spend past the limit, so it hears that the pause replaced the stall.
            await self._notify_chat(
                workspace,
                project,
                ticket,
                f"{watch_notice_header('Task paused')}\n"
                f"{_reference(ticket)} is no longer stuck: the spend limit paused it. "
                "The chat already shows the person a line saying so."
                f"\n\n{{details}}\n\n{BUDGET_PAUSED_NOTE} If you offered to do it here, "
                "take that back in one line; don't repeat the paused line.",
                f"omni-budget-paused:{ticket.id}:{written[1][-1].position}",
            )
        if len(self._paused_told) >= _PAUSED_TOLD_MAX:
            self._paused_told.clear()
        self._paused_told.add(told)

    async def _start_flag(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        *,
        started: bool,
        flag_prefix: str,
        reason: str,
        applies: Callable[[Ticket], bool],
        started_text: str,
        marker: tuple[str, str],
        notice: str,
        seed: str,
        replaces: tuple[str, ...] = (),
    ) -> bool:
        """Clear our Stuck flag on a task that started, else set it and tell its chat.

        Returns whether the ticket was written.

        *applies* re-checks the locked ticket; *notice* is the chat's note, with
        ``{details}`` where the task's fenced title goes. A flag starting with one of
        *replaces* is ours too, and gives way to *reason*.
        """
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
        trace = self._watch_trace(workspace, project.id)

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Under the ticket's lock, so concurrent passes write it once.
            if not applies(locked):
                return TicketChange()
            current = label_value(locked, STUCK_LABEL)
            if started:
                if current is None or not current.startswith((flag_prefix, *replaces)):
                    return TicketChange()
                return TicketChange(
                    labels=[label for label in locked.labels if label.get("key") != STUCK_LABEL],
                    payload={
                        "text": started_text,
                        "system_actor": SYSTEM_ACTOR_NAME,
                        MARKER_KEY: {"kind": marker[0]},
                    },
                )
            if current is not None and (
                not replaces or current == reason[:200] or not current.startswith(replaces)
            ):
                return TicketChange()
            kept = [label for label in locked.labels if label.get("key") != STUCK_LABEL]
            return TicketChange(
                labels=[*kept, {"key": STUCK_LABEL, "value": reason[:200]}],
                payload={
                    "text": f"Flagged Stuck: {reason}.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": marker[1]},
                    # Readable on the task's activity: which pass and replica wrote the flag.
                    "watch": trace,
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is None or not written[1]:
            return False
        self._factory.ticket_events_written(written[0], written[1])
        chat = label_value(ticket, HAND_OFF_CHAT_LABEL)
        if started or chat is None:
            return True
        # The chat's stuck line states the stall; the note below only prompts the agent.
        from omnigent.omni_agents.task_outcomes import post_stuck

        await asyncio.to_thread(post_stuck, self._factory, project, ticket.id)
        await self._notify_chat(
            workspace, project, ticket, notice, f"{seed}:{ticket.id}:{written[1][-1].position}"
        )
        return True

    async def _notify_chat(
        self, workspace: int, project: Project, ticket: Ticket, notice: str, stable: str
    ) -> None:
        """Send *notice* to the chat that recorded *ticket*, with its title at ``{details}``.

        *stable* names this one notice, so a retried pass delivers it once.
        """
        chat = label_value(ticket, HAND_OFF_CHAT_LABEL)
        if chat is None:
            return
        chat = await asyncio.to_thread(task_chat_or, self._factory, project, ticket.id, chat)
        title = defuse_tags(ticket.title or "Untitled", WRAPPER_TAGS)
        text = notice.replace("{details}", fenced_data("HANDED_OFF_TASK", "Task title", title))
        try:
            await self._delivery.deliver(
                chat,
                TurnDeliveryRequest(
                    workspace_id=workspace,
                    project_id=project.id,
                    user_id=project.user_id,
                    stable_id=hashlib.sha256(stable.encode()).hexdigest()[:32],
                    text=text,
                    automatic=FAILURE_WATCH_ORIGIN,
                    label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
                ),
            )
        except Exception:
            # The flag is on the ticket and in the Tasks tab either way.
            _logger.warning(
                "Failure watch could not reach the chat that recorded a task", exc_info=True
            )

    async def _worker(self, project: Project, ticket: Ticket, role: str, roles: Roles) -> Any:
        """The ticket's own worker when the server keeps one, else the role's session."""
        if ticket_workers_on(project.config):
            worker = await asyncio.to_thread(
                open_ticket_worker, self._factory, project, ticket.id, role
            )
            return await self._session(worker.id) if worker is not None else None
        session_id = roles.sessions.get(role)
        return await self._session(session_id) if session_id else None

    async def _session(self, session_id: str) -> Conversation | None:
        return await asyncio.to_thread(
            self._conversations.get_conversation, session_id, label_keys=_SESSION_LABEL_KEYS
        )

    async def _worker_seen(self, session_id: str) -> float | None:
        """When the worker last wrote in its own session, or ``None`` when unreadable."""
        try:
            items = await asyncio.to_thread(
                self._conversations.list_items,
                session_id,
                limit=_SESSION_ITEMS_READ,
                order="desc",
            )
            mine = (float(item.created_at) for item in items.data if _worker_item(item))
            return next(mine, None)
        except Exception:
            _logger.debug("Failure watch couldn't read a worker's session", exc_info=True)
            return None

    async def _ticket(
        self,
        workspace: int,
        project: Project,
        roles: Roles,
        ticket: Ticket,
        role: str,
        stall_seconds: float,
    ) -> None:
        events = await asyncio.to_thread(
            self._factory.tickets.list_events,
            project.id,
            ticket.id,
            newest_first=True,
            limit=_EVENTS_READ,
        )
        events = list(events.items)
        cycle = read_cycle(events)
        progress = genuine_activity(events)
        last_progress = progress.created_at if progress is not None else ticket.created_at
        worker = await self._worker(project, ticket, role, roles)
        seen = None
        if worker is not None:
            # A worker that is busy in its session, opening a pull request or running tools,
            # is making progress though it hasn't written on the ticket yet.
            seen = await self._worker_seen(worker.id)
            if seen is not None:
                last_progress = max(last_progress, seen)
        now = self._clock()
        # A waiting or asked ticket's worker has no progress to make, so silence isn't a stall.
        found = assess_worker(
            worker,
            now=now,
            last_progress=last_progress,
            stall_seconds=math.inf if _waits_on_someone(ticket) else stall_seconds,
        )
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
        if _restart_flagged(ticket):
            flag = _restart_flag_event(events)
            if flag is not None and _asks_old_question(ticket):
                await self._hand_over_old_flag(project, roles, ticket, role, worker, flag, actor)
                return
            # The flag waits on the coordinator or a person and is never retried here, but
            # once the worker is back and working its warning is stale. Only the worker's own
            # lines count.
            if (
                flag is not None
                and found.health == "ok"
                and worker is not None
                and any(
                    event.position > flag.position
                    and event.actor.session_id == worker.id
                    and not system_event(event)
                    for event in events
                )
            ):
                await self._withdraw_restart_flag(project, ticket, actor, flag)
            elif flag is not None and not _still_down_handled(ticket, events, flag):
                # Telling the coordinator failed, or the server stopped before it could.
                await self._pass_on_still_down(project, roles, ticket, role, worker, flag, actor)
            return
        if _ends_by_itself(ticket) and found.health == "dead":
            # A timed or "on" wait ends by itself, so its worker restarts then. Any other
            # worker that is down is restarted now, as a wait the watch can't end would have it.
            session_id = worker.id if worker is not None else None
            wait = label_value(ticket, WAITING_LABEL) or ""
            marker = {"kind": "waiting-down", "session_id": session_id, "wait": wait}
            if not _newest_watch_line_is(events, marker):
                await self._record(
                    ticket,
                    cycle,
                    f"waiting-down:{session_id or 'none'}:{wait}",
                    f"The worker is down: {found.reason}. It restarts once the wait ends.",
                    actor,
                    marker=marker,
                )
            return
        if found.health == "ok":
            if worker is not None:
                prompt = _unpassed_prompt(events, worker.id)
                if prompt is not None or has_label(ticket, PROMPT_ASK_LABEL):
                    await self._prompt_past(
                        workspace, project, ticket, cycle, worker.id, prompt, actor
                    )
            if _retrying(ticket):
                # Up isn't enough after a retry: only a turn shows the failure is past.
                # Since its restart, or since the retry when it wasn't down to restart.
                since = (
                    (cycle.last_try_at, cycle.last_try_position)
                    if cycle.tries
                    else _retried_at(events)
                )
                if since is not None and (
                    (worker is not None and _agent_state(worker, int(now)) == "running")
                    # Times are whole seconds, and the restart comes a pass after the failure.
                    or (seen is not None and seen >= since[0])
                    # Only the worker's own lines: a person's or coordinator's aren't a turn.
                    or (
                        progress is not None
                        and progress.position > since[1]
                        and worker is not None
                        and progress.actor.session_id == worker.id
                    )
                ):
                    await self._lift_retrying(
                        project,
                        ticket,
                        actor,
                        cycle.key,
                        "Not stuck: the worker is running again.",
                    )
                return
            # Running again isn't enough: a stalled worker can run and still do nothing.
            if (
                cycle.tries
                and progress is not None
                and progress.position > cycle.last_try_position
            ):
                if has_label(ticket, URGENT_ASK_LABEL):
                    if progress.actor.session_id is None:
                        # A person's reply to the ask is no sign the worker is back.
                        return
                    await self._withdraw_urgent_ask(project, ticket, actor)
                await self._record(
                    ticket,
                    cycle,
                    "recovered",
                    f"The worker is back up after {_tries(cycle.tries)}.",
                    actor,
                )
            return
        if found.health == "prompt":
            assert worker is not None
            action = _prompt_action(worker.id)
            if cycle.prompt_session != worker.id:
                paused = await self._record_event(
                    ticket,
                    cycle,
                    f"prompt:{worker.id}:{last_progress}",
                    _prompt_line(action),
                    actor,
                    session_id=worker.id,
                )
                if paused is not None:
                    await self._ask_for_prompt(project, ticket, worker.id, paused, action, actor)
            elif action and asks_only_for_prompt(ticket.labels):
                # Answering one prompt can raise the next before any pass sees the worker
                # past it, so the question may still name the prompt already answered.
                await self._reword_prompt_ask(project, ticket, action, actor)
            return
        if cycle.tries and now - cycle.last_try_at < RESTART_COOLDOWN_S:
            return
        cause = lasting_failure(worker, now=now) if found.health == "dead" else None
        if cause is not None and (cycle.tries or not cycle.after_lasting_failure):
            # A restart meets the same error: say what it is now. Once a person clears the
            # flag, the worker gets one restart before this applies again.
            reference = _reference(ticket)
            await self._flag_stuck(
                project,
                ticket,
                actor,
                reason=f"{_STOPPED_REASON}{cause}",
                question=(
                    f'Work on {reference} stopped: {cause}. Once that\'s fixed, reply "retry" '
                    "here and it starts again."
                ),
                marker={"kind": "stuck", "cycle": cycle.key, "cause": cause},
            )
            return
        if (
            found.health == "dead"
            and worker is not None
            and _agent_state(worker, int(now)) == "unknown"
            and not is_session_closed(worker.labels, worker.title, conversation_id=worker.id)
        ):
            # An "unknown" worker has no runner yet, or its runner's heartbeat is stale while it
            # reconnects. Such a gap usually closes by itself, so neither a person nor a restart
            # is due until it outlasts the start allowance. The heartbeat reads stale only
            # RUNNER_LIVENESS_TTL_S after its last stamp, so the allowance starts there. A runner
            # whose stamp was cleared on a graceful disconnect is measured from the worker's last
            # write instead of its creation.
            if worker.runner_last_seen is not None:
                since = worker.runner_last_seen + RUNNER_LIVENESS_TTL_S
            elif worker.runner_id is not None:
                since = worker.updated_at
            else:
                since = worker.created_at
            if now - since < STRANDED_AFTER_SECONDS:
                return
        urgent = is_urgent_ticket(ticket.labels, ticket.priority)
        limit = _restart_limit(ticket)
        if urgent and not cycle.tries and not has_label(ticket, STUCK_LABEL):
            # Urgent work doesn't wait out a restart: a person is asked now, and the ask
            # is withdrawn if the restart below brings the worker back.
            reference = _reference(ticket)
            await self._flag_stuck(
                project,
                ticket,
                actor,
                reason=f"{_URGENT_ASK_REASON}{found.reason}",
                question=(
                    f"{_URGENT_ASK_QUESTION}{reference} failed: {found.reason}. It's being "
                    "restarted now; this clears by itself if the worker comes back."
                ),
                marker={"kind": "urgent_asked", "cycle": cycle.key},
                extra_labels=[{"key": URGENT_ASK_LABEL, "value": cycle.key}],
            )
        if cycle.tries >= limit:
            reason = f"{_tries(cycle.tries)} didn't help: {found.reason}"
            if urgent:
                reason = f"urgent, and {reason}"
            # The board's coordinator retries or cancels it; with none to tell, the Tasks list
            # asks a person, as it does for Urgent work.
            coordinator = (
                None if role == roles.router else await self._coordinator(project, roles, worker)
            )
            if await self._flag_stuck(
                project,
                ticket,
                actor,
                reason=reason,
                question=None,
                marker={"kind": "stuck", "cycle": cycle.key, "tries": cycle.tries},
                extra_labels=(
                    [] if coordinator else [{"key": STILL_DOWN_ASK_LABEL, "value": "a person"}]
                ),
            ):
                if coordinator is not None:
                    self._queue_still_down(project, ticket, cycle.key, coordinator, found.reason)
            return
        attempt = cycle.tries + 1
        if not await self._record(
            ticket,
            cycle,
            f"restart:{attempt}",
            f"Restarting the worker because {found.reason}. Try {attempt} of {limit}."
            + (" It's Urgent, so a person has been asked too." if urgent else ""),
            actor,
            session_id=worker.id if worker is not None else None,
        ):
            return
        await self._restart(
            workspace,
            project,
            roles,
            ticket,
            role,
            worker,
            found,
            cycle,
            attempt,
            wait_ended=_wait_ended_since(events, cycle),
        )

    async def _restart(
        self,
        workspace: int,
        project: Project,
        roles: Roles,
        ticket: Ticket,
        role: str,
        worker: Conversation | None,
        found: Assessment,
        cycle: Cycle,
        attempt: int,
        *,
        wait_ended: str | None = None,
    ) -> None:
        """Start a missing worker, else have the coordinator restart a wedged one.

        *wait_ended* is why the ticket's wait on another ticket ended while its worker was
        down, which the restarted worker is told rather than woken for separately.
        """
        if worker is not None:
            # A model the worker is pinned to whose budget ran out would only fail it again.
            await self._repin_worker(worker.id)
        if self._reconcile is not None and (worker is None or worker.archived):
            try:
                await self._reconcile(project.id, ticket.id)
                return
            except Exception:
                _logger.warning("Failure watch could not start a ticket worker", exc_info=True)
        if (
            self._replace_worker is not None
            and worker is not None
            and not worker.archived
            and role != roles.router
            and await self._move_worker(project, ticket, role, worker, found, cycle, attempt)
        ):
            if worker.git_branch is not None:
                await self._work_lost(workspace, project, roles, ticket, worker, cycle, attempt)
            return
        coordinator = await self._coordinator(project, roles, worker)
        reference = _reference(ticket)
        title = defuse_tags(ticket.title or "Untitled", WRAPPER_TAGS)
        details = fenced_data("FAILED_WORKER", "Ticket title", title)
        if worker is not None and role == roles.router:
            # The coordinator is the worker; a turn to its own session resumes it.
            target = worker.id
            text = (
                f"{watch_notice_header('Session restarted')}\n"
                f"Your session was restarted because {found.reason}. {_ended_sentence(wait_ended)}"
                f"Pick {reference} back up from its activity log.\n\n{details}"
            )
        else:
            # No live coordinator: start one, or the ticket says why the restart can't happen.
            if coordinator is None:
                coordinator = await self._revive_coordinator(workspace, project, roles, ticket)
            if coordinator is None:
                return
            target = coordinator
            how = (
                f"(identity_id `{role}`, restart true, session_id `{worker.id}`)"
                if worker is not None
                else f"(identity_id `{role}`), since it has no live session"
            )
            text = (
                f"{watch_notice_header('Worker down')}\n"
                f"The worker on {reference} needs a restart because "
                f"{found.reason}. {_ended_sentence(wait_ended)}Role id: `{role}`.\n\n{details}\n\n"
                f"Restart it now with {FACTORY_MCP_SERVICE}__identity_session {how}, then "
                f"tell it to pick {reference} back up. This is try {attempt} of "
                f"{_restart_limit(ticket)}; after that it's flagged Stuck."
            )
        try:
            await self._delivery.deliver(
                target,
                TurnDeliveryRequest(
                    workspace_id=workspace,
                    project_id=project.id,
                    user_id=project.user_id,
                    stable_id=_stable_id(ticket, cycle, attempt),
                    text=text,
                    automatic=FAILURE_WATCH_ORIGIN,
                    label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
                ),
            )
        except Exception:
            # The try still counts: a coordinator that can't take it is part of the failure.
            _logger.warning("Failure watch could not reach the coordinator", exc_info=True)

    async def _move_worker(
        self,
        project: Project,
        ticket: Ticket,
        role: str,
        worker: Conversation,
        found: Assessment,
        cycle: Cycle,
        attempt: int,
    ) -> bool:
        """Start the ticket's worker afresh on a healthy host; ``False`` keeps the restart.

        The restart counts either way, so the limit and the Stuck flag are unchanged.
        """
        assert self._replace_worker is not None
        try:
            moved = await self._replace_worker(
                project, ticket, role, worker, cycle.tries >= 1, cycle.moved_from
            )
        except Exception:
            _logger.warning("Failure watch could not move a ticket worker", exc_info=True)
            return False
        if moved is None:
            return False
        session_id, from_host, to_host = moved
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
        await self._record(
            ticket,
            cycle,
            f"moved:{attempt}",
            f"Moved the worker from host {from_host or 'unknown'} to host {to_host} "
            f"because {found.reason}. A fresh worker picks the ticket up there.",
            actor,
            session_id=session_id,
            marker={
                "kind": "moved",
                "cycle": cycle.key,
                "session_id": session_id,
                "from_host": from_host,
            },
        )
        return True

    async def _work_lost(
        self,
        workspace: int,
        project: Project,
        roles: Roles,
        ticket: Ticket,
        worker: Conversation,
        cycle: Cycle,
        attempt: int,
    ) -> None:
        """Say the moved worker's branch stayed on its old host, out of the new worker's reach.

        The new worker starts on a fresh branch and can't reach the old host's worktree, so
        this is posted on the ticket and to the coordinator, not left to be found later.
        """
        branch = worker.git_branch
        assert branch is not None
        old_host = worker.host_id or "unknown"
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
        await self._record(
            ticket,
            cycle,
            f"lost:{attempt}",
            f"Work may be lost: branch `{branch}` stayed on host {old_host}. Commits on it "
            "that were never pushed can't be reached from the new worker, which starts over.",
            actor,
        )
        coordinator = await self._coordinator(project, roles, worker)
        if coordinator is None:
            return
        text = (
            f"{watch_notice_header('Work may be lost')}\n"
            f"The worker on {_reference(ticket)} was moved off host {old_host}. Its branch "
            f"`{branch}` stayed there, so commits on it that were never pushed can't be reached. "
            "A fresh worker starts over on the ticket."
        )
        try:
            await self._delivery.deliver(
                coordinator,
                TurnDeliveryRequest(
                    workspace_id=workspace,
                    project_id=project.id,
                    user_id=project.user_id,
                    stable_id=_stable_id(ticket, cycle, attempt, "lost"),
                    text=text,
                    automatic=FAILURE_WATCH_ORIGIN,
                    label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
                ),
            )
        except Exception:
            _logger.warning(
                "Failure watch could not tell the coordinator of lost work", exc_info=True
            )

    async def _keep_board_roles(
        self,
        workspace: int,
        project: Project,
        roles: Roles,
        in_flight: Sequence[str],
        *,
        initial: str | None = None,
    ) -> Roles:
        """Revive the board's coordinator and back office when neither is running.

        A quiet board writes no ticket to wake them, so this runs on the timer, for a board
        with open work only. An idle session is left alone. Returns the roles as they stand
        after any revival, so the rest of the pass sees the new sessions.
        """
        if self._start_role is None:
            return roles
        page = await asyncio.to_thread(
            self._factory.tickets.scan_ticket_page, project.id, in_flight
        )
        if initial is not None:
            self._board_open[project.id] = (initial, list(page.items))
        # The watch's own notices about the agent's chat or jobs are not work for its roles.
        open_work = [ticket for ticket in page.items if not is_watch_flag(ticket)]
        if not open_work:
            return roles
        anchor = _anchor_ticket(open_work)
        if all(has_label(t, STUCK_LABEL) or has_label(t, NEEDS_HUMAN_LABEL) for t in open_work):
            _logger.warning(
                "Every open ticket on %s is flagged, so a board role's line goes on the oldest",
                project.id,
            )
        revived = False
        # A task handed to another agent is that agent's to work, so it gives this board's
        # back office nothing to do and no reason to start one.
        back_office = [
            role
            for role in roles.names
            if role not in roles.retired and identity_key(role) == BACK_OFFICE_IDENTITY_UUID
        ]
        if all(label_value(t, HANDED_OFF_LABEL) is not None for t in page.items):
            # Nothing to do is as good as running: a flag it raised before the hand-off lifts.
            for role in back_office:
                self._gave_up.discard((project.id, role))
                self._no_host_asked.discard((project.id, role))
                await self._clear_board_flag(project, role, "back office", page.items)
            back_office = []
        board_roles = [
            (roles.router, "coordinator"),
            *((role, "back office") for role in back_office),
        ]
        for identity_id, label in board_roles:
            if identity_id is None or identity_id in roles.retired:
                continue
            key = (project.id, identity_id)
            session_id = roles.sessions.get(identity_id)
            session = await self._session(session_id) if session_id else None
            if session is None or (session.host_id is None and session.runner_id is None):
                runnable = await self._adopt_runnable(project, identity_id, label, session)
                if runnable is not None:
                    session_id, session = runnable.id, runnable
                    revived = True
            # The same judgement a worker gets: a missing, closed, archived or disconnected
            # session is down; an idle one is fine, unless it never got a host to run on.
            now = self._clock()
            unplaced = (
                session is not None
                and _never_placed(session, now)
                and await asyncio.to_thread(
                    role_placed_at_start, self._factory, project, identity_id, session
                )
            )
            found = (
                Assessment("dead", "its session never got a host")
                if unplaced
                else assess_worker(session, now=now, last_progress=now, stall_seconds=math.inf)
            )
            mid_turn = found.health == "dead" and await self._still_at_work(session, now)
            if mid_turn:
                found = Assessment("ok")
            if found.health != "dead":
                self._gave_up.discard(key)
                self._no_host_asked.discard(key)
                if not (
                    label == "coordinator"
                    and session is not None
                    and self._lead_flag_held(key, session.id, page.items)
                ):
                    await self._clear_board_flag(project, identity_id, label, page.items)
                if label == "coordinator" and initial is not None and session is not None:
                    try:
                        if not mid_turn and await self._keep_lead_at_work(
                            workspace, project, identity_id, session, page.items, initial, now
                        ):
                            revived = True
                    except Exception:
                        _logger.warning(
                            "Failure watch couldn't check a coordinator's tickets", exc_info=True
                        )
                continue
            await self._load_revives(project, identity_id, session_id, page.items)
            if key in self._gave_up or self._cooling(*key):
                continue
            try:
                runner_error = runner_start_failure(session)
                if runner_error is not None and runner_error.startswith(_NO_HARNESS_HOST_PREFIX):
                    # No host can run it, so another start only fails the same way.
                    await self._give_up(
                        project,
                        anchor,
                        label,
                        identity_id,
                        f"can't start: no host can run this harness. {runner_error}",
                    )
                    continue
                cause = lasting_failure(session, now=now)
                if cause == _LASTING_FAILURES["budget_exhausted"] and session is not None:
                    used_up = budget_used_up(
                        session.labels.get(_LAST_TASK_ERROR_MESSAGE_LABEL_KEY) or ""
                    )
                    if used_up is not None:
                        await self._give_up(
                            project,
                            anchor,
                            label,
                            identity_id,
                            f"stopped: {used_up}",
                            then=_BUDGET_STEP,
                        )
                        continue
                    # It moved to another model, so a prompt continues it there.
                    cause = None
                if cause is not None:
                    # A restart would meet the same error again, so a person decides.
                    await self._give_up(project, anchor, label, identity_id, f"stopped: {cause}")
                    continue
                cut_at = runner_cut_at(session)
                uncounted = [
                    at
                    for at in self._uncounted_times.get(key, [])
                    if now - at < BOARD_REVIVE_WINDOW_S
                ]
                counted = (
                    cut_at is None
                    or cut_at - self._last_revive_at.get(key, -math.inf) < BOARD_CUT_AFTER_S
                    or len(uncounted) >= BOARD_REVIVES_PER_WINDOW
                )
                if counted and self._revives_used(key, now) >= BOARD_REVIVES_PER_WINDOW:
                    how = (
                        f"and its runner never started: {runner_error}"
                        if runner_error is not None
                        else "and keeps stopping"
                    )
                    await self._give_up(
                        project,
                        anchor,
                        label,
                        identity_id,
                        f"has been started again {BOARD_REVIVES_PER_WINDOW} times in an hour "
                        + how,
                    )
                    continue
                # An idle session that stopped on one turn's error is prompted, not replaced.
                # One whose runner never started or went away can't take a prompt, so its role
                # is started again, which resumes the session when it can.
                errored = (
                    session is not None
                    and not unplaced
                    and not session.archived
                    and runner_error is None
                    and cut_at is None
                    and session.labels.get(_LAST_TASK_ERROR_CODE_LABEL_KEY)
                    not in _RUNNER_CUT_CODES
                    and _agent_state(session, int(now)) in ("error", "failed")
                )
                started = await self._revive(
                    workspace,
                    project,
                    identity_id,
                    label,
                    anchor,
                    existing=session.id if errored and session is not None else None,
                    cut_at=None if counted else cut_at,
                    # Resuming a session that has no host would only hand it back.
                    replacing=session.id if unplaced and session is not None else None,
                )
            except Exception:
                _logger.warning("Failure watch skipped a board role", exc_info=True)
                continue
            if started is not None:
                revived = True
                await self._clear_board_flag(project, identity_id, label, page.items)
        if not revived:
            return roles
        return await asyncio.to_thread(project_roles, self._factory.identities, project)

    def _lead_flag_held(
        self, key: tuple[str, str], session_id: str, tickets: Sequence[Ticket]
    ) -> bool:
        """Whether the coordinator's flag stays though its session reads healthy: it was
        handed to a person, or the session a restart couldn't replace is still the one."""
        unreplaced = self._lead_unreplaced.get(key)
        return _lead_handed_to_person(tickets) or (
            unreplaced is not None and unreplaced[1] == session_id
        )

    async def _keep_lead_at_work(
        self,
        workspace: int,
        project: Project,
        identity_id: str,
        session: Conversation,
        tickets: Sequence[Ticket],
        initial: str,
        now: float,
    ) -> bool:
        """Wake an idle coordinator that left tickets assigned to it in the first stage.

        An idle session with a host reads as healthy, but one whose turn ended on a host
        drop or a refused tool takes no new ticket on its own. It's woken with the tickets
        named; if the turn never runs, it's started fresh. Returns whether it was started.
        """
        key = (project.id, identity_id)
        present = {ticket.id for ticket in tickets}
        for named_key in [k for k in self._lead_named_at if k[0] == project.id]:
            if named_key[1] not in present:
                del self._lead_named_at[named_key]
        if _lead_handed_to_person(tickets):
            # Read from the board, so it holds across restarts: tried again only once the
            # person clears the question.
            self._lead_gave_up.add(key)
            return False
        if key in self._lead_gave_up:
            self._lead_gave_up.discard(key)
            for named_key in [k for k in self._lead_named_at if k[0] == project.id]:
                del self._lead_named_at[named_key]
        unreplaced = self._lead_unreplaced.get(key)
        if unreplaced is not None:
            tried_at, stale = unreplaced
            seen = await self._worker_seen(session.id) if stale == session.id else None
            if stale == session.id and (seen is None or seen < tried_at):
                # Its flag says why; waking it again would only queue more turns for it.
                return False
            self._lead_unreplaced.pop(key, None)
        waiting = [
            ticket
            for ticket in tickets
            if ticket.stage_id == initial
            and _assignee_is(ticket, identity_id)
            and not has_label(ticket, STUCK_LABEL)
            and not has_label(ticket, NEEDS_HUMAN_LABEL)
            and not has_label(ticket, WAITING_LABEL)
            and now - ticket.updated_at >= LEAD_BACKLOG_S
        ]
        busy = _agent_state(session, int(now)) in ("running", "waiting for approval")
        woken = self._lead_woken.get(key)
        if woken is not None:
            at, woken_session, named = woken
            untouched = [t for t in waiting if t.id in named and t.updated_at < at]
            if woken_session != session.id or len(untouched) < len(named):
                # Another session took over, or the turn ran and touched a named ticket.
                self._lead_woken.pop(key, None)
                return False
            if busy:
                return False
            seen = await self._worker_seen(session.id)
            if seen is not None and seen >= at:
                # The turn ran, whatever it decided about the tickets.
                self._lead_woken.pop(key, None)
                return False
            if now - at < LEAD_WAKE_GRACE_S:
                return False
            self._lead_woken.pop(key, None)
            if self._cooling(*key):
                for ticket in untouched:
                    self._lead_named_at.pop((project.id, ticket.id), None)
                return False
            await self._load_revives(project, identity_id, session.id, tickets)
            for ticket in untouched:
                self._lead_named_at.pop((project.id, ticket.id), None)
            if self._revives_used(key, now) >= BOARD_REVIVES_PER_WINDOW:
                await self._give_up(
                    project, untouched[0], "coordinator", identity_id, _LEAD_GAVE_UP_CAUSE
                )
                return False
            # Its own session took the wake and never ran it, so resuming that one would
            # only hold the next brief the same way.
            started = await self._revive(
                workspace, project, identity_id, "coordinator", untouched[0], replacing=session.id
            )
            if started is None:
                self._lead_unreplaced[key] = (now, session.id)
            return started is not None
        # A turn that ended on a host drop can leave the session reading idle or unknown;
        # either way it isn't at work, so only a running or asking one is left alone. Just
        # started again, it has its brief to read the board.
        if busy or self._cooling(*key):
            return False
        fresh = [
            ticket
            for ticket in waiting
            if (named_at := self._lead_named_at.get((project.id, ticket.id))) is None
            or now - named_at >= LEAD_REWAKE_S
            # Changed since, as when handed back to it.
            or ticket.updated_at > named_at
        ]
        if not fresh:
            return False
        # The same tickets named to the same session within a rewake period are one turn,
        # however often a deferred delivery is sent again.
        named_ids = ",".join(sorted(ticket.id for ticket in fresh))
        stable_id = hashlib.sha256(
            f"failure-watch-lead-wake-v2:{project.id}:{session.id}:{named_ids}:"
            f"{int(now // LEAD_REWAKE_S)}".encode()
        ).hexdigest()[:32]
        try:
            accepted = await self._delivery.deliver(
                session.id,
                TurnDeliveryRequest(
                    workspace_id=workspace,
                    project_id=project.id,
                    user_id=project.user_id,
                    stable_id=stable_id,
                    text=lead_backlog_brief(fresh),
                    automatic=FAILURE_WATCH_ORIGIN,
                    label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
                ),
            )
        except Exception:
            # Deferred or failed: nothing was taken, so the next pass sends it again.
            _logger.warning("Failure watch could not wake a coordinator", exc_info=True)
            return False
        if accepted is False:
            # Refused, as at the spend limit: starting it again wouldn't help.
            return False
        for ticket in fresh:
            self._lead_named_at[(project.id, ticket.id)] = now
        # Held for a host that's away counts as taken, as does any retry the plane asks for:
        # either way the session didn't run it, which the grace then decides on.
        self._lead_woken[key] = (now, session.id, frozenset(ticket.id for ticket in fresh))
        return False

    async def _adopt_runnable(
        self, project: Project, identity_id: str, label: str, current: Conversation | None
    ) -> Conversation | None:
        """Point the role at another of its open sessions that is at work, when its own has none.

        A role has one session. One left without its pointer, or replaced by a session that
        never got a host, would otherwise run beside a new start or not run at all. The
        hostless session it replaces has no runner to stop, so it is archived.
        """
        try:
            sessions = await asyncio.to_thread(
                role_sessions, self._conversations, project, identity_id
            )
        except Exception:
            _logger.warning("Failure watch couldn't list the %s's sessions", label, exc_info=True)
            return None
        now = self._clock()
        if current is not None and now - current.created_at < IDENTITY_START_TIMEOUT_SECONDS:
            # A start still binding its host isn't hostless yet.
            return None
        runnable = None
        for session in sessions:
            if session.host_id is None or (current is not None and session.id == current.id):
                continue
            fresh = session.runner_id is not None and runner_seen_is_fresh(
                session.runner_last_seen, int(now)
            )
            seen = None if fresh else await self._worker_seen(session.id)
            if fresh or (seen is not None and now - seen < BOARD_BUSY_WITHIN_S):
                runnable = session
                break
        if runnable is None:
            return None
        if not await asyncio.to_thread(
            self._factory.identities.set_active_session,
            project.id,
            identity_id,
            runnable.id,
            expected=current.id if current is not None else None,
        ):
            return None
        _logger.info("Failure watch gave the %s back its running session %s", label, runnable.id)
        if current is not None and not current.archived:
            await asyncio.to_thread(
                self._conversations.update_conversation, current.id, archived=True
            )
        return await self._session(runnable.id)

    async def _still_at_work(self, session: Conversation | None, now: float) -> bool:
        """Whether a board role whose runner looks gone still wrote in its session lately.

        Only the runner's own signals, a stale heartbeat or a dropped connection, are doubted:
        a closed, archived or failed session is down whatever it wrote.
        """
        if session is None or _agent_state(session, int(now)) not in ("unknown", "disconnected"):
            return False
        seen = await self._worker_seen(session.id)
        return seen is not None and now - seen < BOARD_BUSY_WITHIN_S

    def _cooling(self, project_id: str, identity_id: str) -> bool:
        """Whether *identity_id* was revived less than a cooldown ago on this project."""
        revived_at, _ = self._revived.get((project_id, identity_id), (-math.inf, None))
        return self._clock() - revived_at < RESTART_COOLDOWN_S

    async def _load_revives(
        self,
        project: Project,
        identity_id: str,
        session_id: str | None,
        tickets: Sequence[Ticket],
    ) -> None:
        """Read a board role's revives in the window, and a flag it still has, off its tickets.

        Counts live in memory, so without this each server restart would start the cap over and
        flag another task. Done once per role; a revive line without a role is matched by session.
        """
        key = (project.id, identity_id)
        if key in self._revives_loaded:
            return
        self._revives_loaded.add(key)
        now = self._clock()
        seen: list[float] = []
        latest = -math.inf
        cut: list[float] = []
        for ticket in sorted(tickets, key=lambda ticket: ticket.created_at)[:_REVIVE_TICKETS_READ]:
            try:
                events = await asyncio.to_thread(
                    self._factory.tickets.list_events,
                    project.id,
                    ticket.id,
                    newest_first=True,
                    limit=_EVENTS_READ,
                )
            except Exception:
                _logger.warning("Failure watch couldn't read a board role's lines", exc_info=True)
                continue
            newest_stuck = True
            for event in events.items:
                marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
                if not isinstance(marker, dict):
                    continue
                kind = marker.get("kind")
                board = marker.get("cycle") == "board"
                if kind == "stuck":
                    # The newest flag on a still-Stuck task is the one standing.
                    if newest_stuck and board and marker.get("identity") == identity_id:
                        if has_label(ticket, STUCK_LABEL):
                            if marker.get("cause") == NO_HOST_CAUSE:
                                # Not a give-up: a connected host brings the role back.
                                self._no_host_asked.add(key)
                            else:
                                self._gave_up.add(key)
                    newest_stuck = False
                    continue
                role = marker.get("identity")
                mine = role == identity_id or (
                    role is None
                    and session_id is not None
                    and marker.get("session_id") == session_id
                )
                if kind == "revive" and board and mine:
                    at = marker.get("at")
                    at = float(at if isinstance(at, int) else event.created_at)
                    latest = max(latest, at)
                    if now - at < BOARD_REVIVE_WINDOW_S:
                        (seen if marker.get("counted", True) else cut).append(at)
        # Read before this watch revives the role, so nothing here is counted twice.
        self._revive_times[key] = sorted([*seen, *self._revive_times.get(key, [])])
        self._uncounted_times[key] = sorted([*cut, *self._uncounted_times.get(key, [])])
        if latest > self._last_revive_at.get(key, -math.inf):
            self._last_revive_at[key] = latest

    def _revives_used(self, key: tuple[str, str], now: float) -> int:
        """How many times *key* was revived in the window, pruning older tries."""
        times = [at for at in self._revive_times.get(key, []) if now - at < BOARD_REVIVE_WINDOW_S]
        self._revive_times[key] = times
        return len(times)

    async def _revive_coordinator(
        self, workspace: int, project: Project, roles: Roles, ticket: Ticket
    ) -> str | None:
        """Start the board's coordinator for a restart that has none, or flag *ticket* why not."""
        if roles.router is None:
            await self._flag_role_down(project, ticket, "coordinator", None)
            return None
        key = (project.id, roles.router)
        await self._load_revives(project, roles.router, roles.sessions.get(roles.router), [ticket])
        if self._cooling(*key):
            # Revived a moment ago, possibly by this pass: that session is the coordinator.
            _, started = self._revived[key]
            if started is None:
                await self._flag_role_down(project, ticket, "coordinator", roles.router)
            return started
        if (
            key in self._gave_up
            or self._revives_used(key, self._clock()) >= BOARD_REVIVES_PER_WINDOW
        ):
            await self._give_up(
                project,
                ticket,
                "coordinator",
                roles.router,
                "keeps stopping and isn't started again",
            )
            return None
        return await self._revive(workspace, project, roles.router, "coordinator", ticket)

    async def _revive(
        self,
        workspace: int,
        project: Project,
        identity_id: str,
        label: str,
        ticket: Ticket,
        *,
        existing: str | None = None,
        cut_at: int | None = None,
        replacing: str | None = None,
    ) -> str | None:
        """Start a board role's session, or brief its *existing* one, and say so on *ticket*.

        With *replacing*, that session is retired and a new one started in its place.

        A revive for a runner cut at *cut_at* doesn't count toward the cap. A start that fails
        is flagged on *ticket* instead. Returns the session id, or ``None``.
        """
        key = (project.id, identity_id)
        now = self._clock()
        self._last_revive_at[key] = now
        (self._revive_times if cut_at is None else self._uncounted_times).setdefault(
            key, []
        ).append(now)
        started = existing
        if started is None and self._start_role is not None:
            try:
                started = (
                    await self._start_role(project, identity_id, replacing=replacing)
                    if replacing is not None
                    else await self._start_role(project, identity_id)
                )
            except NoConnectedHostForRole:
                # Nothing started, so this try doesn't count against the cap, and the role
                # isn't marked as having failed to start. A person is asked once, not per try.
                (self._revive_times if cut_at is None else self._uncounted_times)[key].remove(now)
                if key not in self._no_host_asked:
                    self._no_host_asked.add(key)
                    await self._flag_stuck(
                        project,
                        ticket,
                        EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID),
                        reason=f"no connected host can run the {label}",
                        question=(
                            f"No connected host can run {label}; connect one or change its host"
                        ),
                        marker={
                            "kind": "stuck",
                            "cycle": "board",
                            "identity": identity_id,
                            "cause": NO_HOST_CAUSE,
                        },
                    )
                return None
            except Exception:
                _logger.warning("Failure watch could not start the %s", label, exc_info=True)
        if started is None:
            self._revived[key] = (now, None)
            await self._flag_role_down(project, ticket, label, identity_id)
            return None
        self._revived[key] = (now, started)
        self._no_host_asked.discard(key)
        if existing is None and label == "coordinator":
            # A fresh start was told nothing yet: tickets named to its predecessor are
            # named to it once its brief has had the cooldown to move them.
            self._lead_woken.pop(key, None)
            for named_key in [k for k in self._lead_named_at if k[0] == project.id]:
                del self._lead_named_at[named_key]
        attempt = f"cut{cut_at}" if cut_at is not None else str(len(self._revive_times[key]))
        stable_id = hashlib.sha256(
            f"failure-watch-revive-v1:{project.id}:{started}:{attempt}".encode()
        ).hexdigest()[:32]
        try:
            await self._delivery.deliver(
                started,
                TurnDeliveryRequest(
                    workspace_id=workspace,
                    project_id=project.id,
                    user_id=project.user_id,
                    stable_id=stable_id,
                    text=REVIVED_BRIEF,
                    automatic=FAILURE_WATCH_ORIGIN,
                    label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
                ),
            )
        except Exception:
            _logger.warning("Failure watch could not brief a revived %s", label, exc_info=True)
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
        marker: dict[str, Any] = {
            "kind": "revive",
            "cycle": "board",
            "session_id": started,
            "identity": identity_id,
            "at": int(now),
        }
        text = f"The {label} wasn't running, so it was started again."
        if cut_at is not None:
            marker.update(counted=False, cut_at=cut_at)
            text = f"The {label}'s runner stopped after a long run, so its session was resumed."
        # A restart that worked changes nothing for the person; failures and give-ups still flag.
        await self._record(
            ticket,
            Cycle("board"),
            f"revive:{started}:{attempt}",
            text,
            actor,
            marker=marker,
            agents_only=True,
        )
        return started

    async def _give_up(
        self,
        project: Project,
        ticket: Ticket,
        label: str,
        identity_id: str,
        reason: str,
        *,
        then: str | None = None,
    ) -> None:
        """Stop reviving *identity_id* and flag *ticket* for a person, once."""
        self._gave_up.add((project.id, identity_id))
        await self._flag_role_down(project, ticket, label, identity_id, reason, then=then)

    async def _flag_role_down(
        self,
        project: Project,
        ticket: Ticket,
        label: str,
        identity_id: str | None,
        reason: str = "isn't running and couldn't be started",
        *,
        then: str | None = None,
    ) -> None:
        """Flag one task for a person: the board's *label* is down, for *reason*.

        *then* is what the person does about it, when that's more than checking the session.

        One problem is one question: a board whose *label* is already flagged on a task isn't
        flagged again, and a task the board's "isn't running, so N tasks can't start" question
        covers is left to it. The flag goes on *ticket* unless it's covered, else on the
        oldest task that isn't, and says how many tasks wait.
        """
        # The board's open tickets, from this pass's scan: a ticket that has since moved to
        # an end stage isn't among them, so it's never flagged.
        initial, open_tickets = self._board_open.get(project.id, (None, [ticket]))
        if not open_tickets:
            return
        prefix = f"the {label} "
        if any((label_value(t, STUCK_LABEL) or "").startswith(prefix) for t in open_tickets):
            return
        covers_new = False
        if label == "coordinator" and identity_id is not None and initial is not None:
            roles = await asyncio.to_thread(project_roles, self._factory.identities, project)
            covers_new = await asyncio.to_thread(
                router_is_down,
                self._factory,
                project,
                identity_id,
                roles.sessions.get(identity_id),
            )
        unstarted: set[str] = set()
        if covers_new:
            # The same tasks the not-started question names: in the first stage, no session.
            waiting = [t.id for t in open_tickets if t.stage_id == initial]
            totals = await asyncio.to_thread(
                self._factory.tickets.card_session_totals, project.id, waiting
            )
            unstarted = {ticket_id for ticket_id in waiting if not totals.get(ticket_id)}
        waiting_on_it = [
            t for t in open_tickets if t.id not in unstarted and not held_for_go(t.labels)
        ]
        candidates = [
            t
            for t in waiting_on_it
            if not has_label(t, STUCK_LABEL) and not has_label(t, NEEDS_HUMAN_LABEL)
        ]
        if not candidates:
            return
        target = min(candidates, key=lambda t: (t.created_at, t.number))
        count = len(waiting_on_it)
        waiting = f"so {count} task{'s' if count != 1 else ''} can't go on"
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
        await self._flag_stuck(
            project,
            target,
            actor,
            reason=f"the {label} {reason}",
            question=(
                f"The {label} for this board {reason}, {waiting}. "
                + (
                    then
                    or "Check its session, then remove the stuck label to let it be tried again."
                )
            ),
            marker={"kind": "stuck", "cycle": "board", "identity": identity_id},
        )

    async def _clear_board_flag(
        self, project: Project, identity_id: str, label: str, tickets: Sequence[Ticket]
    ) -> bool:
        """Lift the flag a board role's failure put on a ticket, once the role runs again.

        Only a ticket whose newest Stuck marker is this role's board flag is touched, so a
        flag a person or a task's own worker set stays.
        """
        cleared = False
        for ticket in tickets:
            if not has_label(ticket, STUCK_LABEL):
                continue
            events = await asyncio.to_thread(
                self._factory.tickets.list_events,
                project.id,
                ticket.id,
                newest_first=True,
                limit=_EVENTS_READ,
            )
            newest = next(
                (
                    marker
                    for event in events.items
                    if isinstance(event.payload, dict)
                    and isinstance(marker := event.payload.get(MARKER_KEY), dict)
                    and marker.get("kind") == "stuck"
                ),
                None,
            )
            if (
                newest is None
                or newest.get("cycle") != "board"
                or newest.get("identity") != identity_id
            ):
                continue

            def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
                if not has_label(locked, STUCK_LABEL):
                    return TicketChange()
                labels = [
                    label_
                    for label_ in locked.labels
                    if label_.get("key") not in (STUCK_LABEL, NEEDS_HUMAN_LABEL)
                ]
                return TicketChange(
                    labels=labels,
                    payload={
                        "text": f"The {label} is running again.",
                        "system_actor": SYSTEM_ACTOR_NAME,
                        MARKER_KEY: {"kind": "board_back", "cycle": "board"},
                    },
                )

            actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
            written = await asyncio.to_thread(
                self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
            )
            if written is not None and written[1]:
                self._factory.ticket_events_written(written[0], written[1])
                cleared = True
        return cleared

    async def _coordinator(
        self, project: Project, roles: Roles, worker: Conversation | None
    ) -> str | None:
        """The router's session, when it's open, in this project and isn't the worker."""
        session_id = roles.sessions.get(roles.router or "")
        if session_id is None or (worker is not None and session_id == worker.id):
            return None
        session = await self._session(session_id)
        if (
            session is None
            or session.archived
            or is_session_closed(session.labels, session.title, conversation_id=session.id)
            or parse_id(session.project_id) != parse_id(project.id)
        ):
            return None
        return session.id

    async def _hand_over_old_flag(
        self,
        project: Project,
        roles: Roles,
        ticket: Ticket,
        role: str,
        worker: Conversation | None,
        flag: TicketEvent,
        actor: EventActor,
    ) -> None:
        """Take back the question an older build asked with the restart limit's flag.

        The flag stays and goes to the coordinator as a new one would, so the person's
        Needs you no longer lists a chore they can't do.
        """
        coordinator = (
            None if role == roles.router else await self._coordinator(project, roles, worker)
        )

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if not _restart_flagged(locked) or not _asks_old_question(locked):
                return TicketChange()
            labels = [
                label
                for label in locked.labels
                if label.get("key") != NEEDS_HUMAN_LABEL or not _restart_flag_label(locked, label)
            ]
            if coordinator is None:
                labels.append({"key": STILL_DOWN_ASK_LABEL, "value": "a person"})
            return TicketChange(
                labels=labels,
                payload={
                    "text": "The question is withdrawn: the board handles a worker that stays "
                    "down.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": "still_down_handed_over"},
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is None or not written[1]:
            return
        self._factory.ticket_events_written(written[0], written[1])
        if coordinator is not None:
            self._queue_still_down(project, ticket, _flag_cycle(flag), coordinator)

    def _queue_still_down(
        self,
        project: Project,
        ticket: Ticket,
        cycle: str,
        coordinator: str,
        cause: str | None = None,
    ) -> None:
        """Add *ticket* to the still-down notice this pass sends *coordinator*.

        *cause* defaults to the one its Stuck flag gives.
        """
        if cause is None:
            cause = (label_value(ticket, STUCK_LABEL) or "").split("didn't help: ", 1)[-1]
        hits = self._still_down.setdefault(project.id, [])
        if all(hit.ticket.id != ticket.id for hit in hits):
            hits.append(_StillDown(ticket, cycle, cause, coordinator))

    async def _pass_on_still_down(
        self,
        project: Project,
        roles: Roles,
        ticket: Ticket,
        role: str,
        worker: Conversation | None,
        flag: TicketEvent,
        actor: EventActor,
    ) -> None:
        """Tell the coordinator about a restart flag it never heard of, or else ask a person."""
        coordinator = (
            None if role == roles.router else await self._coordinator(project, roles, worker)
        )
        if coordinator is not None:
            self._queue_still_down(project, ticket, _flag_cycle(flag), coordinator)
            return

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if not _restart_flagged(locked) or has_label(locked, STILL_DOWN_ASK_LABEL):
                return TicketChange()
            return TicketChange(
                labels=[*locked.labels, {"key": STILL_DOWN_ASK_LABEL, "value": "a person"}],
                payload={
                    "text": "The coordinator isn't running, so a person is asked to retry or "
                    "cancel.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": "still_down_person", "cycle": _flag_cycle(flag)},
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _tell_still_down(self, workspace: int, project: Project) -> None:
        """Tell the coordinator about this pass's still-down tickets, one notice per cause.

        Tickets that stopped for the same reason are one problem, so they're one notice with
        a count, oldest first, and one line on each ticket saying where it went.
        """
        hits = self._still_down.pop(project.id, [])
        by_cause: dict[tuple[str, str], list[_StillDown]] = {}
        for hit in hits:
            by_cause.setdefault((hit.coordinator, hit.cause), []).append(hit)
        actor = EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)
        for (coordinator, cause), group in by_cause.items():
            group.sort(key=lambda hit: (hit.ticket.created_at, hit.ticket.number or 0))
            count = len(group)
            refs = ", ".join(_reference(hit.ticket) for hit in group)
            titles = "\n".join(
                f"{_reference(hit.ticket)}: {hit.ticket.title or 'Untitled'}" for hit in group
            )
            noun = "task" if count == 1 else "tasks"
            text = (
                f"{watch_notice_header('Workers still down')}\n"
                f"{count} {noun} stopped because the worker stayed down after its restarts: "
                f"{cause}. Oldest first: {refs}.\n\n"
                f"{fenced_data('FAILED_WORKERS', 'Ticket titles', titles)}\n\n"
                f"{STILL_DOWN_STEPS}"
            )
            seed = ",".join(f"{hit.ticket.id}:{hit.cycle}" for hit in group)
            stable_id = hashlib.sha256(
                f"failure-watch-still-down-v1:{project.id}:{seed}".encode()
            ).hexdigest()[:32]
            try:
                await self._delivery.deliver(
                    coordinator,
                    TurnDeliveryRequest(
                        workspace_id=workspace,
                        project_id=project.id,
                        user_id=project.user_id,
                        stable_id=stable_id,
                        text=text,
                        automatic=FAILURE_WATCH_ORIGIN,
                        label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
                    ),
                )
            except Exception:
                # Its tickets have no "sent" line, so the next pass tries again.
                _logger.warning("Failure watch could not tell the coordinator", exc_info=True)
                continue
            others = count - 1
            line = "Sent to the coordinator to retry or cancel" + (
                f", with {others} other {'task' if others == 1 else 'tasks'} stopped the same way."
                if others
                else "."
            )
            for hit in group:
                await self._record(
                    hit.ticket,
                    Cycle(hit.cycle),
                    "still-down-told",
                    line,
                    actor,
                    marker={"kind": "still_down_told", "cycle": hit.cycle},
                )

    async def _ask_for_prompt(
        self,
        project: Project,
        ticket: Ticket,
        worker_id: str,
        paused: TicketEvent,
        action: str,
        actor: EventActor,
    ) -> None:
        """Ask a person to answer the worker's permission prompt, marked as the watch's own.

        The marker names the worker and the paused line, so taking it back later leaves any
        other question alone. Someone else's open question stands, and none is added; the
        watch's own ask about an earlier prompt is replaced.
        """
        question = _prompt_ask_question(action)

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if needs_human(locked.labels) is not None and not asks_only_for_prompt(locked.labels):
                return TicketChange()
            return TicketChange(
                labels=[
                    *(label for label in locked.labels if not _prompt_ask_label(label)),
                    {"key": NEEDS_HUMAN_LABEL, "value": question[:200]},
                    {"key": PROMPT_ASK_LABEL, "value": f"{worker_id}:{paused.position}"},
                ],
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _reword_prompt_ask(
        self, project: Project, ticket: Ticket, action: str, actor: EventActor
    ) -> None:
        """Make the watch's own ask name the prompt the worker is waiting on now."""
        question = _prompt_ask_question(action)[:200]

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if not asks_only_for_prompt(locked.labels) or needs_human(locked.labels) == question:
                return TicketChange()
            return TicketChange(
                labels=[
                    *(label for label in locked.labels if label.get("key") != NEEDS_HUMAN_LABEL),
                    {"key": NEEDS_HUMAN_LABEL, "value": question},
                ],
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _prompt_past(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        cycle: Cycle,
        worker_id: str,
        prompt: TicketEvent | None,
        actor: EventActor,
    ) -> None:
        """Say a worker is past its permission prompt, and take back the watch's ask about it.

        Only the ask the watch marked when the worker paused is taken back: the prompt was
        the person's to answer, and it's gone. Any other question stands.
        """
        text = "The worker is no longer waiting on its permission prompt."
        marker = {"kind": PROMPT_PAST_KIND, "cycle": cycle.key, "session_id": worker_id}
        withdrawn = f"{text} The question about it is withdrawn."

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Under the ticket's lock: a question raised since replaced the marked one, and a
            # restarted worker doesn't take back the ask about the one before it.
            marked = [
                str(label.get("value") or "").rpartition(":")[0]
                for label in locked.labels
                if label.get("key") == PROMPT_ASK_LABEL
            ]
            if worker_id not in marked:
                return TicketChange()
            kept = [label for label in locked.labels if not _prompt_ask_label(label)]
            if len(kept) == len(locked.labels) - 1:
                # Only the marker was left: someone else's question stands.
                return TicketChange(labels=kept)
            return TicketChange(
                labels=kept,
                latest_update=withdrawn,
                payload={"text": withdrawn, "system_actor": SYSTEM_ACTOR_NAME, MARKER_KEY: marker},
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])
            if any(_marker_kind(event) == PROMPT_PAST_KIND for event in written[1]):
                return
        if prompt is not None:
            if not await self._tell_asker(workspace, project, ticket, worker_id, prompt):
                # Unsaid, so the next pass finds the prompt again and tells them then.
                return
            await self._record(
                ticket,
                cycle,
                f"prompt_past:{worker_id}:{prompt.position}",
                text,
                actor,
                marker=marker,
            )

    async def _tell_asker(
        self,
        workspace: int,
        project: Project,
        ticket: Ticket,
        worker_id: str,
        prompt: TicketEvent,
    ) -> bool:
        """Tell the agent whose question is open that the worker is past its prompt.

        Its question may have been about the prompt, which is gone; whether it was is the
        asker's to say, so the watch neither reads the question nor takes it back.

        :returns: False when the asker couldn't be told yet, so the next pass tries again.
        """
        current = await asyncio.to_thread(self._factory.tickets.get_ticket, project.id, ticket.id)
        if (
            current is None
            or needs_human(current.labels) is None
            or has_label(current, PROMPT_ASK_LABEL)
        ):
            return True
        asks = await asyncio.to_thread(
            self._factory.tickets.recent_events,
            project.id,
            ticket.id,
            ASK_EVENT,
            before=_NO_POSITION_LIMIT,
            limit=_ASKS_READ,
        )
        # A reworded ask is the same question, rewritten by whoever holds it for its asker.
        ask = next(
            (event for event in asks if not event.payload.get(ASK_REWORDED_PAYLOAD_KEY)), None
        )
        asker = ask.actor.session_id if ask is not None else None
        # A person's question is theirs to clear, and the worker knows it's past its prompt.
        if ask is None or asker is None or asker == worker_id:
            return True
        if not _question_is_the_asks(needs_human(current.labels), ask) or not (
            await self._ask_still_open(project, ticket, ask)
        ):
            return True
        question = ask.payload.get("question")
        if not isinstance(question, str) or not question:
            question = needs_human(current.labels) or ""
        stable_id = hashlib.sha256(
            f"failure-watch-prompt-past-v1:{ticket.id}:{prompt.position}:{ask.position}".encode()
        ).hexdigest()[:32]
        text = (
            f"{watch_notice_header('Prompt answered')}\n"
            f"The worker on {_reference(current)} is no longer waiting on its permission "
            "prompt. The question you raised there is still open:\n\n"
            f"{fenced_data('OPEN_QUESTION', 'Question', question)}\n\n"
            "If it was about that prompt, take it back with `omnigent_factory__ticket_update`. "
            "If it wasn't, leave it."
        )
        try:
            accepted = await self._delivery.deliver(
                asker,
                TurnDeliveryRequest(
                    workspace_id=workspace,
                    project_id=project.id,
                    user_id=project.user_id,
                    stable_id=stable_id,
                    text=text,
                    automatic=FAILURE_WATCH_ORIGIN,
                    label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
                ),
            )
        except Exception:
            _logger.warning("Failure watch could not tell an asker", exc_info=True)
            return False
        # Refused, as for a closed session, is final; only a retry the plane asks for waits.
        return accepted is not None

    async def _ask_still_open(self, project: Project, ticket: Ticket, ask: TicketEvent) -> bool:
        """Whether the open question is still the one *ask* raised: no write since raised
        another, such as a Stuck flag's, which has no ask of its own."""
        events = await asyncio.to_thread(
            self._factory.tickets.list_events,
            project.id,
            ticket.id,
            newest_first=True,
            limit=_EVENTS_READ,
        )
        for event in events.items:
            if event.position <= ask.position:
                return True
            # Lines that don't record it, such as the watch's own, raise nothing.
            if event.needs_human_raised:
                return False
        # Older than the events read: unknown, so nobody is told.
        return False

    async def _withdraw_urgent_ask(
        self, project: Project, ticket: Ticket, actor: EventActor
    ) -> None:
        """Take back the ask an Urgent ticket got on its first failure, once it's back up."""

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if not has_label(locked, URGENT_ASK_LABEL):
                return TicketChange()
            return TicketChange(
                labels=_without_urgent_ask(locked.labels),
                payload={
                    "text": "Not stuck: the worker is back up, so the question is withdrawn.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": "urgent_ask_withdrawn"},
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _lift_retrying(
        self, project: Project, ticket: Ticket, actor: EventActor, cycle: str, text: str
    ) -> None:
        """Lift a retried task's Stuck flag: its restarted worker runs, or none here will."""

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if not _retrying(locked):
                return TicketChange()
            return TicketChange(
                labels=[label for label in locked.labels if not _retrying_label(label)],
                payload={
                    "text": text,
                    "system_actor": SYSTEM_ACTOR_NAME,
                    # Ends the cycle, so a later failure gets its restarts again.
                    MARKER_KEY: {"kind": "recovered", "cycle": cycle},
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _withdraw_restart_flag(
        self, project: Project, ticket: Ticket, actor: EventActor, flag: TicketEvent
    ) -> None:
        """Lift the restart limit's flag and its question once the worker is back up."""
        cycle = flag.payload[MARKER_KEY].get("cycle")

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if not _restart_flagged(locked):
                return TicketChange()
            return TicketChange(
                labels=[
                    label for label in locked.labels if not _restart_flag_label(locked, label)
                ],
                payload={
                    "text": "Not stuck: the worker is back up, so the question is withdrawn.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    # Ends the cycle, so a later failure gets its restarts again.
                    MARKER_KEY: {"kind": "recovered", "cycle": cycle},
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _flag_stuck(
        self,
        project: Project,
        ticket: Ticket,
        actor: EventActor,
        *,
        reason: str,
        question: str | None,
        marker: dict[str, Any],
        extra_labels: Sequence[dict[str, str]] = (),
    ) -> bool:
        """Flag *ticket* Stuck for *reason*, and ask *question* of a person unless ``None``.

        Returns whether the flag was written by this call.
        """
        flagged = False

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Under the ticket's lock, so concurrent passes flag it once. An Urgent ticket's
            # early ask gives way to the flag that follows it, which says what happened since.
            urgent_ask = has_label(locked, URGENT_ASK_LABEL)
            # A retry's flag gives way to what happened since, with a new ask.
            # So does a not-picked-up flag, once a restart of its stranded worker has news.
            current = [
                label
                for label in locked.labels
                if not _retrying_label(label)
                and not (
                    label.get("key") == STUCK_LABEL
                    and is_role_unstarted_reason(str(label.get("value") or ""))
                )
            ]
            if not urgent_ask and any(
                label.get("key") in (STUCK_LABEL, NEEDS_HUMAN_LABEL) for label in current
            ):
                return TicketChange()
            if urgent_ask and marker.get("kind") == "urgent_asked":
                return TicketChange()
            labels = _without_urgent_ask(current) if urgent_ask else current
            if any(label.get("key") in (STUCK_LABEL, NEEDS_HUMAN_LABEL) for label in labels):
                # Someone asked their own question since: it stands, and the ask just ends.
                return TicketChange(labels=labels)
            nonlocal flagged
            flagged = True
            # Who answers is this flag's to say, not one left from an earlier one.
            labels = [label for label in labels if label.get("key") != STILL_DOWN_ASK_LABEL]
            labels += [
                {"key": STUCK_LABEL, "value": reason[:200]},
                *([{"key": NEEDS_HUMAN_LABEL, "value": question[:200]}] if question else []),
                *extra_labels,
            ]
            return TicketChange(
                labels=labels,
                payload={
                    "text": f"Flagged Stuck: {reason}.",
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: marker,
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket, project.id, ticket.id, actor=actor, edit=edit
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])
        return flagged and written is not None and bool(written[1])

    async def _record(
        self,
        ticket: Ticket,
        cycle: Cycle,
        what: str,
        text: str,
        actor: EventActor,
        *,
        session_id: str | None = None,
        marker: dict[str, Any] | None = None,
        agents_only: bool = False,
    ) -> bool:
        """Append one activity line; ``False`` when another pass already wrote it.

        *marker* replaces the line's marker, which otherwise names its kind, cycle and session.
        An *agents_only* line is bookkeeping a person's view of the task leaves out.
        """
        event = await self._record_event(
            ticket,
            cycle,
            what,
            text,
            actor,
            session_id=session_id,
            marker=marker,
            agents_only=agents_only,
        )
        return event is not None

    async def _record_event(
        self,
        ticket: Ticket,
        cycle: Cycle,
        what: str,
        text: str,
        actor: EventActor,
        *,
        session_id: str | None = None,
        marker: dict[str, Any] | None = None,
        agents_only: bool = False,
    ) -> TicketEvent | None:
        """:meth:`_record`, returning the line written, or ``None``."""
        kind = what.split(":", 1)[0]
        if marker is None:
            marker = {"kind": kind, "cycle": cycle.key}
            if session_id is not None:
                marker["session_id"] = session_id
        event = await asyncio.to_thread(
            self._factory.tickets.append_event,
            ticket.project_id,
            ticket.id,
            kind="execution",
            payload={
                "text": text,
                "system_actor": SYSTEM_ACTOR_NAME,
                MARKER_KEY: marker,
                **({"audience": "agents"} if agents_only else {}),
            },
            actor=actor,
            event_id=_event_id(ticket, cycle, what),
        )
        if event is not None:
            self._factory.ticket_activity_hinted(ticket.project_id, (ticket.id,))
        return event


def _tries(count: int) -> str:
    return f"{count} restart{'s' if count != 1 else ''}"


def _retrying_label(label: dict[str, Any]) -> bool:
    return label.get("key") == STUCK_LABEL and str(label.get("value") or "").startswith(
        _RETRYING_REASON
    )


def _retried_at(events: Sequence[TicketEvent]) -> tuple[int, int] | None:
    """When and at which position a person's retry was written, newest first."""
    for event in sorted(events, key=lambda event: event.position, reverse=True):
        marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
        if isinstance(marker, dict) and marker.get("kind") == "retry":
            return event.created_at, event.position
    return None


def _retrying(ticket: Ticket) -> bool:
    """*ticket* was retried by a person and its restarted worker hasn't run yet."""
    return any(_retrying_label(label) for label in ticket.labels)


def _may_retry_on_reply(ticket: Ticket) -> bool:
    """Whether *ticket* carries a flag of the watch's that a person's reply can retry."""
    stuck = label_value(ticket, STUCK_LABEL)
    return stuck is not None and stuck.startswith(_STOPPED_REASON)


def _retryable_flag(events: Sequence[TicketEvent]) -> TicketEvent | None:
    """The newest Stuck flag, when it's the watch's flag for a lasting failure a retry may
    lift; ``None`` once the work recovered or was retried since."""
    for event in sorted(events, key=lambda event: event.position, reverse=True):
        marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
        if not isinstance(marker, dict):
            continue
        kind = marker.get("kind")
        if kind in ("retry", "recovered"):
            return None
        if kind == "stuck":
            return event if marker.get("cause") else None
    return None


def _retry_replied(events: Sequence[TicketEvent], flag: TicketEvent) -> bool:
    """Whether a person replied after *flag* asking for the work to be tried again."""
    for event in events:
        if (
            event.position <= flag.position
            or event.kind != "comment"
            or event.actor.user_id is None
            or event.actor.agent_id is not None
            or event.actor.session_id is not None
        ):
            continue
        text = str(event.payload.get("text") or "")
        if _RETRY_REPLY.search(text) and not _NOT_A_RETRY.search(text):
            return True
    return False


#: The marker of the line saying a worker is past the permission prompt it was paused on.
PROMPT_PAST_KIND = "prompt_past"
#: Marks the ask the watch raised for a worker's permission prompt: ``<worker>:<position>``
#: of the paused line, so taking it back leaves anyone else's question alone.
PROMPT_ASK_LABEL = "prompt-ask"
#: Above any ticket event's position, to read a ticket's newest events of a kind.
_NO_POSITION_LIMIT = 2**62
#: Latest asks read to find the one an open question was raised by, past rewordings.
_ASKS_READ = 5
#: How that ask's question starts.
_PROMPT_ASK_QUESTION = "The worker is waiting on a permission prompt"


def _prompt_action(worker_id: str) -> str:
    """`` to <what the prompt asks>`` when this replica holds the prompt, else empty."""
    from omnigent.factory.task_approvals import approval_action
    from omnigent.runtime import pending_elicitations

    pending = pending_elicitations.snapshot_for(worker_id)
    return f" to {approval_action(pending[0])}" if pending else ""


def _prompt_ask_question(action: str) -> str:
    return f"{_PROMPT_ASK_QUESTION}{action}. Approve or decline it under Needs you."


def _prompt_line(action: str) -> str:
    """The paused line: what the prompt asks, when known, and where to answer it."""
    return (
        f"Paused: the worker is waiting on a permission prompt{action}. It's under Needs you, "
        "with Approve and Decline; nobody needs to open the worker's session."
    )


def _prompt_ask_label(label: dict[str, Any]) -> bool:
    """*label* is the watch's prompt ask or its marker, not a question someone else asked."""
    key, value = label.get("key"), str(label.get("value") or "")
    return key == PROMPT_ASK_LABEL or (
        key == NEEDS_HUMAN_LABEL and value.startswith(_PROMPT_ASK_QUESTION)
    )


def asks_only_for_prompt(labels: list[dict[str, Any]]) -> bool:
    """Whether the ticket's open question is the watch's own ask about a worker's prompt,
    which the prompt's Approve and Decline answer."""
    question = needs_human(labels)
    return (
        question is not None
        and question.startswith(_PROMPT_ASK_QUESTION)
        and any(label.get("key") == PROMPT_ASK_LABEL for label in labels)
    )


def _question_is_the_asks(label: str | None, ask: TicketEvent) -> bool:
    """Whether the ``needs-human`` label is *ask*'s question, not one set later without an ask.

    A bare label carries its question in the ask; a label with text is the ask's when the
    one is the other, whole or cut short.
    """
    text = (label or "").strip()
    if not text:
        return True
    asked = ask.payload.get("question")
    asked = asked.strip() if isinstance(asked, str) else ""
    return bool(asked) and (asked.startswith(text) or text.startswith(asked))


def _marker_kind(event: TicketEvent) -> str | None:
    marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
    return marker.get("kind") if isinstance(marker, dict) else None


def _unpassed_prompt(events: Sequence[TicketEvent], worker_id: str) -> TicketEvent | None:
    """The first paused line for *worker_id* since its last past-the-prompt line, if any.

    The first, since the pause began there: the line is written again after other activity.
    """
    first = None
    for event in sorted(events, key=lambda event: event.position, reverse=True):
        marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
        if not isinstance(marker, dict) or marker.get("session_id") != worker_id:
            continue
        if marker.get("kind") == PROMPT_PAST_KIND:
            break
        if marker.get("kind") == "prompt":
            first = event
    return first


def _waits_on_someone(ticket: Ticket) -> bool:
    """A task waiting on an answer or another task, so its worker is quiet by design.

    The watch's own early ask for an Urgent task is not such an answer: its worker is still
    expected to run, so a stall on it counts as before.
    """
    if has_label(ticket, WAITING_LABEL):
        return True
    return has_label(ticket, NEEDS_HUMAN_LABEL) and not _urgent_ask(ticket)


def _urgent_ask(ticket: Ticket) -> bool:
    return has_label(ticket, URGENT_ASK_LABEL) or any(
        label.get("key") == NEEDS_HUMAN_LABEL
        and str(label.get("value") or "").startswith(_URGENT_ASK_QUESTION)
        for label in ticket.labels
    )


def _ends_by_itself(ticket: Ticket) -> bool:
    """A ``waiting`` label that ends without a person: a time, a ticket, a branch or a deploy."""
    raw = label_value(ticket, WAITING_LABEL)
    return raw is not None and (
        parse_wait(ticket.labels) is not None
        or wait_ticket_number(raw) is not None
        or wait_branch(raw) is not None
        or wait_deploy(raw) is not None
    )


def _newest_watch_line_is(events: Sequence[TicketEvent], marker: Mapping[str, Any]) -> bool:
    """Whether the newest line the watch wrote on a ticket already says *marker*'s state."""
    for event in sorted(events, key=lambda event: event.position, reverse=True):
        found = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
        if isinstance(found, dict):
            return all(found.get(key) == value for key, value in marker.items())
    return False


def _wait_ended_since(events: Sequence[TicketEvent], cycle: Cycle) -> str | None:
    """Why the ticket's wait ended after its cycle's last restart, if it did and none has told."""
    for event in sorted(events, key=lambda event: event.position, reverse=True):
        if event.position <= cycle.last_try_position:
            break
        reason = event.payload.get(WAIT_CLEARED_KEY) if isinstance(event.payload, dict) else None
        if isinstance(reason, str):
            return reason
    return None


def _ended_sentence(reason: str | None) -> str:
    return f"Its wait ended: {reason}. " if reason else ""


#: What a not-picked-up flag says right after its role's name.
_ROLE_UNSTARTED_LEAD = role_unstarted_reason("", 0).rsplit(" after ", 1)[0]
#: A not-picked-up flag's lift when no worker is due to pick the ticket up any more.
_UNPICKED_LIFTED = "It's no longer waiting to be picked up."


def _unpicked_flag(ticket: Ticket) -> str | None:
    """*ticket*'s Stuck reason when it's the one for a role that hasn't picked it up."""
    stuck = label_value(ticket, STUCK_LABEL)
    return stuck if stuck is not None and is_role_unstarted_reason(stuck) else None


def _own_work(ticket: Ticket) -> bool:
    """A task an Omni chat recorded for this agent's own workers, which its back office has."""
    return (
        has_label(ticket, TASK_LABEL_KEY)
        and not has_label(ticket, HANDED_OFF_LABEL)
        and (role := assignee_role(ticket.labels)) != ""
        and identity_key(role) == BACK_OFFICE_IDENTITY_UUID
    )


def _watched(project: Project) -> bool:
    """Agent boards, and any project that opts in with ``reliability.watch_failures``."""
    if agent_block(project.config) is not None:
        return True
    raw = project.config.get("reliability") if isinstance(project.config, Mapping) else None
    return isinstance(raw, dict) and raw.get("watch_failures") is True
