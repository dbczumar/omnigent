"""The auditor's review passes: one turn in its long-lived session, on a schedule and on demand.

Every Omni Agent's auditor keeps one session. A pass is a turn delivered into it: due
every interval (15 minutes), or sooner when :func:`request_audit_pass` names a sign that
something went wrong. A pass is recorded only once its turn is accepted, so a pass that a
restart or a refusal interrupted runs again on the next tick, and a repeat of the same
pass is one turn: its id is the last recorded pass's time.

The last pass's time lives in the project's Factory settings, so a restart neither skips
nor doubles a pass. An on-demand request is held in memory until its pass runs; a request
lost to a restart waits for the next scheduled pass.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope, project_owner_scope
from omnigent.factory.instructions import fenced_data
from omnigent.factory.project_settings import AUDIT_LAST_PASS_SETTING
from omnigent.factory.ticket_store import parse_id
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.auditor import AUDITOR_IDENTITY_UUID
from omnigent.planes.api import TurnDeliveryRequest
from omnigent.planes.project_records import factory_settings, retired_identities
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.planes.api import TurnDelivery

_logger = logging.getLogger(__name__)

#: How often a pass is due, in seconds.
PASS_INTERVAL_S = 15 * 60
#: How often the loop looks, in seconds. Short enough that an on-demand pass starts in time.
PASS_TICK_S = 30.0
# Writes stamped slightly before a pass's time, by a server whose clock runs behind, still count.
_CHANGE_MARGIN_S = 60
#: The environment variable that sets the interval, in seconds, for tests.
PASS_INTERVAL_ENV = "OMNIGENT_AUDITOR_PASS_SECONDS"
#: The environment variable that turns the loop off when set to ``0``.
PASSES_ENV = "OMNIGENT_AUDITOR_PASSES"
#: The most projects one tick reads auditors for.
PASS_PROJECTS_MAX = 1000
#: A request is due once it has been quiet for a tick, but no later than this, so a burst
#: that keeps arriving still gets its pass.
REQUEST_MAX_WAIT_S = 60.0
#: The longest sign text a pass names.
_REASON_MAX_CHARS = 200
_LINKS_MAX = 20
#: The origin a pass turn is saved under.
PASS_ORIGIN = "auditor-pass"


def passes_enabled() -> bool:
    """Whether the server runs the pass loop (on unless the environment turns it off)."""
    return os.environ.get(PASSES_ENV, "1").strip() != "0"


def pass_interval_seconds() -> float:
    """The interval between scheduled passes: 15 minutes, unless the environment sets it."""
    raw = os.environ.get(PASS_INTERVAL_ENV)
    try:
        value = float(raw) if raw else PASS_INTERVAL_S
    except ValueError:
        return PASS_INTERVAL_S
    return value if value > 0 else PASS_INTERVAL_S


@dataclass
class _Request:
    reason: str
    links: tuple[str, ...]
    first_at: float
    last_at: float


class AuditorPasses:
    """Deliver each Omni Agent auditor's passes on the server's schedule.

    :param factory: The Factory runtime.
    :param delivery: Delivers a turn into a session.
    :param start_role: Starts a board role's session, as ticket workers' ``start_role``
        does, and returns its session id or ``None``.
    :param owned_projects: Batch lookup of the projects this replica runs passes for.
    """

    def __init__(
        self,
        factory: FactoryRuntime,
        delivery: TurnDelivery,
        start_role: Callable[[Project, str], Awaitable[str | None]],
        *,
        owned_projects: Callable[[list[str]], Awaitable[list[str]]] | None = None,
        owner_scope: Callable[[str | None], AbstractContextManager[object]] | None = None,
        interval_s: float | None = None,
        tick_s: float | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._factory = factory
        self._delivery = delivery
        self._start_role = start_role
        self._owned_projects = owned_projects
        self._owner_scope = owner_scope
        self._cursor: tuple[int, str] | None = None
        self._interval = interval_s if interval_s is not None else pass_interval_seconds()
        self._tick = tick_s if tick_s is not None else min(PASS_TICK_S, self._interval)
        self._clock = clock
        self._task: asyncio.Task[None] | None = None
        self._lock = threading.Lock()
        self._requests: dict[str, _Request] = {}

    def start(self) -> None:
        async def run() -> None:
            while True:
                await asyncio.sleep(self._tick)
                try:
                    await self.check_once()
                except Exception:
                    _logger.exception("Auditor pass check failed")

        self._task = asyncio.create_task(run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def request(self, project_id: str, reason: str, links: Sequence[str] = ()) -> None:
        """Ask for a pass on *project_id*'s auditor soon. Requests that arrive together make
        one pass; any thread may call this."""
        key = parse_id(project_id)
        if key is None:
            return
        now = self._clock()
        text = " ".join(reason.split())[:_REASON_MAX_CHARS] or "requested"
        named = tuple(" ".join(link.split())[:500] for link in links[:_LINKS_MAX] if link)
        with self._lock:
            pending = self._requests.get(key)
            first = pending.first_at if pending is not None else now
            self._requests[key] = _Request(text, named, first_at=first, last_at=now)

    async def check_once(self) -> None:
        """Run the passes that are due now, one bounded page of projects per tick."""
        if not self._factory.background_enabled():
            return
        now = self._clock()
        page = await asyncio.to_thread(
            self._factory.identities.projects_with_identity_page,
            AUDITOR_IDENTITY_UUID,
            after=self._cursor,
            limit=PASS_PROJECTS_MAX,
        )
        # A short page ends the rotation; the next tick starts again from the first project.
        self._cursor = page[-1] if len(page) == PASS_PROJECTS_MAX else None
        if not page:
            return
        if self._owned_projects is not None:
            owned = set(await self._owned_projects([project_id for _, project_id in page]))
            page = [
                (workspace, project_id) for workspace, project_id in page if project_id in owned
            ]
        by_workspace: dict[int, list[str]] = {}
        for workspace, project_id in page:
            by_workspace.setdefault(workspace, []).append(project_id)
        for workspace, ids in by_workspace.items():
            # Each workspace's projects are read and passed in that workspace's scope.
            with background_scope(workspace):
                try:
                    projects = await asyncio.to_thread(self._agent_projects, ids)
                except Exception:
                    _logger.warning("Auditor passes skipped a workspace", exc_info=True)
                    continue
                for project in projects:
                    try:
                        await self._pass_for(project, now)
                    except Exception:
                        _logger.warning("Auditor passes skipped a project", exc_info=True)

    def _agent_projects(self, ids: list[str]) -> list[Project]:
        """The Omni Agent projects among *ids* with Factory on, their auditor not retired,
        read in one batch."""
        found = self._factory.projects(ids)
        turned_on = self._factory.settings.projects_turned_on(
            {project.id: project.config for project in found.values()}
        )
        return [
            project
            for project in found.values()
            if project.id in turned_on
            and agent_block(project.config) is not None
            and AUDITOR_IDENTITY_UUID not in retired_identities(factory_settings(project.config))
            and self._factory.enabled_for(project.user_id)
        ]

    def _due(self, project_id: str, last: int, now: float) -> bool:
        with self._lock:
            pending = self._requests.get(project_id)
        if pending is not None and (
            now - pending.last_at >= self._tick or now - pending.first_at >= REQUEST_MAX_WAIT_S
        ):
            return True
        return now - last >= self._interval

    async def _pass_for(self, project: Project, now: float) -> None:
        # The pass acts as the project's owner, as the other background loops do.
        scope = await project_owner_scope(self._factory, project, self._owner_scope)
        with scope:
            await self._pass_for_owner(project, now)

    async def _pass_for_owner(self, project: Project, now: float) -> None:
        last = factory_settings(project.config).get(AUDIT_LAST_PASS_SETTING)
        if not isinstance(last, int) or isinstance(last, bool):
            # The first look starts the interval, so an existing agent doesn't pass at once.
            await asyncio.to_thread(
                self._factory.settings.record_audit_pass, project.id, expected=None, at=int(now)
            )
            return
        if not self._due(project.id, last, now):
            return
        with self._lock:
            pending = self._requests.get(project.id)
        if pending is None and not await self._changed_since(project, last):
            # A scheduled pass with nothing new to review advances the time and spends no turn.
            # A person's request always runs.
            await asyncio.to_thread(
                self._factory.settings.record_audit_pass, project.id, expected=last, at=int(now)
            )
            return
        try:
            session_id = await self._session_for(project)
            if session_id is None:
                return
            reason = pending.reason if pending is not None else None
            links = pending.links if pending is not None else ()
            # One id per recorded pass: a retry of this pass is the same turn.
            stable_id = hashlib.sha256(
                f"auditor-pass-v1:{project.id}:{last}".encode()
            ).hexdigest()[:32]
            accepted = await self._delivery.deliver(
                session_id,
                _request(project, stable_id, _pass_text(reason, last, links)),
            )
        except Exception:
            _logger.warning("Couldn't deliver an auditor pass to %s", project.id, exc_info=True)
            return
        if accepted is None and not await asyncio.to_thread(
            _pass_saved, self._factory, session_id, stable_id
        ):
            # Deferred: nothing was taken, so the next tick sends the same pass again.
            return
        # Saved, or refused (as at the spend limit, which starting it again wouldn't fix).
        recorded = await asyncio.to_thread(
            self._factory.settings.record_audit_pass, project.id, expected=last, at=int(now)
        )
        if recorded:
            with self._lock:
                if self._requests.get(project.id) is pending:
                    self._requests.pop(project.id, None)

    async def _changed_since(self, project: Project, last: int) -> bool:
        """Whether a ticket or a session other than the auditor's own changed since *last*.
        A store that can't tell counts as changed."""

        # A margin covers clock skew between the servers that stamp writes and this one.
        since = last - _CHANGE_MARGIN_S

        def changed() -> bool:
            if self._factory.tickets.project_changed_since(project.id, since):
                return True
            store = self._factory.conversation_store
            return store is None or store.project_sessions_updated_since(
                project.id,
                since,
                exclude=(PROJECT_IDENTITY_LABEL_KEY, AUDITOR_IDENTITY_UUID),
            )

        return await asyncio.to_thread(changed)

    async def _session_for(self, project: Project) -> str | None:
        """The auditor's session to deliver to, starting it if it has none; ``None`` while
        it's mid-turn or can't start."""
        identity = await asyncio.to_thread(
            self._factory.identities.get_identity, project.id, AUDITOR_IDENTITY_UUID
        )
        if identity is None:
            return None
        live = await asyncio.to_thread(self._factory.live_identity_session, project, identity)
        if live is not None:
            return None if live.live_status == "running" else live.id
        try:
            return await self._start_role(project, AUDITOR_IDENTITY_UUID)
        except Exception:
            _logger.warning("Couldn't start the auditor for %s", project.id, exc_info=True)
            return None


