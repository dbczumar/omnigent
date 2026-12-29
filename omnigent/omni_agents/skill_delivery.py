"""An Omni Agent's own skills, carried to every session on its project.

The skills come from an :class:`AgentSkillSource`. Each session on the agent's project gets
them in its init: the agent's chats, its role sessions and their workers alike. The runner
writes them as real files into the folders the session's harness watches. After a skill is
created, edited or deleted, :func:`agent_skills_changed` pushes the new set to the running
sessions the way a mandate edit is pushed, and a session launched later reads the current
set at its init.

Until the skills store lands, the source is an in-memory stub with no skills. The store
plugs in with :func:`set_agent_skill_source` and calls :func:`agent_skills_changed_in` from
its change listener.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope
from omnigent.omni_agents import agent_block

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime


class SkillFolder(Protocol):
    """What delivery reads of a skill: its folder name and files by relative path."""

    @property
    def name(self) -> str: ...

    @property
    def files(self) -> Mapping[str, str]: ...


@dataclass(frozen=True)
class AgentSkill:
    """A skill the stub source holds, ``SKILL.md`` included in its files."""

    name: str
    files: Mapping[str, str] = field(default_factory=dict)


def skill_wire(skill: SkillFolder) -> dict[str, Any]:
    """The form the runner's skill writer reads."""
    return {"name": skill.name, "files": dict(skill.files)}


class AgentSkillSource(Protocol):
    """Where an agent's skills are read from; called on a worker thread, so keep it bounded."""

    def skills(self, project_id: str) -> Sequence[SkillFolder]:
        """The agent's current skills; deleted ones are left out."""
        ...


class InMemoryAgentSkillSource:
    """A stand-in source holding skills per project, until the skills store replaces it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._skills: dict[str, dict[str, AgentSkill]] = {}

    def skills(self, project_id: str) -> list[AgentSkill]:
        with self._lock:
            held = self._skills.get(project_id, {})
            return [held[name] for name in sorted(held)]

    def put(self, project_id: str, skill: AgentSkill) -> None:
        with self._lock:
            self._skills.setdefault(project_id, {})[skill.name] = skill

    def delete(self, project_id: str, name: str) -> None:
        with self._lock:
            self._skills.get(project_id, {}).pop(name, None)


_source: AgentSkillSource = InMemoryAgentSkillSource()


def agent_skill_source() -> AgentSkillSource:
    """The source every session's skills are read from."""
    return _source


def set_agent_skill_source(source: AgentSkillSource) -> None:
    """Read agents' skills from *source* from now on."""
    global _source
    _source = source


def agent_skills_changed(app: Any, project: Any) -> None:
    """Push the agent's current skills to its running sessions, after any create, edit or delete.

    The push goes with the session's project text through the refresh-only runner route, in
    the background and only while Factory is on for the project, like a mandate edit.
    """
    from omnigent.server.project_text_refresh import refresh_after_project_text_edit

    refresh_after_project_text_edit(app, project)


async def agent_skills_changed_in(app: Any, project_id: str) -> None:
    """:func:`agent_skills_changed` for a project known by id, e.g. from a store listener."""
    factory = getattr(app.state, "factory", None)
    if factory is None:
        return
    project = await asyncio.to_thread(factory.project, project_id, refresh_gate=False)
    if project is not None:
        agent_skills_changed(app, project)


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
            if project is None or agent_block(project.config) is None:
                return None
            if not self._runtime.project_active(project):
                # An empty list, not None: the runner then clears skills it still holds.
                return []
        return [skill_wire(skill) for skill in agent_skill_source().skills(project.id)]
