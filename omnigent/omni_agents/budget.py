"""An agent at its monthly spend limit: one heads-up near it, a pause at it, and resuming.

An agent's optional monthly limit (set on its Settings page or through its budget tool)
is checked against the month's spend (:mod:`omnigent.factory.agent_spend`) plus the costs
this server hasn't flushed yet:

- **Near the limit (80%)**, the agent's board gets one "waiting on you" task for its
  owner and Managers: raise the limit, or let new work wait until next month. There is
  one per month and limit, and it closes once it's answered or the limit changes. Once
  spend reaches the limit it says so, and raising the limit is its only answer. It's
  a system item: no session is woken by it, and a person's answer to it doesn't wake the
  coordinator either; the budget watch closes it.
- **At the limit**, the agent's own team (its role sessions and the helpers they start)
  stops taking work:

  - no role session starts on its board (:func:`start_refusal`);
  - no Factory turn is delivered to a team session, so coordinators aren't woken for
    new tickets and workers aren't handed comments (:class:`BudgetGatedDelivery`);
  - a team session that ends a turn is stopped (:class:`BudgetWatch`), so running work
    finishes its current turn and then waits;
  - the agent's open tasks say they're paused in their hover (:func:`paused_reason`).
  - a task its chat hands to another agent isn't sent to that agent, whose work would
    spend past this limit; it's sent when budget frees up.

  A person's chat with the agent (its front lead) isn't part of the team and keeps
  answering. Urgent work pauses like any other.
- **When budget frees up** (a raised or removed limit, or a new month), paused work
  resumes in :func:`resume_order`: by priority, then earliest target date, then oldest,
  taking turns between requesters at each priority. Each ticket's worker is brought
  back and told to carry on. Only tickets with no worker to bring back are put to the
  coordinator, in one short turn to triage them. Resuming is idempotent: every message
  has a stable id for the month and limit.

Nothing new is stored: whether an agent is paused is read from its spend and limit.
Spend is approximate, as Factory's is, so an agent can go a little past its limit
before its sessions stop.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import datetime
import hashlib
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.factory.agent_spend import (
    month_spend,
    month_spends,
    month_window,
    unflushed_spend,
)
from omnigent.factory.asks import ASK_EVENT, ASK_RESPONDERS_MAX, ASK_REWORDED_PAYLOAD_KEY
from omnigent.factory.background import background_scope
from omnigent.factory.priority import priority_rank
from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL, label_values
from omnigent.factory.stages import CANCELLED, project_stages
from omnigent.factory.stall import held_for_go
from omnigent.factory.system_actors import BUDGET_AGENT_ID
from omnigent.omni_agents import agent_block, agent_name
from omnigent.omni_agents.hand_offs import hand_off_held
from omnigent.omni_agents.scope import TASK_LABEL_KEY, is_team_session
from omnigent.planes.project_records import EventActor, Ticket, TicketChange, factory_settings
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

if TYPE_CHECKING:
    from fastapi import FastAPI

    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime, SessionTurnEnd, TicketActivityChange
    from omnigent.planes.api import TurnDelivery, TurnDeliveryRequest

_logger = logging.getLogger(__name__)

#: The label on the "near the limit" task, valued ``YYYY-MM:<limit micros>``.
BUDGET_LABEL = "omni-budget"
#: How much of the limit has to be spent for the heads-up, in percent.
NEAR_LIMIT_PERCENT = 80
#: What a paused task's row says it waits on.
PAUSED_BUDGET = "budget"
#: How long one read of an agent's budget is reused. Gates read it on every delivery.
BUDGET_CACHE_SECONDS = 5.0
#: Most pages of open tickets one resume or item search reads, a hundred at a time.
TICKET_PAGES_MAX = 10

RAISE_OPTION = "Raise the limit"
WAIT_OPTION = "Let new work wait until next month"

AT_LIMIT_MESSAGE = (
    "This agent has reached its monthly spend limit, so its new work waits until next "
    "month or until a Manager raises the limit"
)


@dataclass(frozen=True)
class Budget:
    """An agent's spend this month against its limit, in micro-dollars."""

    month: str
    limit_micros: int | None
    spent_micros: int

    @property
    def near_limit(self) -> bool:
        return self.limit_micros is not None and (
            self.spent_micros * 100 >= self.limit_micros * NEAR_LIMIT_PERCENT
        )

    @property
    def at_limit(self) -> bool:
        return self.limit_micros is not None and self.spent_micros >= self.limit_micros

    @property
    def key(self) -> str:
        """The month and limit, which the heads-up and resume messages are kept once for."""
        return f"{self.month}:{self.limit_micros if self.limit_micros is not None else 'none'}"


