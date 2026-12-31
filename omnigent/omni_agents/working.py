"""Which of a person's agents are working right now, and which wait on them.

The sidebar's agent rows show a spinner from this. The sidebar's own session feed only
covers the chats it has loaded, so an agent's task work and older chats would read idle
there. An agent is busy while one of its tasks spins, and waits on the person while one of
its tasks needs them, both read from the same list the Tasks page reads, so the two can't
disagree.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

from omnigent.factory.assignees import Roles, project_roles_many
from omnigent.factory.global_tasks import BoardsPrefetch, ListPhases, list_tasks, prefetch_boards
from omnigent.factory.ticket_card_status import _agent_state

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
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


class _BoardRead(NamedTuple):
    """What one board's tasks say about its agent, for one caller."""

    busy: bool
    #: Numbers of the board's own tasks that wait on the caller, oldest first.
    needs_you: tuple[int, ...]
    #: Where each of those waits: the ticket whose question it is, as ``project:ticket``.
    #: A task waiting through its sub-task names the sub-task, which a child agent's row
    #: may list too, so a group's rows count each question once.
    asks: tuple[str, ...]


_IDLE = _BoardRead(busy=False, needs_you=(), asks=())

_busy_lock = threading.Lock()
#: Each (board, caller)'s answer, with the monotonic time it goes stale.
_busy: dict[tuple[str, str | None], tuple[float, _BoardRead]] = {}
#: After a board changes, its shared answers live at most this much longer, so a busy
#: board's burst of changes costs one scan per window instead of one per poll.
FORGET_GRACE_SECONDS = 2.0
#: When each board last changed (monotonic), for the scans that overlap a change.
_changed_at: dict[str, float] = {}
#: When each board last had a task filed (monotonic). A scan that overlaps a filing shares
#: nothing, so the new task spins on the next poll.
_filed_at: dict[str, float] = {}
#: How long a change is remembered: longer than any scan it could overlap.
CHANGE_MEMORY_SECONDS = 120.0


