"""An Omni Agent's skills, carried to every session that works for it.

Each session's init gets the skills of the agent it works for, which the runner writes
as real files into the folders the session's harness watches. Which skills a session
gets is a typed :class:`SessionSkillTarget`, resolved once per session:

- a person's chat with the agent, or an automation run: the agent's skills and
  Omnigent's read-only system skills;
- a role session, ephemeral worker or specialist on the agent's project: the agent's;
- a role session or worker on a project scaled up from one of the agent's tasks: the
  agent's, since the task's work runs there;
- a person's chat on a scaled-up project, or anything else: none.

After a skill changes, the store's listener pushes the new set to the agent's running
sessions and those of its scaled-up projects; a later launch reads the current set.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from omnigent.omni_agents.memory import DocStore
from omnigent.omni_agents.skills import AgentSkill, add_skills_listener, read_skills

if TYPE_CHECKING:
    from omnigent.entities import Conversation

_logger = logging.getLogger(__name__)


class SessionSkillTarget(StrEnum):
    AGENT_CHAT = "agent_chat"
    AGENT_TEAM = "agent_team"
    SCALED_UP_WORK = "scaled_up_work"
    NONE = "none"

    @property
    def gets_agent_skills(self) -> bool:
        return self is not SessionSkillTarget.NONE

    @property
    def gets_system_skills(self) -> bool:
        return self is SessionSkillTarget.AGENT_CHAT


@dataclass(frozen=True)
class SessionSkillPlan:
    """Which skills one session gets.

    :param home_agent_id: The agent whose skills it gets; ``None`` outside any agent.
    :param active: Whether the feature is on for that agent; off sends an empty set.
    """

    target: SessionSkillTarget
    home_agent_id: str | None = None
    active: bool = True


class SessionSkillResolver(Protocol):
    def skill_plan(self, conversation: Conversation) -> SessionSkillPlan:
        """The session's plan; reads only what's needed to place it."""
        ...


class SystemSkills(Protocol):
    def names(self) -> frozenset[str]: ...

    def skills(self) -> Sequence[AgentSkill]: ...

    def skill(self, name: object) -> AgentSkill | None: ...


class NoSystemSkills:
    """A system-skill set with nothing in it."""

    def names(self) -> frozenset[str]:
        return frozenset()

    def skills(self) -> Sequence[AgentSkill]:
        return ()

    def skill(self, name: object) -> AgentSkill | None:  # noqa: ARG002
        return None


def skill_wire(skill: AgentSkill) -> dict[str, Any]:
    """The form the runner's skill writer reads."""
    return {"name": skill.name, "files": dict(skill.files)}


def session_skills(
    plan: SessionSkillPlan, docs: DocStore, system: SystemSkills
) -> list[dict[str, Any]] | None:
    """The skills *plan* gives a session in wire form; ``None`` outside an agent.

    An inactive agent gets ``[]``, so the runner clears the skills it still holds.
    """
    if not plan.target.gets_agent_skills or plan.home_agent_id is None:
        return None
    if not plan.active:
        return []
    reserved = system.names()
    # A stored skill under a system skill's name never stands in for it.
    offered = [
        skill for skill in read_skills(docs, plan.home_agent_id) if skill.name not in reserved
    ]
    if plan.target.gets_system_skills:
        offered.extend(system.skills())
    return [skill_wire(skill) for skill in offered]


class AgentSkillsProvider:
    """Adds the agent's skills to the init of every session that works for it.

    It has no text of its own; :class:`~.skill_tools.OmniSkillsIndexProvider` adds the
    index. A session outside an agent gets no skills field, so the runner leaves its
    skill folders alone.
    """

    def __init__(
        self,
        resolver: SessionSkillResolver,
        docs: DocStore,
        *,
        system: SystemSkills | None = None,
        enabled: Callable[[], bool] = lambda: True,
    ) -> None:
        self._resolver = resolver
        self._docs = docs
        self._system = system or NoSystemSkills()
        self._enabled = enabled

    def applies(self, conversation: Conversation) -> bool:
        """Only sessions in a project while the feature may be on. Reads nothing."""
        return bool(conversation.project_id) and self._enabled()

    def current_instructions(self, conversation: Conversation) -> str | None:  # noqa: ARG002
        return None

    def current_agent_skills(self, conversation: Conversation) -> list[dict[str, Any]] | None:
        if not self.applies(conversation):
            return None
        return session_skills(self._resolver.skill_plan(conversation), self._docs, self._system)


#: Carries an agent's current skills into one project's running sessions.
RefreshProject = Callable[[str], Awaitable[None]]
#: The projects scaled up from an agent's tasks, which share its skills.
ScaledUpProjects = Callable[[str], Awaitable[Sequence[str]]]


async def agent_skills_changed(
    agent_id: str, *, refresh: RefreshProject, scaled_up: ScaledUpProjects
) -> None:
    """Push *agent_id*'s skills to its running sessions and its scaled-up projects'."""
    await refresh(agent_id)
    for project_id in await scaled_up(agent_id):
        await refresh(project_id)


def push_agent_skill_changes(
    loop: asyncio.AbstractEventLoop,
    *,
    refresh: RefreshProject,
    scaled_up: ScaledUpProjects,
) -> Callable[[], None]:
    """Push every committed skill change to the agent's running sessions, from *loop*.

    The store calls its listeners on whatever thread wrote the skill, so each push is
    handed to the server's loop.

    :returns: A function that stops the pushes.
    """
    pending: set[asyncio.Task[None]] = set()

    async def push(agent_id: str) -> None:
        try:
            await agent_skills_changed(agent_id, refresh=refresh, scaled_up=scaled_up)
        except Exception:  # A failed push waits for the next launch.
            _logger.warning("Couldn't push skills for %s", agent_id, exc_info=True)

    def start(agent_id: str) -> None:
        task = loop.create_task(push(agent_id))
        pending.add(task)
        task.add_done_callback(pending.discard)

    def changed(agent_id: str) -> None:
        try:
            loop.call_soon_threadsafe(start, agent_id)
        except RuntimeError:  # The loop has closed; the next launch reads the current set.
            _logger.debug("Skipped a skills push for %s after shutdown", agent_id)

    return add_skills_listener(changed)
