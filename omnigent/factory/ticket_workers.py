"""One worker session per ticket on an Omni Agent's boards.

Elsewhere a role is one long-lived session that works ticket after ticket. On an
agent's board a role is a template instead: assigning a ticket to it starts a fresh
session from the role (its instructions, harness and permissions), labeled with the
ticket and linked to it. Comments and answers on the ticket go to that session, the
session is archived when the ticket reaches an end stage, and reopening the ticket
brings the same session back. Nothing queues: every assigned ticket gets its own
session at once. Memory and the role's instructions carry what lasts between tickets.

The board's coordinator (its router) stays one long-lived session that never works a
ticket itself. After any ticket write, a coordinator with no live session (never
started, or archived, closed or deleted) is started and told to rebuild from the board.

Reviewers work the same way. A ticket's first move into review starts a session from
each of the project's reviewer roles for that ticket. Every later review of it, after
it's sent back, goes to the same session, so earlier findings stay in context. It
signs off as its role does, on that ticket only, and ends when the ticket does.

:class:`TicketWorkers` reconciles a ticket's worker with the ticket after each write:
it hears ticket writes on the writer's thread and does the work on the server's loop.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import threading
import time
import uuid
from collections.abc import Callable, Collection, Mapping
from typing import TYPE_CHECKING, Any

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.assignees import ASSIGNEE_LABEL, assigned_identity
from omnigent.factory.background import OwnedProjects, background_scope
from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    LEAD_IDENTITY_UUID,
    identity_key,
    parse_id,
    reviewer_identities,
)
from omnigent.factory.priority import PRIORITY_NONE, priority_pace, priority_title
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import Stage, project_stages, review_stage
from omnigent.factory.stall import HANDED_OFF_LABEL, held_for_go
from omnigent.factory.worker_repos import (
    agent_repository,
    answered_at,
    answering_sessions,
    ask_for_repository,
    clear_repository_ask,
    replied_folder,
    repository_ask_answered,
    repository_asked_at,
    task_repository,
)
from omnigent.factory.worker_shipping import ships_prs as project_ships_prs
from omnigent.omni_agents.categories import board_categories, category_ask, ticket_category
from omnigent.stores.conversation_store import (
    PROJECT_IDENTITY_LABEL_KEY,
    SCHEDULED_TASK_ORIGIN_LABEL_KEY,
    SCHEDULED_TASK_RUN_LABEL_KEY,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange
    from omnigent.factory.ticket_store import Ticket, TicketEvent

_logger = logging.getLogger(__name__)

#: The ticket a worker session works, on a session started from a role for one ticket.
TICKET_WORKER_LABEL_KEY = "omnigent.factory_ticket_worker"

_WORKER_LABEL_KEYS = (PROJECT_IDENTITY_LABEL_KEY, TICKET_WORKER_LABEL_KEY)


def worker_ticket_id(labels: Mapping[str, str] | None) -> str | None:
    """The ticket a session works, given its labels: the label's value is the ticket's id.

    ``None`` for every session that isn't a ticket worker.
    """
    return (labels or {}).get(TICKET_WORKER_LABEL_KEY) or None


_LINK_PAGE = 200
# How far back, in pages of edits, a task's repo ask is looked for.
_REPO_UPDATE_PAGES = 5
#: A worker's link involvement while it works its ticket, and once the ticket ended it.
_WORKING = "Works this ticket: its own session from the role"
_ENDED = "Worked this ticket; ended when it closed"
#: A reviewer session's link involvement while the ticket is open, and once it ended.
_REVIEWING = "Reviews this ticket: its own session from the reviewer role"
_REVIEW_ENDED = "Reviewed this ticket; ended when it closed"
_REVIEW_INVOLVEMENTS = frozenset({_REVIEWING, _REVIEW_ENDED})
_ENDED_INVOLVEMENTS = {_WORKING: _ENDED, _REVIEWING: _REVIEW_ENDED}
#: A worker archived because it never got a host; it's never brought back.
_REPLACED = "Worked this ticket; replaced because it never got a host"
#: A worker archived because its host failed and a fresh one took the ticket on another host.
_MOVED = "Worked this ticket; moved to another host when its host failed"
#: Every involvement of a session started to work its ticket, not to review it.
WORKER_INVOLVEMENTS = frozenset({_WORKING, _ENDED, _REPLACED, _MOVED})


def _repository_spec(repository: Any) -> str | None:
    """*repository*, a repo a start uses or ``None``, as one comparable string."""
    if repository is None:
        return None
    return f"{repository.url}#{repository.branch or ''}"


def ticket_workers_on(config: dict[str, Any] | None) -> bool:
    """Whether a project's roles work one session per ticket: an Omni Agent's board."""
    from omnigent.omni_agents import agent_block

    return agent_block(config) is not None


def _workers(
    factory: FactoryRuntime, project: Project, ticket_id: str
) -> list[tuple[Conversation, str | None]]:
    """Every worker linked to the ticket, newest first, with its link's involvement.

    Only sessions the project's owner owns count, so a stray link can't pose as one.
    """
    page = factory.tickets.ticket_sessions(
        project.id, ticket_id, limit=_LINK_PAGE, newest_first=True
    )
    sessions = factory._sessions
    if sessions is None:
        return []
    workers = []
    for link in page.items:
        # A full read: a caller's bounded label projection would hide the worker labels.
        session = sessions.get_conversation(link.session_id)
        if _works_ticket(factory, project, ticket_id, session):
            workers.append((session, link.involvement))
    return workers


def _works_ticket(
    factory: FactoryRuntime, project: Project, ticket_id: str, session: Conversation | None
) -> bool:
    """Whether *session*, linked to the ticket, is one the server started for it."""
    return (
        session is not None
        and parse_id(session.project_id) == parse_id(project.id)
        and session.labels.get(TICKET_WORKER_LABEL_KEY) == ticket_id
        and (
            factory._session_owner is None
            or factory.works_for_project(project, factory._session_owner(session), session)
        )
    )


def ticket_session_ids(factory: FactoryRuntime, project: Project, ticket_id: str) -> set[str]:
    """Ids of the sessions the server started for this ticket, its workers and reviewers.

    Unlike a ticket link or a hand-off label, nobody but the server can make one.
    """
    return {session.id for session, _involvement in _workers(factory, project, ticket_id)}


def tickets_session_ids(
    factory: FactoryRuntime, tickets: Mapping[tuple[str, str], Project]
) -> dict[tuple[str, str], set[str]]:
    """:func:`ticket_session_ids` for each ``(board id, ticket id)`` of *tickets*, whose
    board it is, from one read of their links and one of the linked sessions."""
    from omnigent.factory.ticket_store import TICKET_PAGE_MAX

    keys = list(tickets)
    links: dict[tuple[str, str], list[Any]] = {}
    for start in range(0, len(keys), TICKET_PAGE_MAX):
        links.update(
            factory.tickets.ticket_sessions_across(
                keys[start : start + TICKET_PAGE_MAX], limit=_LINK_PAGE
            )
        )
    sessions = factory._sessions
    if sessions is None:
        return {key: set() for key in keys}
    ids = sorted({link.session_id for found in links.values() for link in found})
    # Full reads, as each ticket's own read makes them.
    read = sessions.get_conversations(ids) if ids else {}
    return {
        key: {
            session.id
            for link in links.get(key, [])
            if (session := read.get(parse_id(link.session_id) or "")) is not None
            and _works_ticket(factory, project, key[1], session)
        }
        for key, project in tickets.items()
    }


def first_worker_at(factory: FactoryRuntime, project: Project, ticket_id: str) -> float | None:
    """When the ticket's first worker was made, or ``None`` before it has had one.

    A task held until the person said go gets its first worker then, not when it was filed.
    """
    times = [
        session.created_at
        for session, involvement in _workers(factory, project, ticket_id)
        if not _reviews(involvement)
    ]
    return min(times) if times else None


def _reviews(involvement: str | None) -> bool:
    """Whether a link is a review session's rather than a worker's."""
    return involvement in _REVIEW_INVOLVEMENTS


def _worker(
    factory: FactoryRuntime,
    project: Project,
    ticket_id: str,
    identity_id: str,
    *,
    include_archived: bool,
    review: bool = False,
) -> Conversation | None:
    """The newest linked session the role started for this ticket, as its worker or,
    with *review*, as its reviewer."""
    for session, involvement in _workers(factory, project, ticket_id):
        if (
            session.labels.get(PROJECT_IDENTITY_LABEL_KEY) == identity_id
            and _reviews(involvement) == review
        ):
            if include_archived:
                return session
            return factory.eligible_project_session(project, session)
    return None


def ticket_reviewer_role(
    factory: FactoryRuntime, project: Project, ticket_id: str, session_id: str
) -> str | None:
    """The reviewer role *session_id* reviews this ticket for, or ``None``.

    Only the open review session the server started for this ticket counts: labeled
    with it, linked to it as reviewing it, owned by the project's owner. A worker never
    counts, even one from a reviewer role, so no session signs off its own work.
    """
    if not ticket_workers_on(project.config):
        return None
    for session, involvement in _workers(factory, project, ticket_id):
        if session.id == session_id:
            if session.archived or involvement != _REVIEWING:
                return None
            return identity_key(session.labels.get(PROJECT_IDENTITY_LABEL_KEY))
    return None


def ticket_worker_id(
    factory: FactoryRuntime,
    project: Project,
    ticket_id: str,
    identity_id: str,
    *,
    review: bool = False,
) -> str | None:
    """The id of the ticket's worker, or with *review* its review session, from
    *identity_id*, archived or not."""
    session = _worker(
        factory, project, ticket_id, identity_id, include_archived=True, review=review
    )
    return session.id if session is not None else None


def worker_still_on(
    factory: FactoryRuntime, project: Project, ticket_id: str, identity_id: str
) -> bool:
    """Whether the role's newest worker for the ticket was started on it and never let go.

    Archived or not: a worker that died is still on its ticket until the ticket ends it. One
    archived to be replaced or moved still counts, since its replacement's start failed.
    """
    for session, involvement in _workers(factory, project, ticket_id):
        if session.labels.get(PROJECT_IDENTITY_LABEL_KEY) == identity_id and not _reviews(
            involvement
        ):
            return involvement != _ENDED
    return False


def worker_set_aside(
    factory: FactoryRuntime, project: Project, ticket_id: str, identity_id: str
) -> bool:
    """Whether the role's newest worker for the ticket was archived to be replaced or moved.

    :func:`worker_still_on` counts such a worker as on, though no worker runs until its
    replacement starts.
    """
    for session, involvement in _workers(factory, project, ticket_id):
        if session.labels.get(PROJECT_IDENTITY_LABEL_KEY) == identity_id and not _reviews(
            involvement
        ):
            return session.archived and involvement in (_REPLACED, _MOVED)
    return False


def open_ticket_worker(
    factory: FactoryRuntime,
    project: Project,
    ticket_id: str,
    identity_id: str | None,
    *,
    review: bool = False,
) -> Conversation | None:
    """The ticket's open worker from *identity_id*, which its activity goes to, or with
    *review* its open review session from that reviewer role."""
    if identity_id is None or not ticket_workers_on(project.config):
        return None
    return _worker(factory, project, ticket_id, identity_id, include_archived=False, review=review)


#: Parents read up from a sub-task to find the task its agent's chat recorded.
_CHAT_ANCESTORS = 5


def _recording_chat(
    factory: FactoryRuntime, project: Project, ticket: Ticket, *, placed: bool = True
) -> Conversation | None:
    """The session on this board that recorded *ticket*, or the task above it.

    That's the agent chat that recorded the task, or the session that filed the ticket,
    such as the back office filing work under the task. Its host and folder are where the
    task's workers start when nothing saves one, so by default only a *placed* one, on a
    host, counts.
    """
    from omnigent.omni_agents import agent_block
    from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL

    sessions = factory._sessions
    if sessions is None or agent_block(project.config) is None:
        return None

    def on_board(session_id: str | None) -> Conversation | None:
        if not session_id:
            return None
        session = sessions.get_conversation(session_id)
        if session is None or session.project_id != project.id:
            return None
        if placed and not session.host_id:
            return None
        # Only the owner's sessions: the label is board-writable, and a collaborator's
        # host isn't the owner's to start on.
        if factory._session_owner is not None and not factory.works_for_project(
            project, factory._session_owner(session), session
        ):
            return None
        return session

    current: Ticket | None = ticket
    for _ in range(_CHAT_ANCESTORS):
        if current is None:
            return None
        chat_id = next(
            (
                label.get("value")
                for label in current.labels
                if label.get("key") == HAND_OFF_CHAT_LABEL and label.get("value")
            ),
            None,
        )
        # A sub-task's worker can start before it's placed under its task, so the
        # session that filed it is read too.
        created = factory.tickets.list_events(project.id, current.id, limit=1).items
        creator = created[0].actor.session_id if created else None
        found = on_board(chat_id) or on_board(creator)
        if found is not None:
            return found
        family = factory.tickets.get_family(project.id, current.id)
        parent = family.parent if family is not None else None
        if parent is None or parent.project_id != project.id:
            return None
        current = factory.tickets.get_ticket(project.id, parent.ticket_id)
    return None


def _standing_job_or_chat(
    factory: FactoryRuntime, project: Project, ticket: Ticket
) -> tuple[bool, Conversation | None]:
    """Whether a standing job's run filed *ticket*, else the session that recorded it."""
    from omnigent.omni_agents.automations import SOURCE_TICKET_LABEL_KEY
    from omnigent.stores.conversation_store import (
        SCHEDULED_TASK_ORIGIN_LABEL_KEY,
        SCHEDULED_TASK_RUN_LABEL_KEY,
    )

    source = next(
        (
            label.get("value")
            for label in ticket.labels
            if label.get("key") == SOURCE_TICKET_LABEL_KEY
        ),
        None,
    )
    if isinstance(source, str) and source.startswith("via "):
        return True, None
    chat = _recording_chat(factory, project, ticket, placed=False)
    if chat is not None and (
        SCHEDULED_TASK_RUN_LABEL_KEY in chat.labels
        or SCHEDULED_TASK_ORIGIN_LABEL_KEY in chat.labels
    ):
        return True, None
    return False, chat