class _Scan:
    """A board scan under way: its answer, once ``done`` is set."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.read: _BoardRead | None = None
        self.started = time.monotonic()


#: The scan under way for each (board, caller); a read that misses the cache while one
#: runs waits for it, so a burst of polls holds one worker thread on the board, not one each.
_scans: dict[tuple[str, str | None], _Scan] = {}
#: Longest a read waits on another's scan before scanning itself.
SCAN_WAIT_SECONDS = 30.0


def clear_busy_cache() -> None:
    """Forget every shared answer, so the next read scans the boards again."""
    with _busy_lock:
        _busy.clear()
        _changed_at.clear()
        _filed_at.clear()


def forget_board_busy(project_id: str, filed: bool = False) -> None:
    """Let one board's shared answers go stale within :data:`FORGET_GRACE_SECONDS`.

    :param filed: The change filed a task, so drop them now: the new task must spin on the
        next poll, and filings are rare enough that skipping the grace costs little.
    """
    current = time.monotonic()
    with _busy_lock:
        _changed_at[project_id] = current
        if filed:
            _filed_at[project_id] = current
        forgotten = current - CHANGE_MEMORY_SECONDS
        for changes in (_changed_at, _filed_at):
            for stale in [pid for pid, at in changes.items() if at < forgotten]:
                del changes[stale]
        for key in [key for key in _busy if key[0] == project_id]:
            until, read = _busy[key]
            if filed:
                del _busy[key]
            else:
                _busy[key] = (min(until, current + FORGET_GRACE_SECONDS), read)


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
    phases: ListPhases | None = None,
) -> dict[str, Any]:
    """Which of *agents* are working for the caller.

    An agent the caller owns or manages counts any of its running sessions, and any of its
    tasks that spin. On one only shared with them, the owner's work isn't theirs to watch:
    only a task they asked for counts, and their own chats are in the sidebar's session feed.

    An agent waits on the caller while one of its own board's tasks has a question only
    they can answer, or a stall asks them about it.

    *phases* collects how long each step took, the boards' list steps summed over the boards.

    :returns: ``{"agents": [agent id, ...], "needs_you": {agent id: [task number, ...]},
        "needs_you_asks": {agent id: [ask key, ...]}}``, the numbers oldest first.
    """
    phases = phases or ListPhases()
    by_project = {agent.project.id: agent for agent in agents}
    shared = (
        _SharedReads(factory, user_id, list(by_project.values())) if factory is not None else None
    )
    if shared is not None:
        # The boards this poll scans itself read their tickets, links and workers once together.
        shared.read_boards(_unscanned(by_project.values(), user_id))
    phases.mark("boards")
    running_agents: set[str] = set()
    try:
        ids = store.list_running_session_ids(list(by_project), limit=RUNNING_SESSIONS_MAX)
        sessions = store.get_conversations(ids) if ids else {}
    except Exception:  # A spinner is never worth failing the page.
        _logger.warning("Couldn't read which agents are working", exc_info=True)
        sessions = {}
    for session in sessions.values():
        agent = by_project.get(session.project_id or "")
        if agent is None or not _turn_running(session, now):
            continue
        if _watches_all(agent):
            running_agents.add(agent.id)
    phases.mark("running")
    needs_you: dict[str, list[int]] = {}
    asks: dict[str, list[str]] = {}
    for agent in by_project.values():
        # Read even when the agent already runs: a running agent can still wait on you.
        read = _board_read(factory, agent, user_id, shared, phases)
        phases.mark("scans")
        if read.busy:
            running_agents.add(agent.id)
        if read.needs_you:
            needs_you[agent.id] = list(read.needs_you)
            asks[agent.id] = list(read.asks)
    return {"agents": sorted(running_agents), "needs_you": needs_you, "needs_you_asks": asks}


def _unscanned(agents: Iterable[OmniAgent], user_id: str | None) -> list[OmniAgent]:
    """The agents whose board this poll will scan itself: not answered by the cache, and not
    being scanned by another poll."""
    current = time.monotonic()
    with _busy_lock:
        found = []
        for agent in agents:
            key = (agent.project.id, user_id)
            cached = _busy.get(key)
            if (cached is None or cached[0] <= current) and key not in _scans:
                found.append(agent)
        return found


class _SharedReads:
    """What every board scan of one request reads alike: the boards the caller can see, the
    roles of the agents' boards, and the boards' tickets. The first two are read by the first
    scan that misses the cache, so a request that hits the cache reads neither."""

    def __init__(
        self, factory: FactoryRuntime, user_id: str | None, agents: list[OmniAgent]
    ) -> None:
        self._factory = factory
        self._user_id = user_id
        self._agents = agents
        self._read = False
        self._visible: list[tuple[Project, int]] | None = None
        self._roles: dict[str, Roles] | None = None
        self.boards: BoardsPrefetch | None = None

    def read_boards(self, agents: list[OmniAgent]) -> None:
        """Read the tickets, links and workers of *agents*' boards together, for their scans."""
        if not agents:
            return
        # The boards' prompts are read with them when the lists' visible boards are known.
        visible, roles = self.get()
        try:
            self.boards = prefetch_boards(
                self._factory, self._user_id, [agent.project for agent in agents], visible, roles
            )
        except Exception as exc:  # noqa: BLE001 -- each scan reads for itself instead.
            _logger.warning("Couldn't read the agents' boards together (%s)", type(exc).__name__)

    def get(self) -> tuple[list[tuple[Project, int]] | None, dict[str, Roles] | None]:
        """The visible boards and roles, or ``None`` for each that failed to read, so the
        scan reads it for itself and its own failure is handled there."""
        if not self._read:
            self._read = True
            try:
                self._visible = self._factory.task_projects(self._user_id)
            except Exception as exc:  # noqa: BLE001 -- each scan reports its own failure to read.
                _logger.warning(
                    "Couldn't read the boards a person can see (%s)", type(exc).__name__
                )
            try:
                self._roles = project_roles_many(
                    self._factory.identities, [agent.project for agent in self._agents]
                )
            except Exception as exc:  # noqa: BLE001 -- each scan reports its own failure to read.
                _logger.warning("Couldn't read the agents' roles (%s)", type(exc).__name__)
        return self._visible, self._roles


def _watches_all(agent: OmniAgent) -> bool:
    """The caller owns or manages *agent*, so all of its work is theirs to watch."""
    return agent.access in ("owner", "manager")


def _ask_keys(row: dict[str, Any]) -> list[str]:
    """The tickets whose questions make *row* wait on the caller."""
    if not row.get("ask_needs_you"):
        subs = [sub for sub in row.get("sub_tasks") or () if sub.get("needs_you")]
        if subs:
            return [key for sub in subs for key in _ask_keys(sub)]
    return [f"{row['project_id']}:{row['id']}"]