def limit_of(project: Project) -> int | None:
    """The agent's monthly limit, or ``None`` without one (or for any other project)."""
    block = agent_block(project.config)
    limit = block.get("monthly_limit_micros") if block is not None else None
    return limit if type(limit) is int and limit > 0 else None


_cache: dict[tuple[int, str, int], tuple[float, Budget]] = {}
_cache_lock = threading.Lock()


def _workspace() -> int:
    from omnigent.db.db_models import current_workspace_id

    return current_workspace_id()


def forget(project_id: str) -> None:
    """Drop cached reads for *project_id*, as after its limit changes."""
    with _cache_lock:
        for key in [key for key in _cache if key[1] == project_id]:
            del _cache[key]


def read_budget(
    factory: FactoryRuntime,
    project: Project,
    *,
    now: float | None = None,
    fresh: bool = False,
) -> Budget | None:
    """*project*'s budget this month, or ``None`` when it isn't an agent's board.

    An agent without a limit is never near or at it, and costs no spend read.
    """
    if agent_block(project.config) is None:
        return None
    clock = time.time() if now is None else now
    month = month_window(clock)[0]
    limit = limit_of(project)
    if limit is None:
        return Budget(month, None, 0)
    key = (_workspace(), project.id, limit)
    if not fresh and now is None:
        with _cache_lock:
            cached = _cache.get(key)
        if cached is not None and clock - cached[0] < BUDGET_CACHE_SECONDS:
            if cached[1].month == month:
                return cached[1]
    budget = Budget(month, limit, month_spent(factory, project, now=clock))
    if now is None:
        with _cache_lock:
            _cache[key] = (clock, budget)
    return budget


def read_budgets(factory: FactoryRuntime, projects: Sequence[Project]) -> dict[str, Budget | None]:
    """:func:`read_budget` for each of *projects*, by id, with the spend of those not cached
    read together rather than one read each."""
    clock = time.time()
    month = month_window(clock)[0]
    budgets: dict[str, Budget | None] = {}
    missing: dict[str, tuple[Project, int, tuple[Any, ...]]] = {}
    for project in projects:
        if agent_block(project.config) is None:
            budgets[project.id] = None
            continue
        limit = limit_of(project)
        if limit is None:
            budgets[project.id] = Budget(month, None, 0)
            continue
        key = (_workspace(), project.id, limit)
        with _cache_lock:
            cached = _cache.get(key)
        if cached is not None and clock - cached[0] < BUDGET_CACHE_SECONDS:
            if cached[1].month == month:
                budgets[project.id] = cached[1]
                continue
        missing[project.id] = (project, limit, key)
    spent = months_spent(factory, [project for project, _, _ in missing.values()], now=clock)
    for project_id, (_project, limit, key) in missing.items():
        budget = Budget(month, limit, spent[project_id])
        with _cache_lock:
            _cache[key] = (clock, budget)
        budgets[project_id] = budget
    return budgets


def month_spent(factory: FactoryRuntime, project: Project, *, now: float) -> int:
    """This month's spend on *project*, counting cost the buffer hasn't written yet."""
    return months_spent(factory, [project], now=now)[project.id]


def months_spent(
    factory: FactoryRuntime, projects: Sequence[Project], *, now: float
) -> dict[str, int]:
    """:func:`month_spent` for each of *projects*, by id, their spend read together."""
    if not projects:
        return {}
    views = month_spends(factory, [project.id for project in projects], now=now)
    spent: dict[str, int] = {}
    for project in projects:
        view = views[project.id]
        spent[project.id] = int(view["spent_micros"])
        if view["tracked"]:
            spent[project.id] += unflushed_spend(factory, project.id, now=now)
    return spent


