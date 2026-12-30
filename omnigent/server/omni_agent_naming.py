"""Name a new Omni Agent from its chat's first message, while its first turn runs.

The agent's own first turn takes several seconds to reach its introduction, so the
server asks the session's runner for a quick name, icon and description in parallel,
on the same economy model background titles use. That naming is final; the agent's
introduction then only seeds its instructions. Whichever comes first names the agent,
so a failed or slow attempt leaves the naming to the agent, as before. The two are
ordered within one server process; replicas don't share that ordering.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.automations import agent_level
from omnigent.omni_agents.budget import team_session
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.server.background_session_titles import (
    BackgroundTitleRequest,
    RunnerBackgroundTitleGenerator,
    background_title_prompt,
)
from omnigent.server.omni_agents import AGENT_ICONS, OmniAgentService

if TYPE_CHECKING:
    from omnigent.entities.conversation import Conversation
    from omnigent.runner.routing import RunnerRouter
    from omnigent.server.schemas import SessionEventInput

_logger = logging.getLogger(__name__)

#: Past this the agent's own introduction has usually named it, so the attempt stops.
NAMING_TIMEOUT_S = 20.0
#: How long to wait for a session still starting to have a runner to ask.
RUNNER_WAIT_S = 15.0
_RUNNER_POLL_S = 0.5
#: The same limits the agent's introduction tool holds its own naming to.
NAME_MAX_CHARS = 40
DESCRIPTION_MAX_CHARS = 200
_GENERIC_NAMES = frozenset({"agent", "assistant", "new agent"})

NAMING_INSTRUCTIONS = (
    "Instead of a title, name a new agent whose job is the request in the user's message. "
    "Return exactly one line in this form: Name | icon | description\n"
    "- Name: two or three words for the agent's job, in title case, such as Alert Triage. "
    'Not "Agent" or "Assistant". If the message gives the agent a name, use that name.\n'
    f"- icon: the one word from this list that best suits the job: {', '.join(AGENT_ICONS)}.\n"
    "- description: one line of at most 80 characters on what the agent is for, in the "
    "user's terms.\n"
    "Example: Flaky Test Fixer | ducky | Finds and fixes flaky tests in the app's repo"
)

# Agents with an attempt under way in this process, so a second message doesn't start another.
# custom-lint: disable-next=workspace-scoped-cache -- keyed by globally unique project id
_in_flight: set[str] = set()
# custom-lint: disable-next=workspace-scoped-cache -- holds task objects
_tasks: set[asyncio.Task[None]] = set()


def parse_naming(text: str | None) -> tuple[str, str, str] | None:
    """The name, icon and description in the model's one line, or ``None`` if unusable."""
    if not text:
        return None
    parts = [part.strip().strip("\"'`*").strip() for part in text.strip().split("|")]
    if len(parts) != 3:
        return None
    name, icon, description = parts
    icon = icon.lower()
    if not 0 < len(name) <= NAME_MAX_CHARS or name.lower() in _GENERIC_NAMES:
        return None
    if icon not in AGENT_ICONS or not 0 < len(description) <= DESCRIPTION_MAX_CHARS:
        return None
    return name, icon, description


def schedule_naming_at_send(
    *,
    factory: Any,
    runner_router: RunnerRouter | None,
    conversation: Conversation,
    event: SessionEventInput,
    sender_user_id: str | None,
) -> None:
    """Start naming the agent behind *conversation* from *event*, if it's still unnamed.

    Only its owner's or a Manager's own chat names it, as with its introduction.

    Returns at once; the attempt runs in the background and never fails the send.
    """
    project_id = conversation.project_id
    if (
        factory is None
        or getattr(factory, "project_store", None) is None
        or runner_router is None
        or project_id is None
        or conversation.parent_conversation_id is not None
        or event.type != "message"
        or event.data.get("role", "user") != "user"
        or project_id in _in_flight
    ):
        return
    prompt = background_title_prompt(event)
    if not prompt.strip():
        return
    _in_flight.add(project_id)
    task = asyncio.create_task(
        _name_at_send(factory, runner_router, conversation, project_id, prompt, sender_user_id),
        name=f"omni-agent-naming-{project_id}",
    )
    _tasks.add(task)

    def _done(completed: asyncio.Task[None]) -> None:
        _tasks.discard(completed)
        _in_flight.discard(project_id)

    task.add_done_callback(_done)


def _unnamed_owner(
    factory: Any, project_id: str, conversation: Conversation, sender_user_id: str | None
) -> str | None:
    """The owner of the unnamed agent *project_id*, or ``None`` when there's none to name.

    ``None`` too when *sender_user_id* couldn't rename it, or *conversation* is its team's.
    """
    with background_scope(current_workspace_id()):
        project = factory.project(project_id, refresh_gate=False)
        block = agent_block(project.config) if project is not None else None
        if block is None or block.get("unnamed") is not True or block.get("builtin") is not None:
            return None
        level = agent_level(factory, project, sender_user_id)
        if level is None or level < LEVEL_MANAGE or team_session(factory, conversation):
            return None
    return project.user_id or ""


async def _generate(
    runner_router: RunnerRouter, conversation: Conversation, prompt: str
) -> str | None:
    """Ask the session's runner for the naming line, waiting briefly for a starting runner."""
    deadline = time.monotonic() + RUNNER_WAIT_S
    while (
        await asyncio.to_thread(runner_router.client_for_existing_conversation, conversation.id)
        is None
    ):
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(_RUNNER_POLL_S)
    generator = RunnerBackgroundTitleGenerator(runner_router, timeout_seconds=NAMING_TIMEOUT_S)
    return await generator(
        BackgroundTitleRequest(
            session_id=conversation.id,
            prompt=prompt,
            agent_id=conversation.agent_id,
            harness_override=conversation.harness_override,
            model_override=conversation.model_override,
            additional_instructions=NAMING_INSTRUCTIONS,
        )
    )


async def _name_at_send(
    factory: Any,
    runner_router: RunnerRouter,
    conversation: Conversation,
    project_id: str,
    prompt: str,
    sender_user_id: str | None,
) -> None:
    from omnigent.server.routes.sessions import announce_projects_changed

    started = time.perf_counter()
    outcome = "skipped"
    try:
        owner = await asyncio.to_thread(
            _unnamed_owner, factory, project_id, conversation, sender_user_id
        )
        if owner is None:
            return
        async with asyncio.timeout(NAMING_TIMEOUT_S):
            text = await _generate(runner_router, conversation, prompt)
        naming = parse_naming(text)
        if naming is None:
            outcome = "unusable"
            return
        name, icon, description = naming
        service = OmniAgentService(factory.project_store)
        agent = await asyncio.to_thread(
            lambda: service.name_at_send(
                owner or None, project_id, name=name, icon=icon, description=description
            )
        )
        if agent is None:
            outcome = "already_named"
            return
        outcome = "named"
        announce_projects_changed(owner or None)
    except TimeoutError:
        outcome = "timed_out"
    except asyncio.CancelledError:
        raise
    except Exception:  # naming is best-effort; the agent's own introduction still names it
        outcome = "failed"
        _logger.warning(
            "Couldn't name agent %s from its first message",
            project_id,
            exc_info=True,
            extra={"session_id": conversation.id},
        )
    finally:
        _logger.info(
            "agent naming at send session=%s outcome=%s elapsed_ms=%.1f",
            conversation.id,
            outcome,
            (time.perf_counter() - started) * 1000,
            extra={"session_id": conversation.id},
        )
