"""Approximate daily Factory spend per project, in integer micro-dollars.

Each server adds up its Factory sessions' costs in memory, per project, UTC day and
root session. About every :data:`FLUSH_SECONDS`, a flush adds each total to its
``cost_day`` document in place: a locked read of the document, an addition and a
write, in one short transaction per project
(:meth:`~omnigent.factory.beta.store.SqlAlchemyBetaFactoryStore.add_to_totals`).
Shutdown runs a last flush. The spend view reads only ``cost_day`` documents.

The totals are approximate while Factory is in beta, and the spend view says so:

- A crash loses what the server hadn't flushed yet, about the last 30 seconds.
- A normal shutdown can lose totals too. Its last flush writes what the store's write
  rate allows, and drops the totals the rate defers, because no flush comes after it.
  A server whose projects are busier than the write rate can build up a backlog of
  deferred totals, so this can be more than one flush's worth of spend.
- In the rare case that the database applies a commit but reports it as failed, and
  the transaction is retried, its amounts count twice.
- Only each day's totals are kept; there is no record of each turn's cost.
- A full buffer, a refused write or a failed flush drops amounts. This server counts
  them in :attr:`CostBuffer.dropped` and logs them at a bounded rate.

A total that can't be read is never written over: the flush leaves its document as
it is and drops that key's amount, and the spend view reports that it left totals
out.

Each session's part of a total is charged as well, when the total is written, to the
tickets the session is linked to at that moment, or its root session's when it has
none, shared evenly among them. The charges are added to ``cost_ticket`` documents, by
day and ticket, the same way, so a ticket's charge only grows. A charge is written
only after its day total, so the tickets' charges never add up past the totals; a cost
no link claims stays in ``cost_day`` alone, as the work no ticket asked for.

Only Factory sessions' costs reach the buffer. Before a flush reads anything, it
checks that Factory may be on anywhere on this server and that beta storage is
ready, and then asks the project's gate, which checks the project owner's
``factory`` flag and the project's opt-in. The session's own owner isn't asked, so
the costs of a member the project is shared with count toward its total. With
Factory off for the project, nothing is written or read.
"""

# No ``from __future__ import annotations``: FastAPI reads the route's annotations.
import asyncio
import logging
import math
import threading
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Annotated, Any, NamedTuple

from fastapi import APIRouter, Depends, Request

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope
from omnigent.factory.beta.kinds import DOC_KINDS
from omnigent.factory.beta.routes import BetaCaller, BetaGate
from omnigent.factory.beta.store import (
    ADD_MAX,
    PAGE_MAX,
    Additions,
    BetaStoreError,
    SqlAlchemyBetaFactoryStore,
    day_of,
)

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime, SessionCostDelta

_logger = logging.getLogger(__name__)

#: Seconds between two flushes of a server's buffered totals.
FLUSH_SECONDS = 30.0
#: Most totals one server holds, counting those a running flush is writing; a cost
#: for a further total is dropped.
BUFFER_MAX = 10_000
#: Least time between two warnings about dropped amounts.
DROP_LOG_SECONDS = 60.0
#: Seconds to join the timer; shutdown still waits for any running flush.
CLOSE_WAIT_SECONDS = 5.0
#: Most days one spend read covers: as long as a day's totals are kept.
SPEND_DAYS_MAX = 400
#: Most sessions one ticket-link read asks about.
LINK_SESSIONS_MAX = 100

_KIND = "cost_day"
_TICKET_KIND = "cost_ticket"
_FIELD = "micros"


def total_key(day: int, root: str) -> str:
    """The ``cost_day`` key of root session *root*'s total for *day*.

    The day comes first, as six digits, so the keys sort by day.
    """
    return f"{day:06d}:{root}"


class _Total(NamedTuple):
    """Where a buffered amount goes: one ``cost_day`` document."""

    workspace: int
    project: str
    day: int
    root: str

    @property
    def key(self) -> str:
        return total_key(self.day, self.root)


class _Charge(NamedTuple):
    """One session's part of a buffered total, charged to its tickets when the total is
    written."""

    workspace: int
    project: str
    day: int
    root: str
    session: str

    @property
    def of(self) -> _Total:
        """The total this charge is part of."""
        return _Total(self.workspace, self.project, self.day, self.root)


