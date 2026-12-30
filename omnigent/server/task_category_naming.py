"""Name a task's category when it's filed or changed without one.

The name comes from the same runner title call an agent's own name uses, on the chat that
filed the task or, failing that, its agent's own chat. A failed, slow or unreachable call
leaves the category empty; the task's next change tries again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.system_actors import CATEGORY_NAMING_AGENT_ID
from omnigent.factory.ticket_store import EventActor, Ticket
from omnigent.omni_agents.categories import (
    CATEGORY_CHIP_CHARS,
    CATEGORY_LABEL,
    board_categories,
    category_key,
    settled_category,
    ticket_category,
)
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL
from omnigent.omni_agents.scope import is_task
from omnigent.server.background_session_titles import (
    BackgroundTitleRequest,
    RunnerBackgroundTitleGenerator,
    normalize_background_title,
)

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.entities.conversation import Conversation
    from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: The whole attempt; past this the category waits for the task's next change.
NAMING_TIMEOUT_S = 8.0
#: The task details the prompt carries, so a long description doesn't crowd out the rest.
DETAILS_MAX_CHARS = 1_000
#: Events that can leave a task uncategorized and so need a naming attempt.
_NAMING_EVENT_KINDS = frozenset({"created", "updated", "comment"})

NAMING_INSTRUCTIONS = (
    "Name the kind of work this task is. Reply with exactly one of the board's existing "
    "categories listed in the message when it covers the work; otherwise reply with a new "
    f"category of one or two words, at most {CATEGORY_CHIP_CHARS} characters. Return only "
    "the category, with no quotes or punctuation."
)


def category_prompt(title: str, details: str, categories: list[str]) -> str:
    """The naming request: the board's categories, then the task's title and details."""
    board = ", ".join(categories) if categories else "none yet"
    return (
        f"Board categories: {board}\n"
        f"Task title: {title}\n"
        f"Task details: {details[:DETAILS_MAX_CHARS]}"
    )


def parse_category(text: str | None, categories: list[str]) -> str | None:
    """The category the model named: a board category's spelling, or a new one short enough.

    :returns: ``None`` when the reply is unusable or a new name is longer than a chip shows.
    """
    name = normalize_background_title(text, max_chars=CATEGORY_CHIP_CHARS * 4)
    if name is None:
        return None
    settled = settled_category(name, categories)
    if category_key(settled) in {category_key(used) for used in categories}:
        return settled
    return settled if len(settled) <= CATEGORY_CHIP_CHARS else None


def _chat_for(
    factory: FactoryRuntime,
    conversations: ConversationStore,
    project: Project,
    ticket: Ticket,
) -> Conversation | None:
    """The chat that filed *ticket* when one did, else the agent's own chat with its owner."""
    from omnigent.server.omni_agents import OmniAgent, OmniAgentThreads

    filed_in = next(
        (label.get("value") for label in ticket.labels if label.get("key") == HAND_OFF_CHAT_LABEL),
        None,
    )
    if filed_in:
        chat = conversations.get_conversation(filed_in, label_keys=())
        if chat is not None:
            return chat
    agent = OmniAgent.from_project(project)
    if agent is None or not project.user_id:
        return None
    thread_id = OmniAgentThreads(conversations, factory.permission_store).current(
        project.user_id, agent
    )
    return conversations.get_conversation(thread_id, label_keys=()) if thread_id else None


def _store(factory: FactoryRuntime, project: Project, ticket_id: str, category: str) -> bool:
    """Set *category* on the task unless one was set meanwhile; whether it was set."""
    current = factory.tickets.get_ticket(project.id, ticket_id)
    if current is None or ticket_category(current.labels) is not None:
        return False
    labels = [*current.labels, {"key": CATEGORY_LABEL, "value": category}]
    updated = factory.tickets.update_ticket(
        project.id,
        ticket_id,
        actor=EventActor(agent_id=CATEGORY_NAMING_AGENT_ID),
        labels=labels,
    )
    return updated is not None


def _needs_name(factory: FactoryRuntime, project_id: str, ticket_id: str) -> Ticket | None:
    """The task when it's an open task with no category, else ``None``."""
    ticket = factory.tickets.get_ticket(project_id, ticket_id)
    if ticket is None or not is_task(ticket) or ticket_category(ticket.labels) is not None:
        return None
    project = factory.project(project_id, refresh_gate=False)
    if project is None:
        return None
    stage = project_stages(factory_settings(project.config)).get(ticket.stage_id)
    return None if stage is None or stage.is_complete else ticket


async def name_task_category(
    app: Any, conversations: ConversationStore, project_id: str, ticket_id: str
) -> None:
    """Name *ticket_id*'s category through a runner, if it still needs one."""
    factory: FactoryRuntime = app.state.factory
    router = getattr(app.state, "runner_router", None)
    if router is None:
        return
    ticket = await asyncio.to_thread(_needs_name, factory, project_id, ticket_id)
    if ticket is None:
        return
    project = await asyncio.to_thread(factory.project, project_id, refresh_gate=False)
    if project is None:
        return
    chat = await asyncio.to_thread(_chat_for, factory, conversations, project, ticket)
    if chat is None:
        _logger.info("No chat to name task category on; it waits for its next change")
        return
    routed = await asyncio.to_thread(router.client_for_existing_conversation, chat.id)
    if routed is None:
        return
    categories = await asyncio.to_thread(board_categories, factory.tickets, project.id)
    try:
        async with asyncio.timeout(NAMING_TIMEOUT_S):
            text = await RunnerBackgroundTitleGenerator(
                router, timeout_seconds=NAMING_TIMEOUT_S
            )(
                BackgroundTitleRequest(
                    session_id=chat.id,
                    prompt=category_prompt(ticket.title, ticket.description, categories),
                    agent_id=chat.agent_id,
                    harness_override=chat.harness_override,
                    model_override=chat.model_override,
                    additional_instructions=NAMING_INSTRUCTIONS,
                )
            )
    except TimeoutError:
        _logger.info("Task category naming timed out; it waits for its next change")
        return
    category = parse_category(text, categories)
    if category is None:
        _logger.info("Task category naming gave no usable category")
        return
    await asyncio.to_thread(_store, factory, project, ticket_id, category)


def install_task_category_naming(
    app: Any, conversations: ConversationStore
) -> Callable[[], None]:
    """Name uncategorized tasks as their ticket writes land; returns a function that stops it.

    Must be called on the server's event loop. Each ticket has at most one attempt in
    flight, so a burst of writes names it once.
    """
    factory: FactoryRuntime | None = app.state.factory
    if factory is None:
        return lambda: None
    loop = asyncio.get_running_loop()
    in_flight: set[str] = set()
    attempts: set[asyncio.Task[None]] = set()

    def start(project_id: str, ticket_id: str) -> None:
        if ticket_id in in_flight:
            return
        in_flight.add(ticket_id)

        async def attempt() -> None:
            try:
                await name_task_category(app, conversations, project_id, ticket_id)
            except Exception:
                _logger.warning("Couldn't name a task's category", exc_info=True)
            finally:
                in_flight.discard(ticket_id)

        task = asyncio.create_task(attempt(), name=f"task-category-{ticket_id}")
        attempts.add(task)
        task.add_done_callback(attempts.discard)

    def on_change(change: TicketActivityChange) -> None:
        if not any(event.kind in _NAMING_EVENT_KINDS for event in change.events):
            return
        try:
            loop.call_soon_threadsafe(start, change.project_id, change.ticket_id)
        except RuntimeError:
            # The loop is closed: the server is shutting down.
            return

    return factory.on_ticket_events(on_change)
