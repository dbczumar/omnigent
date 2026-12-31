"""Memory on an Omni Agent's board keeps the audience of what it came from.

Shared ``/project/`` memory is in every session's startup index, so private context
must not land there:

- A person's chat saves to that person's own long-term memory, under
  ``/agents/<agent>/``, which other people's sessions never load. A shared write from
  the chat waits as a pending save until the person picks [Save for everyone] or
  [Keep it mine] in the chat.
- A role session's shared write must cite a source everyone with access can see (a
  file, CI run, doc or PR; a ticket or work result only on a Manager's task, since
  only the requester and Managers see a task). Otherwise it is saved for the person
  the session's task is for, in their own memory.
- Every shared entry records its source: what it cites, the date, and the person it
  came from. Managers may delete any shared entry; a person may delete those that
  came from them.

Secrets are never saved: the tools say so, and nothing here asks for one.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.beta.memory import (
    MemoryRead,
    MemoryWrite,
    ProjectMemory,
    in_prefix,
    validate_path,
)
from omnigent.factory.beta.store import BetaStoreError
from omnigent.factory.memory_layout import PROJECT_DECISIONS_PREFIX
from omnigent.omni_agents.mandate_edits import estimate_tokens
from omnigent.omni_agents.memory import (
    MEMORY_SAVE_FENCE,
    PREFERENCES_TARGET_TOKENS,
    personal_root,
    preferences_path,
)
from omnigent.omni_agents.scope import (
    cited_task_requester,
    front_lead_scope,
    is_task_worker,
    task_requester,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MAX_CONTENT_BYTES, MemoryActor
from omnigent.stores.memory_store import validate_path as validate_personal_path

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.beta.tools import BetaToolCall
    from omnigent.factory.runtime import FactoryRuntime

MEMORY_SAVE_KIND = "memory_save"
SAVE_FOR_EVERYONE = "everyone"
KEEP_IT_MINE = "mine"
NO_SOURCE = (
    "Shared memory must cite a `source` everyone with access can see: a file, CI run, "
    "doc or PR, or on a Manager's task its ticket or work result. Nothing was saved."
)
NO_ONES_TASK = (
    "This session's task isn't one person's, and only a task's requester and Managers "
    "see it, so it can't be the `source` of shared memory. Keep it on the ticket, where "
    "its audience can see it, or cite a file, CI run, doc or PR everyone with access can "
    "see. Nothing was saved."
)
#: Sources only a task's requester and Managers can see.
TASK_SOURCE_KINDS = frozenset({"ticket", "work_result"})
SAVE_NOT_FOUND = "Memory save not found"


class MemorySaveChoice(BaseModel):
    """A person's answer to a pending save: share it, or keep it in their own memory."""

    model_config = ConfigDict(extra="forbid", strict=True)
    choice: Literal["everyone", "mine"]


def personal_path(agent_id: str, path: str) -> str:
    """*path* in a person's memory for *agent_id*: ``/project/x`` and ``x`` become
    ``/agents/<agent>/x``; a path already there stays."""
    root = personal_root(agent_id)
    if not path.startswith("/"):
        path = "/" + path
    if not (path == root or path.startswith(root + "/")):
        rest = path.removeprefix("/project") if in_prefix(path, "/project") else path
        path = root + rest
    if path == root:
        raise BetaStoreError(f"Name an entry under {root}/")
    return validate_personal_path(path)


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _personal_store(factory: FactoryRuntime, person: str) -> Any:
    store = factory.personal_memory(person)
    if store is None:
        raise BetaStoreError(
            f"{person}'s own memory is off, on this server or in their settings. "
            "Nothing was saved."
        )
    return store


def person_source(person: str) -> dict[str, str | None]:
    """The source of a shared entry a person saved themselves."""
    return {"kind": "person", "ref": person, "date": _today(), "by": None, "from": person}


