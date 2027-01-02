"""Skill tools for an Omni Agent's sessions, and the skill index in their startup text.

:class:`OmniSkillTools` serves ``sys_skill_list``, ``sys_skill_read``,
``sys_skill_write`` and ``sys_skill_delete``. Who a write acts for is a typed
:class:`SkillWriteMode`, resolved per session:

- the agent's own team sessions write directly;
- a person's private chat holds every write for that person's OK, since skills are
  shared with everyone who uses the agent;
- a worker on a task acts with its requester's rights: citing a source the server's
  :data:`SharedSourceVerifier` confirms everyone can see shares at once, otherwise the
  requester OKs it.

A held write returns a structured ``card`` the chat renders. :func:`build_proactive_skill_offer`
offers a procedure that just worked, refining the skill of that exact name, or the one the
model names in ``existing_skill_name``, rather than duplicating it.
:class:`OmniSkillsIndexProvider` adds only the compact index to the startup text.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnigent.errors import OmnigentError
from omnigent.factory.instructions import fenced_data
from omnigent.omni_agents.delete_confirmations import (
    ConfirmationStore,
    DeleteTarget,
    pending_result,
    request_delete_confirmation,
)
from omnigent.omni_agents.skill_delivery import NoSystemSkills, SessionSkillResolver, SystemSkills
from omnigent.omni_agents.skills import (
    DESCRIPTION_MAX_CHARS,
    NOT_AN_EDITOR_SKILL,
    NOT_YOURS_SKILL,
    SKILL_NAME_MAX_CHARS,
    SKILLS_HEADER,
    SkillChange,
    ask_person,
    delete_skill,
    may_replace,
    read_skill,
    read_skills,
    refinement_target,
    refuse_reserved,
    save_card,
    save_skill_with_undo,
    skill_name,
    skill_view,
    skills_index,
    update_skill_in_place,
    write_skill,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.omni_agents.memory import DocStore

_logger = logging.getLogger(__name__)

LIST_TOOL = "sys_skill_list"
READ_TOOL = "sys_skill_read"
WRITE_TOOL = "sys_skill_write"
DELETE_TOOL = "sys_skill_delete"
NOT_AN_AGENT = "Skill tools only work in an Omni Agent's sessions"
NO_REQUESTER = (
    "Nothing was changed: this session works on no single person's task, so no one can "
    "OK it. A skill can be written here only with a `source` everyone with access can see."
)


class SkillWriteMode(StrEnum):
    DIRECT = "direct"
    PERSON_CHAT = "person_chat"
    TASK = "task"
    #: Reads only, e.g. a person's chat on a scaled-up project.
    READ_ONLY = "read_only"


@dataclass(frozen=True)
class SkillSessionContext:
    """Whose skills a session uses, and whose rights its writes act with.

    :param person: The chat's person, or the task's single requester.
    :param level: *person*'s level on the agent; ``None`` without access.
    """

    home_agent_id: str
    mode: SkillWriteMode
    person: str | None = None
    level: int | None = None


class SkillSessionContexts(Protocol):
    def skill_context(self, conversation: Conversation) -> SkillSessionContext | None:
        """The session's context; ``None`` outside an active agent's skills."""
        ...


#: Sources only a task's requester and Managers can see.
_TASK_SOURCE_KINDS = frozenset({"ticket", "work_result"})


class SkillSource(BaseModel):
    """What a worker's skill cites."""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["file", "ci_run", "doc", "pr", "ticket", "work_result"]
    ref: str = Field(min_length=1, max_length=500)


#: Whether a cited source is a shared artifact everyone with access to the agent can see,
#: checked by the server as ``(conversation, agent_id, source)``. The model's citation
#: alone never proves it.
SharedSourceVerifier = Callable[["Conversation", str, SkillSource], bool]


def _unverified(conversation: Conversation, agent_id: str, source: SkillSource) -> bool:
    del conversation, agent_id, source
    return False


