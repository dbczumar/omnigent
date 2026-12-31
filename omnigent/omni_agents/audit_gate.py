"""Where the auditor's guardrails meet its tools: who is auditing, and what they read.

:mod:`omnigent.omni_agents.auditor_guardrails` decides; this reads the agent's state it
decides on. Only the auditor's and its helpers' sessions are checked here. Everyone
else keeps the agent's normal rules.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.beta import text_history
from omnigent.omni_agents.auditor import (
    AuditCaller,
    audit_caller,
    audit_caller_for_identity,
    audit_helpers,
)
from omnigent.omni_agents.auditor_guardrails import (
    AuditRefusal,
    Evidence,
    IsAuditAuthor,
    TextRevision,
    check_mandate_edit,
    check_memory_change,
    check_skill_edit,
)
from omnigent.omni_agents.mandate_edits import MandateEdit
from omnigent.omni_agents.system_skills import SYSTEM_SKILL_NAMES
from omnigent.planes.project_records import AUDITOR_NAME, factory_settings
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime


def audit_caller_of(
    factory: FactoryRuntime, project_id: str, conversation: Conversation
) -> AuditCaller | None:
    """The auditor or audit helper *conversation* works as on *project_id*, or ``None``.

    A session labeled with an audit role counts even when it isn't that role's active
    session, as a ticket's open worker isn't: what it may change follows its role.
    """
    caller = audit_caller(factory, conversation.id, project_id)
    if caller is not None:
        return caller
    role = (conversation.labels or {}).get(PROJECT_IDENTITY_LABEL_KEY)
    if not role or conversation.project_id != project_id:
        return None
    project = factory.project(project_id)
    if project is None:
        return None
    return audit_caller_for_identity(role, factory_settings(project.config), project_id)


def audit_role_names(factory: FactoryRuntime, project: Project) -> set[str]:
    """The names of the auditor's role and its helpers' roles."""
    names = {AUDITOR_NAME}
    for identity_id in audit_helpers(factory_settings(project.config), project.id):
        identity = factory.identities.get_identity(project.id, identity_id)
        if identity is not None and identity.name:
            names.add(identity.name)
    return names


def audit_author(factory: FactoryRuntime, project: Project) -> IsAuditAuthor:
    """Whether a revision's recorded author was the auditor or one of its helpers.

    A session's revision records its role's name, so this matches by name.
    """
    names = audit_role_names(factory, project)

    def is_audit(by: Mapping[str, Any]) -> bool:
        return by.get("via") == "session" and by.get("role") in names

    return is_audit


def revisions(
    factory: FactoryRuntime, project: Project, subject: str = text_history.MANDATE
) -> list[TextRevision]:
    """*subject*'s text history on *project*, oldest first.

    The store drops a project's oldest revisions to make room, the first change's
    baseline among them. A history that no longer starts at one starts from text whose
    authors are lost, so that text counts as a person's.
    """
    if not text_history.keeps_history(project):
        return []
    out: list[TextRevision] = []
    for doc in reversed(text_history.history(factory, project.id, subject)):
        view = text_history.revision_view(doc)
        by = {key: view[key] for key in ("via", "user_id", "session_id", "role")}
        out.append(TextRevision(text=view["text"], at_s=float(view["at"]), by=by))
    if out and out[0].by.get("via") != "baseline":
        out[0] = TextRevision(text=out[0].text, at_s=out[0].at_s, by={"via": "baseline"})
    return out


def evidence_for(caller: AuditCaller) -> list[Evidence]:
    """What a change by *caller* rests on.

    The auditor reads the agent's shared work; a helper reads one person's own chats,
    which stay that person's.
    """
    if caller.kind == "auditor":
        return [Evidence("analysis", everyone_can_see=True)]
    return [Evidence("analysis", everyone_can_see=False, person_id=caller.person_id)]


def refused(refusal: AuditRefusal | None) -> str | None:
    """A refusal as the tool's error text, or ``None`` when the change may go ahead."""
    return None if refusal is None else f"Refused: {refusal.message}"


def mandate_refusal(
    factory: FactoryRuntime,
    project: Project,
    caller: AuditCaller,
    edit: MandateEdit,
    *,
    current: str,
    result: str,
) -> str | None:
    """Why *caller* may not make *edit* to the mandate, *current*, giving *result*."""
    return refused(
        check_mandate_edit(
            edit,
            kind=caller.kind,
            history=revisions(factory, project),
            current=current,
            result=result,
            evidence=evidence_for(caller),
            is_audit=audit_author(factory, project),
        )
    )


#: Why the auditor can't change a skill's other files: there's no text of theirs to check.
SKILL_FILES_REFUSAL = (
    "Refused: Change a skill's steps, not its other files. Report the file that needs "
    "changing instead."
)


def skill_text(description: str, instructions: str) -> str:
    """What the auditor's skill edits are checked on: the description, then each step."""
    return f"{description}\n\n{instructions}"


def skill_checker(
    factory: FactoryRuntime, project: Project, caller: AuditCaller
) -> Callable[[str, str | None, str | None], str | None]:
    """Why *caller* may not change a skill from one text to another, if it may not.

    Reads the agent's state once, so the check can run while the skill is being saved.
    Skills keep no history, so all of a skill's current text counts as a person's: the
    auditor may add a skill or a step, but rewords and removals are theirs to make.
    """
    is_audit = audit_author(factory, project)
    evidence = evidence_for(caller)

    def check(name: str, current: str | None, new_text: str | None) -> str | None:
        return refused(
            check_skill_edit(
                name,
                kind=caller.kind,
                scope="shared",
                history=[],
                current=current,
                new_text=new_text,
                evidence=evidence,
                is_audit=is_audit,
                system_skill_names=SYSTEM_SKILL_NAMES,
            )
        )

    return check


#: Why the auditor can't replace or delete a shared entry a person saved.
MEMORY_PERSONS_ENTRY_REFUSAL = (
    "A person saved this entry, so it isn't yours to replace or delete. Save "
    "the lesson at a new path, or ask them one question instead."
)

#: Sources only a task's requester and Managers can open.
_TASK_ONLY_SOURCES = frozenset({"ticket", "work_result"})


def memory_checker(
    caller: AuditCaller,
    *,
    text: str | None,
    source_kind: str | None,
) -> Callable[[Mapping[str, Any] | None], None]:
    """What refuses *caller*'s shared memory write of *text* (``None`` deletes), given the
    entry it replaces (``None`` when there's none).

    Reads the agent's state once, so the check can run while the entry is being saved.
    An entry a person saved stays theirs; one the agent's roles saved may be corrected.

    :raises OmnigentError: From the returned check, when it refuses.
    """
    evidence = evidence_for(caller)
    if source_kind is not None:
        evidence.append(
            Evidence("analysis", everyone_can_see=source_kind not in _TASK_ONLY_SOURCES)
        )
    refusal = check_memory_change(kind=caller.kind, scope="shared", evidence=evidence, text=text)

    def check(entry: Mapping[str, Any] | None) -> None:
        if refusal is not None:
            raise OmnigentError(refusal.message, code=ErrorCode.FORBIDDEN)
        if entry is None:
            return
        source = entry.get("source") or {}
        if source.get("kind") == "person" or not source.get("by"):
            raise OmnigentError(MEMORY_PERSONS_ENTRY_REFUSAL, code=ErrorCode.FORBIDDEN)

    return check
