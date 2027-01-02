"""Where an Omni Agent keeps what it learns, and who each saved thing is for.

Every write goes through :func:`route_memory_write`, which decides its audience in code:

- **Shared** memory under ``/project/`` is read by everyone who uses the agent.
- **Personal** memory under ``/agents/<agent>/`` in one person's own long-term memory
  is read only by that person's sessions; their preferences are one entry there.
- **Scratch** is the current task only and is never saved.

Something learned from a private source (a DM, a personal doc or email, a private chat,
or a task's ticket or result) never reaches shared memory on its own: it stays personal
unless its person answers a :class:`PendingMemorySave` with "Save for everyone". A shared
write that only lacks a Manager waits for a Manager's "Save for everyone".

What the model may set is :class:`MemoryToolInput`. Who acts, whether they manage the
agent, how visible the source really is, and a person's answer are server facts, passed to
:func:`route_memory_write` as keyword arguments and never read from the model's input.

:class:`DocStore` is the document interface the learning primitives use; the Factory
beta store satisfies it.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from omnigent.errors import ErrorCode, OmnigentError

#: Where an agent's per-person memory lives in each person's long-term memory.
PERSONAL_ROOT = "/agents"
#: Where an agent's shared memory lives.
SHARED_ROOT = "/project"
#: The fixed entry for how a person likes the agent to work with them.
PREFERENCES_LEAF = "preferences"
#: About how long a person's preferences for one agent should stay.
PREFERENCES_TARGET_TOKENS = 500
#: The most of a person's preferences the startup text carries, about the target above.
PREFERENCES_MAX_CHARS = 2_000
#: Most characters in a memory path's leaf, below the memory store's path limit.
LEAF_MAX_CHARS = 256


def personal_root(agent_id: str) -> str:
    return f"{PERSONAL_ROOT}/{agent_id}"


def preferences_path(agent_id: str) -> str:
    """The one entry a person's preferences for *agent_id* live in."""
    return f"{personal_root(agent_id)}/{PREFERENCES_LEAF}"


class StoredDoc(Protocol):
    @property
    def key(self) -> str: ...
    @property
    def payload(self) -> dict[str, Any]: ...
    @property
    def updated_at(self) -> int: ...


class DocPage(Protocol):
    @property
    def items(self) -> Sequence[StoredDoc]: ...
    @property
    def next_cursor(self) -> str | None: ...


class DocStore(Protocol):
    """The document calls the learning primitives make, as the Factory beta store has them.

    ``put_doc(..., insert_only=True)`` returns ``False`` when the key already exists.
    A refused write raises :class:`ValueError`.
    """

    def get_doc(self, project_id: str, kind: str, key: str) -> StoredDoc | None: ...

    def get_docs_across_projects(
        self, kind: str, refs: Sequence[tuple[str, str]]
    ) -> Mapping[tuple[str, str], StoredDoc]:
        """The documents among the ``(project_id, key)`` *refs*, read in one query.

        At most 100 refs. Missing, damaged and gated-off documents are left out.
        """
        ...

    def list_docs(
        self,
        project_id: str,
        kind: str,
        *,
        prefix: str = "",
        after: str | None = None,
        limit: int = 50,
    ) -> DocPage: ...

    def put_doc(
        self,
        project_id: str,
        kind: str,
        key: str,
        payload: dict[str, Any],
        *,
        insert_only: bool = False,
    ) -> bool: ...

    def update_doc(
        self,
        project_id: str,
        kind: str,
        key: str,
        change: Callable[[dict[str, Any]], dict[str, Any] | None],
        *,
        matches: Callable[[dict[str, Any]], bool] | None = None,
        take_quota: bool = True,
    ) -> bool: ...

    def delete_doc(self, project_id: str, kind: str, key: str) -> bool: ...

    def now(self) -> float: ...


class AudienceScope(StrEnum):
    SHARED = "shared"
    PERSONAL = "personal"
    SCRATCH = "scratch"


class SourceVisibility(StrEnum):
    """Who can see what a memory was learned from."""

    SHARED = "shared"
    PRIVATE_SOURCE = "private_source"
    TASK_ONLY = "task_only"