def save_personal(factory: FactoryRuntime, person: str, path: str, text: str) -> None:
    _personal_store(factory, person).write(MemoryActor(ACTOR_TYPE_USER, person), path, text)


def _manages(level: int | None) -> bool:
    return (level or 0) >= LEVEL_MANAGE


def _deleted(deleted: bool) -> str:
    return "Memory deleted." if deleted else "Memory entry not found."


NOT_YOURS = (
    "Only a Manager, or the person a shared entry came from, can replace or delete it. "
    "To add a fact, use a new path."
)


def _check_may_change(entry: dict[str, Any] | None, level: int | None, person: str | None) -> None:
    """Replacing a shared entry takes the same right as deleting it."""
    if entry is None or (level or 0) >= LEVEL_MANAGE:
        return
    if person is None or (entry.get("source") or {}).get("from") != person:
        raise OmnigentError(NOT_YOURS, code=ErrorCode.FORBIDDEN)


def delete_shared(memory: ProjectMemory, path: str, level: int | None, person: str | None) -> bool:
    """Delete a shared entry for a Manager, or for the person it came from."""
    entry = memory.read(path)
    if entry is None:
        return False
    _check_may_change(entry, level, person)
    return memory.delete(path)


def _ask(call: BetaToolCall, person: str, path: str, text: str) -> str:
    # Check now what either choice would refuse later, so the card's two buttons both work.
    personal_path(call.project.id, path)
    if len(text.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise BetaStoreError(f"text exceeds {MAX_CONTENT_BYTES} bytes")
    if in_prefix(path, PROJECT_DECISIONS_PREFIX):
        # Decisions come only from a person's answer; a pending save there could never land.
        raise BetaStoreError("Project decisions come only from a person's answer on a ticket")
    entry = ProjectMemory(call.runtime.beta, call.project.id).read(path)
    _check_may_change(entry, call.level, person)
    save_id = uuid.uuid4().hex
    payload = {"v": 1, "path": path, "text": text, "person": person, "created": _today()}
    if not call.runtime.beta.put_doc(call.project.id, MEMORY_SAVE_KIND, save_id, payload):
        raise BetaStoreError("Memory is unavailable for this project")
    block = f'{{"agent": "{call.project.id}", "save": "{save_id}"}}'
    return (
        "Not saved yet: shared memory reaches everyone's sessions, so the person decides. "
        "Ask them in one short line whether everyone should know this, and end your reply "
        "with this block exactly; the chat shows it as [Save for everyone] and [Keep it "
        f"mine]:\n\n```{MEMORY_SAVE_FENCE}\n{block}\n```"
    )


CITED_ONLY_ADDS = (
    "This session isn't on that task, so for its requester it only adds new entries to "
    "their own memory. Their preferences and existing entries change only from their "
    "chat or their task's worker. Use a new path. Nothing was saved."
)


def _own_notes(call: BetaToolCall, role: str, path: str, refusal: str) -> BetaStoreError:
    """*refusal*, naming where the role's own notes would keep what *path* holds."""
    from omnigent.factory.beta.tools import _worker_ticket

    if not in_prefix(path, "/project"):
        return BetaStoreError(refusal)
    rest = path.removeprefix("/project")
    ticket_id = _worker_ticket(call)
    folder = f"/identities/{role}" + (f"/tickets/{ticket_id}" if ticket_id else "")
    return BetaStoreError(
        f"{refusal} To keep it in your role's own notes instead, write it to {folder}{rest} "
        "with no `source`."
    )


def _on_a_ticket(call: BetaToolCall) -> bool:
    """Whether *call*'s session works a ticket: linked to one, or labelled its worker."""
    from omnigent.factory.beta.tools import _worker_ticket

    return (
        is_task_worker(call.runtime, call.project.id, call.conversation)
        or _worker_ticket(call) is not None
    )


def agent_memory_change(
    call: BetaToolCall, options: MemoryWrite | MemoryRead, role: str | None
) -> str | None:
    """Apply a memory write or delete on an agent's board, or ``None`` to leave it to
    Factory's own rules (a role's own notes, and sessions that aren't scoped here)."""
    factory, project = call.runtime, call.project
    writing = isinstance(options, MemoryWrite)
    path = options.path if options.path.startswith("/") else "/" + options.path
    memory = ProjectMemory(factory.beta, project.id)
    scope = front_lead_scope(factory, call.conversation)
    if scope is not None:
        person = scope.person
        if person is None:
            raise BetaStoreError("This chat's person can't be read, so memory can't change.")
        if in_prefix(path, "/project"):
            validate_path(path)
            if isinstance(options, MemoryWrite):
                return _ask(call, person, path, options.text)
            return _deleted(delete_shared(memory, path, call.level, person))
        personal = personal_path(project.id, path)
        if isinstance(options, MemoryWrite):
            save_personal(factory, person, personal, options.text)
            saved = f"Saved to {person}'s own memory at {personal}."
            if personal != preferences_path(project.id):
                return saved
            # Preferences load in full into their chat and their tasks' workers.
            call.edited.append(project)
            tokens = estimate_tokens(options.text)
            if tokens <= PREFERENCES_TARGET_TOKENS:
                return saved
            return (
                f"{saved} It's about {tokens:,} tokens, over its {PREFERENCES_TARGET_TOKENS} "
                "target: merge what overlaps and drop what no longer applies."
            )
        store = _personal_store(factory, person)
        deleted = _deleted(store.delete(MemoryActor(ACTOR_TYPE_USER, person), personal))
        if personal == preferences_path(project.id):
            call.edited.append(project)
        return deleted
    if role is None or not in_prefix(path, "/project"):
        return None
    validate_path(path)
    audit_check = _audit_check(call, options)
    if audit_check is not None:
        if not writing:
            entry = memory.read(path)
            if entry is None:
                return _deleted(False)
            audit_check(entry)
        elif isinstance(options, MemoryWrite) and options.source is None:
            raise OmnigentError(AUDIT_NO_SOURCE, code=ErrorCode.FORBIDDEN)
    # A role acts for the person its task is for, with their rights, not its owner's.
    requester = task_requester(factory, project.id, call.conversation)
    requester_level = factory.project_level(project, requester) if requester else None
    if not writing:
        return _deleted(delete_shared(memory, path, requester_level, requester))
    assert isinstance(options, MemoryWrite)
    if options.source is None:
        if requester is None:
            raise _own_notes(call, role, path, NO_SOURCE)
        return _save_for(call, requester, path, options.text, "No source cited")
    # A session linked to no ticket (the Lead, say) acts for the person whose task it
    # cites. It gets their say over what's shared, not their right to replace entries:
    # anything in its context can name a ticket.
    may_change_level, may_change_person = requester_level, requester
    if requester is None and options.source.kind == "ticket" and not _on_a_ticket(call):
        requester = cited_task_requester(factory, project.id, options.source.ref)
        requester_level = factory.project_level(project, requester) if requester else None
        if requester is not None and requester_level is None:
            # They've left the agent: its content no longer goes to them.
            requester = None
        if requester is not None and not _manages(requester_level):
            personal = personal_path(project.id, path)
            if personal == preferences_path(project.id) or (
                _personal_store(factory, requester).get(
                    MemoryActor(ACTOR_TYPE_USER, requester), personal
                )
                is not None
            ):
                raise BetaStoreError(CITED_ONLY_ADDS)
    # A Manager's answer on their own task is shared at once; anyone else's stays theirs.
    if options.source.kind in TASK_SOURCE_KINDS and not _manages(requester_level):
        if requester is None:
            raise BetaStoreError(NO_ONES_TASK)
        return _save_for(
            call, requester, path, options.text, "A task isn't a source everyone can see"
        )
    source = {
        "kind": options.source.kind,
        "ref": options.source.ref,
        "date": _today(),
        "by": role,
        "from": requester,
    }
    _check_may_change(memory.read(path), may_change_level, may_change_person)
    memory.write(path, options.text, source, check=audit_check)
    return f"Memory saved for everyone, citing {options.source.kind} {options.source.ref}."


AUDIT_NO_SOURCE = "A shared entry from you cites a source everyone who uses the agent can open."


def _audit_check(
    call: BetaToolCall, options: MemoryWrite | MemoryRead
) -> Callable[[Mapping[str, Any] | None], None] | None:
    """For the auditor or a helper, what refuses its shared write or delete given the
    entry there; ``None`` for anyone else.

    Its write is checked first on no entry, so a refusal that doesn't depend on the
    entry comes before anything else happens.

    :raises OmnigentError: When the auditor can't make the change at all.
    """
    from omnigent.omni_agents import audit_gate
    from omnigent.omni_agents.auditor import audit_caller

    caller = audit_caller(call.runtime, call.conversation.id, call.project.id)
    if caller is None:
        return None
    write = options if isinstance(options, MemoryWrite) else None
    source = None if write is None else write.source
    check = audit_gate.memory_checker(
        caller,
        text=None if write is None else write.text,
        source_kind=None if source is None else source.kind,
    )
    check(None)
    return check


def _save_for(call: BetaToolCall, requester: str, path: str, text: str, why: str) -> str:
    """Save a role's write in its requester's own memory, saying why it wasn't shared."""
    project = call.project
    personal = personal_path(project.id, path)
    save_personal(call.runtime, requester, personal, text)
    if personal == preferences_path(project.id):
        # Preferences load in full into their chat and their tasks' workers.
        call.edited.append(project)
    return f"{why}, so this was saved only for {requester}, in their own memory at {personal}."


def _pending(
    factory: FactoryRuntime, project: Project, save_id: str, user_id: str
) -> dict[str, Any]:
    doc = (
        factory.beta.get_doc(project.id, MEMORY_SAVE_KIND, save_id)
        if len(save_id) == 32 and all(c in "0123456789abcdef" for c in save_id)
        else None
    )
    payload = doc.payload if doc is not None else {}
    if payload.get("v") != 1 or payload.get("person") != user_id:
        raise OmnigentError(SAVE_NOT_FOUND, code=ErrorCode.NOT_FOUND)
    return payload


def read_save(
    factory: FactoryRuntime, project: Project, save_id: str, user_id: str
) -> dict[str, Any]:
    """A pending save, for the person it waits on; anyone else gets not found."""
    payload = _pending(factory, project, save_id, user_id)
    return {"id": save_id, "path": payload["path"], "text": payload["text"]}


def decide_save(
    factory: FactoryRuntime,
    project: Project,
    save_id: str,
    user_id: str,
    choice: Literal["everyone", "mine"],
) -> dict[str, Any]:
    """Save a pending entry for everyone, citing its person, or keep it in their memory."""
    payload = _pending(factory, project, save_id, user_id)
    path, text = payload["path"], payload["text"]
    memory = ProjectMemory(factory.beta, project.id)
    level = factory.project_level(project, user_id)
    if choice == SAVE_FOR_EVERYONE:
        if (level or 0) < LEVEL_EDIT:
            raise OmnigentError(SAVE_NOT_FOUND, code=ErrorCode.NOT_FOUND)
        _check_may_change(memory.read(path), level, user_id)
    # Claim the save before applying it, so two answers can't both land.
    if not factory.beta.delete_doc(project.id, MEMORY_SAVE_KIND, save_id):
        raise OmnigentError(SAVE_NOT_FOUND, code=ErrorCode.NOT_FOUND)
    if choice == SAVE_FOR_EVERYONE:
        memory.write(path, text, person_source(user_id))
        saved_at = path
    else:
        saved_at = personal_path(project.id, path)
        save_personal(factory, user_id, saved_at, text)
    return {"id": save_id, "choice": choice, "path": saved_at}
