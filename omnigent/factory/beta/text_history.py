"""A project's history of changes to its standing text, with restore.

Each change is one ``text_revision`` document that holds the text as it stood after
the change, and who made it. A change's earlier text is the revision before it, so the
first change on a project also records the text it replaced, as a ``baseline``.

Only an Omni Agent's project keeps a history today: there the agent rewrites its own
mandate and adds or changes its roles without asking, so a Manager needs to see each
change and can put an earlier version back. A role's revisions, under its ``persona-``
subject, hold its name and instructions and whether it is in use, so undoing a role the
agent added retires it.
"""

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import SQLAlchemyError

from omnigent.db.envelope import EnvelopeCipherUnavailableError
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.beta.routes import BetaCaller, BetaGate
from omnigent.factory.beta.store import PAGE_MAX, BetaCapError, BetaStoreError, Doc
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.factory.project_settings import factory_settings, validate_mandate
from omnigent.omni_agents import agent_block
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.server.project_text_refresh import refresh_after_project_text_edit

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

_log = logging.getLogger(__name__)

KIND = "text_revision"
MANDATE = "mandate"
#: A role's subject is this prefix and its id.
PERSONA_PREFIX = "persona-"
_PERSONA_ID = re.compile("[0-9a-f]{32}")

#: How a revision came about: the text before the first change, a session's write, a
#: person's edit, or a person putting an earlier version back.
Via = Literal["baseline", "session", "person", "restore"]

# A lost record never undoes the change it describes.
_BEST_EFFORT_ERRORS = (BetaStoreError, SQLAlchemyError, EnvelopeCipherUnavailableError)

# Nanoseconds, padded so keys sort by time within a subject.
_AT_WIDTH = 20


def keeps_history(project: "Project") -> bool:
    """Whether *project* records its text changes: an Omni Agent's project does."""
    return agent_block(project.config) is not None


def mandate_of(project: "Project") -> str:
    """The project's mandate as stored, empty when it has none."""
    mandate = factory_settings(project.config).get("mandate")
    return mandate if isinstance(mandate, str) else ""


def capture_replaced(
    authorize: Callable[["Project", "Session"], None] | None = None,
) -> tuple[Callable[["Project", "Session"], None], list[str]]:
    """An ``authorize`` callback for ``settings.update`` that keeps the mandate the write
    replaces, read under the project's row lock, so a write racing it can't make the
    recorded change start from the wrong text. Wraps *authorize* when given.

    :returns: The callback, and the list whose last item is the replaced mandate.
    """
    replaced: list[str] = []

    def check(project: "Project", session: "Session") -> None:
        if authorize is not None:
            authorize(project, session)
        replaced.append(mandate_of(project))

    return check, replaced


def _key(subject: str, at_ns: int) -> str:
    return f"{subject}:{at_ns:0{_AT_WIDTH}d}:{uuid.uuid4().hex}"


def _revisions(runtime: "FactoryRuntime", project_id: str, subject: str) -> list[Doc]:
    """Every readable revision of *subject*, oldest first. The kind's cap is a page."""
    page = runtime.beta.list_docs(project_id, KIND, prefix=f"{subject}:", limit=PAGE_MAX)
    return [doc for doc in page.items if isinstance(doc.payload.get("text"), str)]


def _put(
    runtime: "FactoryRuntime",
    project_id: str,
    subject: str,
    payload: dict[str, Any],
    keep: str | None = None,
) -> str:
    """Store one revision. At the kind's cap, which the mandate and every role share,
    make room by dropping the oldest revision of any subject, never *keep*: the baseline
    the same change just wrote, which its undo needs."""
    key = _key(subject, payload["at_ns"])
    try:
        runtime.beta.put_doc(project_id, KIND, key, payload)
    except BetaCapError:
        # The kind's cap is one page.
        docs = runtime.beta.list_docs(project_id, KIND, limit=PAGE_MAX).items
        candidates = sorted(
            (doc for doc in docs if doc.key != keep),
            key=lambda doc: (_at_ns(doc), doc.key),
        )
        if not candidates:
            raise
        runtime.beta.delete_doc(project_id, KIND, candidates[0].key)
        runtime.beta.put_doc(project_id, KIND, key, payload)
    return key