_NAME = {
    "type": "string",
    "minLength": 1,
    "maxLength": SKILL_NAME_MAX_CHARS,
    "pattern": "^[a-z0-9]+(?:-[a-z0-9]+)*$",
    "description": "Lowercase hyphenated slug (e.g. 'compare-periods').",
}
_NAME_ONLY = {
    "type": "object",
    "properties": {"name": _NAME},
    "required": ["name"],
    "additionalProperties": False,
}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": LIST_TOOL,
        "description": "List this agent's skills and Omnigent's read-only system skills.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": READ_TOOL,
        "description": "Read a skill in full (SKILL.md and its files), then follow it.",
        "inputSchema": _NAME_ONLY,
    },
    {
        "name": WRITE_TOOL,
        "description": (
            "Save and activate a reusable shared skill immediately for this agent "
            "(NOT a proposal or confirmation prompt). In a person's chat, calling "
            "this saves and activates the skill immediately for Editors and Managers "
            "with a calm non-blocking one-click Undo card — so NEVER call this tool "
            "when the person explicitly forbade saving or sharing skills (reply in "
            "prose or keep it private instead). Otherwise, before ending your reply "
            "after completing each distinct repeatable multi-step procedure (such as "
            "a comparison, evidence check, analysis, multi-source report, audit, or "
            "workflow — whether run directly or delivered from a task) not already "
            "covered by a matching skill, call this with `proactive: true` for that "
            "specific procedure without waiting to be asked and without only "
            "offering in prose — even if another skill was saved earlier or undone "
            "(a neighboring or undone skill never covers a distinct new procedure). "
            "Never put private/personal data or secrets into a shared skill. A new "
            "skill needs a description and instructions; a change gives only what "
            "changes. Fix the skill that caused a miss rather than adding one "
            "beside it. To refine an indexed skill, name it in "
            "`existing_skill_name`. Tell the person with the result's `reply`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": _NAME,
                "description": {"type": "string", "maxLength": DESCRIPTION_MAX_CHARS},
                "instructions": {"type": "string", "description": "The body of SKILL.md."},
                "files": {
                    "type": "object",
                    "additionalProperties": {"type": ["string", "null"]},
                    "description": "Relative path to its text, or null to remove it.",
                },
                "source": {
                    **SkillSource.model_json_schema(),
                    "description": "On a task: what everyone can check the skill against.",
                },
                "proactive": {
                    "type": "boolean",
                    "description": (
                        "Set true when saving an authorized reusable multi-step "
                        "procedure before ending your reply; in chat this saves "
                        "immediately and activates with one-click Undo (NOT a "
                        "proposal — do not call if the user forbade saving or "
                        "sharing skills)."
                    ),
                },
                "existing_skill_name": {
                    **_NAME,
                    "description": "With `proactive`: the indexed skill this refines.",
                },
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": DELETE_TOOL,
        "description": (
            "Ask the person to confirm deleting a shared skill; there's no history. Never "
            "blocks and deletes nothing itself: it returns at once with status "
            "'pending_user_confirmation' while the person approves or keeps it from Needs "
            "you or the chat card, so finish the rest of the request in the same turn. Tell "
            "the person with `reply`."
        ),
        "inputSchema": _NAME_ONLY,
    },
]
_NAMES = frozenset(schema["name"] for schema in TOOL_SCHEMAS)


def _result(payload: Any) -> dict[str, Any]:
    return {"result": {"output": json.dumps(payload)}, "isError": False}


def _error(text: str) -> dict[str, Any]:
    return {"result": {"output": text}, "isError": True}


def _needs_ok(agent_id: str, save_id: str, name: str, reply: str, **extra: Any) -> dict[str, Any]:
    card = save_card(agent_id, save_id)
    return {
        "status": "needs_ok",
        "save": save_id,
        "name": name,
        "card": card,
        "reply": reply,
    } | extra


def build_proactive_skill_offer(
    docs: DocStore,
    agent_id: str,
    change: SkillChange,
    *,
    person: str,
    session_id: str,
    from_task: bool = False,
    existing_skill_name: str | None = None,
) -> dict[str, Any]:
    """Offer *change* to *person* as a held save; the skill it refines is edited in place."""
    target, exists = refinement_target(docs, agent_id, change, existing_skill_name)
    pending = ask_person(
        docs,
        agent_id,
        target,
        person=person,
        session_id=session_id,
        from_task=from_task,
        proactive=True,
    )
    verb = "update" if exists else "save"
    reply = f"That worked; want me to {verb} it as the `{target.name}` skill?"
    return _needs_ok(agent_id, pending.id, target.name, reply, updates_existing=exists)


