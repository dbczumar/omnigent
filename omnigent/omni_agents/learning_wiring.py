"""Clean server wiring adapters for Omni Agents v2 learning primitives.

Connects the standalone learning modules (``skills``, ``skill_delivery``,
``memory``, ``preferences``, ``standing_approvals``, ``guidance``,
``startup_text``, ``mandate_edits``, ``learning_triggers``, ``auditor``)
to Omnigent's Factory beta store and system-skill registry without creating
reverse dependencies from ``omnigent.factory`` into ``omnigent.omni_agents``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from omnigent.omni_agents.guidance import GuidanceAudience, guidance_for
from omnigent.omni_agents.memory import DocPage, DocStore, StoredDoc
from omnigent.omni_agents.preferences import preferences_block
from omnigent.omni_agents.skills import AgentSkill, skills_index
from omnigent.omni_agents.startup_text import (
    ActiveGoal,
    StartupContext,
    assemble_startup_text,
    measure_startup_text,
    render_active_goals,
)
from omnigent.omni_agents.system_skills import (
    SYSTEM_SKILL_NAMES,
    SystemSkill,
    system_skill,
    system_skills,
)


def _to_agent_skill(skill: SystemSkill) -> AgentSkill:
    return AgentSkill(
        name=skill.name,
        description=skill.description,
        files=dict(skill.files),
        updated_at=0,
        updated_by="",
    )


class BuiltinSystemSkills:
    """Adapter exposing ``system_skills`` through ``skill_delivery.SystemSkills``."""

    def names(self) -> frozenset[str]:
        return SYSTEM_SKILL_NAMES

    def skills(self) -> Sequence[AgentSkill]:
        return tuple(_to_agent_skill(s) for s in system_skills())

    def skill(self, name: object) -> AgentSkill | None:
        if not isinstance(name, str):
            return None
        found = system_skill(name)
        return _to_agent_skill(found) if found is not None else None


class FactoryBetaDocStore(DocStore):
    """Thin adapter exposing a Factory beta store as a learning :class:`DocStore`."""

    def __init__(self, beta: Any, *, clock: Callable[[], int] | None = None) -> None:
        self._beta = beta
        self._clock = clock or (lambda: int(time.time()))

    def get_doc(self, project_id: str, kind: str, key: str) -> StoredDoc | None:
        return self._beta.get_doc(project_id, kind, key)

    def get_docs_across_projects(
        self, kind: str, refs: Sequence[tuple[str, str]]
    ) -> Mapping[tuple[str, str], StoredDoc]:
        return self._beta.get_docs_across_projects(kind, refs)

    def list_docs(
        self,
        project_id: str,
        kind: str,
        *,
        prefix: str = "",
        after: str | None = None,
        limit: int = 50,
    ) -> DocPage:
        return self._beta.list_docs(
            project_id,
            kind,
            prefix=prefix,
            after=after,
            limit=limit,
        )

    def put_doc(
        self,
        project_id: str,
        kind: str,
        key: str,
        payload: dict[str, Any],
        *,
        insert_only: bool = False,
    ) -> bool:
        return bool(
            self._beta.put_doc(
                project_id,
                kind,
                key,
                payload,
                insert_only=insert_only,
            )
        )

    def update_doc(
        self,
        project_id: str,
        kind: str,
        key: str,
        change: Callable[[dict[str, Any]], dict[str, Any] | None],
        *,
        matches: Callable[[dict[str, Any]], bool] | None = None,
        take_quota: bool = True,
    ) -> bool:
        return bool(
            self._beta.update_doc(
                project_id,
                kind,
                key,
                change,
                matches=matches,
                take_quota=take_quota,
            )
        )

    def delete_doc(self, project_id: str, kind: str, key: str) -> bool:
        return bool(self._beta.delete_doc(project_id, kind, key))

    def now(self) -> int:
        return self._clock()


def assemble_agent_startup_text(
    *,
    audience: GuidanceAudience = GuidanceAudience.FRONT_CHAT,
    is_new_agent: bool = False,
    active_goals: Sequence[ActiveGoal] = (),
    mandate: str | None = None,
    skills: Sequence[AgentSkill] = (),
    memory_index: str | None = None,
    person: str | None = None,
    preferences_text: str | None = None,
) -> str:
    """Assemble and budget-check the 5-layer startup text for an Omni Agent."""
    identity_text = guidance_for(audience, new_agent=is_new_agent)
    goals_text = render_active_goals(active_goals) if active_goals else None
    skills_text = skills_index(skills) if skills else None
    memory_parts: list[str] = []
    if memory_index and memory_index.strip():
        memory_parts.append(memory_index.strip())
    if person and preferences_text and preferences_text.strip():
        pref_block = preferences_block(
            person,
            preferences_text,
            for_chat=(audience is GuidanceAudience.FRONT_CHAT),
        )
        if pref_block:
            memory_parts.append(pref_block)
    combined_memory = "\n\n".join(memory_parts) if memory_parts else None

    assembled = assemble_startup_text(
        StartupContext(
            identity_and_hard_rules=identity_text,
            active_goals=goals_text,
            agent_mandate=mandate,
            skill_index=skills_text,
            memory_and_preferences=combined_memory,
        )
    )
    measure_startup_text(assembled, enforce=True)
    return assembled