def previous_month_at_limit(factory: FactoryRuntime, project: Project, *, now: float) -> bool:
    """Whether last month's spend reached the agent's current limit."""
    limit = limit_of(project)
    if limit is None:
        return False
    today = datetime.datetime.fromtimestamp(now, tz=datetime.UTC).date()
    last_of_previous = today.replace(day=1) - datetime.timedelta(days=1)
    end = datetime.datetime.combine(
        last_of_previous, datetime.time(12), tzinfo=datetime.UTC
    ).timestamp()
    return bool(month_spend(factory, project.id, now=end)["spent_micros"] >= limit)


def at_limit(factory: FactoryRuntime, project: Project) -> bool:
    budget = read_budget(factory, project)
    return budget is not None and budget.at_limit


def start_refusal(factory: FactoryRuntime, project: Project) -> str | None:
    """Why no role session may start on *project* now, or ``None`` when one may."""
    return AT_LIMIT_MESSAGE if at_limit(factory, project) else None


def holds_delivery(factory: FactoryRuntime, project_id: str, session_id: str) -> bool:
    """Whether a Factory turn for *session_id* waits: its agent is at its limit and the
    session is part of the agent's team, not a person's chat."""
    project = factory.project(project_id, refresh_gate=False)
    if project is None or limit_of(project) is None or not at_limit(factory, project):
        return False
    session = factory.session_conversation(session_id, label_keys=(PROJECT_IDENTITY_LABEL_KEY,))
    return session is not None and is_team_session(factory, session)


def is_budget_item(ticket: Ticket) -> bool:
    return BUDGET_LABEL in label_values(ticket.labels)


def paused_reason(
    ticket: Ticket, *, done: bool, waiting: bool, budget: Budget | None
) -> str | None:
    """``"budget"`` for an open task its agent's limit holds back, else ``None``.

    A task waiting on a person's answer waits on them, not on the budget.
    """
    if budget is None or not budget.at_limit or done or waiting or is_budget_item(ticket):
        return None
    return PAUSED_BUDGET


def _target_date(ticket: Ticket) -> str:
    from omnigent.factory.global_tasks import TARGET_DATE_LABEL

    value = label_values(ticket.labels).get(TARGET_DATE_LABEL) or ""
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except ValueError:
        # No date, or one that isn't a date, sorts after every real date.
        return "9999-12-31"


def resume_order(tickets: Iterable[Ticket]) -> list[Ticket]:
    """Paused work in the order it resumes.

    By priority (Urgent first, no priority last), then earliest target date, then
    oldest. Within each priority, requesters take turns: each round takes every
    requester's next ticket, earliest first, so one requester's pile doesn't hold back
    everyone else's work at the same priority.
    """
    by_rank: dict[int, list[Ticket]] = {}
    for ticket in tickets:
        by_rank.setdefault(priority_rank(ticket.priority), []).append(ticket)
    ordered: list[Ticket] = []
    for rank in sorted(by_rank):

        def key(ticket: Ticket) -> tuple[str, int, str]:
            return (_target_date(ticket), ticket.created_at, ticket.id)

        queues: dict[str | None, deque[Ticket]] = {}
        for ticket in sorted(by_rank[rank], key=key):
            queues.setdefault(ticket.requested_by, deque()).append(ticket)
        while queues:
            heads = sorted(queues.items(), key=lambda item: key(item[1][0]))
            for requester, queue in heads:
                ordered.append(queue.popleft())
                if not queue:
                    del queues[requester]
    return ordered


def _open_tickets(factory: FactoryRuntime, project: Project) -> list[Ticket]:
    board = project_stages(factory_settings(project.config)).stages
    open_ids = [stage.id for stage in board if not stage.is_complete]
    tickets: list[Ticket] = []
    after = None
    for _ in range(TICKET_PAGES_MAX):
        page = factory.tickets.scan_ticket_page(project.id, open_ids, after=after)
        tickets.extend(page.items)
        after = page.next_cursor
        if after is None:
            break
    return tickets


def _budget_items(factory: FactoryRuntime, project: Project, *, every_stage: bool) -> list[Ticket]:
    board = project_stages(factory_settings(project.config)).stages
    stage_ids = [stage.id for stage in board if every_stage or not stage.is_complete]
    items: list[Ticket] = []
    after = None
    for _ in range(TICKET_PAGES_MAX):
        page = factory.tickets.scan_ticket_page(project.id, stage_ids, after=after)
        items.extend(ticket for ticket in page.items if is_budget_item(ticket))
        after = page.next_cursor
        if after is None:
            break
    return items