def filed_by_standing_job(factory: FactoryRuntime, project: Project, ticket: Ticket) -> bool:
    """Whether a standing job's run, which no one watches, filed *ticket*."""
    return _standing_job_or_chat(factory, project, ticket)[0]


def _asking_mode(factory: FactoryRuntime, project: Project, ticket: Ticket) -> str | None:
    """The mode of the session that recorded *ticket*, which its worker runs no looser than.

    ``None`` when no session recorded it, as for a task filed from the Tasks page. A session
    whose mode can't be read, and a standing job's run, count as ones that ask.
    """
    from omnigent.server.scheduled.harness_settings import source_permission_mode

    standing_job, chat = _standing_job_or_chat(factory, project, ticket)
    # A standing job runs with no one watching, so what it files asks before it changes
    # anything: "check my PRs" never pushes, comments or merges on its own. Its reads
    # don't ask: see omnigent.factory.worker_reads.
    if standing_job:
        return "default"
    if chat is None:
        return None
    mode = source_permission_mode(chat)
    return "default" if mode in (None, "custom") else mode


#: How old a session with no host and no runner must be before it counts as stranded,
#: so a start still placing itself is left alone.
STRANDED_AFTER_SECONDS = 120
#: How long a caller that saw a coordinator start with no host waits before replacing it,
#: so a start that is still binding its host is left alone.
HOSTLESS_BRIEF_REPLACE_AFTER_SECONDS = 10


def _host_runs_harness(host: Any, harness: str | None) -> bool:
    """Whether *host* may run *harness*. With no harness known, any host will do.

    A host that reports the harness missing or needing auth is passed over: a worker started
    there stalls without a runner. A host that hasn't reported it yet is kept, as the web
    composer does, so a freshly connected host isn't mistaken for an unusable one.
    """
    from omnigent.harness_availability import reported_harness_availability

    if harness is None:
        return True
    return reported_harness_availability(harness, host.configured_harnesses)[0] is not False


#: How long a placement counts toward its host before the session count shows it.
_PENDING_PLACEMENT_S = 60.0


def _worker_harness(factory: FactoryRuntime, project: Project, role_id: str) -> str | None:
    """The native harness a role's worker starts on, or ``None`` when it isn't known up front.

    A role naming an agent starts on that agent's harness; one that names none starts on the
    agent's saved worker harness, when it has one.
    """
    from omnigent.factory.agent_worker_harness import saved_worker_harness
    from omnigent.native.native_coding_agents import native_coding_agent_for_agent_name

    role = factory.identities.get_identity(project.id, role_id)
    if role is not None and role.agent_id is not None:
        agent = factory.agent_store.get(role.agent_id) if factory.agent_store else None
        native = native_coding_agent_for_agent_name(agent.name if agent is not None else None)
        return native.harness if native is not None else None
    return saved_worker_harness(project.config)


def _role_harness(factory: FactoryRuntime, project: Project, role_id: str) -> str | None:
    """The harness a board role's start runs: its own harness override, else its worker's."""
    from omnigent.harness_aliases import canonicalize_harness

    identity = factory.identities.get_identity(project.id, role_id)
    override = identity.session_overrides.get("harness") if identity is not None else None
    if isinstance(override, str) and override:
        return canonicalize_harness(override) or override
    return _worker_harness(factory, project, role_id)


def _task_placement(
    app: Any,
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket | None,
    harness: str | None = None,
) -> tuple[str, str | None] | None:
    """The online host, and folder, a task's sessions start on when nothing saves one.

    That's the chat that recorded the task; else, as for a task filed from the Tasks page,
    the host the agent's own latest chat runs on; else the board Lead's; else the least
    busy of the owner's online hosts, in the agent's own folder. With a *harness*, the
    last two picks skip hosts that report it not ready, sign-in included, since no person
    is there to sign in for a worker.
    """
    from omnigent.factory.identity_store import IDENTITY_PAGE_MAX, effective_router
    from omnigent.omni_agents import agent_block

    hosts = getattr(app.state, "host_store", None)
    if hosts is None:
        return None
    if agent_block(project.config) is None:
        return _source_task_placement(app, factory, project, harness)

    def usable(host_id: str) -> bool:
        host = hosts.get_host(host_id)
        return host is not None and hosts.is_online(host_id) and _host_runs_harness(host, harness)

    chat = _recording_chat(factory, project, ticket) if ticket is not None else None
    if chat is not None and chat.host_id and usable(chat.host_id):
        return chat.host_id, chat.workspace
    from omnigent.omni_agents.folders import chat_folder

    owned = _owner_placement_hosts(app, project.user_id, harness) if project.user_id else []
    # The person's own chats show which host is the agent's: its folder and repos are
    # there, and an otherwise quiet host the person never uses would win on load alone.
    own = _agent_chat_host(factory, project, {host.host_id for host in owned})
    if own is not None:
        return own[0], own[1] or chat_folder(project)
    roles = factory.identities.list_identities(project.id, limit=IDENTITY_PAGE_MAX).items
    router_id = effective_router(factory_settings(project.config), [role.id for role in roles])
    lead = next((role for role in roles if role.id == router_id), None)
    session = (
        factory.project_session(
            project, lead.active_session_id, label_keys=(PROJECT_IDENTITY_LABEL_KEY,)
        )
        if lead is not None and lead.active_session_id
        else None
    )
    if (
        session is not None
        and session.labels.get(PROJECT_IDENTITY_LABEL_KEY) == router_id
        and session.host_id
        and usable(session.host_id)
    ):
        return session.host_id, session.workspace
    if not owned:
        return None
    target = _least_busy_owned_host(app, factory, owned, harness)
    # The host makes the agent's own folder at launch, as it does for its chats.
    return (target or owned[0].host_id), chat_folder(project)


def _source_task_placement(
    app: Any, factory: FactoryRuntime, project: Project, harness: str | None
) -> tuple[str, str | None] | None:
    """Where a project made from an agent's task starts its sessions: where that task's
    own sessions would, since the board saves no host of its own."""
    from omnigent.omni_agents import agent_block
    from omnigent.omni_agents.task_projects import linked_task

    link = linked_task(project)
    store = factory.project_store
    if link is None or store is None or project.user_id is None:
        return None
    board_id, ticket_id = link
    # Only the owner's own agent: the link is config, never a way onto another's hosts.
    board = store.get(board_id, user_id=project.user_id)
    if board is None or board.user_id != project.user_id or agent_block(board.config) is None:
        return None
    task = factory.tickets.get_ticket(board.id, ticket_id)
    return _task_placement(app, factory, board, task, harness)


#: Most recently active sessions read on an agent's board to find its own chat's host.
#: Its role sessions list too, so a busy board needs room for a chat among them.
_AGENT_CHAT_SCAN = 60
#: Sessions a schedule started: their host was placed for them, as a role session's was.
_SCHEDULED_SESSION_LABEL_KEYS = (SCHEDULED_TASK_ORIGIN_LABEL_KEY, SCHEDULED_TASK_RUN_LABEL_KEY)


