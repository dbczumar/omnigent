"""A person's routes to the deletions their agents asked them to confirm, under ``/v1``.

- ``GET /delete-confirmations``: the caller's confirmations still waiting, for Needs you.
- ``GET /delete-confirmations/{id}``: one of the caller's, for its chat card.
- ``POST /delete-confirmations/{id}``: the caller's answer, ``{"decision": "approve"|"deny"}``,
  only in person, so an agent can never approve its own deletion.

Anyone else's confirmation answers the same 404 as a missing one.
"""

# Omit ``from __future__ import annotations`` so FastAPI evaluates the body model.
import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.delete_confirmations import DeleteConfirmations, DeleteDecision
from omnigent.server.auth import RESERVED_USER_LOCAL, AuthProvider
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.routes.scheduled_task_permissions import request_from_agent


class DeleteConfirmationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: DeleteDecision


def create_delete_confirmation_router(
    auth_provider: AuthProvider | None,
    confirmations: Callable[[], DeleteConfirmations | None],
) -> APIRouter:
    """Build the routes; mount them under ``/v1``.

    :param confirmations: The server's confirmations, or ``None`` while Omni Agents are off.
    """
    router = APIRouter(include_in_schema=False)

    def service() -> DeleteConfirmations:
        found = confirmations()
        if found is None:
            raise OmnigentError("Confirmation not found", code=ErrorCode.NOT_FOUND)
        return found

    def caller(request: Request) -> tuple[str, str | None]:
        user_id = require_user(request, auth_provider)
        return (user_id if user_id is not None else RESERVED_USER_LOCAL), user_id

    @router.get("/delete-confirmations")
    async def list_delete_confirmations(request: Request) -> dict[str, Any]:
        owner, _user_id = caller(request)

        def run() -> dict[str, Any]:
            pending = service().list_open(owner)
            return {"object": "list", "data": [item.view() for item in pending]}

        return await asyncio.to_thread(run)

    @router.get("/delete-confirmations/{confirmation_id}")
    async def get_delete_confirmation(request: Request, confirmation_id: str) -> dict[str, Any]:
        owner, _user_id = caller(request)
        return await asyncio.to_thread(lambda: service().get(owner, confirmation_id).view())

    @router.post("/delete-confirmations/{confirmation_id}")
    async def answer_delete_confirmation(
        request: Request, confirmation_id: str, body: DeleteConfirmationAnswer
    ) -> dict[str, Any]:
        if request_from_agent(request):
            raise OmnigentError("Only the person can answer this", code=ErrorCode.FORBIDDEN)
        owner, user_id = caller(request)

        def run() -> dict[str, Any]:
            return service().decide(owner, user_id, confirmation_id, body.decision).view()

        return await asyncio.to_thread(run)

    return router


__all__ = ["DeleteConfirmationAnswer", "create_delete_confirmation_router"]