def _board_read(
    factory: FactoryRuntime | None,
    agent: OmniAgent,
    user_id: str | None,
    shared: _SharedReads | None = None,
    phases: ListPhases | None = None,
) -> _BoardRead:
    """Whether one of the caller's watched tasks on *agent*'s own board spins, and which of
    its tasks wait on the caller.

    Each board is read on its own, so one board that fails leaves the others' spinners
    right. A failure is logged by its type only, never with the task text it came from.
    """
    if factory is None:
        return _IDLE
    key = (agent.project.id, user_id)
    deadline = time.monotonic() + SCAN_WAIT_SECONDS
    while True:
        with _busy_lock:
            cached = _busy.get(key)
            if cached is not None and cached[0] > time.monotonic():
                return cached[1]
            running = _scans.get(key)
            if running is None:
                mine = _scans[key] = _Scan()
                break
        # Another poll is scanning this board: take its answer rather than scanning too,
        # however long the scan runs, since a slow scan is when a second one costs most.
        if running.done.wait(max(0.0, deadline - time.monotonic())):
            with _busy_lock:
                filed = _filed_at.get(key[0])
            # A task filed while that scan ran must spin now, so its answer won't do.
            if running.read is not None and (filed is None or filed < running.started):
                return running.read
            continue
        return _scan_board(factory, agent, user_id, key, shared, phases)
    try:
        mine.read = _scan_board(factory, agent, user_id, key, shared, phases)
        return mine.read
    finally:
        with _busy_lock:
            if _scans.get(key) is mine:
                del _scans[key]
        mine.done.set()


def _scan_board(
    factory: FactoryRuntime,
    agent: OmniAgent,
    user_id: str | None,
    key: tuple[str, str | None],
    shared: _SharedReads | None = None,
    phases: ListPhases | None = None,
) -> _BoardRead:
    """Scan *agent*'s board for the caller and share the answer while it's fresh."""
    if shared is None:
        shared = _SharedReads(factory, user_id, [agent])
    current = time.monotonic()
    visible, roles = shared.get()
    try:
        listed = list_tasks(
            factory,
            user_id,
            project_id=agent.project.id,
            agent_filter="all",
            done_days=0,
            own_board=True,
            visible=visible,
            known_roles=roles,
            prefetch=shared.boards,
            phases=phases,
        )
    except Exception as exc:  # noqa: BLE001 -- one board's read must not blank the others.
        _logger.warning("Couldn't read which tasks are in hand (%s)", type(exc).__name__)
        return _IDLE
    # The board's own tasks only: a child agent's rows listed here via this board are that
    # child's to show in its own row.
    rows = [row for row in listed["data"] if row["project_id"] == agent.project.id]
    busy = any(row["spinning"] and (_watches_all(agent) or row["mine"]) for row in rows)
    asked = {
        ref["ticket_id"]
        for ask in listed.get("recovery_asks") or ()
        for ref in ask.get("ticket_ids") or ()
        if ref.get("project_id") == agent.project.id
    }
    waiting = sorted(
        (
            row
            for row in rows
            if row.get("state") != "done" and (row.get("needs_you") or row["id"] in asked)
        ),
        key=lambda row: (row["created_at"], row["number"]),
    )
    read = _BoardRead(
        busy=busy,
        needs_you=tuple(row["number"] for row in waiting),
        asks=tuple(dict.fromkeys(key for row in waiting for key in _ask_keys(row))),
    )
    with _busy_lock:
        ended = time.monotonic()
        # Fresh from when the answer arrived, so a slow scan still leaves one to share.
        until = ended + BUSY_CACHE_SECONDS
        changed = _changed_at.get(key[0])
        # The board changed while this scan ran, so its answer may predate the change.
        if changed is not None and changed >= current:
            until = min(until, changed + FORGET_GRACE_SECONDS)
        filed = _filed_at.get(key[0])
        if filed is not None and filed >= current:
            until = min(until, filed)
        for stale in [k for k, (expiry, _) in _busy.items() if expiry <= ended]:
            del _busy[stale]
        _busy[key] = (until, read)
        while len(_busy) > BUSY_CACHE_MAX:
            del _busy[next(iter(_busy))]
    return read