def _agent_chat_host(
    factory: FactoryRuntime, project: Project, usable: Collection[str]
) -> tuple[str, str | None] | None:
    """The host, and folder, of the owner's latest chat with the agent, if it's in *usable*.

    Role sessions, sub-agents and sessions an agent or a schedule started don't count:
    their host was itself a placement, not the person's choice.
    """
    from omnigent.stores.conversation_store import is_agent_created

    sessions = factory._sessions
    if sessions is None or not usable or not project.user_id or not project.name:
        return None
    try:
        page = sessions.list_conversations(
            limit=_AGENT_CHAT_SCAN,
            kind="default",
            owned_by=project.user_id,
            project=project.name,
            sort_by="updated_at",
            order="desc",
        )
    except Exception:
        _logger.warning("Could not read the agent's chats for placement", exc_info=True)
        return None
    for session in page.data:
        labels = session.labels or {}
        if (
            session.project_id == project.id
            and session.parent_conversation_id is None
            and PROJECT_IDENTITY_LABEL_KEY not in labels
            and not is_agent_created(labels)
            and not any(key in labels for key in _SCHEDULED_SESSION_LABEL_KEYS)
            and session.host_id is not None
            and session.host_id in usable
        ):
            return session.host_id, session.workspace
    return None


def _owner_placement_hosts(app: Any, owner: str, harness: str | None) -> list[Any]:
    """The owner's live hosts that can run *harness* unattended, most recently active first.

    A server-managed sandbox isn't the owner's machine, so it's left out. The store is the
    source for every replica, so a host whose tunnel lives on another replica is included.
    """
    from omnigent.server.host_placement import host_runs_harness
    from omnigent.stores.host_store import host_is_live

    hosts = getattr(app.state, "host_store", None)
    if hosts is None:
        return []
    return [
        host
        for host in hosts.list_hosts(owner)
        if host.sandbox_provider is None
        and host_is_live(host)
        and host_runs_harness(host.configured_harnesses, harness, unattended=True)
    ]


def _least_busy_owned_host(
    app: Any,
    factory: FactoryRuntime,
    owned: list[Any],
    harness: str | None,
    *,
    exclude: Collection[str] = (),
) -> str | None:
    """The least busy of *owned*, load from any replica, or ``None`` when none can be ranked.

    Ranking uses this replica's live sample for a host it holds and the sample each host
    stored on its heartbeat for the rest, so the choice doesn't depend on which replica
    answers. A pick is only a lookup: :meth:`TicketWorkers._start` records it once a worker
    really starts there.
    """
    from omnigent.server.host_placement import rank_owned_hosts

    workers = getattr(app.state, "ticket_workers", None)
    try:
        ranked = rank_owned_hosts(
            owned,
            registry=getattr(app.state, "host_registry", None),
            conversations=factory._sessions,
            harness=harness,
            exclude=exclude,
            pending=workers.pending_placements() if workers is not None else None,
            unattended=True,
        )
    except Exception:
        _logger.warning("Could not rank the owner's hosts; using the most recent", exc_info=True)
        return None
    return ranked[0] if ranked else None


#: The start of the Stuck reason for a task no owned host can run the worker's harness on.
NO_HARNESS_HOST_REASON_PREFIX = "No online host of yours has "


def _is_placement_stuck_reason(value: object) -> bool:
    """Whether a Stuck flag's value is one a task's placement sets, so placement may clear it."""
    from omnigent.omni_agents.hand_offs import OWN_WORK_NO_HOST_REASON

    return value == OWN_WORK_NO_HOST_REASON or (
        isinstance(value, str) and value.startswith(NO_HARNESS_HOST_REASON_PREFIX)
    )


def _runs_on_owned_hosts(project: Project) -> bool:
    """Whether a project's workers are placed on the owner's own hosts."""
    from omnigent.factory.session_overlay import SANDBOX_HOST_CHOICE
    from omnigent.omni_agents import agent_block

    config = project.config
    return (
        agent_block(config) is not None
        and config.get("host_type") != "managed"
        and config.get("host_id") != SANDBOX_HOST_CHOICE
    )


def _no_usable_host_reason(app: Any, project: Project, harness: str | None) -> str | None:
    """Why no owned host can run *harness*, in the person's words, or ``None`` when one can.

    ``None`` too when the owner has no live host at all: that case keeps the usual start path.
    """
    from omnigent.native.native_coding_agents import native_coding_agent_for_harness
    from omnigent.stores.host_store import host_is_live

    hosts = getattr(app.state, "host_store", None)
    if hosts is None or harness is None or not project.user_id:
        return None
    live = [
        host
        for host in hosts.list_hosts(project.user_id)
        if host.sandbox_provider is None and host_is_live(host)
    ]
    if not live or any(_host_runs_harness(host, harness) for host in live):
        return None
    native = native_coding_agent_for_harness(harness)
    name = native.display_name if native is not None else harness
    return (
        f"{NO_HARNESS_HOST_REASON_PREFIX}{name} set up. "
        "Set it up on a host, then restart the task."
    )


class NoConnectedHostForRole(RuntimeError):
    """A board role's start was refused: no connected host can run its harness.

    Nothing started, so the caller raises the question rather than counting a start.
    """


def _role_saves_placement(factory: FactoryRuntime, project: Project, role_id: str) -> bool:
    """Whether the role or its board names the role's host, or runs it in a sandbox."""
    from omnigent.factory.session_overlay import uses_sandbox_placement

    identity = factory.identities.get_identity(project.id, role_id)
    overrides = identity.session_overrides if identity is not None else {}
    return bool(
        overrides.get("host_id") or project.config.get("host_id")
    ) or uses_sandbox_placement(overrides, project.config)


def role_placed_at_start(
    factory: FactoryRuntime, project: Project, role_id: str, session: Conversation
) -> bool:
    """Whether *session*, the role's, gets its host from the start that made it.

    So it is on a board placed on the owner's hosts, for a role and board that name no
    host and no sandbox: there a session that has no host when made never gets one.
    A sandbox start still binding its host doesn't count.
    """
    from omnigent.factory.identity_sessions import unbound_sandbox_start
    from omnigent.factory.session_overlay import uses_sandbox_placement

    if not _runs_on_owned_hosts(project) or _role_saves_placement(factory, project, role_id):
        return False
    identity = factory.identities.get_identity(project.id, role_id)
    overrides = identity.session_overrides if identity is not None else {}
    return not unbound_sandbox_start(
        session, sandbox_placement=uses_sandbox_placement(overrides, project.config)
    )


def _role_placement(
    app: Any, factory: FactoryRuntime, project: Project, role_id: str, harness: str | None
) -> tuple[str, str | None] | None:
    """The owned host, and folder, a board role with no saved host starts on.

    ``None`` when the role's own placement applies: it or its board names a host, it runs
    in a sandbox, or the board isn't placed on the owner's hosts.

    :raises NoConnectedHostForRole: when none of the owner's connected hosts can run it.
        A session started with no host is never placed later, so it would never run.
    """
    if not _runs_on_owned_hosts(project) or _role_saves_placement(factory, project, role_id):
        return None
    if getattr(app.state, "host_store", None) is None:
        return None
    placement = _task_placement(app, factory, project, None, harness)
    if placement is None:
        raise NoConnectedHostForRole(role_id)
    return placement


def role_start_placement(
    app: Any, factory: FactoryRuntime, project: Project, role_id: str
) -> tuple[str, str | None] | None:
    """Where a board role's session started outside its tickets, as by its Lead, runs when
    neither it nor its board saves a host: where the board's tasks do.

    ``None``, never a refusal, for a role that saves its own placement, or one whose live
    session on a host the start just joins: that one needs no placement.

    :raises NoConnectedHostForRole: when none of the owner's connected hosts can run it.
    """
    role_id = identity_key(role_id) or role_id
    if _role_saves_placement(factory, project, role_id):
        return None
    active = _active_session_id(factory, project, role_id)
    live = factory.session_conversation(active) if active is not None else None
    if live is not None and not live.archived and live.host_id is not None:
        return None
    harness = _role_harness(factory, project, role_id)
    if _no_connected_host_for_role(app, factory, project, role_id, harness):
        raise NoConnectedHostForRole(role_id)
    return _role_placement(app, factory, project, role_id, harness)


def _no_connected_host_for_role(
    app: Any, factory: FactoryRuntime, project: Project, role_id: str, harness: str | None
) -> bool:
    """Whether no connected host the role starts on can run *harness*.

    A role naming a host is checked on that host alone; otherwise any of the owner's
    connected hosts counts. Nothing is ruled out when the harness isn't known, or when the
    role runs in a sandbox or on a managed host.
    """
    from omnigent.factory.session_overlay import SANDBOX_HOST_CHOICE, uses_sandbox_placement
    from omnigent.stores.host_store import host_is_live

    hosts = getattr(app.state, "host_store", None)
    if hosts is None or harness is None or not project.user_id:
        return False
    if not _runs_on_owned_hosts(project):
        return False
    identity = factory.identities.get_identity(project.id, role_id)
    overrides = identity.session_overrides if identity is not None else {}
    if uses_sandbox_placement(overrides, project.config):
        return False
    named = overrides.get("host_id") or project.config.get("host_id")
    if named == SANDBOX_HOST_CHOICE:
        return False
    live = [
        host
        for host in hosts.list_hosts(project.user_id)
        if host.sandbox_provider is None and host_is_live(host)
    ]
    return not any(
        _host_runs_harness(host, harness) and (not named or host.host_id == named) for host in live
    )


def _stranded_placement(
    project: Project,
    session: Conversation,
    placement: tuple[str, str | None] | None,
    *,
    min_age: float | None = None,
) -> bool:
    """Whether *session* never got a host and *placement*'s host can take its place.

    Such a session can't run, so it's replaced by one there: only on a board that saves
    no host, once the session has had *min_age* seconds (by default
    ``STRANDED_AFTER_SECONDS``) to place itself.
    """
    import time

    from omnigent.factory.session_overlay import uses_sandbox_placement

    return (
        placement is not None
        and not session.archived
        and session.host_id is None
        and session.runner_id is None
        and time.time() - session.created_at
        >= (STRANDED_AFTER_SECONDS if min_age is None else min_age)
        and not project.config.get("host_id")
        and not uses_sandbox_placement({}, project.config)
    )