class _TicketTotal(NamedTuple):
    """Where a ticket's charge goes: one ``cost_ticket`` document."""

    workspace: int
    project: str
    day: int
    ticket: str

    @property
    def key(self) -> str:
        return total_key(self.day, self.ticket)


_Entry = _Total | _Charge | _TicketTotal


class CostBuffer:
    """This server's cost totals that aren't written yet, flushed every :data:`FLUSH_SECONDS`.

    A flush takes everything in the buffer at once, so two flushes never write the same
    amount, and flushes run one at a time. The totals a running flush took still count
    toward the buffer's capacity until it ends, so costs that arrive during a flush
    can't take the buffer past its limit. :meth:`close` stops the timer and runs a last
    flush.

    :param runtime: The runtime whose beta store and gates the flushes use.
    :param capacity: Most totals the buffer holds, counting those a running flush took.
    :param clock: Seconds since the epoch. A cost is dated when it's added.
    :param start: Whether to start the flush timer now.
    """

    def __init__(
        self,
        runtime: "FactoryRuntime",
        *,
        capacity: int = BUFFER_MAX,
        clock: Callable[[], float] = time.time,
        start: bool = True,
    ) -> None:
        self._runtime, self._capacity, self._clock = runtime, capacity, clock
        self._totals: dict[_Entry, int] = {}
        #: The totals a running flush took. They count toward the capacity until it ends.
        self._in_flight: dict[_Entry, int] = {}
        #: How many different totals are buffered or in flight, at most the capacity.
        self._held = 0
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._stop = threading.Event()
        self._closed = False
        #: Costs refused by the buffer, and totals that flushes couldn't write.
        self.dropped = 0
        #: Totals that flushes left untouched because their documents couldn't be read.
        self.unreadable = 0
        self._last_log = float("-inf")
        self._thread = threading.Thread(target=self._run, name="factory-cost", daemon=True)
        if start:
            self._thread.start()

    def add(self, event: "SessionCostDelta") -> None:
        """Add a priced turn's cost to its total. The caller has already passed the gate."""
        project = event.conversation.project_id
        if project is None:
            return
        day = event.day if event.day is not None else day_of(self._clock())
        root = event.conversation.root_conversation_id
        if not math.isfinite(event.delta_usd) or not DOC_KINDS[_KIND].key.matches(
            total_key(day, root)
        ):
            self._drop(1)
            return
        try:
            micros = (
                event.micro_usd
                if event.micro_usd is not None
                else round(event.delta_usd * 1_000_000)
            )
        except OverflowError:
            self._drop(1)
            return
        if not micros:
            return
        total = _Total(current_workspace_id(), project, day, root)
        charge = _Charge(total.workspace, project, day, root, event.conversation.id)
        with self._lock:
            # A cost for a total the buffer or a running flush already holds is always
            # added. A cost for a new total needs room under the capacity. A session's
            # charge goes with its total and takes no room of its own.
            held = total in self._totals or total in self._in_flight
            accepted = not self._closed and (held or self._held < self._capacity)
            if accepted:
                if not held:
                    self._held += 1
                self._totals[total] = self._totals.get(total, 0) + micros
                self._totals[charge] = self._totals.get(charge, 0) + micros
        if not accepted:
            self._drop(1)

    def pending(self, project_id: str, first_day: int, last_day: int) -> int:
        """Micro-dollars buffered for *project_id* from *first_day* through *last_day*.

        Totals a running flush took aren't counted: they're being written, so a read of
        the store sees them moments later.
        """
        workspace = current_workspace_id()
        with self._lock:
            return sum(
                micros
                for total, micros in self._totals.items()
                if type(total) is _Total
                and total.workspace == workspace
                and total.project == project_id
                and first_day <= total.day <= last_day
            )

    def flush(self) -> int:
        """Write every buffered total and its tickets' charges, and return how many day
        totals were written.

        Totals past the store's write rate go back into the buffer for the next flush,
        except at shutdown. Any other total that isn't written is dropped and counted.
        """
        with self._flush_lock:
            with self._lock:
                taken, self._totals = self._totals, {}
                self._in_flight = taken
                final = self._closed
            groups: dict[tuple[int, str], list[_Entry]] = {}
            for entry in taken:
                groups.setdefault((entry.workspace, entry.project), []).append(entry)
            written, retry = 0, dict[_Entry, int]()
            try:
                for (workspace, project), entries in groups.items():
                    added = self._write_all(
                        workspace,
                        project,
                        _KIND,
                        {entry: taken[entry] for entry in entries if type(entry) is _Total},
                        retry,
                        final,
                    )
                    written += len(added)
                    tickets = {
                        entry: taken[entry] for entry in entries if type(entry) is _TicketTotal
                    }
                    charges = [entry for entry in entries if type(entry) is _Charge]
                    # A charge waits with its total, and is charged only once the total is
                    # written, so the tickets' charges never add up past the day's totals.
                    for charge in charges:
                        if charge.of in retry:
                            retry[charge] = taken[charge]
                    self._charge(
                        workspace,
                        project,
                        {charge: taken[charge] for charge in charges if charge.of.key in added},
                        tickets,
                    )
                    self._write_all(workspace, project, _TICKET_KIND, tickets, retry, final)
            finally:
                self._put_back(retry)
            return written

    def _write_all[Amount: (_Total, _TicketTotal)](
        self,
        workspace: int,
        project: str,
        kind: str,
        amounts: dict[Amount, int],
        retry: dict[_Entry, int],
        final: bool,
    ) -> set[str]:
        """Add one project's amounts to their *kind* totals, and return the keys added.

        Totals past the write rate go into *retry*, unless the flush is *final*.
        """
        entries = list(amounts)
        added: set[str] = set()
        for start in range(0, len(entries), ADD_MAX):
            chunk = {entry.key: entry for entry in entries[start : start + ADD_MAX]}
            result = self._write(
                workspace, project, kind, {key: amounts[entry] for key, entry in chunk.items()}
            )
            if result is None:
                self._drop(len(chunk))
                continue
            added.update(result.added)
            self.unreadable += len(result.unreadable)
            if result.refused:
                from omnigent.factory.beta import hooks

                hooks.count_refused("BetaCapError", len(result.refused))
            lost = len(result.unreadable) + len(result.refused)
            if final:
                lost += len(result.deferred)
            else:
                retry.update((chunk[key], amounts[chunk[key]]) for key in result.deferred)
            if lost:
                self._drop(lost)
        return added

    def _charge(
        self,
        workspace: int,
        project: str,
        charges: dict[_Charge, int],
        tickets: dict[_TicketTotal, int],
    ) -> None:
        """Add each session's written cost to *tickets*, shared evenly among the tickets
        the session is linked to now, or its root session's when it has none.

        A cost no link claims stays in the day's totals alone, as the work no ticket asked
        for. So does one whose links can't be read.
        """
        if not charges:
            return
        sessions = sorted({id_ for charge in charges for id_ in (charge.session, charge.root)})
        links: dict[str, list[str]] = {}
        try:
            with background_scope(workspace):
                # Each read finishes at least one session, so this ends.
                while sessions:
                    found, done = self._runtime.tickets.session_ticket_links(
                        project, sessions[:LINK_SESSIONS_MAX]
                    )
                    links.update(found)
                    if not done:
                        # Not a session id the store keeps: nothing links it.
                        done = set(sessions[:LINK_SESSIONS_MAX])
                    sessions = [session for session in sessions if session not in done]
        except Exception as exc:  # noqa: BLE001 - charges are lossy, as totals are.
            _logger.warning("Couldn't read the ticket links for costs (%s)", type(exc).__name__)
            return
        key_format = DOC_KINDS[_TICKET_KIND].key
        for charge, micros in charges.items():
            claimed = [
                ticket
                for ticket in links.get(charge.session) or links.get(charge.root) or ()
                if key_format.matches(total_key(charge.day, ticket))
            ]
            if not claimed:
                continue
            for ticket, share in zip(claimed, split(micros, len(claimed)), strict=True):
                total = _TicketTotal(workspace, project, charge.day, ticket)
                tickets[total] = tickets.get(total, 0) + share

    def _put_back(self, retry: dict[_Entry, int]) -> None:
        """End a flush: put the totals it deferred back into the buffer.

        The deferred totals go first, since they are the oldest. Then the costs that
        arrived during the flush are added, within the capacity: a cost for a total
        already kept is always added to it, and a new total past the capacity is
        dropped and counted. A session's charge is kept with its total.
        """
        lost = 0
        with self._lock:
            newer, self._totals = self._totals, retry
            # Only day totals take room, as in :meth:`add`; a deferred ticket total is
            # part of a day total already written.
            held = sum(type(entry) is _Total for entry in retry)
            for entry, micros in newer.items():
                if type(entry) is _Charge:
                    keep = entry.of in self._totals
                elif entry in self._totals or type(entry) is _TicketTotal:
                    keep = True
                elif held < self._capacity:
                    keep, held = True, held + 1
                else:
                    keep = False
                    lost += 1
                if keep:
                    self._totals[entry] = self._totals.get(entry, 0) + micros
            self._in_flight = {}
            self._held = held
        if lost:
            self._drop(lost)

    def _write(
        self, workspace: int, project: str, kind: str, amounts: dict[str, int]
    ) -> Additions | None:
        """Add one project's amounts to their *kind* totals.

        :returns: What the store did with each key, or ``None`` when nothing was written
            because the gate is closed or the write failed.
        """
        runtime = self._runtime
        try:
            with background_scope(workspace):
                # The first two checks run no query. The project's gate then asks the
                # project owner's flag, not the session owner's, so a shared member's
                # costs count toward the project they worked in.
                if not (
                    runtime.may_be_enabled()
                    and runtime.beta_ready()
                    and runtime.beta_open(project)
                ):
                    return None
                return runtime.beta.add_to_totals(project, kind, amounts, field=_FIELD)
        except BetaStoreError as exc:
            from omnigent.factory.beta import hooks

            hooks.count_refused(type(exc).__name__)
            _logger.warning(
                "A Factory cost flush was refused and dropped (%s): %s",
                type(exc).__name__,
                exc,
            )
            return None
        except Exception as exc:  # noqa: BLE001 - beta totals are lossy and counted.
            # No traceback: the bounded drop warning also covers a long outage.
            _logger.warning("A Factory cost flush failed (%s)", type(exc).__name__)
            return None

    def _drop(self, count: int) -> None:
        with self._lock:
            self.dropped += count
            now = time.monotonic()
            if now - self._last_log < DROP_LOG_SECONDS:
                return
            self._last_log = now
            dropped = self.dropped
        _logger.warning("Dropped Factory cost amounts; this server has dropped %d", dropped)

    def _run(self) -> None:
        while not self._stop.wait(FLUSH_SECONDS):
            try:
                self.flush()
            except Exception:
                _logger.exception("A Factory cost flush failed")

    def close(self) -> None:
        """Stop the timer and write what's left. Costs added after this are dropped."""
        with self._lock:
            self._closed = True
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=CLOSE_WAIT_SECONDS)
        # Waits for a flush the timer may still be running, then writes the rest.
        self.flush()


