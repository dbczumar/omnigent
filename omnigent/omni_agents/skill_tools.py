"""Skill tools for an Omni Agent's sessions, and the skill index in their startup text.

:class:`OmniSkillTools` is a Factory tool provider, served next to the board tools.
It works only in sessions on an agent's project. A write from a person's chat waits for
that person's OK (:func:`~omnigent.omni_agents.skills.ask_person`), since everyone will
use the skill. A worker on a task acts for the task's requester: it shares a skill at once
only when it cites a source everyone can see, and otherwise waits for the requester's OK.

:class:`OmniSkillsInstructionsProvider` gives every session on an agent's project the
skills guidance and one line per skill, so a session reads a skill only when it's relevant.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from omnigent.db.db_models import current_workspace_id
from omnigent.errors import OmnigentError
from omnigent.factory.background import background_scope
from omnigent.factory.beta.memory import MemorySource
from omnigent.factory.instructions import fenced_data
from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.automations import agent_level
from omnigent.omni_agents.scope import front_lead_scope, is_task_worker, task_requester
from omnigent.omni_agents.skills import (
    DESCRIPTION_MAX_CHARS,
    NOT_YOURS_SKILL,
    SKILL_NAME_MAX_CHARS,
    SKILLS_GUIDANCE,
    SkillChange,
    agent_project_active,
    ask_person,
    delete_skill,
    may_replace,
    read_skill,
    read_skills,
    save_block,
    skills_index,
    write_skill,
)

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

LIST_TOOL = "omni_skill_list"
READ_TOOL = "omni_skill_read"
WRITE_TOOL = "omni_skill_write"
DELETE_TOOL = "omni_skill_delete"
NOT_AN_AGENT = "Skill tools only work in an Omni Agent's sessions"
#: A task write that no one can OK: its task has no single person it's for.
NO_REQUESTER = (
    "Nothing was changed: this session works on no single person's task, so no one can "
    "OK it. A skill can be written here only with a `source` everyone with access can see."
)

_NAME = {
    "type": "string",
    "minLength": 1,
    "maxLength": SKILL_NAME_MAX_CHARS,
    "description": "The skill's name: lowercase letters, digits and hyphens.",
}

_SCHEMAS = [
    {
        "name": LIST_TOOL,
        "description": "List this agent's skills: each one's name and description.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": READ_TOOL,
        "description": (
            "Read one of this agent's skills in full: its instructions (SKILL.md) and "
            "every file in its folder. Read a skill when it's relevant, then follow it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"name": _NAME},
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": WRITE_TOOL,
        "description": (
            "Create or change one of this agent's skills, shared with everyone who uses "
            "it. A new skill needs a description and instructions; a change gives only "
            "what changes. `files` adds or replaces scripts and reference files in its "
            "folder, and null removes one. In a person's chat, or on a task someone asked "
            "for, the change waits for that person's OK, and the result says so; on a "
            "task, a `source` shares it at once."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": _NAME,
                "description": {
                    "type": "string",
                    "maxLength": DESCRIPTION_MAX_CHARS,
                    "description": "What the skill is for and when to use it, in one line.",
                },
                "instructions": {
                    "type": "string",
                    "description": "The body of SKILL.md: the procedure or reference itself.",
                },
                "files": {
                    "type": "object",
                    "additionalProperties": {"type": ["string", "null"]},
                    "description": "Relative path, e.g. 'scripts/check.sh', to its text, or null.",
                },
                "source": {
                    **MemorySource.model_json_schema(),
                    "description": (
                        "On a task: what the skill cites, a file, CI run, doc, PR, ticket or "
                        "work result that everyone with access can see. Cited, it's shared "
                        "at once; uncited, the task's requester OKs it first."
                    ),
                },
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": DELETE_TOOL,
        "description": (
            "Delete one of this agent's skills. It's gone: there's no history. In a "
            "person's chat, or on a task, it waits for that person's OK."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"name": _NAME},
            "required": ["name"],
            "additionalProperties": False,
        },
    },
]
_NAMES = frozenset(schema["name"] for schema in _SCHEMAS)


def _result(payload: Any) -> dict[str, Any]:
    return {"result": {"output": json.dumps(payload)}, "isError": False}


def _error(text: str) -> dict[str, Any]:
    return {"result": {"output": text}, "isError": True}


def skill_view(skill: Any, *, full: bool = False) -> dict[str, Any]:
    view: dict[str, Any] = {
        "name": skill.name,
        "description": skill.description,
        "updated_at": skill.updated_at,
    }
    if full:
        view["instructions"] = skill.instructions
        view["files"] = {path: text for path, text in skill.files.items() if path != "SKILL.md"}
    return view


class OmniSkillTools:
    """Serves the skill tools; they work on agents' projects only."""

    def __init__(self, factory: FactoryRuntime) -> None:
        self._factory = factory

    def tools(self) -> list[dict[str, Any]]:
        return _SCHEMAS

    async def call(
        self,
        conversation: Conversation,
        name: str,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        *,
        request: Request | None = None,
    ) -> dict[str, Any]:
        del actor, request
        if name not in _NAMES:
            return _error(f"Unknown Omni tool {name!r}")
        try:
            return await to_thread_joined(self._call, conversation, name, arguments or {})
        except OmnigentError as error:
            return _error(error.message)

    def _call(self, conversation: Conversation, name: str, arguments: dict[str, Any]) -> Any:
        project_id = conversation.project_id
        if not project_id or not agent_project_active(self._factory, project_id):
            return _error(NOT_AN_AGENT)
        if name == LIST_TOOL:
            skills = read_skills(self._factory, project_id)
            return _result({"skills": [skill_view(skill) for skill in skills]})
        if name == READ_TOOL:
            skill = read_skill(self._factory, project_id, arguments.get("name"))  # type: ignore[arg-type]
            if skill is None:
                return _error(f"No skill named {arguments.get('name')!r}")
            return _result(skill_view(skill, full=True))
        delete = name == DELETE_TOOL
        change = SkillChange.parse({"name": arguments.get("name")} if delete else arguments)
        scope = front_lead_scope(self._factory, conversation)
        if scope is not None:
            # A person's chat is private and skills are shared, so the person decides.
            if scope.person is None:
                return _error("Couldn't tell whose chat this is, so the skill wasn't changed")
            pending = ask_person(
                self._factory,
                project_id,
                change,
                person=scope.person,
                session_id=conversation.id,
                delete=delete,
            )
            shared = (
                f"The skill `{change.name}` is shared with everyone who uses this agent, "
                "so it's deleted once you OK it."
                if delete
                else f"The skill `{change.name}` will be shared with everyone who uses "
                "this agent, so it's saved once you OK it."
            )
            return _result(
                {
                    "status": "needs_ok",
                    "save": pending.id,
                    "name": change.name,
                    "ask": save_block(project_id, pending.id),
                    "reply": shared,
                }
            )
        if is_task_worker(self._factory, project_id, conversation):
            return self._task_change(
                conversation, project_id, change, delete=delete, source=arguments.get("source")
            )
        if delete:
            if not delete_skill(self._factory, project_id, change.name):
                return _error(f"No skill named {change.name!r}")
            return _result({"deleted": change.name})
        skill, created = write_skill(
            self._factory, project_id, change, by=f"session:{conversation.id}"
        )
        return _result({"status": "created" if created else "updated", **skill_view(skill)})

    def _task_change(
        self,
        conversation: Conversation,
        project_id: str,
        change: SkillChange,
        *,
        delete: bool,
        source: Any,
    ) -> dict[str, Any]:
        """A write by a worker on a task: it acts with the task requester's rights.

        Cited, it's shared at once, as a role's shared memory is, and replacing a skill
        takes a Manager or the one who last wrote it. Otherwise it waits for the
        requester's OK, as a person's own chat does.
        """
        factory = self._factory
        person = task_requester(factory, project_id, conversation)
        if source is not None and not delete:
            try:
                cited = MemorySource.model_validate(source)
            except ValidationError as error:
                return _error(f"Invalid source: {error.errors(include_url=False)}")
            project = factory.project(project_id, refresh_gate=False)
            level = agent_level(factory, project, person) if person and project else None
            if not may_replace(read_skill(factory, project_id, change.name), level, person):
                return _error(NOT_YOURS_SKILL)
            skill, created = write_skill(
                factory, project_id, change, by=person or f"session:{conversation.id}"
            )
            return _result(
                {
                    "status": "created" if created else "updated",
                    "cites": f"{cited.kind} {cited.ref}",
                    **skill_view(skill),
                }
            )
        if person is None:
            return _error(NO_REQUESTER)
        pending = ask_person(
            factory,
            project_id,
            change,
            person=person,
            session_id=conversation.id,
            delete=delete,
        )
        shared = (
            f"The skill `{change.name}` is shared with everyone who uses this agent, "
            "so it's deleted once the person this task is for OKs it."
            if delete
            else f"The skill `{change.name}` will be shared with everyone who uses this "
            "agent, so it's saved once the person this task is for OKs it."
        )
        return _result(
            {
                "status": "needs_ok",
                "save": pending.id,
                "name": change.name,
                "ask": save_block(project_id, pending.id),
                "reply": shared,
            }
        )


class OmniSkillsInstructionsProvider:
    """The skills guidance and index for every session on an active agent's project."""

    for_sdk_harnesses = True

    def __init__(self, runtime: FactoryRuntime) -> None:
        self._runtime = runtime

    def applies(self, conversation: Conversation) -> bool:
        return bool(conversation.project_id) and self._runtime.may_be_enabled()

    def current_instructions(self, conversation: Conversation) -> str | None:
        if not self.applies(conversation):
            return None
        assert conversation.project_id is not None
        with background_scope(current_workspace_id()):
            project = self._runtime.project(conversation.project_id, refresh_gate=False)
            if project is None or agent_block(project.config) is None:
                return None
            if not self._runtime.project_active(project):
                return None
            skills = read_skills(self._runtime, project.id)
        index = skills_index(skills)
        if skills:
            index = fenced_data("SKILLS", "This agent's skills, by name and description", index)
        return f"{SKILLS_GUIDANCE}\n\n{index}"