def _assigned_role(ticket: Ticket) -> str | None:
    for label in ticket.labels:
        if label.get("key") == ASSIGNEE_LABEL:
            return assigned_identity(label.get("value"))
    return None


def _ended(project: Project, ticket: Ticket) -> bool:
    stage = project_stages(factory_settings(project.config)).get(ticket.stage_id)
    return stage is not None and stage.is_complete


def opening_stage(project: Project) -> Stage | None:
    """Where a standing job's task goes when its worker starts: the one stage between the
    initial stage and the first review or end stage, or ``None`` when there isn't exactly one.
    """
    settings = factory_settings(project.config)
    stages = project_stages(settings)
    review = review_stage(settings, stages)
    between: list[Stage] = []
    for stage in stages.stages[1:]:
        if stage.is_complete or (review is not None and stage.id == review.id):
            break
        between.append(stage)
    return between[0] if len(between) == 1 else None


def _in_review(project: Project, ticket: Ticket) -> bool:
    settings = factory_settings(project.config)
    stage = review_stage(settings, project_stages(settings))
    return stage is not None and ticket.stage_id == stage.id


def _reviewer_roles(project: Project) -> tuple[str, ...]:
    return tuple(
        role
        for role in reviewer_identities(factory_settings(project.config))
        if identity_key(role) != LEAD_IDENTITY_UUID
    )


def _priority_note(priority: int, *, end: str = "\n") -> str:
    """``Priority: Urgent.`` and its pace, or nothing for a ticket without a priority."""
    title = priority_title(priority)
    return f"Priority: {title}. {priority_pace(priority)}{end}" if title is not None else ""


def ticket_branch_name(number: int | None) -> str:
    """A new branch for one worker of T-*number*, unique so a later worker gets its own."""
    return f"omni/t-{number}-{uuid.uuid4().hex[:8]}"


def kickoff_text(
    number: int | None,
    title: str,
    branch: str | None = None,
    *,
    priority: int = PRIORITY_NONE,
    shared_folder: bool = False,
    own_folder: bool = False,
    categories: list[str] | None = None,
    ships_prs: bool = False,
    keep_stage: bool = False,
) -> str:
    """The first turn a ticket's worker gets, with how its priority paces the work and its
    own *branch* when it has one, or, in a *shared_folder*, that it has none. In its
    *own_folder*, with no repo named, it's told how to make or find one when it needs one.

    *categories*, the board's, is given only for a ticket with no category of its own: the
    worker names one, since whoever filed the ticket may not have. *ships_prs*: its
    project's owner pre-authorized pushing and merging its own PR. With *keep_stage*, for a
    task a standing job filed, it leaves the stage alone until the work is done: no one
    watches to answer the move's prompt, and the server makes the opening move itself.
    """
    moving = (
        "post progress on it, and leave its stage as it is until the work is done"
        if keep_stage
        else "move it to the stage that fits, and post progress on it"
    )
    text = (
        f"You're this role's worker for T-{number}: {title}\n"
        f"{_priority_note(priority)}"
        f"Work only T-{number}, end to end. Read it with ticket_get, {moving}. "
        "Comments and answers on it come to this "
        "session. It ends when the ticket reaches an end stage, so save anything later "
        "tickets need in memory."
    )
    if branch:
        text += (
            f"\nYou're in your own git worktree on branch `{branch}`, made for T-{number}. "
            "Commit and push only there."
        )
        if ships_prs:
            from omnigent.factory.worker_shipping import kickoff_note

            text += f"\n{kickoff_note(branch)}"
    elif shared_folder and own_folder:
        text += f"\n{NO_REPOSITORY_KICKOFF}"
    elif shared_folder:
        text += f"\n{NO_WORKTREE_KICKOFF}"
    if categories is not None:
        text += f"\n{category_ask(number, categories)}"
    return text


#: What a ticket's worker with no worktree of its own is told, and what its ticket says.
NO_WORKTREE_KICKOFF = (
    "You have no git worktree of your own: you started in your host's folder, which other "
    "sessions share. The ticket already says so. Don't commit, rebase or switch branches "
    "here; make your own branch in a worktree of your own first, or report on the ticket "
    "that you can't."
)
#: What a worker whose task names no repo is told: it starts in the agent's own folder.
NO_REPOSITORY_KICKOFF = (
    "No repo was named, so you started in the agent's own folder; work that needs none "
    "goes on here. For a new repo, `git init` a new folder here. If you need an existing "
    "repo's code, call worker_repo to pick one from past work and attach it."
)
NO_WORKTREE_COMMENT = (
    "This worker has no git worktree of its own: none could be made for it, so it started "
    "in its host's shared folder and won't commit there until it has a branch of its own."
)

#: How the note that a worker with a branch was kept rather than moved begins.
NOT_MOVED_COMMENT_START = "Kept this worker on host"


def back_office_kickoff_text(number: int | None, title: str, priority: int = PRIORITY_NONE) -> str:
    """The first turn the back office gets for a ticket: route it, don't work it."""
    return (
        f"You're this agent's back office for T-{number}: {title}\n"
        f"{_priority_note(priority)}"
        f"Decide who does T-{number} and file its work, as your back-office guidance says; "
        "never do the work yourself. Comments and answers on it come to this session. It "
        "ends when the ticket reaches an end stage."
    )


def review_kickoff_text(number: int | None, title: str, priority: int = PRIORITY_NONE) -> str:
    """The first turn a ticket's reviewer session gets, before the review itself."""
    return (
        f"You're this reviewer role's session for T-{number}: {title}\n"
        f"{_priority_note(priority)}"
        f"Review only T-{number}. Each review of it comes to this session, including "
        "re-reviews after it's sent back, so keep your findings in mind and check what "
        "changed since. Sign off or send it back as the role's instructions say. It ends "
        "when the ticket reaches an end stage, so save anything later reviews need in memory."
    )


def reopen_text(number: int | None, priority: int = PRIORITY_NONE) -> str:
    """The turn a worker gets when its ticket comes back from an end stage."""
    return (
        f"T-{number} was reopened. {_priority_note(priority, end=' ')}"
        "Read its latest comments with ticket_get and continue."
    )


#: The first turn a coordinator started with no live session gets: the board, not an
#: old context, says where things stand.
COORDINATOR_RESTART_TEXT = (
    "You're this agent's coordinator, started because it had no running session. "
    "Nothing is lost: the board is the record. Rebuild from it before you act: "
    "list the open tickets with ticket_list, read the ones waiting on you, and carry on "
    "from what they say. Don't redo what the board shows is done."
)


#: How long a board waits to start its coordinator again after a start failed.
COORDINATOR_RETRY_SECONDS = 300.0
#: Waits before each re-send of a turn no host could take, before the task is flagged Stuck.
KICKOFF_RETRY_SECONDS = (5.0, 15.0, 40.0)
#: How long after the server starts its open tickets are reconciled, so hosts reconnect first.
BOOT_SWEEP_DELAY_SECONDS = 30.0
_BOOT_SWEEP_PROJECTS_PER_PAGE = 20
#: Who a no-host Stuck flag's activity line is from.
KICKOFF_ACTOR_NAME = "task-start"


def _active_session_id(factory: FactoryRuntime, project: Project, identity_id: str) -> str | None:
    identity = factory.identities.get_identity(project.id, identity_id)
    return identity.active_session_id if identity is not None else None