def split(micros: int, ways: int) -> list[int]:
    """*micros* in *ways* whole shares that add back up to it."""
    share, rest = divmod(micros, ways)
    return [share + (1 if index < rest else 0) for index in range(ways)]


def record(runtime: "FactoryRuntime", event: "SessionCostDelta") -> None:
    """The cost callback: add a priced turn's cost to this server's buffer.

    It runs only after the event passed its gate. The buffer starts with the first cost
    and never after the runtime has started closing.
    """
    if runtime._cost_buffer_closed:
        return
    buffer = runtime._store(
        "cost_buffer", lambda: None if runtime._cost_buffer_closed else CostBuffer(runtime)
    )
    if buffer is not None:
        buffer.add(event)


def pending(runtime: "FactoryRuntime", project_id: str, first_day: int, last_day: int) -> int:
    """This server's unflushed costs for *project_id* in the day range; 0 without a buffer."""
    buffer = runtime._stores.get("cost_buffer")
    return buffer.pending(project_id, first_day, last_day) if buffer is not None else 0


def spend(
    store: SqlAlchemyBetaFactoryStore,
    project_id: str,
    *,
    days: int = 30,
    now: float | None = None,
) -> dict[str, Any]:
    """The project's integer micro-dollar totals for each UTC day of the last *days*.

    Days count days since the Unix epoch, and the window ends today. The window's
    ``cost_day`` documents are read as one range of keys, from the first day's to the
    last day's, a page at a time, so the number of queries grows with the number of
    totals and not with the number of days. Totals that can't be read are left out,
    and the result says so.

    :raises BetaStoreError: When *days* isn't between 1 and :data:`SPEND_DAYS_MAX`.
    """
    return spend_many(store, [project_id], days=days, now=now)[project_id]


