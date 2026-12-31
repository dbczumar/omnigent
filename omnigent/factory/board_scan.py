"""Rotate through active boards and remind the router about stalled or untriaged work."""

from __future__ import annotations

import asyncio
import functools
import itertools
import json
import logging
import math
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import httpx
from cachetools import LRUCache
from sqlalchemy.exc import SQLAlchemyError

from omnigent.build_commit import running_build_commit
from omnigent.db.db_models import DEFAULT_WORKSPACE_ID, workspace_scope
from omnigent.db.envelope import EnvelopeCipherUnavailableError, EnvelopeDecodeError
from omnigent.debug_logging import debug_event
from omnigent.entities import Conversation, Project
from omnigent.factory.asks import Ask, is_merge_ask_for
from omnigent.factory.assignees import Roles, project_roles
from omnigent.factory.background import (
    OwnedProjects,
    ResolveProjects,
    background_scope,
    project_owner_scope,
)
from omnigent.factory.priority import PRIORITY_URGENT, URGENT_STALL_MINUTES
from omnigent.factory.project_settings import factory_enabled, factory_settings
from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange
from omnigent.factory.stages import Stages, project_stages
from omnigent.factory.stall import (
    NEEDS_HUMAN_LABEL,
    WAITING_LABEL,
    BranchWait,
    DeployWait,
    agent_label,
    assignee_person,
    assignee_role,
    check_wait_value,
    genuine_activity,
    held_for_go,
    needs_link,
    parse_wait,
    positive_minutes,
    stall_rules,
    stall_watched,
    system_event,
    untimed_wait_watched,
    wait_branch,
    without_holds,
)
from omnigent.factory.ticket_outputs import linked_pull_requests
from omnigent.factory.ticket_store import EventActor, PendingNotification, ScanEvent, Ticket
from omnigent.factory.waits import release_branch_waits, release_deploy_waits, release_waits
from omnigent.planes.api import TurnDeliveryRequest
from omnigent.server import github_pr_status
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

_logger = logging.getLogger(__name__)


def _saved_rotation(state: Mapping[str, Any]) -> tuple[int, str] | None:
    """The board key the saved rotation stopped after; a missing or unreadable one starts over."""
    after = state.get("after")
    if (
        isinstance(after, list)
        and len(after) == 2
        and isinstance(after[0], int)
        and not isinstance(after[0], bool)
        and isinstance(after[1], str)
        and after[1]
    ):
        return after[0], after[1]
    return None


class _CatchUp:
    """Whether a server's rotation has gone round once since it started."""

    _UNSET: Any = object()

    def __init__(self) -> None:
        self._start: Any = self._UNSET
        self._last: Any = self._UNSET
        self._wrapped = False
        self.done = False

    def running(self, after: tuple[int, str] | None) -> bool:
        """Whether the rotation, about to resume after *after*, is still catching up."""
        if self._start is self._UNSET:
            self._start = after
        elif after != self._last:
            # Adopted from another lease holder; a cursor behind this server's last one means
            # that holder reached the end.
            behind = after is None or (self._last is not None and after < self._last)
            self._passed(after, wrapped=behind)
        return not self.done

    def advanced(self, after: tuple[int, str] | None, *, wrapped: bool) -> None:
        """Note that the rotation stopped after *after*, having reached the end if *wrapped*."""
        self._last = after
        self._passed(after, wrapped=wrapped)

    def _passed(self, after: tuple[int, str] | None, *, wrapped: bool) -> None:
        if wrapped:
            # Back at the start, or round twice: a handoff moved the rotation past the start.
            self.done = self.done or self._start is None or self._wrapped
            self._wrapped = True
        if self._wrapped and after is not None and self._start is not None:
            self.done = self.done or after >= self._start


SCAN_SECONDS = 60
REMINDERS_PER_PASS = 10
SCAN_LEASE = "factory-board-stall-scan"
#: Active boards one tick scans in full.
ACTIVE_BOARDS_PER_TICK = 4
#: Board keys one tick reads. A board whose factory is off costs a few reads but doesn't
#: take an active board's slot, so the rotation reaches boards behind many.
BOARD_KEYS_PER_TICK = 24
#: Boards a tick scans out of turn because a timed wait the scan already read is due.
DUE_BOARDS_PER_TICK = 4
#: Boards a tick rechecks out of turn for a branch wait, so a push ends it within a tick.
BRANCH_BOARDS_PER_TICK = 16
#: The rotation's rate from a server's start until it has gone round once. Only the
#: rotation notes waits set before the start, for the due and branch-wait passes, so a
#: restart would otherwise leave them a whole rotation late.
CATCH_UP_BOARDS_PER_TICK = 16
CATCH_UP_KEYS_PER_TICK = 96
SYSTEM_ACTOR = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:board-stall-scanner").hex
#: The most linked pull requests whose state one tick reads per project.
MERGE_CHECKS_PER_TICK = 10
#: How long before the scan reads the same pull request's state again.
MERGE_REREAD_SECONDS = 300.0
#: How long one tick waits for GitHub before moving on.
MERGE_READ_DEADLINE_S = 10.0
#: Only merges this recent wake a role, so old merges don't wake every active ticket.
MERGED_RECENT_SECONDS = 24 * 3600
SYSTEM_MESSAGE_PREFIX = (
    "Automatic board check: the board stall scanner wrote this message. "
    "The project owner did not write this message.\n"
)
UNTIMED_WAIT_NOTE = (
    'The "waiting" label has no ISO time with a zone. Replace it with a label that starts with '
    "an ISO time with a zone, then the note, so the scanner can remind you when it is due."
)


