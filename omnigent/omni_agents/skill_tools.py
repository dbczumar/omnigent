# Before editing, read CLAUDE.md in this directory.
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
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnigent.db.db_models import current_workspace_id
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.background import background_scope
from omnigent.factory.instructions import fenced_data
from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents.mandate_edits import level_role
from omnigent.omni_agents.scope import (
    ActingFor,
    _linked_requesters,
    acting_for,
    front_lead_scope,
    is_task_worker,
    is_team_session,
    serves_scaled_up_skills,
)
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
    skills_home,
    skills_index,
    write_skill,
)
from omnigent.omni_agents.system_skills import is_system_skill, system_skill, system_skills
from omnigent.omni_agents.task_projects import linked_task
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent.entities import Conversation, Project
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
#: A worker's write acts with its requester's rights, and sharing needs an Editor's.
NOT_AN_EDITOR_SKILL = (
    "Nothing was changed: the person this task is for is {role}, and only an Editor or a "
    "Manager can share a skill for everyone on this agent."
)
NO_ACCESS_SKILL = (
    "Nothing was changed: the person this task is for has no access to this agent, so no "
    "skill can be shared for them."
)


#: Beside a chat's save card the model tends to restate the card ("it needs your OK below"),
#: which reads wrong once the card is answered, so the result spells out how to reply.
#: The card is the `ask` block the model writes, so the rule has to keep it.
CHAT_REPLY_RULE = (
    "Answer anything else they asked first. For this change, say only `reply`, then end "
    "your reply with `ask` exactly: it shows the card. Don't say it needs their OK, isn't "
    "saved yet, or what happens once they approve: the card shows their answer and your "
    "words don't update."
)


def _chat_reply(change: SkillChange) -> str:
    """The lead-in a chat writes just above the save card.

    The card names the skill, says what it does and shows the person's answer, so the
    lead-in only points at it: any outcome or description here repeats the card, and reads
    wrong once the person discards it.
    """
    return f"Here's the {change.name} skill:"


#: Sources only a task's requester and Managers can see.
_TASK_SOURCE_KINDS = frozenset({"ticket", "work_result"})


class SkillSource(BaseModel):
    """What a worker's skill cites, as a shared memory fact does.

    Mirrors the factory's ``MemorySource``, which the omni side can't import; a test keeps
    the two in step.
    """

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["file", "ci_run", "doc", "pr", "ticket", "work_result"]
    ref: str = Field(min_length=1, max_length=500)


_NAME = {
    "type": "string",
    "minLength": 1,
    "maxLength": SKILL_NAME_MAX_CHARS,
    "description": "The skill's name: lowercase letters, digits and hyphens.",
}