def spend_many(
    store: SqlAlchemyBetaFactoryStore,
    project_ids: Sequence[str],
    *,
    days: int = 30,
    now: float | None = None,
) -> dict[str, dict[str, Any]]:
    """:func:`spend` for each of *project_ids*, by id as given, with every project's first
    page of totals read together and only a longer window's further pages read on their own.

    :raises BetaStoreError: When *days* isn't between 1 and :data:`SPEND_DAYS_MAX`.
    """
    if not 1 <= days <= SPEND_DAYS_MAX:
        raise BetaStoreError(f"days must be between 1 and {SPEND_DAYS_MAX}")
    today = day_of(time.time() if now is None else now)
    first = today - days + 1
    window = {"first_prefix": total_key(first, ""), "last_prefix": total_key(today, "")}
    if len(set(project_ids)) == 1:
        pages = {
            project_id: store.list_docs(project_id, _KIND, **window, limit=PAGE_MAX)
            for project_id in set(project_ids)
        }
    else:
        pages = store.list_docs_first_pages(list(project_ids), _KIND, **window, limit=PAGE_MAX)
    return {
        project_id: _window_spend(store, project_id, pages[project_id], window, first, today)
        for project_id in project_ids
    }


def _window_spend(
    store: SqlAlchemyBetaFactoryStore,
    project_id: str,
    page: Any,
    window: dict[str, str],
    first: int,
    today: int,
) -> dict[str, Any]:
    by_day = dict.fromkeys(range(first, today + 1), 0)
    key_format = DOC_KINDS[_KIND].key
    unreadable = 0
    # The keys run from the first day's key prefix through the last day's. Each page
    # starts past the last one's final key, and the project holds at most the kind's
    # cap of documents, so this ends.
    while True:
        unreadable += page.unreadable
        for doc in page.items:
            day = int(doc.key.partition(":")[0]) if key_format.matches(doc.key) else None
            micros = doc.payload.get(_FIELD)
            if day in by_day and doc.payload["v"] == 1 and type(micros) is int:
                by_day[day] += micros
            else:
                unreadable += 1
        if (after := page.next_cursor) is None:
            break
        page = store.list_docs(project_id, _KIND, **window, after=after, limit=PAGE_MAX)
    reasons = ["lossy_collection"]
    if unreadable:
        reasons.append("unreadable_totals")
    return {
        "unit": "micro_usd",
        "first_day": first,
        "last_day": today,
        "by_day": [{"day": day, "micros": micros} for day, micros in by_day.items()],
        "total_micros": sum(by_day.values()),
        "approximate": True,
        "approximation_reasons": reasons,
    }


