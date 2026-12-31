"""Routes for a board's team, which the project page's team chips read and edit."""

# No ``from __future__ import annotations``: FastAPI must see the routes' dependency
# annotations, which are local to the router factory, as real objects.
import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request

from omnigent.factory.access import FactoryAccess, FactoryCaller, factory_for
from omnigent.factory.board_team import (
    KIND_MAX_CHARS,
    TeamAdd,
    add_team_member,
    list_team,
    remove_team_member,
)
from omnigent.factory.module import gate
from omnigent.server.auth import LEVEL_MANAGE


def create_board_team_router(access: FactoryAccess) -> APIRouter:
    router = APIRouter(include_in_schema=False)
    reader = Annotated[FactoryCaller, Depends(gate(access))]
    manager = Annotated[FactoryCaller, Depends(gate(access, min_level=LEVEL_MANAGE))]
    team_path = "/projects/{project_id}/team"

    @router.get(team_path)
    async def list_members(request: Request, caller: reader) -> dict[str, Any]:
        """The board's team members, in the order they were added."""
        factory = factory_for(request, caller.project.user_id)
        return await asyncio.to_thread(list_team, factory, caller)

    @router.post(team_path)
    async def add_member(request: Request, body: TeamAdd, caller: manager) -> dict[str, Any]:
        """Record an agent for a kind of work; a kind keeps the member it has."""
        factory = factory_for(request, caller.project.user_id)
        return await asyncio.to_thread(add_team_member, factory, caller, body.agent_id, body.kind)

    @router.delete(team_path + "/{kind}")
    async def remove_member(
        request: Request,
        kind: Annotated[str, Path(max_length=KIND_MAX_CHARS)],
        caller: manager,
    ) -> dict[str, Any]:
        """Take a kind's member off the team."""
        factory = factory_for(request, caller.project.user_id)
        return await asyncio.to_thread(remove_team_member, factory, caller, kind)

    return router