def _done_stage(project: Project) -> str | None:
    ends = project_stages(factory_settings(project.config)).end_stages
    return next(
        (stage.id for stage in ends if stage.outcome != CANCELLED),
        ends[0].id if ends else None,
    )


def _named(project: Project) -> str:
    # The ask also shows in the creator's panel, where "This agent" reads as the creator.
    return agent_name(project.name, project.config)


_NEAR_TITLE_SUFFIX = " is near its monthly spend limit"


def _near_title(project: Project) -> str:
    return _named(project) + _NEAR_TITLE_SUFFIX


#: The "near" title items filed before titles named the agent.
_UNNAMED_NEAR_TITLE = "This agent" + _NEAR_TITLE_SUFFIX


def _title(project: Project, budget: Budget) -> str:
    if budget.at_limit:
        return f"{_named(project)} has reached its monthly spend limit"
    return _near_title(project)


def _options(budget: Budget) -> list[str]:
    # At the limit new work already waits, so waiting is no longer a choice to offer.
    return [RAISE_OPTION] if budget.at_limit else [RAISE_OPTION, WAIT_OPTION]


def _question(project: Project, budget: Budget) -> str:
    # Everyone the board is shared with reads its tickets, and spend is only for the owner
    # and Managers, so the amounts stay on the Settings page.
    assert budget.limit_micros is not None
    if budget.at_limit:
        return (
            f"{_named(project)} has reached its monthly spend limit, so its new work is "
            "paused until next month. Raise the limit to resume it?"
        )
    return (
        f"{_named(project)} is near its monthly spend limit. Raise the limit, or let new "
        "work wait until next month?"
    )


#: The last line of the description, which people read. Agents' own rule is in their guidance.
_DESCRIPTION_TAIL = "This task is for the agent's owner and Managers."


def _description(budget: Budget) -> str:
    if budget.at_limit:
        return (
            "This agent has reached its monthly spend limit, so its new work is paused: no new "
            "sessions start, and running ones stop after their current turn. Chat keeps "
            "answering.\n\n"
            "To resume the paused work, raise the limit on the agent's Settings page, or ask "
            "the agent in chat to raise it. Otherwise it resumes next month.\n\n"
            + _DESCRIPTION_TAIL
        )
    return (
        "This agent is close to its monthly spend limit. At the limit its new work waits: "
        "no new sessions start, and running ones stop after their current turn. Chat keeps "
        "answering.\n\n"
        "To keep work going, raise the limit on the agent's Settings page, or ask the agent "
        "in chat to raise it. Or let new work wait until next month.\n\n" + _DESCRIPTION_TAIL
    )


_item_lock = threading.Lock()
_items_known: set[tuple[int, str, str]] = set()


def ensure_item(factory: FactoryRuntime, project: Project, budget: Budget) -> Ticket | None:
    """File the month's "near the limit" task once; returns it when this call filed it."""
    if not budget.near_limit:
        return None
    from omnigent.omni_agents.tools import _managers

    marker = (_workspace(), project.id, budget.key)
    with _item_lock:
        if marker in _items_known:
            return None
        # A restarted server finds the item it filed before.
        if any(
            label_values(ticket.labels).get(BUDGET_LABEL) == budget.key
            for ticket in _budget_items(factory, project, every_stage=True)
        ):
            _items_known.add(marker)
            return None
        question = _question(project, budget)
        owner = project.user_id
        try:
            managers = _managers(factory, project)
        except Exception:
            _logger.warning("Asking only the owner about %s's limit", project.id, exc_info=True)
            managers = []
        responders = list(dict.fromkeys([owner, *managers]))[:ASK_RESPONDERS_MAX]
        stages = project_stages(factory_settings(project.config))
        ticket, events, _ = factory.tickets.create_ticket_recording(
            project.id,
            title=_title(project, budget),
            description=_description(budget),
            actor=EventActor(agent_id=BUDGET_AGENT_ID),
            stage_id=stages.initial.id,
            labels=[
                {"key": TASK_LABEL_KEY, "value": ""},
                {"key": BUDGET_LABEL, "value": budget.key},
                {"key": NEEDS_HUMAN_LABEL, "value": question[:200]},
            ],
            requested_by=owner,
            events=[
                (
                    "ask",
                    {
                        "reason": "question",
                        "responders": [user for user in responders if user],
                        "question": question,
                        "options": _options(budget),
                    },
                )
            ],
        )
        _items_known.add(marker)
    factory.ticket_events_written(ticket, events)
    _logger.info("Filed the budget heads-up %s for agent %s", ticket.id, project.id)
    return ticket