class SourceKind(StrEnum):
    FILE = "file"
    CI_RUN = "ci_run"
    DOC = "doc"
    PR = "pr"
    DM = "dm"
    PERSONAL_DOC = "personal_doc"
    PERSONAL_EMAIL = "personal_email"
    PRIVATE_CHAT = "private_chat"
    TICKET = "ticket"
    WORK_RESULT = "work_result"


SOURCE_VISIBILITY: dict[SourceKind, SourceVisibility] = {
    SourceKind.FILE: SourceVisibility.SHARED,
    SourceKind.CI_RUN: SourceVisibility.SHARED,
    SourceKind.DOC: SourceVisibility.SHARED,
    SourceKind.PR: SourceVisibility.SHARED,
    SourceKind.DM: SourceVisibility.PRIVATE_SOURCE,
    SourceKind.PERSONAL_DOC: SourceVisibility.PRIVATE_SOURCE,
    SourceKind.PERSONAL_EMAIL: SourceVisibility.PRIVATE_SOURCE,
    SourceKind.PRIVATE_CHAT: SourceVisibility.PRIVATE_SOURCE,
    SourceKind.TICKET: SourceVisibility.TASK_ONLY,
    SourceKind.WORK_RESULT: SourceVisibility.TASK_ONLY,
}


def source_visibility(kind: SourceKind | None) -> SourceVisibility:
    """Who can see *kind*; an unnamed source is treated as private."""
    return SOURCE_VISIBILITY[kind] if kind is not None else SourceVisibility.PRIVATE_SOURCE


class MemoryKind(StrEnum):
    """A fact about the work, or how one person likes the agent to work with them."""

    FACT = "fact"
    PREFERENCE = "preference"


class SaveChoice(StrEnum):
    """A person's answer to a :class:`PendingMemorySave`, shown as its two buttons."""

    EVERYONE = "everyone"  # [Save for everyone]
    MINE = "mine"  # [Keep it mine]
    DISCARD = "discard"  # [Don't save]


class RoutingAction(StrEnum):
    WRITE = "write"
    ASK = "ask"
    DISCARD = "discard"


class RoutingReason(StrEnum):
    TRANSIENT = "transient"
    PREFERENCE = "preference"
    PERSONAL_REQUESTED = "personal_requested"
    SCRATCH_REQUESTED = "scratch_requested"
    SHARED_ALLOWED = "shared_allowed"
    PERSON_CHOSE_EVERYONE = "person_chose_everyone"
    PERSON_CHOSE_MINE = "person_chose_mine"
    PERSON_DISCARDED = "person_discarded"
    MANAGER_APPROVED = "manager_approved"
    PRIVATE_SOURCE = "private_source"
    NEEDS_MANAGER = "needs_manager"


class MemoryToolInput(BaseModel):
    """What the model may set when it asks to remember something; nothing here is trusted.

    :param path: The entry's path inside the agent's memory.
    :param scope: Where the model suggests it goes; code decides.
    :param source_kind: What the model says it learned this from. It can only make a
        write more private; the server's verified visibility decides sharing.
    :param transient: A one-off ("just this once"): used for this task, never saved.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str = Field(min_length=1, max_length=LEAF_MAX_CHARS)
    content: str
    scope: AudienceScope | None = None
    summary: str | None = None
    kind: MemoryKind = MemoryKind.FACT
    source_kind: SourceKind | None = None
    transient: bool = False


class MemoryWriteRequest(BaseModel):
    """One thing to remember, for the server-known *person* on *agent_id*.

    Build it from the model's input with :meth:`from_tool`; the fields besides
    *agent_id* and *person* are the model's and are routed as suggestions only.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_id: str = Field(min_length=1)
    person: str = Field(min_length=1)
    leaf: str = Field(min_length=1, max_length=LEAF_MAX_CHARS)
    content: str
    kind: MemoryKind = MemoryKind.FACT
    requested_scope: AudienceScope | None = None
    source_kind: SourceKind | None = None
    transient: bool = False

    @classmethod
    def from_tool(cls, tool: MemoryToolInput, *, agent_id: str, person: str) -> MemoryWriteRequest:
        """*tool*'s write, for the *person* and *agent_id* the server resolved."""
        return cls(
            agent_id=agent_id,
            person=person,
            leaf=tool.path,
            content=tool.content,
            kind=tool.kind,
            requested_scope=tool.scope,
            source_kind=tool.source_kind,
            transient=tool.transient,
        )