def _refused_wait(labels: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a ``waiting`` label holds free text that no wait form accepts."""
    raw = next((label.get("value", "") for label in labels if label["key"] == "waiting"), None)
    if raw is None:
        return False
    try:
        check_wait_value(raw)
    except ValueError:
        return True
    return False


def reminder_id(
    workspace: int, project: str, ticket: str, generation: str, *, kind: str = "stall"
) -> str:
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"board-{kind}-v1:{workspace}:{project}:{ticket}:{generation}"
    ).hex


def _log_merged(project_id: str, ticket_id: str, url: str, merged_at: object) -> None:
    """Log a merge once, when its reminder's fixed id first saves, keyed like KPIs' PRs."""
    try:
        # Imported here so loading the server doesn't load the beta package.
        from omnigent.factory.beta.pr_metrics import pr_key

        key = pr_key(url)
    except (ImportError, ValueError) as exc:
        # Telemetry never stops the scan's remaining reminders; the error type keeps the URL out.
        _logger.warning(
            "Board scan couldn't key a merged PR for telemetry: %s", type(exc).__name__
        )
        return
    _logger.info(
        "Factory ticket PR merged",
        extra=debug_event(
            "factory_pr_merged",
            project_id=project_id,
            ticket_id=ticket_id,
            pr_key=key,
            merged_at=merged_at,
        ),
    )


async def _public_credential(_user_id: str | None) -> tuple[str, str | None]:
    return github_pr_status.PUBLIC_SCOPE, None


def _label_snapshot(event: ScanEvent) -> list[Any] | None:
    payload = event.payload or {}
    changes = payload.get("changes", {})
    labels = (
        payload.get("labels")
        if event.kind == "created"
        else (changes.get("labels") if isinstance(changes, dict) else None)
    )
    return labels if isinstance(labels, list) else None


def wait_origin(events: list[ScanEvent], raw: str) -> ScanEvent | None:
    """Identify a proven transition into this wait within the bounded activity window."""
    if any(event.payload_unreadable for event in events):
        return None
    # Without the earlier label snapshot in these twenty events, use the router fallback.
    known = False
    previous = None
    origin = None
    for event in reversed(events):
        labels = _label_snapshot(event)
        if not isinstance(labels, list):
            continue
        current = next(
            (
                label.get("value", "")
                for label in labels
                if isinstance(label, dict) and label.get("key") == "waiting"
            ),
            None,
        )
        if current == raw and (event.kind == "created" or (known and previous != raw)):
            origin = event
        elif current != raw:
            origin = None
        previous, known = current, True
    return origin


def seconds_or_off(value: object, default: float) -> float | None:
    """*value* as a positive number of seconds, ``None`` (off) when negative, else *default*.

    A deployment turns a loop off with a finite negative value. Zero, NaN, infinities and
    non-numbers keep *default*, so an unset or malformed hook never stops the loop.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    seconds = float(value)
    if not math.isfinite(seconds) or seconds == 0:
        return default
    return None if seconds < 0 else seconds


class BoardScanDelivery(Protocol):
    """Resolve only live sessions belonging to the project and its owner."""

    async def resolve_sessions(
        self, project: Project, session_ids: Sequence[str]
    ) -> Mapping[str, str | None]:
        """Map live session ids to their role id, or None for a live session without a role."""
        ...

    async def deliver(
        self, project: Project, session_ids: Sequence[str], reminder: TurnDeliveryRequest
    ) -> Literal["delivered", "retry", "refused"]:
        """Recheck the recipient and accept the turn once under reminder.stable_id."""
        ...


@dataclass
class _ReminderBudget:
    remaining: int = REMINDERS_PER_PASS


class _ScanSessions:
    """One project's routing snapshot. Local reads stay lazy without a delivery hook."""

    def __init__(
        self,
        runtime: FactoryRuntime,
        project: Project,
        roles: Roles,
        router: Callable[[Project], Conversation | None],
        delivery: BoardScanDelivery | None,
    ) -> None:
        self._runtime = runtime
        self._project = project
        self._roles = roles
        self._router = router
        self._delivery = delivery
        self._router_loaded = False
        self._router_id: str | None = None
        self._checked: set[str] = set()
        self._live: dict[str, str | None] = {}

    async def resolve(self, setters: Sequence[str] = ()) -> None:
        """Batch role sessions and any additional wait setters, including negative answers."""
        if self._delivery is None:
            return
        requested = set(setters)
        if not self._checked:
            requested.update(session for session in self._roles.sessions.values() if session)
        requested.difference_update(self._checked)
        if requested:
            live = await self._delivery.resolve_sessions(self._project, sorted(requested))
            self._live.update((key, live[key]) for key in requested if key in live)
            self._checked.update(requested)

    async def setter(self, session_id: str) -> str | None:
        if self._delivery is not None:
            return session_id if session_id in self._live else None
        session = await asyncio.to_thread(
            self._runtime.project_session, self._project, session_id, label_keys=()
        )
        return session.id if session else None

    async def router(self) -> str | None:
        if self._delivery is not None:
            return await self.role(self._roles.router)
        if not self._router_loaded:
            session = await asyncio.to_thread(self._router, self._project)
            self._router_id = session.id if session else None
            self._router_loaded = True
        return self._router_id

    async def role(self, role_id: str | None) -> str | None:
        if not role_id or role_id in self._roles.retired or role_id not in self._roles.names:
            return None
        session_id = self._roles.sessions.get(role_id)
        if not session_id:
            return None
        if self._delivery is not None:
            if session_id not in self._checked:
                await self.resolve()
            return session_id if self._live.get(session_id) == role_id else None
        session = await asyncio.to_thread(
            self._runtime.project_session,
            self._project,
            session_id,
            label_keys=(PROJECT_IDENTITY_LABEL_KEY,),
        )
        if session is None or session.labels.get(PROJECT_IDENTITY_LABEL_KEY) != role_id:
            return None
        return session.id


class BoardScan:
    def __init__(
        self,
        runtime: FactoryRuntime,
        owner_scope: Callable[[str | None], AbstractContextManager[object]] | None,
        digest_writes: Callable[[], bool],
        router: Callable[[Project], Conversation | None],
        *,
        enabled: Callable[[], bool] = lambda: True,
        owned_projects: OwnedProjects | None = None,
        delivery: BoardScanDelivery | None = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        github_transport: httpx.AsyncBaseTransport | None = None,
        github_credential: Callable[[str | None], Awaitable[tuple[str, str | None]]] | None = None,
        scan_interval: Callable[[], float] | None = None,
    ) -> None:
        self._runtime = runtime
        self._owner_scope = owner_scope
        self._scan_interval = scan_interval
        self._digest_writes = digest_writes
        self._router = router
        self._enabled = enabled
        self._owned_projects = owned_projects
        self._delivery = delivery
        self._clock = clock
        runtime.backlog.enabled = self._open
        self._monotonic = monotonic
        self._holder = uuid.uuid4().hex
        #: The saved rotation this server last read or wrote; unset, so its first lease adopts it.
        self._rotation_seen: tuple[Any, Any] | None = None
        self._next_at = 0.0
        self._project_after: tuple[int, str] | None = None
        # Where this server's rotation started, until it has gone round once; see
        # CATCH_UP_BOARDS_PER_TICK. Unset before its first rotation tick.
        self._catch_up = _CatchUp()
        self._cycles: dict[tuple[int, str], tuple[str | None, str, set[str]]] = {}
        self._finished_after: dict[tuple[int, str], str | None] = {}
        # Each timed wait the scan has read or a write set, by board and ticket: when it's
        # due. A due one sends its board ahead of the rotation, so the wake isn't a whole
        # rotation late.
        self._timed_waits: dict[tuple[int, str, str], float] = {}
        # Each board with a branch wait this server set or read, rechecked every tick so a
        # push ends a wait within a tick. The value changes on each note, so a recheck that
        # read no waits doesn't forget a board whose wait was set meanwhile.
        self._branch_boards: dict[tuple[int, str], int] = {}
        self._branch_notes = itertools.count()
        self._tick_branch_checked: set[tuple[int, str]] = set()
        self._stop_noting_waits = runtime.on_ticket_events(self._note_waits_set)
        self._github_transport = github_transport
        self._github_credential = github_credential or _public_credential
        # Merged links this process already reminded about; the event id is the durable dedupe.
        self._merge_reminded: LRUCache[tuple[int, str, str, str], bool] = LRUCache(4096)
        # Each PR's last read by account: when, and the status, which every project reuses.
        self._merge_read: LRUCache[tuple[str, str], tuple[float, dict[str, Any] | None]] = (
            LRUCache(4096)
        )
        # Each project's own rotation through its active tickets.
        self._merge_cursor: dict[tuple[int, str], str | None] = {}
        # Each branch's last head read by account, so every project waiting on it shares one read.
        self._branch_read: LRUCache[
            tuple[str, tuple[str, str, str]], tuple[float, int, github_pr_status.BranchHead]
        ] = LRUCache(1024)
        # Each (owner, repo, wait commit, head) compared, by account: a pair's answer never
        # changes, so it is read once.
        self._compared: LRUCache[tuple[str, tuple[str, str, str, str]], str] = LRUCache(4096)
        self._scan_tick = 0
        self._tick_counts = {"active": 0, "checked": 0, "ended": 0}
        self._tick_inactive: Counter[str] = Counter()
        self._closed_logged_at = -math.inf
        self._closed_gates: tuple[bool, bool, bool] | None = None

    async def _seconds_between_scans(self) -> float | None:
        """The scan interval, read off the event loop: ``None`` is off, a failed read is 60 s."""
        if self._scan_interval is None:
            return SCAN_SECONDS
        try:
            return seconds_or_off(await asyncio.to_thread(self._scan_interval), SCAN_SECONDS)
        except Exception:
            _logger.warning("Could not read the Factory board scan interval", exc_info=True)
            return SCAN_SECONDS

    async def _append_reminder(self, ticket: Ticket, **fields: Any) -> bool:
        """Append a reminder off the event loop and, once saved, wake open panels on it."""

        def append() -> bool:
            saved = self._runtime.tickets.append_scan_reminder(ticket, **fields)
            if saved:
                # On the worker too: the hint takes the runtime's thread lock.
                self._runtime.ticket_activity_hinted(ticket.project_id, (ticket.id,))
            return saved

        return await asyncio.to_thread(append)

    def _open(self) -> bool:
        return self._enabled() and self._runtime.background_enabled() and self._digest_writes()

    def _inactive_reason(self, project: Project) -> str:
        """Which of :meth:`FactoryRuntime.project_active`'s gates is shut, for the tick log."""
        if not self._runtime.enabled_for(project.user_id):
            return "owner off"
        if not factory_enabled(project.config):
            return "factory off"
        return "no lead"

    async def maybe_scan(
        self,
        *,
        leased: bool,
        renew: Callable[[], bool] | None = None,
        resolve: ResolveProjects | None = None,
    ) -> None:
        """Scan the pod's slice or use the existing election without project ownership."""
        if self._monotonic() < self._next_at:
            return
        if not await asyncio.to_thread(self._open):
            if self._monotonic() >= self._closed_logged_at + SCAN_SECONDS:
                self._closed_logged_at = self._monotonic()
                gates = await asyncio.to_thread(
                    lambda: (
                        self._enabled(),
                        self._runtime.background_enabled(),
                        self._digest_writes(),
                    )
                )
                # A scan that stays closed logs its gates once, not every minute.
                if gates != self._closed_gates:
                    self._closed_gates = gates
                    _logger.info(
                        "Board scan tick skipped: closed (enabled %s, background %s, digests %s)",
                        *gates,
                    )
            return
        self._closed_gates = None
        seconds = await self._seconds_between_scans()
        # Off: check the setting again after the built-in interval.
        self._next_at = self._monotonic() + (SCAN_SECONDS if seconds is None else seconds)
        if seconds is None:
            return
        self._scan_tick += 1
        deadline = self._monotonic() + 90
        # One line per tick, so a scan that never reaches a board shows why on a deployment.
        tick: dict[str, Any] = {
            "outcome": "scanned",
            "keys": 0,
            "visited": 0,
            "due": 0,
            "branch": 0,
        }
        self._tick_counts = {"active": 0, "checked": 0, "ended": 0}
        self._tick_branch_checked = set()
        self._tick_inactive = Counter()
        try:
            await self._scan_tick_body(leased, renew, resolve, deadline, tick)
        except BaseException as error:
            tick["outcome"] = f"failed: {type(error).__name__}"
            raise
        finally:
            inactive = ", ".join(f"{n} {why}" for why, n in sorted(self._tick_inactive.items()))
            _logger.info(
                "Board scan tick %s: %s; %s board keys, %s visited%s%s, %s active%s; "
                "branch waits %s checked, %s ended; rotation after %s",
                self._scan_tick,
                tick["outcome"],
                tick["keys"],
                tick["visited"],
                f", {tick['due']} due" if tick["due"] else "",
                f", {tick['branch']} for branch waits" if tick["branch"] else "",
                self._tick_counts["active"],
                f" (inactive: {inactive})" if inactive else "",
                self._tick_counts["checked"],
                self._tick_counts["ended"],
                self._project_after[1] if self._project_after else "the start",
            )

    async def _scan_tick_body(
        self,
        leased: bool,
        renew: Callable[[], bool] | None,
        resolve: ResolveProjects | None,
        deadline: float,
        tick: dict[str, Any],
    ) -> None:
        """One scan tick, recording in *tick* how far it got."""
        rotation_saved = False
        saved_after: tuple[int, str] | None = None
        try:
            if self._owned_projects is not None:
                if resolve is None:
                    resolve = self._runtime.project_ownership.for_tick(self._owned_projects)
            elif leased:
                if not self._runtime.beta_ready():
                    tick["outcome"] = "lease storage unavailable"
                    _logger.warning("Board stall scan deferred: lease storage unavailable")
                    return
                refused: dict[str, Any] = {}
                with workspace_scope(DEFAULT_WORKSPACE_ID):
                    saved = await asyncio.to_thread(
                        functools.partial(
                            self._runtime.beta.acquire_lease,
                            SCAN_LEASE,
                            self._holder,
                            120,
                            refused=refused,
                        )
                    )
                if saved is not None:
                    # The rotation rides in the lease, so a handoff resumes where it stopped.
                    # This server's own cursor is never behind what it last saw saved, even when
                    # its save failed, so it adopts only a rotation another server wrote since.
                    saved_after = _saved_rotation(saved)
                    seen = (saved.get("after"), saved.get("by"))
                    if seen != self._rotation_seen:
                        self._project_after = saved_after
                        self._rotation_seen = seen
                    rotation_saved = True
                if saved is None:
                    until = refused.get("lease_until")
                    expiry = (
                        "an unknown time"
                        if until is None
                        else datetime.fromtimestamp(until, UTC).strftime("%H:%M:%SZ")
                    )
                    tick["outcome"] = (
                        f"lease held by {refused.get('holder') or 'an unreadable holder'}"
                        f" until {expiry} (this server is {self._holder})"
                    )
                    # A wait set through this server is known only here, so it is still
                    # rechecked; ending one is idempotent under the ticket's lock.
                    await self._scan_branch_boards(None, deadline, tick)
                    # Timed waits wake only with the lease: the holder's rotation reads
                    # those set through here, so notes kept meanwhile would only pile up.
                    self._timed_waits.clear()
                    return
            elif renew is not None and not await asyncio.to_thread(renew):
                tick["outcome"] = "lost the outbox lease"
                return
            if not await asyncio.to_thread(self._open):
                tick["outcome"] = "closed"
                return
            try:
                done = await self._scan_due_boards(resolve, deadline, tick)
                await self._scan_boards(resolve, deadline, tick, skip=done)
                await self._scan_branch_boards(resolve, deadline, tick)
            finally:
                # A tick that didn't move the rotation has nothing to save.
                if rotation_saved and self._project_after != saved_after:
                    await self._save_rotation()
        except (SQLAlchemyError, ValueError, EnvelopeCipherUnavailableError):
            tick["outcome"] = "unavailable"
            _logger.warning(
                "Board stall scan unavailable",
                exc_info=True,
                extra=debug_event("factory_stall_scan_unavailable"),
            )

    async def _save_rotation(self) -> None:
        """Save the rotation with the lease's renewal, only while this server still holds it.

        A lease lost mid-tick keeps the new holder's rotation rather than rolling it back.
        """
        after = self._project_after
        state = {"after": [after[0], after[1]] if after is not None else None, "by": self._holder}
        try:
            with workspace_scope(DEFAULT_WORKSPACE_ID):
                await asyncio.to_thread(
                    self._runtime.beta.checkpoint_lease, SCAN_LEASE, self._holder, 120, state=state
                )
            self._rotation_seen = (state["after"], state["by"])
        except Exception:
            _logger.warning("Board scan could not save its rotation", exc_info=True)

    async def _scan_boards(
        self,
        resolve: ResolveProjects | None,
        deadline: float,
        tick: dict[str, Any],
        skip: Collection[tuple[int, str]] = (),
    ) -> None:
        """Scan the rotation's next active boards, recording in *tick* how far it got."""
        catching_up = self._catch_up.running(self._project_after)
        active_limit, key_limit = (
            (CATCH_UP_BOARDS_PER_TICK, CATCH_UP_KEYS_PER_TICK)
            if catching_up
            else (ACTIVE_BOARDS_PER_TICK, BOARD_KEYS_PER_TICK)
        )
        try:
            await self._scan_rotation(resolve, deadline, tick, skip, active_limit, key_limit)
        finally:
            if catching_up:
                self._catch_up.advanced(self._project_after, wrapped=tick.get("wrapped", False))

    async def _scan_rotation(
        self,
        resolve: ResolveProjects | None,
        deadline: float,
        tick: dict[str, Any],
        skip: Collection[tuple[int, str]],
        active_limit: int,
        key_limit: int,
    ) -> None:
        keys = await asyncio.to_thread(
            self._runtime.tickets.scan_project_keys,
            self._project_after,
            key_limit + 1,
        )
        tick["keys"] = len(keys)
        candidates = keys[:key_limit]
        owned = None
        if resolve is not None:
            if not await asyncio.to_thread(self._open):
                return
            owned = (await resolve([project_id for _, project_id in candidates])).owned
        budget = _ReminderBudget()
        for workspace, project_id in candidates:
            if not budget.remaining:
                tick["outcome"] = "stopped: reminder budget spent"
                return
            if not await asyncio.to_thread(self._open):
                tick["outcome"] = "stopped: closed"
                return
            if self._monotonic() >= deadline:
                tick["outcome"] = "stopped: out of time"
                return
            if self._tick_counts["active"] >= active_limit:
                return
            self._project_after = (workspace, project_id)
            if (owned is not None and project_id not in owned) or (workspace, project_id) in skip:
                continue
            tick["visited"] += 1
            try:
                with background_scope(workspace):
                    await self._project(workspace, project_id, deadline, budget)
            except Exception as exc:
                # Session lookup failures may contain private hook data.
                _logger.warning(
                    "Board stall scan deferred project %s (%s)",
                    project_id,
                    type(exc).__name__,
                    exc_info=self._delivery is None,
                    extra=debug_event("factory_stall_scan_deferred", project_id=project_id),
                )
        if len(keys) <= key_limit:
            self._project_after = None
            tick["wrapped"] = True

    def _due_boards(self) -> list[tuple[int, str]]:
        """Boards with a timed wait the scan has read or a write set that is due now, oldest
        first."""
        now = self._clock()
        due: dict[tuple[int, str], float] = {}
        # A copy: a ticket write notes waits from its own thread.
        for (workspace, project_id, _ticket_id), at in list(self._timed_waits.items()):
            key = (workspace, project_id)
            if at <= now:
                due[key] = min(at, due.get(key, at))
        return sorted(due, key=due.__getitem__)[:DUE_BOARDS_PER_TICK]

    async def _scan_due_boards(
        self, resolve: ResolveProjects | None, deadline: float, tick: dict[str, Any]
    ) -> set[tuple[int, str]]:
        """Scan each board whose timed wait is due now, with its own reminder budget.

        A wait still due after its board's scan, because it couldn't be delivered or the scan
        didn't reach its page, is left to the rotation rather than retried every tick.
        Returns the boards it scanned, which the rotation then passes over this tick.
        """
        due = self._due_boards()
        scanned: set[tuple[int, str]] = set()
        if not due:
            return scanned
        owned = None
        if resolve is not None:
            if not await asyncio.to_thread(self._open):
                return scanned
            owned = (await resolve([project_id for _, project_id in due])).owned
        budget = _ReminderBudget()
        # A board scanned out of turn doesn't take one of the rotation's active-board slots.
        active = self._tick_counts["active"]
        for workspace, project_id in due:
            if not budget.remaining or self._monotonic() >= deadline:
                break
            if not await asyncio.to_thread(self._open):
                break
            if owned is not None and project_id not in owned:
                self._forget_waits(workspace, project_id)
                continue
            scanned.add((workspace, project_id))
            tick["due"] += 1
            # Read before the scan: a wait falling due mid-scan, after its page, stays noted.
            scanned_at = self._clock()
            try:
                with background_scope(workspace):
                    await self._project(workspace, project_id, deadline, budget)
            except Exception as exc:
                _logger.warning(
                    "Board stall scan deferred due project %s (%s)",
                    project_id,
                    type(exc).__name__,
                    exc_info=self._delivery is None,
                    extra=debug_event("factory_stall_scan_deferred", project_id=project_id),
                )
            self._forget_waits(workspace, project_id, due_by=scanned_at)
        self._tick_counts["active"] = active
        return scanned

    def _forget_waits(self, workspace: int, project_id: str, *, due_by: float = math.inf) -> None:
        """Forget the board's timed waits, or only those due by *due_by*."""
        for key, at in list(self._timed_waits.items()):
            if key[:2] == (workspace, project_id) and at <= due_by:
                # Only if unchanged: a write may have reset or dropped it since, from its
                # own thread.
                if self._timed_waits.get(key) == at:
                    self._timed_waits.pop(key, None)

    async def _asked_on_parent(self, project_id: str, ticket_ids: set[str]) -> set[str]:
        """Which of *ticket_ids* have a parent with an open question for a person.

        A worker that stops on its parent's question waits on that person too, so it isn't
        stalled while the question is open, labelled or not.
        """
        parents = await asyncio.to_thread(
            self._runtime.tickets.scan_parent_refs, project_id, sorted(ticket_ids)
        )
        if not parents:
            return set()
        read = await asyncio.to_thread(
            self._runtime.tickets.get_tickets_across,
            sorted({parent.project_id for parent in parents.values()}),
            sorted({parent.ticket_id for parent in parents.values()}),
        )
        asked = {
            ticket_id
            for ticket_id, parent in read.items()
            if any(label.get("key") == NEEDS_HUMAN_LABEL for label in parent.labels)
        }
        return {child for child, parent in parents.items() if parent.ticket_id in asked}

    def _note_waits(self, workspace: int, project_id: str, page: Sequence[Ticket]) -> None:
        """Remember when each timed wait on *page* is due, and forget the ones that ended."""
        for ticket in page:
            wait = parse_wait(ticket.labels)
            if wait is None:
                self._timed_waits.pop((workspace, project_id, ticket.id), None)
            else:
                self._timed_waits[(workspace, project_id, ticket.id)] = wait[1]

    def close(self) -> None:
        """Stop noting the waits that writes set, once this scan's server stops."""
        self._stop_noting_waits()

    def _note_waits_set(self, change: TicketActivityChange) -> None:
        """Note the waits a ticket write set, so the next tick acts on them.

        A timed wait is noted for the due pass, and a board whose write set a branch wait
        is rechecked. Runs on the writer's thread, so a wait set after its board's last
        rotation read still wakes on time when the server it was set through holds the
        scan lease.
        """
        board = (change.workspace_id, change.project_id)
        for event in change.events:
            payload = event.payload if isinstance(event.payload, dict) else {}
            changes = payload.get("changes")
            labels = changes.get("labels") if isinstance(changes, dict) else payload.get("labels")
            if not isinstance(labels, list):
                continue
            waits = [
                label
                for label in labels
                if isinstance(label, dict)
                and label.get("key") == WAITING_LABEL
                and isinstance(label.get("value", ""), str)
            ]
            timed = parse_wait(waits)
            if timed is None:
                self._timed_waits.pop((*board, change.ticket_id), None)
            else:
                self._timed_waits[(*board, change.ticket_id)] = timed[1]
            if any(wait_branch(label.get("value", "")) is not None for label in waits):
                self._branch_boards[board] = next(self._branch_notes)

    async def _wait_stages(self, project: Project) -> Stages | None:
        """The board's stages for ending its waits, or ``None`` when its reminders are off."""
        raw = project.config.get("reliability")
        if isinstance(raw, dict) and raw.get("enabled") is False:
            return None
        configured = await asyncio.to_thread(factory_settings, project.config)
        return project_stages(configured)

    async def _end_waits(self, workspace: int, project: Project, stages: Stages) -> None:
        """End the board's waits that have ended, reading each branch they name once."""
        key = (workspace, project.id)
        self._tick_branch_checked.add(key)
        noted = self._branch_boards.get(key)
        on_branches: list[tuple[Ticket, BranchWait]] = []
        on_deploys: list[tuple[Ticket, DeployWait]] = []
        await asyncio.to_thread(
            release_waits, self._runtime, project, stages, on_branches, on_deploys
        )
        if on_deploys:
            try:
                self._tick_counts["ended"] += len(
                    await release_deploy_waits(
                        self._runtime,
                        project,
                        on_deploys,
                        await asyncio.to_thread(running_build_commit),
                        lambda pairs: self._comparisons(project.user_id, pairs),
                    )
                )
            except Exception:
                _logger.warning("Board scan could not check deploy waits", exc_info=True)
        if on_branches:
            self._branch_boards.setdefault(key, next(self._branch_notes))
        elif self._branch_boards.get(key) == noted:
            self._branch_boards.pop(key, None)
        self._tick_counts["checked"] += len(on_branches)
        try:
            self._tick_counts["ended"] += len(
                await release_branch_waits(
                    self._runtime,
                    project,
                    on_branches,
                    lambda keys, fresh: self._branch_heads(project.user_id, keys, fresh=fresh),
                    lambda pairs: self._comparisons(project.user_id, pairs),
                )
            )
        except Exception:
            _logger.warning("Board scan could not check branch waits", exc_info=True)

    async def _scan_branch_boards(
        self, resolve: ResolveProjects | None, deadline: float, tick: dict[str, Any]
    ) -> None:
        """Recheck the waits on each board with a branch wait that this tick hasn't read.

        Only waits: the rest of the board waits for its turn in the rotation.
        """
        boards = [key for key in list(self._branch_boards) if key not in self._tick_branch_checked]
        boards = boards[:BRANCH_BOARDS_PER_TICK]
        if not boards or not await asyncio.to_thread(self._open):
            return
        owned = None
        if resolve is not None:
            owned = (await resolve([project_id for _, project_id in boards])).owned
        for key in boards:
            workspace, project_id = key
            if self._monotonic() >= deadline or not await asyncio.to_thread(self._open):
                return
            # To the back, so a pass capped by many boards reaches the rest next tick.
            note = self._branch_boards.pop(key, None)
            if note is None:
                continue
            self._branch_boards[key] = note
            if owned is not None and project_id not in owned:
                # Its owning pod reaches it in its own rotation.
                self._branch_boards.pop(key, None)
                continue
            tick["branch"] += 1
            try:
                with background_scope(workspace):
                    project = await asyncio.to_thread(self._runtime.project, project_id)
                    if project is None or not await asyncio.to_thread(
                        self._runtime.enabled_for, project.user_id
                    ):
                        self._branch_boards.pop(key, None)
                        continue
                    scope = await project_owner_scope(self._runtime, project, self._owner_scope)
                    with scope:
                        stages = await self._wait_stages(project)
                        if stages is None:
                            self._branch_boards.pop(key, None)
                            continue
                        await self._end_waits(workspace, project, stages)
            except Exception as exc:
                _logger.warning(
                    "Board scan could not recheck branch waits on project %s (%s)",
                    project_id,
                    type(exc).__name__,
                    exc_info=self._delivery is None,
                    extra=debug_event("factory_branch_wait_recheck_failed", project_id=project_id),
                )

    async def _project(
        self, workspace: int, project_id: str, deadline: float, budget: _ReminderBudget
    ) -> None:
        project = await asyncio.to_thread(self._runtime.project, project_id)
        if project is None:
            self._forget_waits(workspace, project_id)
            self._tick_inactive["deleted"] += 1
            self._cycles.pop((workspace, project_id), None)
            self._finished_after.pop((workspace, project_id), None)
            return
        # The owner hook if supplied, else the owner's tickets-store generation, as the outbox.
        scope = await project_owner_scope(self._runtime, project, self._owner_scope)
        with scope:
            if not await asyncio.to_thread(self._runtime.project_active, project):
                self._forget_waits(workspace, project_id)
                reason = await asyncio.to_thread(self._inactive_reason, project)
                self._tick_inactive[reason] += 1
                # A board with its factory off or no Lead still ends its waits, so a worker that
                # comes back isn't held by a stale one; an owner without Factory gets no writes.
                if reason != "owner off":
                    inactive_stages = await self._wait_stages(project)
                    if inactive_stages is not None:
                        await self._end_waits(workspace, project, inactive_stages)
                return
            self._tick_counts["active"] += 1
            raw = project.config.get("reliability")
            settings = raw if isinstance(raw, dict) else {}
            stage_list = await self._wait_stages(project)
            if stage_list is None:
                return  # Before opening the sealed settings, as reminders are off.
            # Waits on other tickets end on every board the scan reminds on, watched or not.
            await self._end_waits(workspace, project, stage_list)
            board = stage_list.stages
            rules = stall_rules(project.config, board)
            if not rules.enabled:
                return
            triage_minutes = settings.get("triage_minutes", 5)
            triage_minutes = (
                max(0, triage_minutes)
                if isinstance(triage_minutes, (int, float))
                and not isinstance(triage_minutes, bool)
                else 5
            )
            initial = board[0] if triage_minutes > 0 and not board[0].is_complete else None
            scan_stages = {stage.id: stage.name for stage in board if not stage.is_complete}
            finished_stages = [stage.id for stage in board if stage.is_complete]
            roles = await asyncio.to_thread(project_roles, self._runtime.identities, project)
            after, ceiling, unseen_stalls = self._cycles.get(
                (workspace, project_id), (None, "", None)
            )
            if unseen_stalls is None:
                unseen_stalls = {
                    key[2]
                    for key in self._runtime.backlog.stalls
                    if key[:2] == (workspace, project_id)
                }
            sessions = _ScanSessions(self._runtime, project, roles, self._router, self._delivery)
            deferred = untriageable = unwritten_waits = 0
            invalid_waits = 0
            unreadable_tickets: list[int | None] = []
            active_attempted = follow_up_loaded = False
            follow_up_router = None
            resume_after = after
            for page_index in range(6):
                finished = page_index == 0
                if not finished and (not scan_stages or not budget.remaining):
                    break
                if finished and not finished_stages:
                    continue
                if not await asyncio.to_thread(self._open) or self._monotonic() >= deadline:
                    break
                page = await asyncio.to_thread(
                    self._runtime.tickets.scan_ticket_page,
                    project_id,
                    finished_stages if finished else list(scan_stages),
                    after=self._finished_after.get((workspace, project_id)) if finished else after,
                )
                self._note_waits(workspace, project_id, page.items)
                if not finished and not ceiling and page.items:
                    first = page.items[0]
                    ceiling = f"{first.created_at}:{first.id}"
                invalid_waits += sum(
                    any(label["key"] == "waiting" for label in ticket.labels)
                    and parse_wait(ticket.labels) is None
                    and not held_for_go(ticket.labels)
                    and not stall_watched(
                        ticket.labels,
                        ticket.stage_id,
                        rules.watched,
                        roles.names,
                        linked=False,
                        prose_wait_ok=ticket.stage_id == board[0].id,
                    )
                    for ticket in page.items
                )
                # A role's untimed wait past the first stage is judged like an idle card.
                untimed = (
                    set()
                    if finished
                    else {
                        ticket.id
                        for ticket in page.items
                        if untimed_wait_watched(
                            ticket.labels, ticket.stage_id, board[0].id, rules.watched, roles.names
                        )
                    }
                )
                # Without an `agent` label, a person's ticket needs a linked agent session.
                link_ids = (
                    []
                    if finished
                    else [
                        ticket.id
                        for ticket in page.items
                        if needs_link(ticket.labels, ticket.stage_id, rules.watched)
                    ]
                )
                linked = (
                    await asyncio.to_thread(
                        self._runtime.tickets.scan_linked_tickets, project_id, link_ids
                    )
                    if link_ids
                    else set()
                )
                watched = {
                    ticket.id
                    for ticket in page.items
                    if not finished
                    and stall_watched(
                        ticket.labels,
                        ticket.stage_id,
                        rules.watched,
                        roles.names,
                        linked=ticket.id in linked,
                        prose_wait_ok=(
                            ticket.stage_id == board[0].id and parse_wait(ticket.labels) is None
                        ),
                    )
                }
                if watched or untimed:
                    asked = await self._asked_on_parent(project_id, watched | untimed)
                    watched -= asked
                    untimed -= asked
                candidates = [
                    ticket
                    for ticket in page.items
                    if (
                        not finished
                        and (
                            ticket.id in watched
                            or self._triage_candidate(ticket, initial.id if initial else None)
                            or ticket.id in untimed
                        )
                    )
                    or (
                        (wait := parse_wait(ticket.labels)) is not None
                        and wait[1] <= self._clock()
                    )
                ]
                eligible = {
                    ticket.id
                    for ticket in candidates
                    if not finished and parse_wait(ticket.labels) is None
                }
                for ticket in page.items:
                    unseen_stalls.discard(ticket.id)
                    if ticket.id not in eligible:
                        self._runtime.backlog.observe(
                            project_id, ticket.id, None, "", False, self._clock()
                        )
                activity = (
                    await asyncio.to_thread(
                        self._runtime.tickets.scan_ticket_activity,
                        project_id,
                        [ticket.id for ticket in candidates],
                        payload_ticket_ids=[
                            ticket.id
                            for ticket in candidates
                            if ticket.id not in untimed
                            and any(label["key"] == "waiting" for label in ticket.labels)
                        ],
                    )
                    if candidates
                    else {}
                )
                for events in activity.values():
                    events.sort(key=lambda event: event.position, reverse=True)
                waits = {ticket.id: parse_wait(ticket.labels) for ticket in candidates}
                origins = {
                    ticket_id: wait_origin(activity.get(ticket_id, []), wait[0])
                    for ticket_id, wait in waits.items()
                    if wait is not None
                }
                if origins and self._delivery is not None:
                    if not await asyncio.to_thread(self._open) or self._monotonic() >= deadline:
                        return
                    await sessions.resolve(
                        [
                            origin.actor.session_id
                            for origin in origins.values()
                            if origin and origin.actor.session_id
                        ]
                    )
                for ticket in candidates:
                    events = activity.get(ticket.id, [])
                    if any(event.payload_unreadable for event in events):
                        unreadable_tickets.append(ticket.number)
                    wait = waits[ticket.id]
                    if wait is not None:
                        if not budget.remaining:
                            break
                        if (
                            not await asyncio.to_thread(self._open)
                            or self._monotonic() >= deadline
                        ):
                            return
                        origin = origins[ticket.id]
                        setter = origin.actor.session_id if origin else None
                        target = await sessions.setter(setter) if setter else None
                        if target is None:
                            target = await sessions.router()
                        if target is None:
                            continue
                        budget.remaining -= 1
                        cursor = f"{ticket.created_at}:{ticket.id}"
                        if finished:
                            self._finished_after[(workspace, project_id)] = cursor
                        else:
                            resume_after = cursor
                            active_attempted = True
                        setter_name = setter or (
                            origin.actor.user_id if origin else "an unknown setter"
                        )
                        quoted_note = json.dumps(wait[2][:500], ensure_ascii=False)
                        saved = await self._append_reminder(
                            ticket,
                            event_id=reminder_id(
                                workspace,
                                project_id,
                                ticket.id,
                                origin.id if origin else f"unknown:{ticket.next_event_position}",
                                kind="wait",
                            ),
                            actor=EventActor(user_id=project.user_id, agent_id=SYSTEM_ACTOR),
                            text=(
                                SYSTEM_MESSAGE_PREFIX
                                + f'T-{ticket.number} "{ticket.title[:80]}" is due.\n'
                                + f"Note from {setter_name}: {quoted_note}"
                            ),
                            waiting=wait[0],
                            recipient=target,
                            remote=self._delivery is not None,
                        )
                        unwritten_waits += not saved
                        continue
                    triage = self._triage_candidate(ticket, initial.id if initial else None)
                    prose_wait = next(
                        (
                            label.get("value", "")
                            for label in ticket.labels
                            if label["key"] == "waiting"
                        ),
                        None,
                    )
                    genuine = self._triage_created(events) if triage else genuine_activity(events)
                    generation = None
                    quiet = ticket.id in untimed
                    if prose_wait is not None and not quiet:
                        # Empty labels and unparseable timestamps are prose waits too.
                        genuine = wait_origin(events, prose_wait)
                        if (
                            genuine is None
                            and events
                            and not any(event.payload_unreadable for event in events)
                        ):
                            # A visible wait snapshot bounds its age even without a proven origin.
                            genuine = next(
                                (
                                    event
                                    for event in reversed(events)
                                    if any(
                                        isinstance(label, dict)
                                        and label.get("key") == "waiting"
                                        and label.get("value", "") == prose_wait
                                        for label in (_label_snapshot(event) or [])
                                    )
                                ),
                                events[-1],
                            )
                            generation = f"prose-wait:{prose_wait}"
                    if genuine is None:
                        if (
                            triage
                            and len(events) == 20
                            and not any(
                                event.kind == "created" and event.position == 0 for event in events
                            )
                        ):
                            untriageable += 1
                        elif not triage and len(events) == 20:
                            deferred += 1
                            _logger.warning(
                                "Board stall scan deferred ticket number %s: system event window",
                                ticket.number,
                            )
                        continue
                    reminder_key = generation or genuine.id
                    digest_id = reminder_id(
                        workspace,
                        project_id,
                        ticket.id,
                        reminder_key,
                        kind="untriaged" if triage else "stall",
                    )
                    role_id = reminder_id(
                        workspace, project_id, ticket.id, reminder_key, kind="stall-role"
                    )
                    follow_up_id = reminder_id(
                        workspace, project_id, ticket.id, reminder_key, kind="stall-follow-up"
                    )
                    minutes = triage_minutes if triage else rules.minutes_for(ticket.stage_id)
                    minutes = positive_minutes(minutes, rules.default_minutes)
                    # Urgent work is checked sooner and goes to the router on its first stall.
                    urgent = not triage and ticket.priority == PRIORITY_URGENT
                    if urgent:
                        minutes = min(minutes, URGENT_STALL_MINUTES)
                    age = self._clock() - genuine.created_at
                    noted_at = self._runtime.backlog.observe(
                        project_id,
                        ticket.id,
                        roles.sessions.get(assignee_role(ticket.labels)),
                        reminder_key,
                        not triage and age >= minutes * 60,
                        self._clock(),
                    )
                    # Which key the first reminder used says whether a live role got it.
                    first_reminder = next((event for event in events if event.id == role_id), None)
                    reminded = first_reminder is not None or any(
                        event.id == digest_id for event in events
                    )
                    if (
                        age < minutes * 60
                        or any(event.id == follow_up_id for event in events)
                        or not budget.remaining
                    ):
                        continue
                    # The router follow-up needs a live role's reminder and a silent threshold
                    # after that reminder, not after the genuine activity.
                    if reminded and (
                        first_reminder is None
                        or self._clock() < max(first_reminder.created_at, noted_at) + minutes * 60
                    ):
                        continue
                    if not await asyncio.to_thread(self._open) or self._monotonic() >= deadline:
                        return
                    escalated = reminded
                    if reminded or urgent:
                        # Read the router once per pass, even when it is offline. Its own memo:
                        # unlike the triage lookup, this one skips a retired router.
                        if not follow_up_loaded:
                            follow_up_router = await sessions.role(roles.router)
                            follow_up_loaded = True
                        # Without a router, an urgent ticket's first stall reminds its assignee.
                        escalated = reminded or (
                            follow_up_router is not None
                            and assignee_role(ticket.labels) != roles.router
                        )
                    if escalated:
                        target = follow_up_router
                        if target is None:
                            continue
                        event_id = follow_up_id
                    else:
                        assignee = assignee_role(ticket.labels)
                        # An unaddressed digest can expire and block the first real wake.
                        if (
                            not triage
                            and prose_wait is None
                            and not roles.sessions.get(assignee)
                            and not roles.sessions.get(roles.router or "")
                        ):
                            continue
                        target = await sessions.role(assignee)
                        # The router's own reminder stays in its digest key: it heard already.
                        reached_role = target is not None and assignee != roles.router
                        event_id = role_id if reached_role else digest_id
                        # Remote reminders need a frozen recipient before the outbox sends them.
                        if self._delivery is not None and target is None:
                            target = await sessions.router()
                            if target is None:
                                continue
                    budget.remaining -= 1
                    active_attempted = True
                    resume_after = f"{ticket.created_at}:{ticket.id}"
                    if triage:
                        text = self._triage_message(ticket, scan_stages[ticket.stage_id], age)
                    elif escalated and not reminded:
                        text = (
                            f'Urgent "{ticket.title[:80]}" has stalled for {int(age // 60)} '
                            f"minutes. Assignee: {self._assignee_name(ticket, roles.names)}; "
                            f"stage: {rules.watched[ticket.stage_id]}. Urgent work comes to "
                            "you on its first stall: check the work and decide the next step "
                            "now."
                        )
                    elif reminded:
                        text = (
                            f'"{ticket.title[:80]}" has stalled for {int(age // 60)} minutes, '
                            f"and its assignee {self._assignee_name(ticket, roles.names)} "
                            "has not acted on the earlier reminder. "
                            f"Stage: {rules.watched[ticket.stage_id]}. "
                            "Please check the work and decide the next step."
                        )
                    else:
                        text = (
                            f'"{ticket.title[:80]}" has stalled for {int(age // 60)} minutes. '
                            f"Assignee: {self._assignee_name(ticket, roles.names)}; "
                            f"stage: {rules.watched[ticket.stage_id]}. "
                            "Please check the work and decide the next step."
                        )
                    if quiet and _refused_wait(ticket.labels):
                        text += " " + UNTIMED_WAIT_NOTE
                    await self._append_reminder(
                        ticket,
                        event_id=event_id,
                        actor=EventActor(user_id=project.user_id, agent_id=SYSTEM_ACTOR),
                        text=SYSTEM_MESSAGE_PREFIX + text,
                        recipient=target,
                        remote=self._delivery is not None,
                    )
                if finished:
                    if budget.remaining:
                        self._finished_after[(workspace, project_id)] = page.next_cursor
                    continue
                after = page.next_cursor
                if after is None:
                    # A complete active-ticket traversal also proves cached deletions absent.
                    for ticket_id in unseen_stalls:
                        self._runtime.backlog.observe(
                            project_id, ticket_id, None, "", False, self._clock()
                        )
                    unseen_stalls.clear()
                    self._cycles.pop((workspace, project_id), None)
                    break
                self._cycles[(workspace, project_id)] = (after, ceiling, unseen_stalls)
            if not budget.remaining and active_attempted:
                after = resume_after
                self._cycles[(workspace, project_id)] = (after, ceiling, unseen_stalls)
            if budget.remaining and scan_stages:
                # Merge reminders share the tick's ten-write budget with stall reminders.
                await self._merge_wakes(
                    workspace, project, scan_stages, roles, sessions, budget, deadline
                )
            if (
                after is not None
                or deferred
                or untriageable
                or unwritten_waits
                or unreadable_tickets
                or invalid_waits
            ):
                _logger.warning(
                    "Board stall scan project %s deferred work: "
                    "more tickets=%s, system windows=%d, "
                    "untriageable tickets=%d, unwritten waits=%d, "
                    "unreadable tickets=%s, invalid waits=%d",
                    project_id,
                    after is not None,
                    deferred,
                    untriageable,
                    unwritten_waits,
                    unreadable_tickets,
                    invalid_waits,
                )

    async def _merge_wakes(
        self,
        workspace: int,
        project: Project,
        active: dict[str, str],
        roles: Roles,
        sessions: _ScanSessions,
        budget: _ReminderBudget,
        deadline: float,
    ) -> None:
        """Remind each active ticket's role once about a newly merged linked PR.

        Each tick reads one page of tickets in the *active* stages after its own cursor, at most
        :data:`MERGE_CHECKS_PER_TICK` of their link lists and as many PR states, in one
        batch as the project owner's GitHub account. Reminders spend the remaining
        scan budget and never move or complete a ticket.
        """
        if not await asyncio.to_thread(self._open) or self._monotonic() >= deadline:
            return
        credential, token = await self._github_credential(project.user_id)
        if credential == github_pr_status.PUBLIC_SCOPE:
            # Unauthenticated reads would spend the ticket page's shared hourly allowance.
            return
        if github_pr_status.account_paused(credential, self._monotonic()):
            return
        scope = (workspace, project.id)
        page = await asyncio.to_thread(
            self._runtime.tickets.scan_ticket_page,
            project.id,
            list(active),
            after=self._merge_cursor.get(scope),
        )
        self._merge_cursor[scope] = page.next_cursor
        link_ids = [
            ticket.id
            for ticket in page.items
            if needs_link(without_holds(ticket.labels), ticket.stage_id, active)
        ]
        linked = (
            await asyncio.to_thread(
                self._runtime.tickets.scan_linked_tickets, project.id, link_ids
            )
            if link_ids
            else set()
        )
        wanted = [
            ticket
            for ticket in page.items
            if assignee_role(ticket.labels) not in roles.retired
            and (
                stall_watched(
                    without_holds(ticket.labels),
                    ticket.stage_id,
                    active,
                    roles.names,
                    linked=ticket.id in linked,
                )
            )
        ]
        if not wanted:
            return
        with_links = await asyncio.to_thread(
            self._runtime.tickets.scan_output_tickets, project.id, [ticket.id for ticket in wanted]
        )
        ordered = [ticket for ticket in wanted if ticket.id in with_links]
        if not ordered:
            return
        now = self._monotonic()
        pending: dict[str, list[Ticket]] = {}
        reused: dict[str, list[Ticket]] = {}
        ticket_links: dict[str, list[str]] = {}

        def read_at(url: str) -> float:
            return self._merge_read.get((credential, url), (float("-inf"), None))[0]

        for index, ticket in enumerate(ordered):
            if index >= MERGE_CHECKS_PER_TICK or len(pending) >= MERGE_CHECKS_PER_TICK:
                # Resume after the last ticket whose links this tick read.
                last = ordered[index - 1]
                self._merge_cursor[scope] = f"{last.created_at}:{last.id}"
                break
            try:
                outputs = await asyncio.to_thread(
                    self._runtime.tickets.recent_events,
                    project.id,
                    ticket.id,
                    "output",
                    before=ticket.next_event_position,
                )
            except EnvelopeDecodeError:
                _logger.warning("Board scan skipped unreadable links on T-%s", ticket.number)
                continue
            urls = [
                url
                for url, _ in linked_pull_requests(
                    ((event.position, event.payload) for event in outputs), 20
                )
            ]
            # A full output page cannot establish a bare number's repository.
            ticket_links[ticket.id] = urls if len(outputs) < 20 else []
            due = []
            for url in urls:
                if (
                    not github_pr_status.is_github_pull_request(url)
                    or github_pr_status.is_settled(url)
                    or (*scope, ticket.id, url) in self._merge_reminded
                ):
                    continue
                if now - read_at(url) >= MERGE_REREAD_SECONDS:
                    due.append(url)
                else:
                    # Read recently, perhaps for another project: reuse that status for free.
                    reused.setdefault(url, []).append(ticket)
            # Least recently read first, so a ticket with many links reads each in turn.
            due.sort(key=read_at)
            full = False
            for url in due:
                if url not in pending and len(pending) >= MERGE_CHECKS_PER_TICK:
                    full = True
                    break
                pending.setdefault(url, []).append(ticket)
            if full:
                # Read this ticket's other links next tick, unless it alone fills a batch.
                last = ordered[index - 1] if index > 0 else ticket
                self._merge_cursor[scope] = f"{last.created_at}:{last.id}"
                break
        if self._monotonic() >= deadline or not await asyncio.to_thread(self._open):
            return
        statuses = [
            status
            for url in reused
            if (status := self._merge_read[(credential, url)][1]) is not None
        ]
        if pending:
            for url in pending:
                self._merge_read[(credential, url)] = (now, None)
            try:
                fetched = await github_pr_status.pull_request_statuses(
                    list(pending),
                    scope=credential,
                    token=token,
                    transport=self._github_transport,
                    deadline_s=MERGE_READ_DEADLINE_S,
                    checks=False,
                    public_fallback=False,
                    pause_account=True,
                    now=self._monotonic,
                )
            except Exception:
                _logger.warning("Board scan could not read pull request state", exc_info=True)
                fetched = []
            for status in fetched:
                self._merge_read[(credential, status["url"])] = (now, status)
            statuses.extend(fetched)
        if not statuses:
            return
        for url, listed in reused.items():
            pending.setdefault(url, []).extend(listed)
        fresh: dict[str, Ticket] = {}
        links = Counter(ticket.id for listed in pending.values() for ticket in listed)
        for status in statuses:
            url = status["url"]
            state = status.get("state")
            recent = state == "MERGED" and self._recent(status.get("merged_at"))
            # A private repository's PR state never reaches a reminder that members can see.
            public = status.get("public") is True
            if state is not None and (
                state == "CLOSED" or not public or (state == "MERGED" and not recent)
            ):
                github_pr_status.mark_settled(url)
            if not recent or not public:
                continue
            for listed in pending.get(url, []):
                # A reminder written this pass moves the ticket's snapshot on.
                ticket = fresh.get(listed.id, listed)
                if not budget.remaining:
                    return
                if not await asyncio.to_thread(self._open) or self._monotonic() >= deadline:
                    return
                target = await sessions.role(assignee_role(ticket.labels))
                if target is None:
                    target = await sessions.router()
                if target is None:
                    continue
                event_id = reminder_id(workspace, project.id, ticket.id, url, kind="merged")
                saved = await self._append_reminder(
                    ticket,
                    event_id=event_id,
                    actor=EventActor(user_id=project.user_id, agent_id=SYSTEM_ACTOR),
                    text=SYSTEM_MESSAGE_PREFIX
                    + f'T-{ticket.number} "{ticket.title[:80]}": linked PR {url} merged. '
                    "Verify it delivers this ticket's approved change, then finish any duties "
                    "still open on the ticket. This reminder doesn't move or accept the ticket.",
                    recipient=target,
                    remote=self._delivery is not None,
                    clear_ask=lambda event, url=url, ticket_id=ticket.id: is_merge_ask_for(
                        Ask.from_event(event, owner=project.user_id),
                        url,
                        linked_urls=ticket_links[ticket_id],
                    ),
                )
                budget.remaining -= 1
                if saved:
                    _log_merged(project.id, ticket.id, url, status.get("merged_at"))
                if (
                    saved
                    and links[ticket.id] > 1
                    and (
                        reread := await asyncio.to_thread(
                            self._runtime.tickets.get_ticket, project.id, ticket.id
                        )
                    )
                ):
                    fresh[ticket.id] = reread
                if saved or await asyncio.to_thread(
                    self._runtime.tickets.has_event, project.id, ticket.id, event_id
                ):
                    self._merge_reminded[(*scope, ticket.id, url)] = True

    async def _branch_heads(
        self, user_id: str | None, keys: Sequence[tuple[str, str, str]], *, fresh: bool = False
    ) -> dict[tuple[str, str, str], github_pr_status.BranchHead]:
        """Each branch's head as *user_id*'s account reads it; *fresh* reuses only this tick's."""
        credential, token = await self._github_credential(user_id)
        now = self._monotonic()
        # Reads without credentials share a small hourly allowance, so they come less often.
        reuse = (
            github_pr_status.PUBLIC_CACHE_TTL_S
            if credential == github_pr_status.PUBLIC_SCOPE
            else SCAN_SECONDS / 2
        )
        heads: dict[tuple[str, str, str], github_pr_status.BranchHead] = {}
        due = []
        for key in keys:
            read = self._branch_read.get((credential, key))
            if read is not None and (
                read[1] == self._scan_tick if fresh else now - read[0] < reuse
            ):
                heads[key] = read[2]
            else:
                due.append(key)
        if due:
            fetched = await github_pr_status.branch_heads(
                due,
                scope=credential,
                token=token,
                transport=self._github_transport,
                now=self._monotonic,
                deadline_s=MERGE_READ_DEADLINE_S,
            )
            for key, head in fetched.items():
                # A failed read is tried again next tick rather than reused.
                if head is not None:
                    self._branch_read[(credential, key)] = (now, self._scan_tick, head)
                heads[key] = head
        return heads

    async def _comparisons(
        self, user_id: str | None, pairs: Sequence[tuple[str, str, str, str]]
    ) -> dict[tuple[str, str, str, str], str | None]:
        """How each pair's head relates to its wait commit as *user_id*'s account reads it."""
        credential, token = await self._github_credential(user_id)
        found: dict[tuple[str, str, str, str], str | None] = {}
        due = []
        for pair in pairs:
            known = self._compared.get((credential, pair))
            if known is None:
                due.append(pair)
            else:
                found[pair] = known
        if due:
            fetched = await github_pr_status.commit_comparisons(
                due,
                scope=credential,
                token=token,
                transport=self._github_transport,
                now=self._monotonic,
                deadline_s=MERGE_READ_DEADLINE_S,
            )
            for pair, status in fetched.items():
                # A failed read is tried again next tick rather than kept.
                if status is not None:
                    self._compared[(credential, pair)] = status
                found[pair] = status
        return found

    def _recent(self, merged_at: object) -> bool:
        """A merge from the last day, so old merges don't wake every active ticket at once."""
        if not isinstance(merged_at, str):
            return False
        try:
            when = datetime.fromisoformat(merged_at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return False
        return self._clock() - when <= MERGED_RECENT_SECONDS

    @staticmethod
    def _triage_candidate(ticket: Ticket, initial: str | None) -> bool:
        return ticket.stage_id == initial and not any(
            label.get("key") in ("assignee", "waiting", "needs-human") for label in ticket.labels
        )

    @staticmethod
    def _triage_created(events: Sequence[PendingNotification]) -> PendingNotification | None:
        created = next(
            (event for event in events if event.kind == "created" and event.position == 0), None
        )
        if created is None:
            return None
        if created.actor.agent_id is not None or created.actor.session_id is not None:
            return None
        if any(
            not system_event(event)
            and (event.actor.agent_id is not None or event.actor.session_id is not None)
            for event in events
        ):
            return None
        return created

    @staticmethod
    def _triage_message(ticket: Ticket, stage_name: str, age: float) -> str:
        return (
            f"A ticket a person filed is still untriaged in {stage_name}, with no assignee:\n"
            f'- "{ticket.title[:80]}" (`{ticket.id}`), filed {max(1, int(age // 60))} min ago: '
            "no assignee"
            + (
                ""
                if any(label.get("key") == "kind" for label in ticket.labels)
                else " and no kind"
            )
            + "\nTriage it now: set `kind` and `assignee` and open that role's session, "
            "or move it on."
        )

    @classmethod
    def _assignee_name(cls, ticket: Ticket, roles: Mapping[str, str]) -> str:
        role = roles.get(assignee_role(ticket.labels))
        if role is not None:
            return role
        agent = agent_label(ticket.labels)
        reason = f"agent: {agent[:80]}" if agent else "a linked agent session"
        return f"{assignee_person(ticket.labels)} ({reason})"