def _request(project: Project, stable_id: str, text: str) -> TurnDeliveryRequest:
    return TurnDeliveryRequest(
        workspace_id=current_workspace_id(),
        project_id=project.id,
        user_id=project.user_id,
        stable_id=stable_id,
        text=text,
        automatic=PASS_ORIGIN,
        label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
    )


def _pass_saved(factory: FactoryRuntime, session_id: str, stable_id: str) -> bool:
    """Whether the session's store holds the pass although delivery returned ``None``: the
    plane saves a turn it holds for the host to wake, and that is not a deferral."""
    store = factory.conversation_store
    if store is None:
        return False
    return store.get_item(session_id, stable_id) is not None or store.factory_delivery_saved(
        session_id, stable_id
    )


def _pass_text(reason: str | None, last: int, links: Sequence[str]) -> str:
    since = datetime.fromtimestamp(last, UTC).isoformat(timespec="seconds")
    lines = [
        f"Audit pass ({'requested' if reason is not None else 'scheduled'}): review what's new "
        f"since {since}. Follow your auditor guidance for this pass."
    ]
    if reason is not None:
        lines.append(fenced_data("AUDIT_REASON", "What asked for this pass", reason))
    if links:
        lines.append(fenced_data("AUDIT_LINKS", "Links the sign named", "\n".join(links)))
    return "\n\n".join(lines)


_installed: AuditorPasses | None = None


def install(passes: AuditorPasses | None) -> None:
    """Make *passes* the loop :func:`request_audit_pass` reaches; ``None`` removes it."""
    global _installed
    _installed = passes


def request_audit_pass(project_id: str, reason: str, links: Sequence[str] = ()) -> None:
    """Ask for an audit pass on *project_id*'s auditor, starting within about a minute.

    *reason* says what the sign was and *links* name the work it came from. Does nothing
    when the loop isn't running, as on a server without Factory.
    """
    passes = _installed
    if passes is None:
        return
    passes.request(project_id, reason, links)


__all__ = [
    "PASSES_ENV",
    "PASS_INTERVAL_ENV",
    "PASS_INTERVAL_S",
    "AuditorPasses",
    "install",
    "pass_interval_seconds",
    "passes_enabled",
    "request_audit_pass",
]
