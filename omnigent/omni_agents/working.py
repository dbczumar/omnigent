"""Which of a person's agents and tasks are working right now.

The sidebar's agent rows and the Tasks list show a spinner from this. The sidebar's own
session feed only covers the chats it has loaded, so an agent's task work and older chats
would read idle there. A task spins by the rule in ``omnigent.factory.task_spin``, the same
one the Tasks list reads, so the two can't disagree.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from omnigent.factory.asks import needs_human
from omnigent.factory.global_tasks import TASKS_READ_MAX, staffed_tickets
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.sub_tasks import STUCK_LABEL, SubTask, sub_task_progress
from omnigent.factory.task_approvals import pending_approvals
from omnigent.factory.task_spin import (
    assigned_to_agent,
    quiet_too_long,
    spins,
    started_now,
)
from omnigent.factory.ticket_card_status import _agent_state
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.hand_off_link import asking_of, linked_receiver
from omnigent.omni_agents.hand_offs import hand_off_view

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.factory.ticket_store import Ticket, TicketFamily
    from omnigent.server.omni_agents import OmniAgent
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)
#: The most running sessions one read considers; more than a person runs at once.
RUNNING_SESSIONS_MAX = 200


def _turn_running(session: Conversation, now: int) -> bool:
    """A turn in progress on a live runner: not a prompt waiting on a person, not a
    shell left over after the turn."""
    return _agent_state(session, now, background_counts=False) == "running"


def working(
    *,
    store: ConversationStore,
    factory: FactoryRuntime | None,
    agents: Iterable[OmniAgent],
    user_id: str | None,
    now: int,
) -> dict[str, Any]:
    """Which of *agents* are working for the caller, and the tasks that spin for them.

    An agent the caller owns or manages counts any of its running sessions, and any of its
    tasks that spin. On one only shared with them, the owner's work isn't theirs to watch:
    only a task they asked for counts, and their own chats are in the sidebar's session feed.

    :returns: ``{"agents": [agent id, ...], "tasks": [{"project_id", "ticket_id"}, ...]}``.
    """
    by_project = {agent.project.id: agent for agent in agents}
    try:
        ids = store.list_running_session_ids(list(by_project), limit=RUNNING_SESSIONS_MAX)
        sessions = store.get_conversations(ids) if ids else {}
    except Exception:  # A spinner is never worth failing the page.
        _logger.warning("Couldn't read which agents are working", exc_info=True)
        return {"agents": [], "tasks": []}
    running_agents: set[str] = set()
    for session in sessions.values():
        agent = by_project.get(session.project_id or "")
        if agent is None or not _turn_running(session, now):
            continue
        if _watches_all(agent):
            running_agents.add(agent.id)
    tasks, busy = _spinning_tasks(factory, by_project, user_id, now)
    running_agents.update(by_project[project_id].id for project_id in busy)
    return {"agents": sorted(running_agents), "tasks": tasks}


def _watches_all(agent: OmniAgent) -> bool:
    """The caller owns or manages *agent*, so all of its work is theirs to watch."""
    return agent.access in ("owner", "manager")


def _stuck_label(labels: Iterable[Mapping[str, Any]]) -> bool:
    return any(label.get("key") == STUCK_LABEL and label.get("value") for label in labels)


def _sub_task_spins(sub: SubTask, visible: set[str], now: int) -> bool:
    """Whether a sub-task spins, by the rule as the Tasks list reads an unlisted one."""
    ticket, project = sub.ticket, sub.project
    if ticket is None or project is None or project.id not in visible:
        return False
    done = sub.stage is not None and sub.stage.is_complete
    return spins(
        open_=not done,
        started=not sub.first_stage,
        assigned=assigned_to_agent(ticket.labels, agent_block(project.config) is not None),
        waiting=sub.ask is not None or needs_human(ticket.labels) is not None,
        stuck=_stuck_label(ticket.labels) or quiet_too_long(ticket.updated_at, now),
    )


def _spinning_tasks(
    factory: FactoryRuntime | None,
    by_project: dict[str, OmniAgent],
    user_id: str | None,
    now: int,
) -> tuple[list[dict[str, str]], set[str]]:
    """The watched tasks that spin on the agents' boards, and the boards they're on.

    A task spins for the same reasons the Tasks list gives, read from its board's tickets:
    its sub-tasks on other boards count too, so a parent spins while one of them does.
    """
    if factory is None or not by_project:
        return [], set()
    try:
        recent = factory.tickets.list_recent_families_across(
            list(by_project), limit=TASKS_READ_MAX
        )
        stages = {
            project_id: project_stages(factory_settings(agent.project.config))
            for project_id, agent in by_project.items()
        }
        open_tickets: dict[str, list[tuple[Ticket, TicketFamily]]] = {}
        for ticket, family in recent:
            stage = stages[ticket.project_id].get(ticket.stage_id)
            if ticket.project_id in stages and not (stage is not None and stage.is_complete):
                open_tickets.setdefault(ticket.project_id, []).append((ticket, family))
        return _spins_on_boards(factory, by_project, open_tickets, stages, user_id, now)
    except Exception:
        _logger.warning("Couldn't read which tasks are in hand", exc_info=True)
        return [], set()


def _spins_on_boards(
    factory: FactoryRuntime,
    by_project: dict[str, OmniAgent],
    open_tickets: dict[str, list[tuple[Ticket, TicketFamily]]],
    stages: dict[str, Any],
    user_id: str | None,
    now: int,
) -> tuple[list[dict[str, str]], set[str]]:
    store = factory.conversation_store
    keys: set[tuple[str, str]] = set()
    sub_tasks: dict[tuple[str, str], list[SubTask]] = {}
    progress_states: dict[tuple[str, str], str | None] = {}
    hand_offs: dict[tuple[str, str], dict[str, Any] | None] = {}
    tickets: dict[tuple[str, str], Ticket] = {}
    started_rows: dict[tuple[str, str], bool] = {}
    for project_id, pairs in open_tickets.items():
        agent = by_project[project_id]
        listed = [ticket for ticket, _family in pairs]
        families = {ticket.id: family for ticket, family in pairs}
        found, rows = sub_task_progress(factory, agent.project, listed, families, {})
        staffed = staffed_tickets(factory, listed, stages)
        for ticket in listed:
            key = (project_id, ticket.id)
            tickets[key] = ticket
            progress = found.get(ticket.id)
            progress_states[key] = progress.state if progress is not None else None
            sub_tasks[key] = rows.get(ticket.id, [])
            hand_off = None
            if any(label.get("key") == HANDED_OFF_LABEL for label in ticket.labels):
                receiver = linked_receiver(factory, ticket)
                asking = asking_of(factory, receiver) if receiver is not None else None
                hand_off = hand_off_view(ticket, store, now, receiver=receiver, asking=asking)
            hand_offs[key] = hand_off
            initial = stages[project_id].initial.id
            started_rows[key] = (
                ticket.stage_id != initial
                or key in staffed
                or progress is not None
                or bool(hand_off and hand_off["started"])
            )
            keys.add(key)
    # A prompt a worker is stopped on waits on a person, whoever's the task is.
    approvals = pending_approvals(
        factory,
        user_id,
        [tickets[key] for key in keys],
        theirs={key: by_project[key[0]].project for key in keys},
    )
    visible = set(by_project)
    sub_projects = sorted(
        {sub.project.id for subs in sub_tasks.values() for sub in subs if sub.project is not None}
        - visible
    )
    if sub_projects:
        visible.update(factory.visible_projects(user_id, sub_projects))
    found_tasks: set[tuple[str, str]] = set()
    busy: set[str] = set()
    for key in sorted(keys):
        project_id = key[0]
        ticket = tickets[key]
        hand_off = hand_offs[key]
        state = progress_states[key]
        own = spins(
            open_=True,
            started=started_now(started_rows[key], hand_off),
            assigned=True,
            waiting=bool(
                needs_human(ticket.labels) is not None
                or (hand_off is not None and hand_off["asking"] is not None)
                or state == "waiting"
                or key in approvals
            ),
            stuck=bool(
                _stuck_label(ticket.labels)
                or quiet_too_long(ticket.updated_at, now)
                or (hand_off is not None and hand_off["stalled"])
                or state == "stuck"
            ),
        )
        via_sub_task = any(_sub_task_spins(sub, visible, now) for sub in sub_tasks[key])
        if not (own or via_sub_task):
            continue
        agent = by_project[project_id]
        # Each agent's own task, or one it asked for, counts for the one who asked.
        if _watches_all(agent) or (user_id is not None and ticket.requested_by == user_id):
            found_tasks.add(key)
            busy.add(project_id)
    tasks = [
        {"project_id": project, "ticket_id": ticket} for project, ticket in sorted(found_tasks)
    ]
    return tasks, busy
