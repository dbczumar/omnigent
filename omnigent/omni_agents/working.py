"""Which of a person's agents are working right now.

The sidebar's agent rows show a spinner from this. The sidebar's own session feed only
covers the chats it has loaded, so an agent's task work and older chats would read idle
there. An agent is busy while one of its tasks spins, read from the same list the Tasks
page reads, so the two can't disagree.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.ticket_card_status import _agent_state

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.server.omni_agents import OmniAgent
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)
#: The most running sessions one read considers; more than a person runs at once.
RUNNING_SESSIONS_MAX = 200
#: A board's busy answer is shared by a person's open tabs for this long, so each poll
#: doesn't scan the board again.
#: Set to 0 by the end-to-end harness, which reads each answer as the server settles it.
BUSY_CACHE_SECONDS = float(os.environ.get("OMNIGENT_BUSY_CACHE_SECONDS", "10"))
#: Most (board, caller) answers held at once; the ones stale for longest go first.
BUSY_CACHE_MAX = 512

_busy_lock = threading.Lock()
#: Each (board, caller)'s busy answer, with the monotonic time it goes stale.
_busy: dict[tuple[str, str | None], tuple[float, bool]] = {}
#: Counts every :func:`forget_board_busy`, on any board. A scan that began under an earlier
#: count doesn't write its answer back over a forget. One process-wide count, not one per
#: board, so it stays a single integer however many boards there are, and a missing entry
#: can never match an earlier count.
_forgets = 0


def clear_busy_cache() -> None:
    """Forget every shared answer, so the next read scans the boards again."""
    with _busy_lock:
        _busy.clear()


def forget_board_busy(project_id: str) -> None:
    """Forget the shared answers for one board, so its next read scans it again."""
    global _forgets
    with _busy_lock:
        _forgets += 1
        for key in [key for key in _busy if key[0] == project_id]:
            del _busy[key]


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
    """Which of *agents* are working for the caller.

    An agent the caller owns or manages counts any of its running sessions, and any of its
    tasks that spin. On one only shared with them, the owner's work isn't theirs to watch:
    only a task they asked for counts, and their own chats are in the sidebar's session feed.

    :returns: ``{"agents": [agent id, ...]}``.
    """
    by_project = {agent.project.id: agent for agent in agents}
    try:
        ids = store.list_running_session_ids(list(by_project), limit=RUNNING_SESSIONS_MAX)
        sessions = store.get_conversations(ids) if ids else {}
    except Exception:  # A spinner is never worth failing the page.
        _logger.warning("Couldn't read which agents are working", exc_info=True)
        return {"agents": []}
    running_agents: set[str] = set()
    for session in sessions.values():
        agent = by_project.get(session.project_id or "")
        if agent is None or not _turn_running(session, now):
            continue
        if _watches_all(agent):
            running_agents.add(agent.id)
    for agent in by_project.values():
        if agent.id not in running_agents and _board_busy(factory, agent, user_id):
            running_agents.add(agent.id)
    return {"agents": sorted(running_agents)}


def _watches_all(agent: OmniAgent) -> bool:
    """The caller owns or manages *agent*, so all of its work is theirs to watch."""
    return agent.access in ("owner", "manager")


def _board_busy(factory: FactoryRuntime | None, agent: OmniAgent, user_id: str | None) -> bool:
    """Whether one of the caller's watched tasks on *agent*'s own board spins.

    Each board is read on its own, so one board that fails leaves the others' spinners
    right. A failure is logged by its type only, never with the task text it came from.
    """
    if factory is None:
        return False
    key = (agent.project.id, user_id)
    current = time.monotonic()
    with _busy_lock:
        cached = _busy.get(key)
        forgets = _forgets
    if cached is not None and cached[0] > current:
        return cached[1]
    try:
        rows = list_tasks(
            factory,
            user_id,
            project_id=agent.project.id,
            agent_filter="all",
            done_days=0,
            own_board=True,
        )["data"]
    except Exception as exc:  # noqa: BLE001 -- one board's read must not blank the others.
        _logger.warning("Couldn't read which tasks are in hand (%s)", type(exc).__name__)
        return False
    # The board's own tasks only: a child agent's rows listed here via this board are that
    # child's to show in its own row.
    busy = any(
        row["project_id"] == agent.project.id
        and row["spinning"]
        and (_watches_all(agent) or row["mine"])
        for row in rows
    )
    with _busy_lock:
        # The board changed while this scan ran, so its answer may predate the change.
        if _forgets != forgets:
            return busy
        for stale in [k for k, (until, _) in _busy.items() if until <= current]:
            del _busy[stale]
        _busy[key] = (current + BUSY_CACHE_SECONDS, busy)
        while len(_busy) > BUSY_CACHE_MAX:
            del _busy[next(iter(_busy))]
    return busy