_items_reached: set[tuple[int, str, str]] = set()


def mark_item_reached(factory: FactoryRuntime, project: Project, budget: Budget) -> bool:
    """Reword the month's open "near" heads-up once spend reaches its limit.

    It's filed once per month and limit, so without this it would still say "near" after
    the limit is passed. An answered or closed one is left as it is.
    """
    if not budget.at_limit:
        return False
    marker = (_workspace(), project.id, budget.key)
    if marker in _items_reached:
        return False
    stages = project_stages(factory_settings(project.config))
    title = _title(project, budget)
    question = _question(project, budget)
    changed = False
    items = _budget_items(factory, project, every_stage=False)
    # Set before writing, so an item that can't take the edit isn't retried every turn.
    _items_reached.add(marker)
    for ticket in items:
        if label_values(ticket.labels).get(BUDGET_LABEL) != budget.key:
            continue

        def edit(_project: Any, locked: Ticket, latest: Any) -> TicketChange:
            stage = stages.get(locked.stage_id)
            unanswered = NEEDS_HUMAN_LABEL in label_values(locked.labels)
            if (stage is not None and stage.is_complete) or not unanswered:
                return TicketChange()
            # Only the wording this module wrote at 80%, under whatever name the agent had
            # then; a title a person reworded stays.
            if not locked.title.endswith(_NEAR_TITLE_SUFFIX):
                return TicketChange()
            labels = [
                {**label, "value": question[:200]}
                if label.get("key") == NEEDS_HUMAN_LABEL
                else label
                for label in locked.labels
            ]
            ask = dict(latest.payload) if latest is not None else {"reason": "question"}
            return TicketChange(
                title=title,
                description=_description(budget),
                labels=labels,
                payload={"system_actor": "budget"},
                events=[
                    (
                        ASK_EVENT,
                        {
                            **ask,
                            "question": question,
                            "options": _options(budget),
                            ASK_REWORDED_PAYLOAD_KEY: True,
                        },
                    )
                ],
            )

        written = factory.tickets.edit_ticket(
            project.id,
            ticket.id,
            actor=EventActor(agent_id=BUDGET_AGENT_ID),
            edit=edit,
            latest_kind=ASK_EVENT,
        )
        if written is not None and written[1]:
            factory.ticket_events_written(written[0], written[1])
            _logger.info("Budget heads-up %s now says the limit is reached", ticket.id)
            changed = True
    return changed


def close_item(factory: FactoryRuntime, project: Project, ticket: Ticket, text: str) -> bool:
    """Move an open budget item to its board's done stage; ``False`` if it already moved."""
    done = _done_stage(project)
    if done is None:
        return False
    stages = project_stages(factory_settings(project.config))

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        stage = stages.get(locked.stage_id)
        if stage is not None and stage.is_complete:
            return TicketChange()
        labels = [label for label in locked.labels if label.get("key") != NEEDS_HUMAN_LABEL]
        return TicketChange(
            stage_id=done,
            labels=labels,
            payload={"text": text, "system_actor": "budget"},
        )

    written = factory.tickets.edit_ticket(
        project.id, ticket.id, actor=EventActor(agent_id=BUDGET_AGENT_ID), edit=edit
    )
    if written is None or not written[1]:
        return False
    factory.ticket_events_written(written[0], written[1])
    return True


def close_items(
    factory: FactoryRuntime, project: Project, text: str, *, keep: str | None = None
) -> int:
    """Close the open heads-ups, except one asking about *keep*'s month and limit."""
    closed = 0
    for ticket in _budget_items(factory, project, every_stage=False):
        if keep is not None and label_values(ticket.labels).get(BUDGET_LABEL) == keep:
            continue
        with contextlib.suppress(Exception):
            closed += close_item(factory, project, ticket, text)
    return closed