def ticket_spend(
    store: SqlAlchemyBetaFactoryStore, project_id: str, first_day: int, last_day: int
) -> tuple[dict[str, int], int]:
    """Each ticket's integer micro-dollar charges from *first_day* through *last_day*,
    with how many charges couldn't be read.

    The window's ``cost_ticket`` documents are read as one range of keys a page at a
    time, as :func:`spend` reads the day totals.
    """
    key_format = DOC_KINDS[_TICKET_KIND].key
    by_ticket: dict[str, int] = {}
    unreadable, after = 0, None
    while True:
        page = store.list_docs(
            project_id,
            _TICKET_KIND,
            first_prefix=total_key(first_day, ""),
            last_prefix=total_key(last_day, ""),
            after=after,
            limit=PAGE_MAX,
        )
        unreadable += page.unreadable
        for doc in page.items:
            day, _, ticket = doc.key.partition(":")
            micros = doc.payload.get(_FIELD)
            if (
                key_format.matches(doc.key)
                and first_day <= int(day) <= last_day
                and doc.payload["v"] == 1
                and type(micros) is int
            ):
                by_ticket[ticket] = by_ticket.get(ticket, 0) + micros
            else:
                unreadable += 1
        if (after := page.next_cursor) is None:
            return by_ticket, unreadable


def add_routes(router: APIRouter, gate: BetaGate) -> None:
    """Mount the spend view, for anyone who can read the project."""

    @router.get("/v1/projects/{project_id}/factory/beta/spend")
    async def read_spend(
        request: Request,
        caller: Annotated[BetaCaller, Depends(gate.project())],
        days: int = 30,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            spend, request.app.state.factory.beta, caller.project.id, days=days
        )