def _at_ns(doc: Doc) -> int:
    at_ns = doc.payload.get("at_ns")
    return at_ns if isinstance(at_ns, int) else 0


def role_subject(identity_id: str) -> str | None:
    """The history subject of the role *identity_id*, or ``None`` for an id the history's
    keys can't hold, such as the Lead's."""
    if identity_id == LEAD_IDENTITY_UUID or not _PERSONA_ID.fullmatch(identity_id):
        return None
    return PERSONA_PREFIX + identity_id


@dataclass(frozen=True)
class RoleState:
    """What a role's history keeps: its name and instructions, and whether it's in use
    (``present``); a role that doesn't exist yet, or is retired, isn't."""

    name: str | None
    instructions: str
    present: bool

    def payload(self) -> dict[str, Any]:
        return {"text": self.instructions, "name": self.name, "present": self.present}

    @classmethod
    def of(cls, payload: dict[str, Any]) -> "RoleState":
        name = payload.get("name")
        return cls(
            name if isinstance(name, str) else None,
            payload["text"],
            payload.get("present") is not False,
        )


#: A role before it was added.
ROLE_ABSENT = RoleState(None, "", False)


def _record(
    runtime: "FactoryRuntime",
    project: "Project",
    subject: str,
    before: dict[str, Any],
    after: dict[str, Any],
    by: dict[str, Any],
    restored_from: str | None,
) -> str | None:
    if not keeps_history(project) or before == after:
        return None
    try:
        existing = _revisions(runtime, project.id, subject)
        now = time.time_ns()
        baseline = None
        if not existing or _content(existing[-1].payload) != before:
            # The text before this change isn't the newest revision, as before the
            # first change; record it so this change can be undone.
            baseline = _put(
                runtime,
                project.id,
                subject,
                {"v": 1, **before, "at_ns": now - 1, "by": {"via": "baseline"}},
            )
        payload: dict[str, Any] = {"v": 1, **after, "at_ns": now, "by": by}
        if restored_from is not None:
            payload["restored_from"] = restored_from
        return _put(runtime, project.id, subject, payload, keep=baseline)
    except _BEST_EFFORT_ERRORS:
        _log.warning("Could not record a change to a project's %s", subject, exc_info=True)
        return None


def _content(payload: dict[str, Any]) -> dict[str, Any]:
    """The part of a stored revision a change compares, as its subject records it."""
    if "present" in payload:
        return RoleState.of(payload).payload()
    return {"text": payload["text"]}


def record_change(
    runtime: "FactoryRuntime",
    project: "Project",
    before: str,
    after: str,
    *,
    via: Via,
    user_id: str | None,
    session_id: str | None = None,
    role: str | None = None,
    restored_from: str | None = None,
    subject: str = MANDATE,
) -> str | None:
    """Record that *subject* changed from *before* to *after*; returns the revision's key.

    Does nothing on a project that keeps no history, or when the text didn't change.
    Best effort: the change is already saved, so a refused record is logged, not raised.
    """
    by = {"via": via, "user_id": user_id, "session_id": session_id, "role": role}
    return _record(runtime, project, subject, {"text": before}, {"text": after}, by, restored_from)


def record_role_change(
    runtime: "FactoryRuntime",
    project: "Project",
    identity_id: str,
    before: RoleState,
    after: RoleState,
    *,
    via: Via,
    user_id: str | None,
    session_id: str | None = None,
    role: str | None = None,
    restored_from: str | None = None,
) -> str | None:
    """Record that a role changed from *before* to *after*, as :func:`record_change` does
    for the mandate; ``None`` too for a role whose id the history can't key."""
    subject = role_subject(identity_id)
    if subject is None:
        return None
    by = {"via": via, "user_id": user_id, "session_id": session_id, "role": role}
    return _record(runtime, project, subject, before.payload(), after.payload(), by, restored_from)