@dataclass(frozen=True)
class PendingMemorySave:
    """A write that waits for its person to pick who it's for."""

    id: str
    agent_id: str
    person: str
    leaf: str
    content: str
    source_kind: SourceKind | None
    reason: RoutingReason
    choices: tuple[SaveChoice, ...] = (SaveChoice.EVERYONE, SaveChoice.MINE, SaveChoice.DISCARD)
    needs_manager: bool = False


@dataclass(frozen=True)
class MemoryRoutingDecision:
    """Where a write goes.

    :param owner: Whose personal memory holds it; ``None`` for shared or scratch.
    :param path: The memory path to write; ``None`` for scratch or an ask.
    :param pending: The card to show when *action* is :attr:`RoutingAction.ASK`.
    """

    action: RoutingAction
    scope: AudienceScope | None
    reason: RoutingReason
    owner: str | None = None
    path: str | None = None
    pending: PendingMemorySave | None = None


def _leaf(raw: str) -> str:
    text = raw.strip().strip("/")
    parts = PurePosixPath(text).parts if text else ()
    if not parts or any(part in (".", "..") for part in parts) or "\x00" in text:
        raise OmnigentError(
            f"{raw!r} isn't a memory path inside the agent's memory",
            code=ErrorCode.INVALID_INPUT,
        )
    return "/".join(parts)


def _personal(
    request: MemoryWriteRequest, reason: RoutingReason, leaf: str
) -> MemoryRoutingDecision:
    return MemoryRoutingDecision(
        RoutingAction.WRITE,
        AudienceScope.PERSONAL,
        reason,
        owner=request.person,
        path=f"{personal_root(request.agent_id)}/{leaf}",
    )


def _shared(reason: RoutingReason, leaf: str) -> MemoryRoutingDecision:
    return MemoryRoutingDecision(
        RoutingAction.WRITE, AudienceScope.SHARED, reason, path=f"{SHARED_ROOT}/{leaf}"
    )


def _ask(
    request: MemoryWriteRequest,
    reason: RoutingReason,
    leaf: str,
    *,
    needs_manager: bool = False,
) -> MemoryRoutingDecision:
    pending = PendingMemorySave(
        id=uuid.uuid4().hex,
        agent_id=request.agent_id,
        person=request.person,
        leaf=leaf,
        content=request.content,
        source_kind=request.source_kind,
        reason=reason,
        needs_manager=needs_manager,
    )
    return MemoryRoutingDecision(RoutingAction.ASK, None, reason, pending=pending)


def _visibility(
    request: MemoryWriteRequest, verified: SourceVisibility | None
) -> SourceVisibility:
    # Unverified counts as private, and the model's claim can only narrow what's verified.
    if verified is None:
        return SourceVisibility.PRIVATE_SOURCE
    claimed = source_visibility(request.source_kind)
    return verified if claimed is SourceVisibility.SHARED else claimed


