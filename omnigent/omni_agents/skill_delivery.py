"""An Omni Agent's own skills, carried to every session on its project.

The skills come from the agent's skills store (:mod:`omnigent.omni_agents.skills`). Each
session on the agent's project gets them in its init: the agent's chats, its role sessions
and their workers alike. The runner writes them as real files into the folders the
session's harness watches. After a skill is created, edited or deleted, the store's change
listener pushes the new set to the running sessions the way a mandate edit is pushed, and a
session launched later reads the current set at its init.

A project scaled up from one of the agent's tasks gets the agent's set too, since the work
runs there; an agent's own project always uses its own skills.

A person's chat with the agent and its automation runs also get Omnigent's read-only system
skills (:mod:`omnigent.omni_agents.system_skills`), the procedures for each of the agent's
modes. Role sessions don't: their own guidance covers their work.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope
from omnigent.omni_agents.scope import serves_scaled_up_skills
from omnigent.omni_agents.skills import (
    AgentSkill,
    add_skills_listener,
    read_skills,
    skills_home,
)
from omnigent.omni_agents.system_skills import is_system_skill, system_skills
from omnigent.omni_agents.task_projects import scaled_up_projects
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)


def skill_wire(skill: AgentSkill) -> dict[str, Any]:
    """The form the runner's skill writer reads."""
    return {"name": skill.name, "files": dict(skill.files)}


def agent_skills_changed(app: Any, project: Any) -> None:
    """Push the agent's current skills to its running sessions, after any create, edit or delete.

    The push goes with the session's project text through the refresh-only runner route, in
    the background and only while Factory is on for the project, like a mandate edit.
    """
    from omnigent.server.project_text_refresh import refresh_after_project_text_edit

    refresh_after_project_text_edit(app, project)


async def agent_skills_changed_in(app: Any, project_id: str) -> None:
    """:func:`agent_skills_changed` for a project known by id, as the store reports it.

    The projects scaled up from the agent's tasks share its skills, so they're pushed too.
    """
    factory = getattr(app.state, "factory", None)
    if factory is None:
        return
    project = await asyncio.to_thread(factory.project, project_id, refresh_gate=False)
    if project is None:
        return
    agent_skills_changed(app, project)
    for scaled in await asyncio.to_thread(scaled_up_projects, factory, project):
        agent_skills_changed(app, scaled)


def push_agent_skill_changes(app: Any, loop: asyncio.AbstractEventLoop) -> Callable[[], None]:
    """Push every store change to the agent's running sessions, from *loop*.

    The store calls its listeners on whatever thread wrote the skill, often a worker thread,
    so each push is handed to the server's loop.

    :returns: A function that stops the pushes.
    """
    pending: set[asyncio.Task[None]] = set()

    def start(project_id: str) -> None:
        task = loop.create_task(agent_skills_changed_in(app, project_id))
        pending.add(task)
        task.add_done_callback(pending.discard)

    def changed(project_id: str) -> None:
        try:
            loop.call_soon_threadsafe(start, project_id)
        except RuntimeError:  # the loop has closed; the next launch reads the current set
            _logger.debug("Skipped a skills push for %s after shutdown", project_id)

    return add_skills_listener(changed)


def _home_for(
    runtime: FactoryRuntime, conversation: Conversation, project: Project | None
) -> Project | None:
    """The agent whose skills *conversation* on *project* gets, or ``None``.

    A project scaled up from a task gives its role sessions, their helpers and its task
    workers the agent's skills, not a person's chat there.
    """
    home = skills_home(runtime, project)
    if home is None or home.id == conversation.project_id:
        return home
    return home if serves_scaled_up_skills(runtime, conversation) else None


class AgentSkillsProvider:
    """Adds the agent's skills to the init of every session on an active Omni Agent's project.

    It has no text of its own. A session outside an agent's project gets no skills field, so
    the runner leaves its skill folders alone.

    :param runtime: The server's Factory runtime, for its project and gate reads.
    """

    def __init__(self, runtime: FactoryRuntime) -> None:
        self._runtime = runtime

    def applies(self, conversation: Conversation) -> bool:
        """Only sessions in a project while Factory may be on. Reads nothing."""
        return bool(conversation.project_id) and self._runtime.may_be_enabled()

    def current_instructions(self, conversation: Conversation) -> str | None:  # noqa: ARG002
        return None

    def current_agent_skills(self, conversation: Conversation) -> list[dict[str, Any]] | None:
        """The agent's skills in wire form; none while inactive; ``None`` outside an agent."""
        if not self.applies(conversation):
            return None
        assert conversation.project_id is not None
        with background_scope(current_workspace_id()):
            project = self._runtime.project(conversation.project_id, refresh_gate=False)
            home = _home_for(self._runtime, conversation, project)
            if home is None:
                return None
            if not self._runtime.project_active(home):
                # An empty list, not None: the runner then clears skills it still holds.
                return []
            skills = read_skills(self._runtime, home.id)
        # A stored skill under a system skill's name, saved before the name was reserved,
        # never stands in for it.
        offered = [skill for skill in skills if not is_system_skill(skill.name)]
        if not (conversation.labels or {}).get(PROJECT_IDENTITY_LABEL_KEY):
            offered.extend(system_skills())
        return [skill_wire(skill) for skill in offered]