def revision_view(doc: Doc) -> dict[str, Any]:
    """A revision as the history route returns it."""
    by = doc.payload.get("by")
    by = by if isinstance(by, dict) else {}
    at_ns = doc.payload.get("at_ns")
    return {
        "id": doc.key,
        "text": doc.payload["text"],
        "at": at_ns // 1_000_000_000 if isinstance(at_ns, int) else doc.updated_at,
        "via": by.get("via"),
        "user_id": by.get("user_id"),
        "session_id": by.get("session_id"),
        "role": by.get("role"),
        "restored_from": doc.payload.get("restored_from"),
    }


def role_revision_view(doc: Doc) -> dict[str, Any]:
    """A role's revision as the role history route returns it."""
    state = RoleState.of(doc.payload)
    view = revision_view(doc)
    view.update(
        identity_id=doc.key.split(":", 1)[0].removeprefix(PERSONA_PREFIX),
        name=state.name,
        present=state.present,
    )
    return view


def history(runtime: "FactoryRuntime", project_id: str, subject: str = MANDATE) -> list[Doc]:
    """The subject's revisions, newest first."""
    return list(reversed(_revisions(runtime, project_id, subject)))


def role_history(runtime: "FactoryRuntime", project_id: str) -> list[Doc]:
    """Every role's revisions, newest first."""
    page = runtime.beta.list_docs(project_id, KIND, prefix=PERSONA_PREFIX, limit=PAGE_MAX)
    docs = [doc for doc in page.items if isinstance(doc.payload.get("text"), str)]
    return sorted(docs, key=lambda doc: doc.key.split(":")[1], reverse=True)


class RestoreInput(BaseModel):
    """Which revision's text to put back."""

    model_config = ConfigDict(extra="forbid")
    revision_id: str


def _restore_role(
    runtime: "FactoryRuntime", caller: BetaCaller, revision_id: str
) -> tuple["Project", str, str | None]:
    """Put a role back as *revision_id* has it: retire it if it wasn't in use then, as
    before the agent added it, otherwise bring it back with that name and instructions.

    :returns: The project, the role's id, and the new revision's key.
    """
    from omnigent.factory.identity_store import retired_identities

    project_id = caller.project.id
    doc = runtime.beta.get_doc(project_id, KIND, revision_id)
    if (
        doc is None
        or not revision_id.startswith(PERSONA_PREFIX)
        or not isinstance(doc.payload.get("text"), str)
    ):
        raise OmnigentError("Revision not found", code=ErrorCode.NOT_FOUND)
    identity_id = revision_id.split(":", 1)[0].removeprefix(PERSONA_PREFIX)
    wanted = RoleState.of(doc.payload)
    identity = runtime.identities.get_identity(project_id, identity_id)
    if identity is None:
        raise OmnigentError("That role no longer exists", code=ErrorCode.NOT_FOUND)
    project = caller.project
    retiring = identity.id

    def in_use(of: "Project") -> bool:
        return retiring not in retired_identities(factory_settings(of.config))

    before = RoleState(identity.name, identity.instructions, in_use(project))
    if before.present and not wanted.present:
        project = runtime.settings.set_retired(
            project_id,
            identity.id,
            actor_user_id=caller.user_id,
            retirement={"retired_at": int(time.time()), "reason": "Undone in the role history"},
            actor_level=caller.level,
        )
    elif wanted.present:
        # Rename first: a name another role took since is refused before the role is
        # back in use, so a refused restore changes nothing.
        if (wanted.name, wanted.instructions) != (identity.name, identity.instructions):
            updated = runtime.identities.update_identity(
                project_id,
                identity.id,
                actor_user_id=caller.user_id,
                name=wanted.name,
                instructions=wanted.instructions,
            )
            if updated is None:
                raise OmnigentError("That role no longer exists", code=ErrorCode.NOT_FOUND)
            identity = updated
        if not before.present:
            project = runtime.settings.set_retired(
                project_id,
                identity.id,
                actor_user_id=caller.user_id,
                retirement=None,
                actor_level=caller.level,
            )
    if project is None:
        raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND)
    after = RoleState(identity.name, identity.instructions, in_use(project))
    key = record_role_change(
        runtime,
        project,
        identity.id,
        before,
        after,
        via="restore",
        user_id=caller.user_id,
        restored_from=revision_id,
    )
    return project, identity.id, key