def _stable_id(session_id: str, what: str, key: str) -> str:
    return hashlib.sha256(f"omni-budget:{session_id}:{what}:{key}".encode()).hexdigest()[:32]


def _reference(ticket: Ticket) -> str:
    return f"T-{ticket.number}" if ticket.number else f"ticket {ticket.id}"


def resume_text(ticket: Ticket) -> str:
    return (
        f"The agent's monthly budget has room again, so carry on with {_reference(ticket)} "
        "where you left off."
    )


def triage_text(held: Sequence[Ticket]) -> str:
    listed = ", ".join(_reference(ticket) for ticket in held[:50])
    return (
        "The agent's monthly budget has room again. These paused tickets have no worker "
        f"yet, so please triage them: {listed}."
    )


def _coordinator_session(factory: FactoryRuntime, project: Project) -> str | None:
    from omnigent.factory.identities import router_identity

    router_id = router_identity(factory, project)
    identity = (
        factory.identities.get_identity(project.id, router_id) if router_id is not None else None
    )
    if identity is None:
        return None
    live = factory.live_identity_session(project, identity, read_only=True)
    return live.id if live is not None else None


class BudgetGatedDelivery:
    """Holds Factory turns for an agent's team while the agent is at its limit.

    Wraps the server's turn delivery; everything else passes through. A held turn is
    reported as not delivered, so the sender retries it later or lets it lapse;
    resuming tells each session what it needs.
    """

    def __init__(self, inner: TurnDelivery, factory: Callable[[], FactoryRuntime | None]):
        self._inner = inner
        self._factory = factory

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def deliver(self, session_id: str, request: TurnDeliveryRequest) -> bool | None:
        factory = self._factory()
        # Another workspace's request is the inner delivery's to refuse, before any read.
        if factory is not None and request.workspace_id == _workspace():
            try:
                held = await asyncio.to_thread(
                    contextvars.copy_context().run,
                    holds_delivery,
                    factory,
                    request.project_id,
                    session_id,
                )
            except Exception:
                _logger.warning("Couldn't check the budget for %s", session_id, exc_info=True)
                held = False
            if held:
                _logger.info("Holding a turn for %s: its agent is at its limit", session_id)
                return False
        return await self._inner.deliver(session_id, request)