_SCHEMAS = [
    {
        "name": LIST_TOOL,
        "description": (
            "List this agent's skills, each one's name and description, and Omnigent's "
            "built-in `system_skills`, which can be read but not changed or deleted."
        ),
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
            "for, the change waits for that person's OK; on a task, a `source` everyone can "
            "see (on a Manager's task, its ticket or work result too) shares it at once. "
            "Tell them with the result's one-line `reply`."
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
                    **SkillSource.model_json_schema(),
                    "description": (
                        "On a task: what the skill cites, a file, CI run, doc or PR everyone "
                        "with access can see, or on a Manager's task its ticket or work "
                        "result. Cited, it's shared at once; otherwise the task's requester "
                        "OKs it first."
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
            "person's chat, or on a task, it waits for that person's OK. Tell them with the "
            "result's one-line `reply`."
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
        own = (
            self._factory.project(conversation.project_id, refresh_gate=False)
            if conversation.project_id
            else None
        )
        home = skills_home(self._factory, own)
        if own is None or home is None or not agent_project_active(self._factory, home.id):
            return _error(NOT_AN_AGENT)
        if home.id != own.id and not serves_scaled_up_skills(self._factory, conversation):
            # A person's chat on a scaled-up project doesn't use the agent's skills, so it
            # can't list, read or change them either.
            return _error(NO_REQUESTER)
        project_id = home.id
        if name == LIST_TOOL:
            skills = [
                skill
                for skill in read_skills(self._factory, project_id)
                if not is_system_skill(skill.name)
            ]
            return _result(
                {
                    "skills": [skill_view(skill) for skill in skills],
                    # Omnigent's own, for every agent; they can be read but not changed.
                    "system_skills": [skill_view(skill) for skill in system_skills()],
                }
            )
        if name == READ_TOOL:
            builtin = system_skill(arguments.get("name"))
            if builtin is not None:
                return _result({**skill_view(builtin, full=True), "read_only": True})
            skill = read_skill(self._factory, project_id, arguments.get("name"))  # type: ignore[arg-type]
            if skill is None:
                return _error(f"No skill named {arguments.get('name')!r}")
            return _result(skill_view(skill, full=True))
        delete = name == DELETE_TOOL
        change = SkillChange.parse({"name": arguments.get("name")} if delete else arguments)
        # The auditor's changes are held to its guardrails: checked here on the skill as it
        # stands, and again as a direct save applies them.
        audit_check = self._audit_check(conversation, home, change, delete=delete)
        if audit_check is not None:
            skill = read_skill(self._factory, project_id, change.name)
            if skill is None and delete:
                return _error(f"No skill named {change.name!r}")
            audit_check(
                None
                if skill is None
                else {"description": skill.description, "instructions": skill.instructions}
            )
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
            return _result(
                {
                    "status": "needs_ok",
                    "save": pending.id,
                    "name": change.name,
                    "ask": save_block(project_id, pending.id),
                    "reply": _chat_reply(change),
                    "how_to_reply": CHAT_REPLY_RULE,
                }
            )
        acting = self._acting(own, home, conversation)
        if acting is None and own.id != home.id:
            # A project scaled up from a task has no direct write: every write, a team
            # session's included, acts with the linked task's requester, or is refused.
            return _error(NO_REQUESTER)
        if acting is not None:
            return self._task_change(
                conversation,
                home,
                change,
                delete=delete,
                source=arguments.get("source"),
                acting=acting,
                audit_check=audit_check,
            )
        if delete:
            if not delete_skill(self._factory, project_id, change.name):
                return _error(f"No skill named {change.name!r}")
            return _result({"deleted": change.name})
        skill, created = write_skill(
            self._factory, project_id, change, by=f"session:{conversation.id}", check=audit_check
        )
        return _result({"status": "created" if created else "updated", **skill_view(skill)})

    def _audit_check(
        self, conversation: Conversation, home: Project, change: SkillChange, *, delete: bool
    ) -> Callable[[Mapping[str, Any] | None], None] | None:
        """For the auditor or a helper, what refuses *change* given the stored skill (or
        ``None``) it applies to; ``None`` for anyone else.

        :raises OmnigentError: When the auditor can't make the change at all.
        """
        from omnigent.omni_agents import audit_gate
        from omnigent.omni_agents.auditor import audit_caller

        caller = audit_caller(self._factory, conversation.id, home.id)
        if caller is None:
            return None
        if change.files:
            raise OmnigentError(audit_gate.SKILL_FILES_REFUSAL, code=ErrorCode.FORBIDDEN)
        refusal_of = audit_gate.skill_checker(self._factory, home, caller)

        def check(stored: Mapping[str, Any] | None) -> None:
            if stored is None and (
                delete or change.description is None or change.instructions is None
            ):
                return  # Nothing to change: the write itself says why.
            current = (
                None
                if stored is None
                else audit_gate.skill_text(stored["description"], stored["instructions"])
            )
            new_text = (
                None
                if delete
                else audit_gate.skill_text(
                    change.description
                    if change.description is not None
                    else stored["description"],  # type: ignore[index]
                    change.instructions
                    if change.instructions is not None
                    else stored["instructions"],  # type: ignore[index]
                )
            )
            refusal = refusal_of(change.name, current, new_text)
            if refusal is not None:
                raise OmnigentError(refusal, code=ErrorCode.FORBIDDEN)

        return check

    def _acting(self, own: Project, home: Project, conversation: Conversation) -> ActingFor | None:
        """Whose rights a skill write from *conversation* uses; ``None`` for no task.

        On the agent's own project that's its tasks' requesters. On a project scaled up from
        a task, it's the person the agent's task is for, since the project's own tickets
        name no one. A person's chat there has no task, so it gets ``None``.
        """
        if own.id == home.id:
            return acting_for(self._factory, own, conversation)
        # A person's chat on the scaled-up project has no task to act for.
        if not is_task_worker(self._factory, own.id, conversation) and not is_team_session(
            self._factory, conversation
        ):
            return None
        from omnigent.omni_agents.automations import agent_level

        link = linked_task(own)
        ticket = self._factory.tickets.get_ticket(home.id, link[1]) if link else None
        person = ticket.requested_by if ticket is not None else None
        if person is None:
            return ActingFor(None, None)
        # Tickets filed on the scaled-up project can name other people; then no one's rights
        # cover the write alone, so it takes no shared write.
        others = _linked_requesters(self._factory, own.id, conversation, strict=False)
        if others is None or not others <= {person}:
            return ActingFor(None, None)
        return ActingFor(person, agent_level(self._factory, home, person))

    def _task_change(
        self,
        conversation: Conversation,
        home: Project,
        change: SkillChange,
        *,
        delete: bool,
        source: Any,
        acting: ActingFor,
        audit_check: Callable[[Mapping[str, Any] | None], None] | None,
    ) -> dict[str, Any]:
        """A write by a worker on a task: it acts with the requester's rights.

        The requester must be an Editor, or a Manager, as a shared memory write needs. A
        write citing something everyone can see, or on a Manager's task its ticket, is
        shared at once, and replacing a skill takes a Manager or the person who last wrote
        it. Otherwise it waits for the requester's OK. The skill is the agent's, so it's
        saved on *home*, whichever project the worker runs on.
        """
        factory = self._factory
        person = acting.person
        if person is None:
            return _error(NO_REQUESTER)
        if acting.level is None:
            return _error(NO_ACCESS_SKILL)
        if acting.level < LEVEL_EDIT:
            return _error(NOT_AN_EDITOR_SKILL.format(role=level_role(acting.level)))
        cited: SkillSource | None = None
        if source is not None and not delete:
            try:
                cited = SkillSource.model_validate(source)
            except ValidationError as error:
                return _error(f"Invalid source: {error.errors(include_url=False)}")
        # Only a task's requester and Managers see it, so on anyone else's task citing it
        # doesn't make the skill something everyone could check: it waits for their OK.
        if cited is not None and (
            cited.kind not in _TASK_SOURCE_KINDS or acting.level >= LEVEL_MANAGE
        ):
            if not may_replace(read_skill(factory, home.id, change.name), acting.level, person):
                return _error(NOT_YOURS_SKILL)
            skill, created = write_skill(factory, home.id, change, by=person, check=audit_check)
            return _result(
                {
                    "status": "created" if created else "updated",
                    "cites": f"{cited.kind} {cited.ref}",
                    **skill_view(skill),
                }
            )
        pending = ask_person(
            factory,
            home.id,
            change,
            person=person,
            session_id=conversation.id,
            delete=delete,
            from_task=True,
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
                "ask": save_block(home.id, pending.id),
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
            home = skills_home(self._runtime, project)
            if home is None or not self._runtime.project_active(home):
                return None
            if home.id != conversation.project_id and not serves_scaled_up_skills(
                self._runtime, conversation
            ):
                return None
            skills = read_skills(self._runtime, home.id)
        index = skills_index(skills)
        if skills:
            index = fenced_data("SKILLS", "This agent's skills, by name and description", index)
        return f"{SKILLS_GUIDANCE}\n\n{index}"