def add_routes(router: APIRouter, gate: BetaGate) -> None:
    """Mount the mandate's and the roles' change histories and their restore actions."""
    path = "/v1/projects/{project_id}/factory/mandate-history"

    @router.get(path)
    async def list_history(
        request: Request,
        caller: Annotated[BetaCaller, Depends(gate.project())],
        limit: int = Query(default=PAGE_MAX, ge=1, le=PAGE_MAX),
    ) -> dict[str, Any]:
        docs = await asyncio.to_thread(history, request.app.state.factory, caller.project.id)
        return {
            "kept": keeps_history(caller.project),
            "items": [revision_view(doc) for doc in docs[:limit]],
        }

    @router.post(path + "/restore")
    async def restore(
        request: Request,
        body: RestoreInput,
        caller: Annotated[BetaCaller, Depends(gate.project(min_level=LEVEL_MANAGE))],
    ) -> dict[str, Any]:
        def put_back() -> tuple["Project", str | None]:
            runtime = request.app.state.factory
            project_id = caller.project.id
            doc = runtime.beta.get_doc(project_id, KIND, body.revision_id)
            if (
                doc is None
                or not body.revision_id.startswith(f"{MANDATE}:")
                or not isinstance(doc.payload.get("text"), str)
            ):
                raise OmnigentError("Revision not found", code=ErrorCode.NOT_FOUND)
            text = validate_mandate(doc.payload["text"])
            authorize, replaced = capture_replaced()
            project = runtime.settings.update(
                project_id,
                actor_user_id=caller.user_id,
                actor_level=caller.level,
                changes={"mandate": text},
                authorize=authorize,
            )
            if project is None:
                raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND)
            key = record_change(
                runtime,
                project,
                replaced[-1],
                mandate_of(project),
                via="restore",
                user_id=caller.user_id,
                restored_from=body.revision_id,
            )
            return project, key

        project, key = await asyncio.to_thread(put_back)
        refresh_after_project_text_edit(request.app, project)
        return {"restored": True, "revision_id": key}

    role_path = "/v1/projects/{project_id}/factory/role-history"

    @router.get(role_path)
    async def list_role_history(
        request: Request,
        caller: Annotated[BetaCaller, Depends(gate.project())],
        limit: int = Query(default=PAGE_MAX, ge=1, le=PAGE_MAX),
    ) -> dict[str, Any]:
        docs = await asyncio.to_thread(role_history, request.app.state.factory, caller.project.id)
        return {
            "kept": keeps_history(caller.project),
            "items": [role_revision_view(doc) for doc in docs[:limit]],
        }

    @router.post(role_path + "/restore")
    async def restore_role(
        request: Request,
        body: RestoreInput,
        caller: Annotated[BetaCaller, Depends(gate.project(min_level=LEVEL_MANAGE))],
    ) -> dict[str, Any]:
        project, identity_id, key = await asyncio.to_thread(
            _restore_role, request.app.state.factory, caller, body.revision_id
        )
        refresh_after_project_text_edit(request.app, project, identity_id=identity_id)
        return {"restored": True, "revision_id": key}
