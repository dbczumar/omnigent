"""Which of a person's agents and tasks have a turn running right now.

The sidebar's agent rows and the Tasks list show a spinner from this. The sidebar's own
session feed only covers the chats it has loaded, so an agent's task workers and older
chats would read idle there. This reads the stored turn status, which whichever replica
runs a turn keeps, so any replica answers the same.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from omnigent.factory.ticket_card_status import _agent_state
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.server.omni_agents import OmniAgent
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)
#: The most running sessions one read considers; more than a person runs at once.
RUNNING_SESSIONS_MAX = 200
#: The most tickets one project's running workers are read for.
LINKED_TICKETS_MAX = 50


def _turn_running(session: Conversation, now: int) -> bool:
    """A turn in progress on a live runner: not a prompt waiting on a person, not a
    shell left over after the turn."""
    return _agent_state(session, now, background_counts=False) == "running"


def _works_on_tasks(session: Conversation) -> bool:
    """A team session or a task's worker, as opposed to a chat that asked for the task."""
    labels = session.labels or {}
    return bool(labels.get(PROJECT_IDENTITY_LABEL_KEY) or labels.get(TICKET_WORKER_LABEL_KEY))


def working(
    *,
    store: ConversationStore,
    factory: FactoryRuntime | None,
    agents: Iterable[OmniAgent],
    user_id: str | None,
    now: int,
) -> dict[str, Any]:
    """Which of *agents* have a turn running for the caller, and the tasks their workers run.

    An agent the caller owns or manages counts any of its running sessions. On one only
    shared with them, the owner's work isn't theirs to watch: only a worker on a task they
    asked for counts, and their own chats are in the sidebar's session feed already.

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
    workers: dict[str, list[str]] = {}
    for session in sessions.values():
        agent = by_project.get(session.project_id or "")
        if agent is None or not _turn_running(session, now):
            continue
        if _watches_all(agent):
            running_agents.add(agent.id)
        if _works_on_tasks(session):
            workers.setdefault(agent.project.id, []).append(session.id)
    tasks, busy = _running_tasks(factory, workers, by_project, user_id)
    # A worker on a task the caller watches makes its agent working for them too.
    running_agents.update(by_project[project_id].id for project_id in busy)
    return {"agents": sorted(running_agents), "tasks": tasks}


def _watches_all(agent: OmniAgent) -> bool:
    """The caller owns or manages *agent*, so all of its work is theirs to watch."""
    return agent.access in ("owner", "manager")


def _running_tasks(
    factory: FactoryRuntime | None,
    workers: Mapping[str, Sequence[str]],
    by_project: dict[str, OmniAgent],
    user_id: str | None,
) -> tuple[list[dict[str, str]], set[str]]:
    """The tickets each project's running *workers* are linked to, and the tasks those are
    milestones of, that the caller watches; and the projects whose workers run one."""
    found: set[tuple[str, str]] = set()
    busy: set[str] = set()
    if factory is None:
        return [], busy
    for project_id, session_ids in sorted(workers.items()):
        try:
            links, _ = factory.tickets.session_ticket_links(project_id, list(session_ids))
            ticket_ids = sorted({ticket for linked in links.values() for ticket in linked})
            for ticket_id in ticket_ids[:LINKED_TICKETS_MAX]:
                watched = _watched(factory, by_project, user_id, project_id, ticket_id)
                found.update(watched)
                if watched:
                    busy.add(project_id)
        except Exception:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
            _logger.warning("Couldn't read the tickets of %s's workers", project_id)
    tasks = [{"project_id": project, "ticket_id": ticket} for project, ticket in sorted(found)]
    return tasks, busy


def _watched(
    factory: FactoryRuntime,
    by_project: dict[str, OmniAgent],
    user_id: str | None,
    project_id: str,
    ticket_id: str,
) -> list[tuple[str, str]]:
    """The ticket a worker runs, and the task it's a milestone of, where the caller watches
    them: on an agent they own or manage, or a task they asked for."""

    def watches(project: str, ticket: str) -> bool:
        agent = by_project.get(project)
        if agent is not None and _watches_all(agent):
            return True
        if user_id is None:
            return False
        read = factory.tickets.get_ticket(project, ticket)
        return read is not None and read.requested_by == user_id

    keys = [(project_id, ticket_id)]
    family = factory.tickets.get_family(project_id, ticket_id)
    if family is not None and family.parent is not None:
        keys.append((family.parent.project_id, family.parent.ticket_id))
    return [key for key in keys if watches(*key)]
