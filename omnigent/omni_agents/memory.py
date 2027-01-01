"""Where an Omni Agent keeps what it learns, and who each saved thing is for.

Every write goes through :func:`route_memory_write`, which decides its audience in code:

- **Shared** memory under ``/project/`` is read by everyone who uses the agent.
- **Personal** memory under ``/agents/<agent>/`` in one person's own long-term memory
  is read only by that person's sessions; their preferences are one entry there.
- **Scratch** is the current task only and is never saved.

Something learned from a private source (a DM, a personal doc or email, a private chat,
or a task's ticket or result) never reaches shared memory on its own: it stays personal
unless its person answers a :class:`PendingMemorySave` with "Save for everyone".

:class:`DocStore` is the document interface the learning primitives use; the Factory
beta store satisfies it.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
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


class RoutingAction(StrEnum):
    WRITE = "write"
    ASK = "ask"


class RoutingReason(StrEnum):
    TRANSIENT = "transient"
    PREFERENCE = "preference"
    PERSONAL_REQUESTED = "personal_requested"
    SCRATCH_REQUESTED = "scratch_requested"
    SHARED_ALLOWED = "shared_allowed"
    PERSON_CHOSE_EVERYONE = "person_chose_everyone"
    PERSON_CHOSE_MINE = "person_chose_mine"
    PRIVATE_SOURCE = "private_source"
    NEEDS_MANAGER = "needs_manager"


class MemoryWriteRequest(BaseModel):
    """One thing to remember, as the agent's memory tool asks to save it.

    :param requested_scope: Where the agent suggests it goes; code decides.
    :param choice: Set only from the person's own answer to a pending save card.
    :param transient: A one-off ("just this once"): used for this task, never saved.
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
    choice: SaveChoice | None = None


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
    choices: tuple[SaveChoice, ...] = (SaveChoice.EVERYONE, SaveChoice.MINE)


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


def _ask(request: MemoryWriteRequest, reason: RoutingReason, leaf: str) -> MemoryRoutingDecision:
    pending = PendingMemorySave(
        id=uuid.uuid4().hex,
        agent_id=request.agent_id,
        person=request.person,
        leaf=leaf,
        content=request.content,
        source_kind=request.source_kind,
        reason=reason,
    )
    return MemoryRoutingDecision(RoutingAction.ASK, None, reason, pending=pending)


def route_memory_write(
    request: MemoryWriteRequest, *, actor_is_manager: bool
) -> MemoryRoutingDecision:
    """Decide the audience of *request*.

    A preference is always its person's. A shared write needs a source everyone can see
    and a Manager, or its person's explicit "Save for everyone"; anything else the agent
    wants shared becomes a :class:`PendingMemorySave` for the person to answer.

    :param actor_is_manager: Whether the person the write acts for manages the agent.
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
    if request.choice is SaveChoice.MINE:
        return _personal(request, RoutingReason.PERSON_CHOSE_MINE, leaf)
    if request.choice is SaveChoice.EVERYONE:
        return _shared(RoutingReason.PERSON_CHOSE_EVERYONE, leaf)
    if request.requested_scope is AudienceScope.SCRATCH:
        return MemoryRoutingDecision(
            RoutingAction.WRITE, AudienceScope.SCRATCH, RoutingReason.SCRATCH_REQUESTED
        )
    if request.requested_scope is not AudienceScope.SHARED:
        return _personal(request, RoutingReason.PERSONAL_REQUESTED, leaf)
    if source_visibility(request.source_kind) is not SourceVisibility.SHARED:
        return _ask(request, RoutingReason.PRIVATE_SOURCE, leaf)
    if not actor_is_manager:
        return _ask(request, RoutingReason.NEEDS_MANAGER, leaf)
    return _shared(RoutingReason.SHARED_ALLOWED, leaf)


def decide_memory_save(
    pending: PendingMemorySave, choice: SaveChoice, *, person: str | None
) -> MemoryRoutingDecision:
    """Route *pending* by its person's answer; anyone else's answer is refused."""
    if person is None or person != pending.person:
        raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
    if choice not in pending.choices:
        raise OmnigentError(
            f"{choice!r} isn't one of this save's choices", code=ErrorCode.INVALID_INPUT
        )
    request = MemoryWriteRequest(
        agent_id=pending.agent_id,
        person=pending.person,
        leaf=pending.leaf,
        content=pending.content,
        source_kind=pending.source_kind,
        choice=choice,
    )
    return route_memory_write(request, actor_is_manager=False)