def route_memory_write(
    request: MemoryWriteRequest,
    *,
    actor_is_manager: bool,
    verified_source_visibility: SourceVisibility | None = None,
    choice: SaveChoice | None = None,
) -> MemoryRoutingDecision:
    """Decide the audience of *request*.

    A preference is always its person's. A shared write needs a source the server
    verified everyone can see and a Manager, or an answer to a pending save; anything
    else the agent wants shared becomes a :class:`PendingMemorySave`.

    Every keyword argument is server-supplied, never from the model's input.

    :param actor_is_manager: Whether the person the write acts for manages the agent.
    :param verified_source_visibility: Who the server checked can see the source;
        ``None`` when it didn't, which counts as private.
    :param choice: The answer :func:`decide_memory_save` already authorized.
    """
    if request.transient:
        return MemoryRoutingDecision(
            RoutingAction.WRITE, AudienceScope.SCRATCH, RoutingReason.TRANSIENT
        )
    if request.kind is MemoryKind.PREFERENCE:
        # A rule for everyone is a mandate edit, never a shared preference.
        return MemoryRoutingDecision(
            RoutingAction.WRITE,
            AudienceScope.PERSONAL,
            RoutingReason.PREFERENCE,
            owner=request.person,
            path=preferences_path(request.agent_id),
        )
    leaf = _leaf(request.leaf)
    if choice is SaveChoice.DISCARD:
        return MemoryRoutingDecision(RoutingAction.DISCARD, None, RoutingReason.PERSON_DISCARDED)
    if choice is SaveChoice.MINE:
        return _personal(request, RoutingReason.PERSON_CHOSE_MINE, leaf)
    if choice is SaveChoice.EVERYONE:
        return _shared(RoutingReason.PERSON_CHOSE_EVERYONE, leaf)
    if request.requested_scope is AudienceScope.SCRATCH:
        return MemoryRoutingDecision(
            RoutingAction.WRITE, AudienceScope.SCRATCH, RoutingReason.SCRATCH_REQUESTED
        )
    if request.requested_scope is not AudienceScope.SHARED:
        return _personal(request, RoutingReason.PERSONAL_REQUESTED, leaf)
    if _visibility(request, verified_source_visibility) is not SourceVisibility.SHARED:
        return _ask(
            request, RoutingReason.PRIVATE_SOURCE, leaf, needs_manager=not actor_is_manager
        )
    if not actor_is_manager:
        return _ask(request, RoutingReason.NEEDS_MANAGER, leaf, needs_manager=True)
    return _shared(RoutingReason.SHARED_ALLOWED, leaf)


#: What a non-Manager is told when they try to share a save that needs a Manager.
NEEDS_MANAGER_MEMORY = "Only a Manager of this agent can save this for everyone"


def decide_memory_save(
    pending: PendingMemorySave,
    choice: SaveChoice,
    *,
    person: str | None,
    actor_is_manager: bool,
) -> MemoryRoutingDecision:
    """Route *pending* by an authorized answer.

    Its person may keep it theirs or discard it. "Save for everyone" needs a Manager
    whenever the save requires Manager approval (:attr:`PendingMemorySave.needs_manager`
    or :attr:`RoutingReason.NEEDS_MANAGER`). A Manager may answer another person's
    :attr:`RoutingReason.NEEDS_MANAGER` save; a private-source save is answered only by
    its person (and requires that person to be a Manager to choose ``EVERYONE``).

    :param actor_is_manager: Whether *person* manages the agent, from the server.
    """
    if person is None:
        raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
    if choice not in pending.choices:
        raise OmnigentError(
            f"{choice!r} isn't one of this save's choices", code=ErrorCode.INVALID_INPUT
        )
    manager_only_queue = pending.reason is RoutingReason.NEEDS_MANAGER
    requires_manager = pending.needs_manager or manager_only_queue
    if person != pending.person:
        # A Manager approves or declines another person's non-private save waiting for one.
        if not (manager_only_queue and actor_is_manager):
            raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
        if choice is SaveChoice.MINE:
            raise OmnigentError(
                "Only its person can keep this save as theirs", code=ErrorCode.FORBIDDEN
            )
    if choice is SaveChoice.EVERYONE and not actor_is_manager:
        raise OmnigentError(NEEDS_MANAGER_MEMORY, code=ErrorCode.FORBIDDEN)
    request = MemoryWriteRequest(
        agent_id=pending.agent_id,
        person=pending.person,
        leaf=pending.leaf,
        content=pending.content,
        source_kind=pending.source_kind,
    )
    decision = route_memory_write(request, actor_is_manager=actor_is_manager, choice=choice)
    if requires_manager and choice is SaveChoice.EVERYONE:
        return MemoryRoutingDecision(
            decision.action, decision.scope, RoutingReason.MANAGER_APPROVED, path=decision.path
        )
    return decision