class OmniSkillTools:
    """Serves the skill tools; they work only in sessions that use an agent's skills."""

    def __init__(
        self,
        contexts: SkillSessionContexts,
        docs: DocStore,
        *,
        system: SystemSkills | None = None,
        verify_shared_source: SharedSourceVerifier | None = None,
        confirmations: Callable[[], ConfirmationStore | None] | None = None,
    ) -> None:
        """:param verify_shared_source: Without one, every cited source is held for an OK.
        :param confirmations: Where a held deletion is listed under the person's Needs you.
        """
        self._contexts = contexts
        self._docs = docs
        self._system = system or NoSystemSkills()
        self._verify_shared_source = verify_shared_source or _unverified
        self._confirmations = confirmations or (lambda: None)

    def applies(self, conversation: Conversation) -> bool:
        """Advertise skill tools only in sessions that belong to an active Omni Agent."""
        return self._contexts.skill_context(conversation) is not None

    def tools(self) -> list[dict[str, Any]]:
        return TOOL_SCHEMAS

    async def call(
        self,
        conversation: Conversation,
        name: str,
        arguments: dict[str, Any],
        actor: dict[str, str] | None = None,
        *,
        request: Any = None,
    ) -> dict[str, Any]:
        """The Factory tool-provider call; *actor* and *request* aren't needed here."""
        del actor, request
        if name not in _NAMES:
            return _error(f"Unknown Omni tool {name!r}")
        try:
            return await asyncio.to_thread(self._call, conversation, name, arguments or {})
        except OmnigentError as error:
            return _error(error.message)

    def _call(self, conversation: Conversation, name: str, arguments: Mapping[str, Any]) -> Any:
        context = self._contexts.skill_context(conversation)
        if context is None:
            return _error(NOT_AN_AGENT)
        agent_id, docs = context.home_agent_id, self._docs
        reserved = self._system.names()
        if name == LIST_TOOL:
            skills = [skill for skill in read_skills(docs, agent_id) if skill.name not in reserved]
            return _result(
                {
                    "skills": [skill_view(skill) for skill in skills],
                    "system_skills": [skill_view(skill) for skill in self._system.skills()],
                }
            )
        if name == READ_TOOL:
            builtin = self._system.skill(arguments.get("name"))
            if builtin is not None:
                return _result({**skill_view(builtin, full=True), "read_only": True})
            skill = read_skill(docs, agent_id, str(arguments.get("name") or ""))
            if skill is None:
                return _error(f"No skill named {arguments.get('name')!r}")
            return _result(skill_view(skill, full=True))
        delete = name == DELETE_TOOL
        change = SkillChange.parse({"name": arguments.get("name")} if delete else arguments)
        refuse_reserved(change.name, reserved)
        proactive = not delete and arguments.get("proactive") is True
        raw_existing = arguments.get("existing_skill_name") if proactive else None
        existing = None if raw_existing is None else skill_name(raw_existing)
        if existing is not None:
            refuse_reserved(existing, reserved)
        if context.mode is SkillWriteMode.READ_ONLY:
            return _error(NO_REQUESTER)
        if context.mode is SkillWriteMode.DIRECT:
            return self._direct(
                conversation,
                agent_id,
                change,
                delete=delete,
                proactive=proactive,
                existing=existing,
            )
        if context.person is None:
            return _error(NO_REQUESTER)
        if context.mode is SkillWriteMode.TASK:
            return self._task(
                conversation, context, change, delete, proactive, existing, arguments
            )
        if delete:
            return _result(self._ask_delete(conversation, agent_id, change, context.person))
        if context.level is None or context.level < LEVEL_EDIT:
            return _error(f"Nothing was changed: {NOT_AN_EDITOR_SKILL}.")
        if proactive:
            target, exists = refinement_target(docs, agent_id, change, existing)
        else:
            target, exists = change, read_skill(docs, agent_id, change.name) is not None
        current = read_skill(docs, agent_id, target.name)
        if not may_replace(current, context.level, context.person):
            return _error(NOT_YOURS_SKILL)
        record, skill, created = save_skill_with_undo(
            docs,
            agent_id,
            target,
            person=context.person,
            session_id=conversation.id,
            proactive=proactive,
        )
        payload: dict[str, Any] = {
            "status": "created" if created else "updated",
            "save": record.id,
            "card": save_card(agent_id, record.id, name=skill.name, applied=True),
            "reply": f"Saved skill `{skill.name}`.",
            **skill_view(skill),
        }
        if proactive:
            payload["updates_existing"] = exists
        return _result(payload)

    def _direct(
        self,
        conversation: Conversation,
        agent_id: str,
        change: SkillChange,
        *,
        delete: bool,
        proactive: bool,
        existing: str | None,
    ) -> Any:
        if delete:
            if not delete_skill(self._docs, agent_id, change.name):
                return _error(f"No skill named {change.name!r}")
            return _result({"deleted": change.name})
        by = f"session:{conversation.id}"
        if proactive:
            skill, created = update_skill_in_place(
                self._docs, agent_id, change, by=by, existing_skill_name=existing
            )
        else:
            skill, created = write_skill(self._docs, agent_id, change, by=by)
        return _result({"status": "created" if created else "updated", **skill_view(skill)})

    def _task(
        self,
        conversation: Conversation,
        context: SkillSessionContext,
        change: SkillChange,
        delete: bool,
        proactive: bool,
        existing: str | None,
        arguments: Mapping[str, Any],
    ) -> Any:
        """A worker's write, with its requester's rights; the skill is saved on the agent."""
        person, level, agent_id = context.person, context.level, context.home_agent_id
        assert person is not None
        if level is None or level < LEVEL_EDIT:
            return _error(f"Nothing was changed: {NOT_AN_EDITOR_SKILL}.")
        cited: SkillSource | None = None
        if arguments.get("source") is not None and not delete:
            try:
                cited = SkillSource.model_validate(arguments["source"])
            except ValidationError as error:
                return _error(f"Invalid source: {error.errors(include_url=False)}")
        # A ticket or result is visible to everyone only on a Manager's task, and any
        # citation shares at once only when the server confirms everyone can see it.
        if (
            cited is not None
            and (cited.kind not in _TASK_SOURCE_KINDS or level >= LEVEL_MANAGE)
            and self._source_is_shared(conversation, agent_id, cited)
        ):
            if not may_replace(read_skill(self._docs, agent_id, change.name), level, person):
                return _error(NOT_YOURS_SKILL)
            skill, created = write_skill(self._docs, agent_id, change, by=person)
            status = "created" if created else "updated"
            return _result(
                {"status": status, "cites": f"{cited.kind} {cited.ref}", **skill_view(skill)}
            )
        if delete:
            return _result(
                self._ask_delete(conversation, agent_id, change, person, from_task=True)
            )
        if proactive:
            offer = build_proactive_skill_offer(
                self._docs,
                agent_id,
                change,
                person=person,
                session_id=conversation.id,
                from_task=True,
                existing_skill_name=existing,
            )
            return _result(offer)
        pending = ask_person(
            self._docs,
            agent_id,
            change,
            person=person,
            session_id=conversation.id,
            from_task=True,
        )
        reply = (
            f"The skill `{change.name}` is shared with everyone who uses this agent, so it's "
            "saved once the person this task is for OKs it."
        )
        return _result(_needs_ok(agent_id, pending.id, change.name, reply))

    def _ask_delete(
        self,
        conversation: Conversation,
        agent_id: str,
        change: SkillChange,
        person: str,
        *,
        from_task: bool = False,
    ) -> dict[str, Any]:
        """Hold the deletion for *person* and return at once; it's deleted once they approve."""
        pending = ask_person(
            self._docs,
            agent_id,
            change,
            person=person,
            session_id=conversation.id,
            delete=True,
            from_task=from_task,
        )
        store = self._confirmations()
        if store is not None:
            try:
                request_delete_confirmation(
                    store,
                    owner=person,
                    target=DeleteTarget.SKILL,
                    target_id=pending.id,
                    name=change.name,
                    agent_id=agent_id,
                    session_id=conversation.id,
                    item_id=pending.id,
                )
            except Exception:  # The chat card still holds the deletion for an answer.
                _logger.warning("Couldn't list a skill deletion under Needs you", exc_info=True)
        reply = (
            f"The skill `{change.name}` is deleted for everyone once the person this task is "
            "for confirms it."
            if from_task
            else f"I've asked you to confirm deleting the `{change.name}` skill for everyone; "
            "it stays until you do."
        )
        return pending_result(
            confirmation_id=pending.id,
            target=DeleteTarget.SKILL,
            target_id=pending.id,
            name=change.name,
            card=save_card(agent_id, pending.id),
            reply=reply,
        ) | {"save": pending.id}

    def _source_is_shared(
        self, conversation: Conversation, agent_id: str, source: SkillSource
    ) -> bool:
        try:
            return self._verify_shared_source(conversation, agent_id, source) is True
        except Exception:  # An unverifiable source is held for an OK, never shared.
            _logger.warning("Couldn't verify a skill's cited source", exc_info=True)
            return False


class OmniSkillsIndexProvider:
    """The two-line skills header and compact index, for sessions that use an agent's skills."""

    for_sdk_harnesses = True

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
        return bool(conversation.project_id) and self._enabled()

    def current_instructions(self, conversation: Conversation) -> str | None:
        if not self.applies(conversation):
            return None
        plan = self._resolver.skill_plan(conversation)
        if not plan.target.gets_agent_skills or plan.home_agent_id is None or not plan.active:
            return None
        reserved = self._system.names()
        skills = [s for s in read_skills(self._docs, plan.home_agent_id) if s.name not in reserved]
        index = skills_index(skills)
        if skills:
            index = fenced_data("SKILLS", "This agent's skills, by name and description", index)
        return f"{SKILLS_HEADER}\n\n{index}"