class BudgetWatch:
    """Raises the heads-up and stops team sessions at turn ends, and resumes paused work."""

    def __init__(self, app: FastAPI, factory: FactoryRuntime) -> None:
        self._app = app
        self._factory = factory
        self._loop: asyncio.AbstractEventLoop | None = None
        self._removers: list[Callable[[], None]] = []
        self._tasks: set[concurrent.futures.Future[None]] = set()
        self._resumed: set[tuple[int, str, str]] = set()
        self._hand_off_tools: Any = None

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._removers = [
            self._factory.on_turn_end(self._turn_ended, enabled=lambda: True),
            self._factory.on_ticket_events(self._ticket_written),
        ]

    async def stop(self) -> None:
        for remove in self._removers:
            remove()
        self._removers = []
        for future in list(self._tasks):
            future.cancel()

    def _submit(self, work: Callable[[], Any]) -> None:
        """Run *work* (a coroutine factory) on the server's loop, from any thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        workspace = _workspace()

        async def run() -> None:
            try:
                with background_scope(workspace):
                    await work()
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.warning("Budget work failed", exc_info=True)

        future = asyncio.run_coroutine_threadsafe(run(), loop)
        self._tasks.add(future)
        future.add_done_callback(self._tasks.discard)

    # -- Turn ends: the heads-up, and stopping the team at the limit ---------------

    def _turn_ended(self, event: SessionTurnEnd) -> None:
        conversation = event.conversation
        if conversation.project_id is None:
            return
        factory = self._factory
        project = factory.project(conversation.project_id, refresh_gate=False)
        if project is None or limit_of(project) is None:
            return
        budget = read_budget(factory, project, fresh=True)
        if budget is None:
            return
        if budget.near_limit:
            try:
                ensure_item(factory, project, budget)
            except Exception:
                _logger.warning("Couldn't file the budget heads-up", exc_info=True)
        if not budget.at_limit:
            return
        try:
            mark_item_reached(factory, project, budget)
        except Exception:
            _logger.warning("Couldn't reword the budget heads-up", exc_info=True)
        session = factory.session_conversation(
            conversation.id, label_keys=(PROJECT_IDENTITY_LABEL_KEY,)
        )
        if session is None or not is_team_session(factory, session):
            return
        self._submit(lambda: self._stop_session(project, session.id))

    async def _stop_session(self, project: Project, session_id: str) -> None:
        from omnigent.factory.ticket_workers import _background_request

        stop = getattr(self._app.state, "role_session_stop", None)
        if stop is None:
            return
        owner_scope = getattr(self._app.state, "factory_owner_scope", None)
        scope = (
            await asyncio.to_thread(owner_scope, project.user_id)
            if owner_scope is not None
            else contextlib.nullcontext()
        )
        with scope:
            await stop(_background_request(self._app), session_id, project.user_id)
        _logger.info("Stopped %s: agent %s is at its monthly limit", session_id, project.id)

    # -- Ticket writes: closing an answered heads-up --------------------------------

    def _ticket_written(self, change: TicketActivityChange) -> None:
        events = change.events
        if events and not any(event.kind in ("comment", "updated") for event in events):
            return
        project_id, ticket_id = change.project_id, change.ticket_id

        async def check() -> None:
            factory = self._factory
            project = await asyncio.to_thread(factory.project, project_id, refresh_gate=False)
            if project is None or agent_block(project.config) is None:
                return
            ticket = await asyncio.to_thread(factory.tickets.get_ticket, project_id, ticket_id)
            if ticket is None or not is_budget_item(ticket):
                return
            if NEEDS_HUMAN_LABEL in label_values(ticket.labels):
                return
            await asyncio.to_thread(
                close_item, factory, project, ticket, "Answered, so this is done."
            )

        self._submit(check)

    # -- Resuming -------------------------------------------------------------------

    def schedule_limit_changed(self, project: Project, previous_limit: int | None) -> None:
        """Run :meth:`limit_changed` in the background, so the write that changed it returns."""
        forget(project.id)
        self._submit(lambda: self.limit_changed(project, previous_limit))

    async def limit_changed(self, project: Project, previous_limit: int | None) -> None:
        """After a Manager sets or removes the limit: re-ask if near, resume freed work."""
        factory = self._factory
        forget(project.id)
        budget = await asyncio.to_thread(read_budget, factory, project, fresh=True)
        if budget is None:
            return
        # A heads-up quoting another limit is stale; a new one is filed if still near.
        await asyncio.to_thread(
            close_items,
            factory,
            project,
            "The monthly limit changed, so this is done.",
            keep=budget.key if budget.near_limit else None,
        )
        if budget.near_limit:
            # A limit set below what's already spent would otherwise wait for the next
            # turn to ask, and an agent at it has no next turn.
            try:
                await asyncio.to_thread(self._ensure_current_item, project.id, budget)
            except Exception:
                _logger.warning("Couldn't file the budget heads-up", exc_info=True)
        if budget.at_limit:
            return
        spent = budget.spent_micros
        if budget.limit_micros is None:
            # Without a limit the budget reads no spend; the removed limit is checked
            # against the real month.
            spent = await asyncio.to_thread(month_spent, factory, project, now=time.time())
        if previous_limit is not None and spent >= previous_limit:
            await self.resume(project, budget, reason="the limit was raised")

    def _ensure_current_item(self, project_id: str, budget: Budget) -> None:
        """File *budget*'s heads-up unless a later change already replaced its limit."""
        current = self._factory.project(project_id, refresh_gate=False)
        if current is None or limit_of(current) != budget.limit_micros:
            return
        ensure_item(self._factory, current, budget)

    async def check_project(self, project: Project) -> bool:
        """For a periodic pass: whether *project*'s team is held at its limit.

        A new month resumes the work last month's limit paused, once per month.
        """
        factory = self._factory
        budget = await asyncio.to_thread(read_budget, factory, project)
        if budget is None or budget.limit_micros is None:
            return False
        if budget.at_limit:
            # Turn ends file and reword the heads-up, but the turn that crossed the limit can
            # be counted only after it ended, and at the limit no team turn follows it.
            try:
                await asyncio.to_thread(ensure_item, factory, project, budget)
                await asyncio.to_thread(mark_item_reached, factory, project, budget)
            except Exception:
                _logger.warning("Couldn't reword the budget heads-up", exc_info=True)
            return True
        marker = (_workspace(), project.id, budget.key)
        if marker in self._resumed:
            return False
        paused_last_month = await asyncio.to_thread(
            previous_month_at_limit, factory, project, now=time.time()
        )
        self._resumed.add(marker)
        if paused_last_month:
            await self.resume(project, budget, reason="a new month started")
        return False

    async def resume(self, project: Project, budget: Budget, *, reason: str) -> list[str]:
        """Bring back the board's open work in :func:`resume_order`; returns its order."""
        factory = self._factory
        self._resumed.add((_workspace(), project.id, budget.key))
        tickets = [
            ticket
            for ticket in await asyncio.to_thread(_open_tickets, factory, project)
            if not is_budget_item(ticket)
        ]
        order = resume_order(tickets)
        workers = getattr(self._app.state, "ticket_workers", None)
        held: list[Ticket] = []
        for ticket in order:
            if held_for_go(ticket.labels):
                # The person said not to start it yet; the limit lifting doesn't change that.
                continue
            if hand_off_held(ticket):
                # Another agent does it, so it starts when its request is sent.
                await self.release_hand_off(project, ticket.id)
                continue
            session_id = (
                None if workers is None else await workers.reconcile(project.id, ticket.id)
            )
            if session_id is None:
                held.append(ticket)
                continue
            await self._deliver(
                project,
                session_id,
                resume_text(ticket),
                _stable_id(session_id, f"resume:{ticket.id}", budget.key),
            )
        # A ticket with no worker gets no other message, so the coordinator triages it.
        if held:
            coordinator = await asyncio.to_thread(_coordinator_session, factory, project)
            if coordinator is not None:
                await self._deliver(
                    project,
                    coordinator,
                    triage_text(held),
                    _stable_id(coordinator, "triage", budget.key),
                )
        _logger.info("Resumed %d tickets for agent %s (%s)", len(order), project.id, reason)
        return [ticket.id for ticket in order]

    async def release_hand_off(self, project: Project, ticket_id: str) -> bool:
        """Send a hand-off *project*'s limit held, if the limit allows it now."""
        from omnigent.omni_agents.tools import OmniTaskTools

        if self._hand_off_tools is None:
            self._hand_off_tools = OmniTaskTools(self._factory)
        try:
            released: bool = await self._hand_off_tools.release_held_hand_off(
                self._app, project, ticket_id
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.warning("Couldn't send a held hand-off %s", ticket_id, exc_info=True)
            return False
        return released

    async def _deliver(self, project: Project, session_id: str, text: str, stable: str) -> None:
        from omnigent.planes.api import TurnDeliveryRequest

        delivery = getattr(self._app.state, "turn_delivery", None)
        if delivery is None:
            return
        try:
            await delivery.deliver(
                session_id,
                TurnDeliveryRequest(
                    workspace_id=_workspace(),
                    text=text,
                    user_id=project.user_id,
                    stable_id=stable,
                    automatic="ticket_update",
                    project_id=project.id,
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.warning("Couldn't tell %s to resume", session_id, exc_info=True)


_watch: BudgetWatch | None = None


def install(watch: BudgetWatch | None) -> None:
    """Make *watch* the server's, for the routes and tools that change a limit."""
    global _watch
    _watch = watch


def current() -> BudgetWatch | None:
    return _watch


def team_session(factory: FactoryRuntime, conversation: Conversation) -> bool:
    """Whether *conversation* is part of an agent's team, reading its role label."""
    loaded = (
        conversation
        if PROJECT_IDENTITY_LABEL_KEY in (conversation.labels or {})
        else factory.session_conversation(
            conversation.id, label_keys=(PROJECT_IDENTITY_LABEL_KEY,)
        )
    )
    return loaded is not None and is_team_session(factory, loaded)