class TicketWorkers:
    """Start, end and bring back each assigned ticket's own session on agents' boards."""

    def __init__(self, app: FastAPI, factory: FactoryRuntime) -> None:
        self._app = app
        self._factory = factory
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        #: When the reconcile holding each ticket's lock began.
        self._began: dict[tuple[str, str], float] = {}
        self._coordinator_locks: dict[tuple[int, str], asyncio.Lock] = {}
        #: Projects whose coordinator check is in flight, and when a failed start may retry.
        self._coordinator_checks: set[tuple[int, str]] = set()
        self._coordinator_retry_at: dict[tuple[int, str], float] = {}
        self._remove: Callable[[], None] | None = None
        self._boot_task: asyncio.Task[None] | None = None
        self._stopped = False
        #: When this process placed a worker, by host, so the next pick counts it. Placement
        #: runs in worker threads too, hence the lock.
        self._placements: list[tuple[float, str]] = []
        self._placements_lock = threading.Lock()
        #: Each ticket's start that failed for want of a repo: the answer it tried, as
        #: where the ask and the answer sit, and the repo it tried, so neither is tried
        #: again on every pass until a new answer or another repo comes.
        self._failed_starts: dict[
            tuple[str, str], tuple[tuple[int | None, int | None] | None, str | None]
        ] = {}

    def start(self, *, owned_projects: OwnedProjects | None = None) -> None:
        """Listen for ticket writes, and reconcile open tickets once; call on the server's loop.

        A start that was in memory when the last server stopped was lost with it, and only a
        ticket write starts one again, so each open ticket is reconciled once after boot.
        *owned_projects* keeps that to the projects this replica owns.
        """
        self._loop = asyncio.get_running_loop()
        self._remove = self._factory.on_ticket_events(self._heard)
        # Apart from the reconciles in flight, which callers wait on to settle.
        self._boot_task = self._loop.create_task(
            self._boot_sweep(owned_projects), context=contextvars.Context()
        )

    async def _boot_sweep(self, owned_projects: OwnedProjects | None) -> None:
        await asyncio.sleep(BOOT_SWEEP_DELAY_SECONDS)
        tickets = self._factory.tickets
        after: tuple[int, str] | None = None
        reconciled = 0
        while not self._stopped and self._factory.background_enabled():
            keys = await asyncio.to_thread(
                tickets.scan_project_keys, after, _BOOT_SWEEP_PROJECTS_PER_PAGE
            )
            if not keys:
                break
            after = keys[-1]
            owned = (
                set(await owned_projects([project_id for _, project_id in keys]))
                if owned_projects is not None
                else None
            )
            for workspace, project_id in keys:
                if self._stopped:
                    return
                if owned is not None and project_id not in owned:
                    continue
                try:
                    with background_scope(workspace):
                        reconciled += await self._sweep_project(workspace, project_id)
                except Exception:
                    _logger.warning("Boot sweep skipped project %s", project_id, exc_info=True)
            if len(keys) < _BOOT_SWEEP_PROJECTS_PER_PAGE:
                break
        _logger.info("Boot sweep reconciled %d open ticket(s)", reconciled)

    async def _sweep_project(self, workspace: int, project_id: str) -> int:
        """Reconcile each of the project's open tickets that a role has, one at a time."""
        factory = self._factory
        project = await asyncio.to_thread(factory.project, project_id, refresh_gate=False)
        if (
            project is None
            or not ticket_workers_on(project.config)
            or not await asyncio.to_thread(factory.project_active, project)
        ):
            return 0
        settings = await asyncio.to_thread(factory_settings, project.config)
        stages = [stage.id for stage in project_stages(settings).stages if not stage.is_complete]
        if not stages:
            return 0
        count = 0
        cursor: str | None = None
        while not self._stopped:
            page = await asyncio.to_thread(
                factory.tickets.scan_ticket_page, project.id, stages, after=cursor
            )
            for ticket in page.items:
                if self._stopped:
                    return count
                if _assigned_role(ticket) is None:
                    continue
                await self.reconcile(project.id, ticket.id, workspace_id=workspace)
                count += 1
            cursor = page.next_cursor
            if cursor is None:
                return count
        return count

    async def stop(self) -> None:
        """Stop listening and wait for reconciles in flight."""
        self._stopped = True
        if self._remove is not None:
            self._remove()
            self._remove = None
        tasks = list(self._tasks)
        if self._boot_task is not None:
            tasks.append(self._boot_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _heard(self, change: TicketActivityChange) -> None:
        # On the writer's thread: hand the ticket to the loop and return at once.
        loop = self._loop
        if self._stopped or loop is None or loop.is_closed() or not change.events:
            return
        # A fresh context: the reconcile acts as the project's owner, not with the
        # writer's account authority or its bounded session reads.
        loop.call_soon_threadsafe(
            self._schedule,
            change.workspace_id,
            change.project_id,
            change.ticket_id,
            context=contextvars.Context(),
        )

    def _schedule(self, workspace_id: int, project_id: str, ticket_id: str) -> None:
        if self._stopped:
            return
        task = asyncio.get_running_loop().create_task(
            self.reconcile(project_id, ticket_id, workspace_id=workspace_id),
            context=contextvars.Context(),
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def retry_start(self, project_id: str, ticket_id: str) -> bool:
        """Reconcile the ticket in the background unless one is under way; whether it began.

        Never waits: a start can wait on its host for up to an hour.
        """
        lock = self._locks.get((project_id, ticket_id))
        if self._stopped or (lock is not None and lock.locked()):
            return False
        self._schedule(current_workspace_id(), project_id, ticket_id)
        return True

    def start_under_way_for(self, project_id: str, ticket_id: str) -> float | None:
        """Seconds the reconcile under way on the ticket has run, or ``None`` if none is."""
        lock = self._locks.get((project_id, ticket_id))
        if lock is None or not lock.locked():
            return None
        began = self._began.get((project_id, ticket_id))
        return 0.0 if began is None else max(time.time() - began, 0.0)

    async def reconcile(
        self,
        project_id: str,
        ticket_id: str,
        *,
        workspace_id: int | None = None,
    ) -> str | None:
        """Bring the ticket's worker in line with the ticket; returns its session id."""
        # One reconcile per ticket at a time, so two quick writes start one worker.
        key = (project_id, ticket_id)
        lock = self._locks.setdefault(key, asyncio.Lock())
        workspace = workspace_id if workspace_id is not None else current_workspace_id()
        try:
            async with lock:
                self._began[key] = time.time()
                try:
                    with background_scope(workspace):
                        return await self._reconcile(project_id, ticket_id)
                finally:
                    self._began.pop(key, None)
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.warning("Ticket worker for %s/%s failed", project_id, ticket_id, exc_info=True)
            return None
        finally:
            if not lock.locked() and self._locks.get(key) is lock:
                del self._locks[key]

    async def _reconcile(self, project_id: str, ticket_id: str) -> str | None:
        factory = self._factory
        project = await asyncio.to_thread(factory.project, project_id, refresh_gate=False)
        if (
            project is None
            or not ticket_workers_on(project.config)
            or not await asyncio.to_thread(factory.project_active, project)
        ):
            return None
        # On its own task, so the ticket's worker never waits on the coordinator's start.
        self._schedule_coordinator(project, ticket_id)
        ticket = await asyncio.to_thread(factory.tickets.get_ticket, project.id, ticket_id)
        if ticket is None:
            return None
        role_id = _assigned_role(ticket)
        if role_id is not None and identity_key(role_id) == LEAD_IDENTITY_UUID:
            role_id = None
        # Another agent does a handed-off task, so routing it here would file it twice.
        if (
            role_id is not None
            and identity_key(role_id) == BACK_OFFICE_IDENTITY_UUID
            and any(label.get("key") == HANDED_OFF_LABEL for label in ticket.labels)
        ):
            role_id = None
        ended = _ended(project, ticket)
        # A reviewer role that's also the assignee reviews from a session of its own.
        reviewers = list(_reviewer_roles(project))
        current: tuple[Conversation, str | None] | None = None
        reviews: dict[str, tuple[Conversation, str | None]] = {}
        for session, involvement in await asyncio.to_thread(_workers, factory, project, ticket.id):
            role = session.labels.get(PROJECT_IDENTITY_LABEL_KEY)
            if ended:
                pass
            elif (
                current is None
                and role_id is not None
                and role == role_id
                and not _reviews(involvement)
            ):
                current = (session, involvement)
                continue
            elif (
                role is not None
                and role in reviewers
                and role not in reviews
                and _reviews(involvement)
            ):
                # A review session outlasts the ticket being sent back or reassigned.
                reviews[role] = (session, involvement)
                continue
            if ended and role is not None:
                await asyncio.to_thread(_drop_working_state, factory, project, ticket.id, role)
            if not session.archived:
                # Done, unassigned or handed to another role: this session's part is over.
                await self._archive(project, ticket, session, involvement)
        if ended:
            return None
        if current is None and held_for_go(ticket.labels):
            # The person said not to start it yet; removing the wait starts it.
            role_id = None
        worker = (
            await self._reconcile_one(project, ticket, role_id, current, review=None)
            if role_id is not None
            else None
        )
        in_review = _in_review(project, ticket)
        for role in reviewers:
            try:
                await self._reconcile_one(
                    project, ticket, role, reviews.get(role), review=in_review
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                # One reviewer's failed start leaves the worker and the other reviewers.
                _logger.warning(
                    "Review session for %s/%s failed", project.id, ticket.id, exc_info=True
                )
        return worker

    async def _reconcile_one(
        self,
        project: Project,
        ticket: Ticket,
        role_id: str,
        current: tuple[Conversation, str | None] | None,
        *,
        review: bool | None,
    ) -> str | None:
        """Start, keep or bring back one role's session on the ticket.

        *review* is ``None`` for the assignee's worker; for a reviewer, whether the ticket
        is in review now, the only time its first session starts.
        """
        start = review is None or review
        if current is None:
            return (
                await self._start(project, ticket, role_id, review=review is not None)
                if start
                else None
            )
        worker, involvement = current
        if worker.archived and involvement in (_REPLACED, _MOVED):
            # Its replacement's start failed: try a fresh one rather than revive it.
            return await self._start(project, ticket, role_id) if start else None
        if worker.archived:
            # Only a session that ended with its ticket comes back; one a person
            # archived by hand stays archived.
            if involvement not in (_ENDED, _REVIEW_ENDED):
                return None
            await self._unarchive(project, ticket, worker, involvement)
            if involvement == _ENDED:
                await self._deliver(
                    project,
                    worker.id,
                    reopen_text(ticket.number, ticket.priority),
                    f"reopen:{ticket.next_event_position}",
                    ticket.id,
                )
            # A reviewer hears again when the ticket next moves into review.
            return worker.id
        hostless = review is None and worker.host_id is None and worker.runner_id is None
        harness = await asyncio.to_thread(_worker_harness, self._factory, project, role_id)
        placement = (
            await asyncio.to_thread(
                _task_placement, self._app, self._factory, project, ticket, harness
            )
            if hostless
            else None
        )
        if _stranded_placement(project, worker, placement):
            _logger.info("Replacing hostless worker %s for %s", worker.id, ticket.id)
            await self._archive(project, ticket, worker, involvement, ended=_REPLACED)
            return (
                await self._start(project, ticket, role_id, review=review is not None)
                if start
                else None
            )
        if (
            await asyncio.to_thread(self._factory.eligible_project_session, project, worker)
            is not None
        ):
            return worker.id
        return (
            await self._start(project, ticket, role_id, review=review is not None)
            if start
            else None
        )

    def _schedule_coordinator(self, project: Project, ticket_id: str | None = None) -> None:
        """Check the board's coordinator on a task of its own: one per project at a time,
        and none while a failed start is backing off."""
        key = (current_workspace_id(), project.id)
        loop = asyncio.get_running_loop()
        if (
            self._stopped
            or key in self._coordinator_checks
            or loop.time() < self._coordinator_retry_at.get(key, 0.0)
        ):
            return
        self._coordinator_checks.add(key)
        workspace = key[0]

        async def check() -> None:
            try:
                with background_scope(workspace):
                    await self.keep_coordinator(project, ticket_id=ticket_id)
                self._coordinator_retry_at.pop(key, None)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._coordinator_retry_at[key] = loop.time() + COORDINATOR_RETRY_SECONDS
                _logger.warning("Coordinator for %s failed to start", project.id, exc_info=True)
            finally:
                self._coordinator_checks.discard(key)

        task = loop.create_task(check(), context=contextvars.Context())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def keep_coordinator(
        self,
        project: Project,
        *,
        ticket_id: str | None = None,
        brief: tuple[str, str] | None = None,
        replace_hostless: bool = False,
    ) -> str | None:
        """Start the board's coordinator when it has no live session.

        Returns the started session's id, or ``None`` when the coordinator is live or the
        board has none. One start per project at a time, so a burst of writes starts one.
        With *ticket_id*, the ticket whose write prompted the check, a board that saves no
        host starts it where that ticket's workers would. *brief*, a ``(text, key)`` pair,
        is sent to the coordinator whether it starts or is already live, in place of the
        restart turn, and the session it went to is returned; *key* makes a repeat of the
        same brief one turn. With *replace_hostless*, for a caller that already saw it start
        without one, a live coordinator that never got a host is replaced once a host can
        take it and it's a few seconds old, not only after the usual wait.
        """
        from omnigent.factory.access import FactoryCaller
        from omnigent.factory.coordinator_tools import ensure_coordinator_tools
        from omnigent.factory.identity_sessions import start_identity_session
        from omnigent.factory.identity_store import IDENTITY_PAGE_MAX, effective_router
        from omnigent.runtime import get_policy_store
        from omnigent.server.auth import LEVEL_MANAGE

        factory = self._factory
        key = (current_workspace_id(), project.id)
        lock = self._coordinator_locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                roles = (
                    await asyncio.to_thread(
                        factory.identities.list_identities, project.id, limit=IDENTITY_PAGE_MAX
                    )
                ).items
                router_id = effective_router(
                    factory_settings(project.config), [role.id for role in roles]
                )
                role = next((role for role in roles if role.id == router_id), None)
                if role is None:
                    return None
                session = await asyncio.to_thread(
                    factory.project_session,
                    project,
                    role.active_session_id,
                    label_keys=(PROJECT_IDENTITY_LABEL_KEY,),
                )
                live = (
                    session is not None
                    and session.labels.get(PROJECT_IDENTITY_LABEL_KEY) == role.id
                )
                if live and session is not None:
                    # A coordinator that kept running through a restart was started before
                    # its allowlist could be, so it gets it here, on the board's next write.
                    try:
                        await asyncio.to_thread(
                            ensure_coordinator_tools, get_policy_store(), session.id
                        )
                    except Exception:
                        _logger.warning(
                            "Couldn't give coordinator %s its tool allowlist",
                            session.id,
                            exc_info=True,
                        )
                if live and (session.host_id is not None or session.runner_id is not None):
                    if brief is not None:
                        await self._deliver(project, session.id, brief[0], brief[1], None)
                        return session.id
                    return None
                ticket = (
                    await asyncio.to_thread(factory.tickets.get_ticket, project.id, ticket_id)
                    if ticket_id is not None
                    else None
                )
                harness = await asyncio.to_thread(_worker_harness, factory, project, role.id)
                placement = await asyncio.to_thread(
                    _task_placement, self._app, factory, project, ticket, harness
                )
                if live and session is not None:
                    archive = getattr(self._app.state, "session_archive", None)
                    if (
                        archive is None
                        or project.user_id is None
                        or not _stranded_placement(
                            project,
                            session,
                            placement,
                            min_age=HOSTLESS_BRIEF_REPLACE_AFTER_SECONDS
                            if replace_hostless
                            else None,
                        )
                    ):
                        if brief is not None:
                            await self._deliver(project, session.id, brief[0], brief[1], None)
                            return session.id
                        return None
                    _logger.info("Replacing hostless coordinator %s", session.id)
                    await archive(_background_request(self._app), project.user_id, session.id)
                started = await start_identity_session(
                    _background_request(self._app),
                    factory,
                    FactoryCaller(project.user_id, project, LEVEL_MANAGE),
                    role.id,
                    trigger="coordinator_restart" if brief is None else "coordinator_brief",
                    chat_placement=placement,
                )
                session_id = started["session_id"]
                if started.get("created") is False:
                    # It joined a start already under way, such as a person's: not ours to
                    # brief, though a brief carries someone's ask, so it still goes.
                    if brief is not None:
                        await self._deliver(project, session_id, brief[0], brief[1], None)
                        return session_id
                    return None
                # Only a task the coordinator owns reads Stuck when no host takes its brief.
                owned = (
                    ticket.id
                    if ticket is not None
                    and _assigned_role(ticket) is not None
                    and identity_key(_assigned_role(ticket)) == identity_key(role.id)
                    else None
                )
                text, brief_key = brief or (COORDINATOR_RESTART_TEXT, "coordinator")
                await self._deliver(project, session_id, text, brief_key, owned)
                _logger.info("Started coordinator %s for %s", session_id, project.id)
                return session_id
        finally:
            if not lock.locked() and self._coordinator_locks.get(key) is lock:
                del self._coordinator_locks[key]

    async def start_role(
        self, project: Project, identity_id: str, *, replacing: str | None = None
    ) -> str | None:
        """Start a board role's session, or resume its current one, as a role's session starts.

        Goes through the identity start under the project owner's authority, so the host,
        model and permissions are the role's own. A resumable session is joined rather than
        replaced, and the caller's brief is what brings a disconnected runner back. With
        *replacing*, that session is retired first, once a host can run the role, so a new
        one starts.

        A role and board that save no host start where the board's tasks do, as the
        coordinator's own restart does. The identity start replaces a session of theirs
        that never got a host and never ran, rather than resuming it.

        :raises NoConnectedHostForRole: when no connected host can run the role.
        """
        from omnigent.factory.access import FactoryCaller
        from omnigent.factory.identity_sessions import start_identity_session
        from omnigent.server.auth import LEVEL_MANAGE

        harness = await asyncio.to_thread(_role_harness, self._factory, project, identity_id)
        if await asyncio.to_thread(
            _no_connected_host_for_role, self._app, self._factory, project, identity_id, harness
        ):
            raise NoConnectedHostForRole(identity_id)
        placement = await asyncio.to_thread(
            _role_placement, self._app, self._factory, project, identity_id, harness
        )
        if replacing is not None:
            await self._retire_role_session(project, replacing)
        previous = await asyncio.to_thread(_active_session_id, self._factory, project, identity_id)
        request = _background_request(self._app)
        caller = FactoryCaller(project.user_id, project, LEVEL_MANAGE)
        started = await start_identity_session(
            request,
            self._factory,
            caller,
            identity_id,
            trigger="board_watch",
            chat_placement=placement,
        )
        session_id = started.get("session_id")
        if previous is not None and session_id is not None and session_id != previous:
            # A role has one session: the one this start replaced stops, even if it still runs.
            await self._retire_role_session(project, previous)
        return session_id

    async def _retire_role_session(self, project: Project, session_id: str) -> None:
        archive = getattr(self._app.state, "session_archive", None)
        if archive is None or project.user_id is None:
            return
        try:
            sessions = self._factory._sessions
            session = (
                await asyncio.to_thread(sessions.get_conversation, session_id)
                if sessions is not None
                else None
            )
            if session is not None and session.project_id == project.id and not session.archived:
                await archive(_background_request(self._app), project.user_id, session_id)
        except Exception:
            _logger.warning("Couldn't stop replaced role session %s", session_id, exc_info=True)

    async def replace_worker(
        self,
        project: Project,
        ticket: Ticket,
        role_id: str,
        worker: Conversation,
        restarted: bool,
        moved_from: Collection[str] = (),
    ) -> tuple[str, str | None, str] | None:
        """Start a fresh worker for the ticket on another host, when the worker's own is no good.

        That is when its host is offline, or a restart already failed on it (*restarted*).
        *moved_from* lists hosts this restart cycle already moved the worker off. Returns the
        new session id with the old and the new host id, or ``None`` when the worker stays.
        """
        from omnigent.stores.host_store import host_is_live

        old_host = worker.host_id
        hosts = getattr(self._app.state, "host_store", None)
        registry = getattr(self._app.state, "host_registry", None)
        if (
            old_host is None
            or hosts is None
            or registry is None
            or project.user_id is None
            or getattr(self._app.state, "session_archive", None) is None
        ):
            return None
        host = await asyncio.to_thread(hosts.get_host, old_host)
        old_host_live = host is not None and host_is_live(host)
        if old_host_live and not restarted:
            return None
        # The same lock reconcile takes, so a reconcile can't start a second worker mid-move.
        key = (project.id, ticket.id)
        lock = self._locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                return await self._move_worker_locked(
                    project, ticket, role_id, worker, old_host, set(moved_from), old_host_live
                )
        finally:
            if not lock.locked() and self._locks.get(key) is lock:
                del self._locks[key]

    async def _move_worker_locked(
        self,
        project: Project,
        ticket: Ticket,
        role_id: str,
        worker: Conversation,
        old_host: str,
        moved_from: set[str],
        old_host_live: bool = False,
    ) -> tuple[str, str | None, str] | None:
        from omnigent.factory.identity_sessions import NoWorktreeForWorker
        from omnigent.factory.session_overlay import uses_sandbox_placement
        from omnigent.omni_agents.folders import chat_folder
        from omnigent.server.performance_metrics import (
            record_replacement_without_host,
            record_worker_replacement,
        )

        identity = await asyncio.to_thread(
            self._factory.identities.get_identity, project.id, role_id
        )
        # A role or board that pins its host, or runs on sandboxes, keeps its own placement;
        # the start ignores the target there, so the move would only be a false story.
        if identity is None or (
            identity.session_overrides.get("host_id")
            or project.config.get("host_id")
            or uses_sandbox_placement(identity.session_overrides, project.config)
        ):
            return None
        # A worker with no harness override runs the agent's own harness, which
        # any host can take here; the launch refuses a host that can't run it.
        owned = (
            await asyncio.to_thread(
                _owner_placement_hosts, self._app, project.user_id, worker.harness_override
            )
            if project.user_id is not None
            else []
        )
        target = await asyncio.to_thread(
            _least_busy_owned_host,
            self._app,
            self._factory,
            owned,
            worker.harness_override,
            exclude={old_host, *moved_from},
        )
        if target is None:
            record_replacement_without_host()
            return None
        involvement = next(
            (
                link
                for session, link in await asyncio.to_thread(
                    _workers, self._factory, project, ticket.id
                )
                if session.id == worker.id
            ),
            None,
        )
        try:
            await self._archive(project, ticket, worker, involvement, ended=_MOVED)
            # A worker with its own branch on a live host is kept, to restart there, rather
            # than replaced by one that can't commit in the new host's shared folder. One on a
            # dead host could only restart there until flagged Stuck, so it moves regardless.
            session_id = await self._start(
                project,
                ticket,
                role_id,
                placement_override=(target, chat_folder(project)),
                require_worktree=worker.git_branch is not None and old_host_live,
            )
        except NoWorktreeForWorker as exc:
            await self._restore_worker(project, ticket, worker, involvement)
            await asyncio.to_thread(
                self._say_not_moved, project, ticket, worker, target, exc.cause
            )
            return None
        except Exception:
            # Put the worker back as it was, so the restart that follows has a session to revive.
            _logger.warning("Could not move a ticket worker; keeping it", exc_info=True)
            await self._restore_worker(project, ticket, worker, involvement)
            return None
        if session_id is None:
            # The start declined to place the worker, so it stays where it was.
            await self._restore_worker(project, ticket, worker, involvement)
            return None
        self.record_placement(target)
        record_worker_replacement()
        return session_id, old_host, target

    def _say_not_moved(
        self, project: Project, ticket: Ticket, worker: Conversation, target: str, cause: str
    ) -> None:
        """Say on *ticket*, as its *worker*, why it wasn't moved to *target*.

        Once per worker: each restart try that declines the move again doesn't repeat it.
        """
        from omnigent.factory.access import agent_caller
        from omnigent.factory.tickets import comment_on_ticket

        text = (
            f"{NOT_MOVED_COMMENT_START} {worker.host_id} rather than move it to host {target}: "
            f"no git worktree of its own could be made there, since {cause}. It restarts "
            f"where its branch `{worker.git_branch}` is."
        )
        try:
            said = self._factory.tickets.list_events_of_kind(
                project.id, ticket.id, "comment", limit=100
            ).items
            if any(
                event.actor.session_id == worker.id
                and str(event.payload.get("text") or "").startswith(NOT_MOVED_COMMENT_START)
                for event in said
            ):
                return
            caller = agent_caller(
                self._factory, project, worker.id, None, credential_owner=project.user_id
            )
            comment_on_ticket(self._factory, caller, ticket.id, text=text, audience="human")
        except Exception:
            _logger.warning(
                "Couldn't note T-%s's worker wasn't moved", ticket.number, exc_info=True
            )

    async def _note_placement(self, session_id: str, host_id: str) -> None:
        """Count a fresh start toward its host, once it really landed there.

        A role or board that pins its host ignores the placement, so the pick isn't counted.
        """
        if self._factory._sessions is None:
            return
        try:
            session = await asyncio.to_thread(self._factory._sessions.get_conversation, session_id)
        except Exception:
            _logger.warning("Couldn't read a started worker's host", exc_info=True)
            return
        if session is not None and session.host_id == host_id:
            self.record_placement(host_id)

    def record_placement(self, host_id: str) -> None:
        """Note a worker this process just placed, for :meth:`pending_placements`."""
        with self._placements_lock:
            self._placements.append((time.monotonic(), host_id))

    def pending_placements(self) -> dict[str, int]:
        """Count the workers this process just placed per host; the session count lags them."""
        cutoff = time.monotonic() - _PENDING_PLACEMENT_S
        with self._placements_lock:
            self._placements = [(at, host) for at, host in self._placements if at >= cutoff]
            placed = [host for _, host in self._placements]
        counts: dict[str, int] = {}
        for host in placed:
            counts[host] = counts.get(host, 0) + 1
        return counts

    async def _restore_worker(
        self, project: Project, ticket: Ticket, worker: Conversation, involvement: str | None
    ) -> None:
        try:
            await self._unarchive(project, ticket, worker, involvement)
        except Exception:
            _logger.warning("Could not restore a ticket worker", exc_info=True)

    async def _start(
        self,
        project: Project,
        ticket: Ticket,
        role_id: str,
        *,
        review: bool = False,
        placement_override: tuple[str, str | None] | None = None,
        require_worktree: bool = False,
    ) -> str | None:
        """Start *ticket*'s worker, or reviewer with *review*; ``None`` when it isn't placed.

        :raises NoWorktreeForWorker: With *require_worktree*, when the worker would have no
            git worktree of its own where it starts.
        """
        from omnigent.factory.access import FactoryCaller
        from omnigent.factory.identity_sessions import (
            NoWorktreeForWorker,
            TicketWorker,
            start_identity_session,
        )
        from omnigent.omni_agents.scope import is_task
        from omnigent.server.auth import LEVEL_MANAGE

        request = _background_request(self._app)
        caller = FactoryCaller(project.user_id, project, LEVEL_MANAGE)
        # The back office files work and writes no code, so it gets no branch of its own.
        office = not review and identity_key(role_id) == BACK_OFFICE_IDENTITY_UUID
        if placement_override is not None:
            placement = placement_override
        else:
            harness = await asyncio.to_thread(_worker_harness, self._factory, project, role_id)
            placement = await asyncio.to_thread(
                _task_placement, self._app, self._factory, project, ticket, harness
            )
            if placement is None and _runs_on_owned_hosts(project):
                # Fail at once with the reason, not on a host that can't run the harness.
                # Sandbox projects and non-agent projects never place on the owner's hosts,
                # so they skip this.
                reason = await asyncio.to_thread(
                    _no_usable_host_reason, self._app, project, harness
                )
                if reason is not None:
                    _logger.info("Not starting a worker for %s: %s", ticket.id, reason)
                    await self._mark_unplaced(project, ticket.id, unplaced=True, reason=reason)
                    return None
        ceiling = await asyncio.to_thread(_asking_mode, self._factory, project, ticket)
        repository, folder, ask, comments, asked_at = None, None, False, [], None
        answered, answer = False, None
        if not review and not office and _runs_on_owned_hosts(project):
            comments, updates, asked_at, orchestrators = await asyncio.to_thread(
                self._repo_activity, project, ticket
            )
            answered = repository_ask_answered(
                ticket.labels, comments, asked_at, orchestrators, updates
            )
            repository, unusable = task_repository(ticket, comments, asked_at, orchestrators)
            if repository is None and answered:
                folder = replied_folder(comments, asked_at, orchestrators)
            if (
                repository is None
                and folder is None
                and (repository := agent_repository(project)) is not None
            ) or answered:
                # The agent's default, or the answer, stands in for a label that won't do.
                unusable = None
            # A new worker with no repo named starts in the agent's own folder, with no
            # question; a moved one keeps how it moves.
            ask = placement_override is None
            # Starting is due when nothing was asked yet, the last ask was answered, or a
            # repo is named now, as by a label fixed or a default saved since.
            if ask and not (asked_at is None or answered or repository is not None):
                # Asked already, and not answered yet: it keeps waiting.
                return None
            # The answer this start tries, so one that won't do isn't tried again.
            answer = (
                (asked_at, answered_at(comments, asked_at, orchestrators))
                if ask and answered
                else None
            )
            failed = self._failed_starts.get((project.id, ticket.id))
            if (
                failed is not None
                and failed[1] == _repository_spec(repository)
                and (answer is None or answer == failed[0])
            ):
                # Tried and failed with this repo, and no new answer since.
                return None
            if ask and unusable is not None:
                await asyncio.to_thread(
                    ask_for_repository, self._factory, project, ticket, unusable
                )
                return None
        try:
            started = await start_identity_session(
                request,
                self._factory,
                caller,
                role_id,
                trigger="ticket_review" if review else "ticket_assigned",
                ticket=TicketWorker(
                    ticket.id,
                    f"{'Review of ' if review else ''}T-{ticket.number}: {ticket.title}",
                    review=review,
                    # A reviewer reads the worker's branch; only a worker writes, on its own.
                    branch_name=None if review or office else ticket_branch_name(ticket.number),
                    chat_host_id=placement[0] if placement is not None else None,
                    chat_workspace=placement[1] if placement is not None else None,
                    permission_ceiling=ceiling,
                    require_worktree=require_worktree,
                    repository=repository,
                    needs_repository=ask and repository is not None,
                    folder=folder if ask else None,
                ),
            )
        except NoWorktreeForWorker as exc:
            if not ask:
                raise
            _logger.info("T-%s's worker waits for a repo: %s", ticket.number, exc.cause)
            if exc.host_unreachable:
                # A host that isn't connected is no reason to ask for another repo; the
                # start is tried again once it's back.
                return None
            self._failed_starts[(project.id, ticket.id)] = (
                answer,
                _repository_spec(repository),
            )
            if answer is not None:
                # One follow-up per answer that won't do, saying why; it's asked anew, so
                # the answer isn't tried again.
                await asyncio.to_thread(
                    ask_for_repository,
                    self._factory,
                    project,
                    ticket,
                    exc.cause,
                    follow_up=True,
                )
            elif asked_at is None:
                await asyncio.to_thread(
                    ask_for_repository, self._factory, project, ticket, exc.cause
                )
            return None
        self._failed_starts.pop((project.id, ticket.id), None)
        session_id = started["session_id"]
        # No repo or folder named: the agent's own folder is where this one works.
        own_folder = ask and repository is None and folder is None
        if ask and asked_at is not None:
            # Started from a reply: the question is answered, whoever answered it.
            await asyncio.to_thread(clear_repository_ask, self._factory, project, ticket.id)
        if placement_override is None and placement is not None:
            await self._note_placement(session_id, placement[0])
        # Before the link, which is what lets the ticket's activity, such as the review
        # turn, find the session: the kickoff comes first. Also when this start joined
        # one a timed-out attempt left unlinked: the stable id keeps it to one kickoff.
        shared_folder = False
        if review:
            kickoff = review_kickoff_text(ticket.number, ticket.title, ticket.priority)
        elif office:
            kickoff = back_office_kickoff_text(ticket.number, ticket.title, ticket.priority)
        else:
            standing_job = await asyncio.to_thread(
                filed_by_standing_job, self._factory, project, ticket
            )
            if standing_job:
                await self._make_opening_move(project, ticket)
            started_session = (
                await asyncio.to_thread(self._factory._sessions.get_conversation, session_id)
                if self._factory._sessions is not None
                else None
            )
            branch = started_session.git_branch if started_session is not None else None
            shared_folder = branch is None and started.get("shared_folder") is True
            kickoff = kickoff_text(
                ticket.number,
                ticket.title,
                branch,
                priority=ticket.priority,
                shared_folder=shared_folder,
                own_folder=own_folder,
                ships_prs=project_ships_prs(factory_settings(project.config)),
                # A category label is an edit that would ask, with no one there to answer.
                categories=(
                    await asyncio.to_thread(self._board_categories, project)
                    if not standing_job
                    and is_task(ticket)
                    and ticket_category(ticket.labels) is None
                    else None
                ),
                keep_stage=standing_job,
            )
        await self._deliver(project, session_id, kickoff, "start", ticket.id)
        await asyncio.to_thread(
            self._factory.tickets.link_session,
            project.id,
            ticket.id,
            session_id,
            involvement=_REVIEWING if review else _WORKING,
        )
        if shared_folder and not own_folder:
            await asyncio.to_thread(
                self._say_no_worktree,
                project,
                ticket,
                session_id,
                started.get("no_worktree_cause"),
            )
        self._refresh_agent_sessions(project)
        return session_id

    def _repo_activity(
        self, project: Project, ticket: Ticket
    ) -> tuple[list[TicketEvent], list[TicketEvent], int | None, frozenset[str]]:
        """*ticket*'s latest comments and edits, each newest first, where it last asked for
        a repo, and the sessions among their authors whose replies and clears answer it.

        None of any when they can't be read.
        """
        try:
            tickets = self._factory.tickets
            comments = tickets.list_events_of_kind(
                project.id, ticket.id, "comment", limit=100
            ).items
            asks = tickets.list_events_of_kind(project.id, ticket.id, "ask", limit=20).items
            asked_at = repository_asked_at(asks)
            # Back to the ask, so busy tasks keep the edit that cleared it.
            updates: list[TicketEvent] = []
            cursor = None
            for _ in range(_REPO_UPDATE_PAGES):
                page = tickets.list_events_of_kind(
                    project.id, ticket.id, "updated", after=cursor, limit=100
                )
                updates.extend(page.items)
                cursor = page.next_cursor
                if (
                    cursor is None
                    or asked_at is None
                    or (page.items and page.items[-1].position <= asked_at)
                ):
                    break
            else:
                # Edits past the cap may hold the real clear, so none is credited.
                updates = []
        except Exception:
            _logger.warning("Couldn't read T-%s's activity", ticket.number, exc_info=True)
            return [], [], None, frozenset()
        return (
            comments,
            updates,
            asked_at,
            answering_sessions(self._factory, project, [*comments, *updates]),
        )

    def _board_categories(self, project: Project) -> list[str]:
        """The categories on *project*'s recent tasks; none when they can't be read."""
        try:
            return board_categories(self._factory.tickets, project.id)
        except Exception:
            _logger.warning("Couldn't read the categories on %s", project.id, exc_info=True)
            return []

    def _say_no_worktree(
        self, project: Project, ticket: Ticket, session_id: str, cause: str | None = None
    ) -> None:
        """Comment on *ticket*, as its worker, that the worker has no worktree of its own,
        and the *cause* when the start knows it, so the board shows why without logs.

        Once per worker: a retried start that joins the same session doesn't say it again.
        """
        from omnigent.factory.access import agent_caller
        from omnigent.factory.tickets import comment_on_ticket

        try:
            said = self._factory.tickets.list_events_of_kind(
                project.id, ticket.id, "comment", limit=100
            ).items
            if any(
                event.actor.session_id == session_id
                and str(event.payload.get("text") or "").startswith(NO_WORKTREE_COMMENT)
                for event in said
            ):
                return
            caller = agent_caller(
                self._factory, project, session_id, None, credential_owner=project.user_id
            )
            text = NO_WORKTREE_COMMENT + (f" Why: {cause}." if cause else "")
            comment_on_ticket(self._factory, caller, ticket.id, text=text, audience="human")
        except Exception:
            _logger.warning(
                "Couldn't note T-%s's worker has no worktree", ticket.number, exc_info=True
            )

    def _refresh_agent_sessions(self, project: Project) -> None:
        """Bring a just-linked agent worker its task's person's preferences."""
        from omnigent.omni_agents import agent_block
        from omnigent.server.project_text_refresh import refresh_after_project_text_edit

        if agent_block(project.config) is not None:
            refresh_after_project_text_edit(self._app, project)

    async def _deliver(
        self, project: Project, session_id: str, text: str, key: str, ticket_id: str | None
    ) -> None:
        """Send *text* to the session; one no host could take is held and sent again."""
        if await self._send(project, session_id, text, key):
            if ticket_id is not None:
                await self._mark_unplaced(project, ticket_id, unplaced=False)
            return
        if self._stopped:
            return
        workspace = current_workspace_id()

        async def current() -> Conversation | None:
            """The session, while it and its task still want the turn."""
            if ticket_id is not None:
                ticket = await asyncio.to_thread(
                    self._factory.tickets.get_ticket, project.id, ticket_id
                )
                if ticket is None or _ended(project, ticket):
                    return None
            session = await asyncio.to_thread(
                self._factory._sessions.get_conversation,  # pyrefly: ignore[missing-attribute]  # a started session implies a store
                session_id,
            )
            return None if session is None or session.archived else session

        async def hold() -> None:
            for wait in KICKOFF_RETRY_SECONDS:
                await asyncio.sleep(wait)
                with background_scope(workspace):
                    if await current() is None:
                        return
                    if await self._send(project, session_id, text, key):
                        if ticket_id is not None:
                            await self._mark_unplaced(project, ticket_id, unplaced=False)
                        return
            _logger.warning("No host took %s's turn for %s", session_id, ticket_id)
            if ticket_id is None:
                return
            with background_scope(workspace):
                session = await current()
                if session is None:
                    return
                await self._mark_unplaced(project, ticket_id, unplaced=True)
            # Once the session is old enough to be replaced, a host that came online since
            # takes the task over.
            await asyncio.sleep(
                max(0.0, session.created_at + STRANDED_AFTER_SECONDS + 1 - time.time())
            )
            self._schedule(workspace, project.id, ticket_id)

        task = asyncio.get_running_loop().create_task(hold(), context=contextvars.Context())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, project: Project, session_id: str, text: str, key: str) -> bool:
        """Whether the turn was sent, or anything but a missing host kept it."""
        from omnigent.factory.notification_outcomes import no_host_retry
        from omnigent.planes.api import TurnDeliveryRequest

        stable_id = hashlib.sha256(f"ticket-worker:{session_id}:{key}".encode()).hexdigest()[:32]
        token = no_host_retry.set(False)
        try:
            accepted = await self._app.state.turn_delivery.deliver(
                session_id,
                TurnDeliveryRequest(
                    workspace_id=current_workspace_id(),
                    text=text,
                    user_id=project.user_id,
                    stable_id=stable_id,
                    automatic="ticket_update",
                    project_id=project.id,
                ),
            )
            return not (accepted is None and no_host_retry.get())
        finally:
            no_host_retry.reset(token)

    async def _mark_unplaced(
        self,
        project: Project,
        ticket_id: str,
        *,
        unplaced: bool,
        reason: str | None = None,
    ) -> None:
        """Flag the task Stuck because no host could take its turn, or clear that flag.

        *reason* is the plain flag text when the cause is more specific than no host at all, e.g.
        ``"No online host of yours has Codex set up. ..."``.
        """
        from omnigent.factory.sub_tasks import STUCK_LABEL
        from omnigent.factory.ticket_store import EventActor, TicketChange
        from omnigent.omni_agents.hand_offs import OWN_WORK_NO_HOST_REASON

        flag = reason or OWN_WORK_NO_HOST_REASON

        def ours(ticket: Ticket) -> bool:
            return any(
                label.get("key") == STUCK_LABEL and _is_placement_stuck_reason(label.get("value"))
                for label in ticket.labels
            )

        current = await asyncio.to_thread(self._factory.tickets.get_ticket, project.id, ticket_id)
        if current is None or ours(current) == unplaced:
            return

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            from omnigent.omni_agents.hand_offs import is_role_unstarted_reason

            # The no-host cause is the more useful one to show than a role not picking it up.
            flagged = any(
                label.get("key") == STUCK_LABEL
                and not is_role_unstarted_reason(str(label.get("value") or ""))
                for label in locked.labels
            )
            if (unplaced and flagged) or (not unplaced and not ours(locked)):
                # Another cause's flag is left as it is.
                return TicketChange()
            kept = [label for label in locked.labels if label.get("key") != STUCK_LABEL]
            return TicketChange(
                labels=[*kept, {"key": STUCK_LABEL, "value": flag}] if unplaced else kept,
                payload={
                    "text": f"Flagged Stuck: {flag}."
                    if unplaced
                    else "A host took the task, so it's no longer stuck.",
                    "system_actor": KICKOFF_ACTOR_NAME,
                },
            )

        written = await asyncio.to_thread(
            self._factory.tickets.edit_ticket,
            project.id,
            ticket_id,
            actor=EventActor(user_id=project.user_id),
            edit=edit,
        )
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _make_opening_move(self, project: Project, ticket: Ticket) -> None:
        """Move a standing job's task out of the initial stage for its worker, whose own move
        would wait on a prompt no one watches; only where the board has one stage to go to.
        """
        from omnigent.factory.system_actors import TASK_START_AGENT_ID
        from omnigent.factory.ticket_store import EventActor, TicketChange

        target = opening_stage(project)
        if target is None:
            return
        initial = project_stages(factory_settings(project.config)).initial.id

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if locked.stage_id != initial:
                return TicketChange()
            return TicketChange(
                stage_id=target.id,
                payload={
                    "text": f"Moved to {target.name} as its worker started.",
                    "system_actor": KICKOFF_ACTOR_NAME,
                },
            )

        try:
            written = await asyncio.to_thread(
                self._factory.tickets.edit_ticket,
                project.id,
                ticket.id,
                actor=EventActor(agent_id=TASK_START_AGENT_ID),
                edit=edit,
            )
        except Exception:
            # The worker still starts; its ticket just stays where it was.
            _logger.warning(
                "Couldn't move T-%s as its worker started", ticket.number, exc_info=True
            )
            return
        if written is not None and written[1]:
            self._factory.ticket_events_written(written[0], written[1])

    async def _archive(
        self,
        project: Project,
        ticket: Ticket,
        worker: Conversation,
        involvement: str | None,
        *,
        ended: str | None = None,
    ) -> None:
        archive = getattr(self._app.state, "session_archive", None)
        if archive is None or project.user_id is None:
            return
        # Marked first, so a reopen knows this archive was the ticket's doing.
        await asyncio.to_thread(
            self._factory.tickets.link_session,
            project.id,
            ticket.id,
            worker.id,
            involvement=ended or _ENDED_INVOLVEMENTS.get(involvement or "", _ENDED),
        )
        await archive(_background_request(self._app), project.user_id, worker.id)

    async def _unarchive(
        self, project: Project, ticket: Ticket, worker: Conversation, involvement: str | None
    ) -> None:
        unarchive = getattr(self._app.state, "session_unarchive", None)
        if unarchive is None:
            return
        await unarchive(_background_request(self._app), worker.id)
        await asyncio.to_thread(
            self._factory.tickets.link_session,
            project.id,
            ticket.id,
            worker.id,
            involvement=_REVIEWING if involvement == _REVIEW_ENDED else _WORKING,
        )
        self._refresh_agent_sessions(project)


def _drop_working_state(
    factory: FactoryRuntime, project: Project, ticket_id: str, role: str
) -> None:
    """Delete a role's checkpoint for a finished ticket, which no session will load again.

    Each checkpoint counts against the memory kind's document cap, which no TTL clears.
    """
    from omnigent.factory.beta.memory import ProjectMemory, working_state_path

    ProjectMemory(factory.beta, project.id).delete(working_state_path(role, ticket_id))


def _background_request(app: FastAPI) -> Any:
    """A bare request for calls that read only the app, as the in-process role plane makes."""
    from starlette.requests import Request

    return Request({"type": "http", "app": app, "headers": [], "query_string": b""})
