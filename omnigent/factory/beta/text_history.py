"""A project's history of changes to its standing text, with restore.

Each change is one ``text_revision`` document that holds the text as it stood after
the change, and who made it. A change's earlier text is the revision before it, so the
first change on a project also records the text it replaced, as a ``baseline``.

Only an Omni Agent's project keeps a history today: there the agent rewrites its own
mandate without asking, so a Manager needs to see each change and can put an earlier
version back. The subject in each key leaves room for other texts, such as personas.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import SQLAlchemyError

from omnigent.db.envelope import EnvelopeCipherUnavailableError
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.beta.routes import BetaCaller, BetaGate
from omnigent.factory.beta.store import PAGE_MAX, BetaCapError, BetaStoreError, Doc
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


def _put(runtime: "FactoryRuntime", project_id: str, subject: str, payload: dict[str, Any]) -> str:
    """Store one revision, making room by dropping the subject's oldest at the cap."""
    key = _key(subject, payload["at_ns"])
    try:
        runtime.beta.put_doc(project_id, KIND, key, payload)
    except BetaCapError:
        oldest = runtime.beta.list_docs(project_id, KIND, prefix=f"{subject}:", limit=1).items
        if not oldest:
            raise
        runtime.beta.delete_doc(project_id, KIND, oldest[0].key)
        runtime.beta.put_doc(project_id, KIND, key, payload)
    return key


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
    if not keeps_history(project) or before == after:
        return None
    try:
        existing = _revisions(runtime, project.id, subject)
        now = time.time_ns()
        if not existing or existing[-1].payload["text"] != before:
            # The text before this change isn't the newest revision, as before the
            # first change; record it so this change can be undone.
            _put(
                runtime,
                project.id,
                subject,
                {"v": 1, "text": before, "at_ns": now - 1, "by": {"via": "baseline"}},
            )
        by = {"via": via, "user_id": user_id, "session_id": session_id, "role": role}
        payload: dict[str, Any] = {"v": 1, "text": after, "at_ns": now, "by": by}
        if restored_from is not None:
            payload["restored_from"] = restored_from
        return _put(runtime, project.id, subject, payload)
    except _BEST_EFFORT_ERRORS:
        _log.warning("Could not record a change to a project's %s", subject, exc_info=True)
        return None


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


def history(runtime: "FactoryRuntime", project_id: str, subject: str = MANDATE) -> list[Doc]:
    """The subject's revisions, newest first."""
    return list(reversed(_revisions(runtime, project_id, subject)))


class RestoreInput(BaseModel):
    """Which revision's text to put back."""

    model_config = ConfigDict(extra="forbid")
    revision_id: str


def add_routes(router: APIRouter, gate: BetaGate) -> None:
    """Mount the mandate's change history and its restore action."""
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
