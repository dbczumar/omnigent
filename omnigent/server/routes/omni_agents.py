"""REST API for Omni Agents (``/v1/omni-agents``).

``/v1/agents`` is the harness-bundle catalog, so agents people chat with live here.
See :mod:`omnigent.server.omni_agents` for how an agent and its threads are stored.
Every handler scopes to the caller: their own agents, and the agents others shared
with them through the agent's project shares. Reading an agent needs a Viewer's
level, chatting with it an Editor's, and changing it (name, description and
instructions) a Manager's, who acts as its owner. Each person, owner or not, has
their own thread with it, which only they and the agent's Managers can open.
Only its owner can transfer it to another person, who takes it over by setting
its identity.
"""

from __future__ import annotations

import asyncio
import collections
import datetime
import json
import logging
import threading
import time
from dataclasses import replace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnigent._wrapper_labels import UI_MODE_LABEL_KEY, WRAPPER_LABEL_KEY
from omnigent.entities import ScheduledTask
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory import agent_spend
from omnigent.factory.access import LEVEL_MANAGE, FactoryCaller
from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.list_executor import WORKING_POLLS, single_flight
from omnigent.factory.mandate_write import replace_mandate
from omnigent.factory.priority import PriorityName
from omnigent.factory.sub_tasks import TARGET_DATE_LABEL
from omnigent.factory.tickets import DESCRIPTION_MAX_CHARS, LABEL_VALUE_MAX_CHARS, TITLE_MAX_CHARS
from omnigent.omni_agents import agent_block, slack_app_events, slack_tags
from omnigent.omni_agents import budget as omni_budget
from omnigent.omni_agents import check_in as omni_check_in
from omnigent.omni_agents import slack_app as agent_slack_app
from omnigent.omni_agents import sources as omni_sources
from omnigent.omni_agents.activation import ensure_agent_active
from omnigent.omni_agents.auditor import ensure_auditor
from omnigent.omni_agents.automations import agent_level
from omnigent.omni_agents.back_office import BACK_OFFICE_SETUP_FAILED, ensure_back_office
from omnigent.omni_agents.deletion import AgentDeletion
from omnigent.omni_agents.entries import entry_details
from omnigent.omni_agents.launch_defaults import (
    DEFAULTS_APPLIED,
    DEFAULTS_APPLIED_LABEL_KEY,
    resolve_launch_defaults,
    saved_for_project,
)
from omnigent.omni_agents.person_time import remember_timezone
from omnigent.omni_agents.scope import TASK_LABEL_KEY, PersonScope, ticket_in_scope
from omnigent.omni_agents.slack_app_follows import new_follow
from omnigent.planes.project_records import (
    BACK_OFFICE_IDENTITY_UUID,
    Ticket,
    factory_enabled,
    validate_mandate,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_OWNER, LEVEL_READ, AuthProvider
from omnigent.server.omni_agents import (
    MONTHLY_LIMIT_MAX_MICROS,
    OMNI_BUILTIN,
    OMNI_INSTRUCTIONS,
    SHARED_ACCESS,
    OmniAgent,
    OmniAgentService,
    OmniAgentThreads,
    creation_announcement,
    ensure_thread_presentation,
    shared_agent,
    shared_agent_projects,
)
from omnigent.server.omni_default_text import upgrade_omni_block, upgrade_omni_mandate
from omnigent.server.proactive_agent import TIMEZONE_HEADER, request_timezone
from omnigent.server.routes._auth_helpers import get_session_owner_id, require_user
from omnigent.server.routes._session_create_validation import validate_session_model_metadata
from omnigent.server.routes.projects import delete_project_and_factory_data
from omnigent.server.routes.scheduled_task_permissions import (
    display_names_or_ids,
    request_from_agent,
)
from omnigent.server.routes.sessions import announce_projects_changed
from omnigent.stores.conversation_store import ConversationStore
from omnigent.stores.permission_store import PermissionStore

_logger = logging.getLogger(__name__)


class OmniAgentOrderRequest(BaseModel):
    """The caller's own agents in sidebar order; Omni stays first and isn't ranked."""

    ordered_agent_ids: list[
        Annotated[str, Field(min_length=32, max_length=32, pattern="^[0-9a-f]{32}$")]
    ] = Field(..., max_length=10000)


class CreateOmniAgentRequest(BaseModel):
    #: Left out for a person's new agent from their first message, which names itself.
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = Field(default=None, max_length=16_000)
    #: The caller's agent that is making this one (agents creating agents).
    created_by: str | None = Field(default=None, min_length=1, max_length=64)
    #: A name the person typed before their first message; the agent still introduces
    #: itself but keeps it.
    chosen_name: str | None = Field(default=None, min_length=1, max_length=120)
    #: An avatar the person picked before their first message, kept the same way.
    icon: str | None = Field(default=None, min_length=1, max_length=32)
    #: Started by the New agent composer before the person sends, so Claude is up when the
    #: first message lands; see ``/omni-agents/{id}/claim-warm`` and ``/discard-warm``.
    warm: bool = False
    #: The native harness picked for the agent before it was made, which its settings show.
    worker_harness: str | None = Field(default=None, min_length=1, max_length=64)
    #: The agent picked for that harness, which the agent's chats start on.
    chat_agent_id: str | None = Field(default=None, min_length=1, max_length=64)
    #: The model picked for the agent before it was made; its chats and workers start on it.
    model: str | None = Field(default=None, min_length=1, max_length=256)
    #: The effort picked the same way.
    effort: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def _agents_name_what_they_make(self) -> CreateOmniAgentRequest:
        if self.created_by is not None and self.name is None:
            raise ValueError("An agent making an agent names it")
        if self.warm and self.name is not None:
            raise ValueError("Only a new agent from the composer starts warm")
        if self.name is not None and self.chosen_name is not None:
            raise ValueError("Give a name or a chosen name, not both")
        if self.chat_agent_id is not None and self.worker_harness is None:
            raise ValueError("A chat agent comes with the harness it was picked for")
        return self


class UpdateOmniAgentRequest(BaseModel):
    # A field the agent doesn't keep, such as a chat's ``host_id``, is refused, not dropped.
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = Field(default=None, max_length=16_000)
    icon: str | None = Field(default=None, min_length=1, max_length=32)
    #: The monthly spend limit in micro-dollars; an explicit ``null`` removes it.
    monthly_limit_micros: int | None = Field(default=None, gt=0, le=MONTHLY_LIMIT_MAX_MICROS)
    #: The model new chats and workers start on; an explicit ``null`` drops the saved one.
    model: str | None = Field(default=None, min_length=1, max_length=256)
    #: The effort new chats and workers start on; an explicit ``null`` clears it.
    effort: str | None = Field(default=None, min_length=1, max_length=32)


class TransferOmniAgentRequest(BaseModel):
    #: The person taking the agent over.
    to: str = Field(min_length=1, max_length=128)
    #: Who it goes to; only a person for now.
    kind: Literal["person", "service_principal"] = "person"


class ClaimThreadRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)


class RecoveryAnswerRequest(BaseModel):
    option: Literal["start", "retry", "cancel"]


class SlackTagRequest(BaseModel):
    #: The tag's text, without the bot's own mention.
    text: str = Field(min_length=1, max_length=slack_tags.TAG_MAX_CHARS)
    #: The thread's permalink, kept on the task so people can find where it came from.
    thread_url: str | None = Field(default=None, max_length=slack_tags.THREAD_URL_MAX_CHARS)

    @field_validator("text")
    @classmethod
    def _has_words(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A tag needs words after the mention")
        return value


class NewTaskRequest(BaseModel):
    """A task the person files from the Tasks page onto one of their agents' boards."""

    title: str = Field(min_length=1, max_length=TITLE_MAX_CHARS)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_CHARS)
    #: The task's target date, as an ISO day.
    target_date: str | None = Field(default=None, max_length=LABEL_VALUE_MAX_CHARS)
    priority: PriorityName | None = None

    @field_validator("title")
    @classmethod
    def _has_title(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A task needs a title")
        return value

    @field_validator("target_date")
    @classmethod
    def _is_day(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            datetime.date.fromisoformat(value.strip())
        except ValueError as exc:
            raise ValueError("target_date must be a day like 2027-01-31") from exc
        return value.strip()


class AnswerTaskPromptRequest(BaseModel):
    #: The prompt the person saw, so an answer never reaches a newer one.
    elicitation_id: str = Field(min_length=1, max_length=128)
    action: Literal["accept", "decline"]
    #: A native harness's delivery attempt the person saw, as the chat's card sends it.
    native_delivery_attempt: str | None = Field(default=None, max_length=128)
    #: "Don't ask again": approve and save the rule the prompt offered for the person's
    #: later workers on this agent. Only with ``accept``, and only when one was offered.
    remember: bool = False
    #: The row's ``remember_fingerprint``, when it had one: the exact request shown.
    request_fingerprint: str | None = Field(default=None, max_length=256)


def remember_content(
    body: AnswerTaskPromptRequest, event: dict[str, Any]
) -> dict[str, Any] | None:
    """The answer's content for "Don't ask again", as the prompt's own card sends it."""
    from omnigent.omni_agents.standing_approvals import offered_rule

    if not body.remember:
        return None
    params = event.get("params")
    if body.action != "accept" or offered_rule(params) is None:
        raise OmnigentError("This prompt has no rule to remember", code=ErrorCode.INVALID_INPUT)
    assert isinstance(params, dict)  # offered_rule read it
    content: dict[str, Any] = {"remember": True}
    # Codex binds a remembered rule to the exact request the person saw, so the
    # fingerprint must come from what they saw, not from the card as it is now.
    fingerprint = params.get("approval_request_fingerprint")
    if isinstance(fingerprint, str) and fingerprint:
        if body.request_fingerprint != fingerprint:
            raise OmnigentError(
                "This prompt changed. Refresh it before remembering a rule.",
                code=ErrorCode.CONFLICT,
            )
        content["request_fingerprint"] = body.request_fingerprint
    return content


def _not_found() -> OmnigentError:
    return OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)


#: What each level lets someone do with an agent shared with them, for refusals.
_NEEDS = {LEVEL_EDIT: "an Editor can chat with it", LEVEL_MANAGE: "a Manager can change it"}


#: A warm start older than this was left behind: the composer discards its own after 5 min.
WARM_STALE_S = 6 * 60
#: Chats read per page when looking for an agent's unsent ones.
_UNSENT_SCAN_PAGE = 256


def create_omni_agents_router(
    service: OmniAgentService,
    *,
    auth_provider: AuthProvider | None,
    conversation_store: ConversationStore,
    permission_store: PermissionStore | None,
    slack_apps: agent_slack_app.SlackApps | None = None,
) -> APIRouter:
    """Build the ``/omni-agents`` router; mount it under ``/v1``."""
    router = APIRouter(include_in_schema=False)
    threads = OmniAgentThreads(conversation_store, permission_store)

    def require_owned(user_id: str | None, agent_id: str) -> OmniAgent:
        agent = service.get(user_id, agent_id)
        if agent is None:
            raise _not_found()
        return agent

    def require_agent(
        request: Request, user_id: str | None, agent_id: str, *, min_level: int = LEVEL_READ
    ) -> OmniAgent:
        """The caller's own agent, or one shared with them at *min_level* or above."""
        agent = service.get(user_id, agent_id)
        if agent is not None:
            return agent
        factory = getattr(request.app.state, "factory", None)
        for project, level in shared_agent_projects(factory, user_id, [agent_id]):
            if (found := shared_agent(project, level)) is None:
                continue
            if level < min_level:
                raise OmnigentError(
                    f"Only {_NEEDS.get(min_level, 'its owner')}", code=ErrorCode.FORBIDDEN
                )
            return found
        raise _not_found()

    def list_agents(request: Request, user_id: str | None) -> list[OmniAgent]:
        own = service.list(user_id)
        listed = {agent.id for agent in own}
        factory = getattr(request.app.state, "factory", None)
        shared = [
            agent
            for project, level in shared_agent_projects(factory, user_id)
            if (agent := shared_agent(project, level)) is not None and agent.id not in listed
        ]
        shared.sort(key=lambda agent: (agent.project.name.casefold(), agent.id))
        return [*own, *shared]

    @router.get("/omni-agents")
    async def list_omni_agents(request: Request, background: BackgroundTasks) -> dict[str, Any]:
        """The caller's agents, Omni first; then those shared with them, by name.

        Each entry adds its ``managers``. Creates Omni on first use. Warm starts a page
        left behind without discarding are cleaned up after the response.
        """
        user_id = require_user(request, auth_provider)
        factory = getattr(request.app.state, "factory", None)

        def read() -> list[OmniAgent]:
            return list_agents(request, user_id)

        agents = await asyncio.to_thread(read)
        stale_before = int(time.time()) - WARM_STALE_S
        stale = [
            agent.id
            for agent in agents
            if agent.warm_at is not None and agent.warm_at < stale_before and not agent.shared
        ]
        if stale:
            background.add_task(sweep_warm, request, user_id, stale)
        details = await asyncio.to_thread(entry_details, factory, agents)
        return {
            "object": "list",
            "data": [{**agent.to_response(), **details[agent.id]} for agent in agents],
        }

    async def sweep_warm(request: Request, user_id: str | None, agent_ids: list[str]) -> None:
        """Discard stale warm starts nobody used; end the warm start of any that were."""
        for agent_id in agent_ids:
            try:
                if await purge(request, user_id, agent_id, only_if_unused=True):
                    announce_projects_changed(user_id)
                    continue
                agent = await asyncio.to_thread(service.get, user_id, agent_id)
                if agent is not None:
                    await asyncio.to_thread(service.claim_warm, user_id, agent)
            except Exception:
                _logger.warning("Cleaning up warm agent %s failed", agent_id, exc_info=True)

    @router.put("/omni-agents/order")
    async def save_omni_agent_order(request: Request, body: OmniAgentOrderRequest) -> Response:
        """Save the caller's agent order and refresh their other open windows."""
        user_id = require_user(request, auth_provider)
        await asyncio.to_thread(service.save_order, user_id, body.ordered_agent_ids)
        announce_projects_changed(user_id)
        return Response(status_code=204)

    @router.get("/omni-agents/working")
    async def list_working_omni_agents(request: Request, response: Response) -> dict[str, Any]:
        """The caller's agents with a turn running or a task in hand on their own board,
        and the tasks on each board that wait on the caller.

        Polled every few seconds for the spinners and needs-you pills on agent rows.
        """
        from omnigent.db.statement_count import counting_statements
        from omnigent.factory.global_tasks import ListPhases
        from omnigent.omni_agents.working import working

        user_id = require_user(request, auth_provider)
        factory = getattr(request.app.state, "factory", None)

        def read() -> tuple[dict[str, Any], str]:
            with counting_statements() as statements:
                phases = ListPhases(statements)
                shared = [
                    agent
                    for project, level in shared_agent_projects(factory, user_id)
                    if (agent := shared_agent(project, level)) is not None
                ]
                phases.mark("agents")
                found = working(
                    store=conversation_store,
                    factory=factory,
                    agents=[*service.active(user_id), *shared],
                    user_id=user_id,
                    now=int(time.time()),
                    phases=phases,
                )
                return found, phases.header()

        found, timing = await single_flight(("working", user_id), WORKING_POLLS, read)
        # A poll that joined another's read reports that read's steps.
        response.headers["Server-Timing"] = timing
        return {"object": "omni_agents.working", **found}

    @router.get("/omni-agents/deleted")
    async def list_deleted_omni_agents(request: Request) -> dict[str, Any]:
        """The caller's archived agents, newest first."""
        user_id = require_user(request, auth_provider)
        agents = await asyncio.to_thread(service.list_deleted, user_id)
        agents.sort(key=lambda agent: agent.deleted_at or 0, reverse=True)
        return {"object": "list", "data": [agent.to_response() for agent in agents]}

    @router.post("/omni-agents")
    async def create_omni_agent(request: Request, body: CreateOmniAgentRequest) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)
        if body.model is not None or body.effort is not None:
            if request_from_agent(request):
                raise OmnigentError(
                    "Only a person can set an agent's model or effort", code=ErrorCode.FORBIDDEN
                )
            validate_session_model_metadata(
                model_override=body.model, reasoning_effort=body.effort
            )
        agent = await asyncio.to_thread(
            lambda: service.create(
                user_id,
                name=body.name,
                description=body.description,
                instructions=body.instructions,
                created_by=body.created_by,
                chosen_name=body.chosen_name,
                icon=body.icon,
                warm_at=int(time.time()) if body.warm else None,
                worker_harness=body.worker_harness,
                chat_agent_id=body.chat_agent_id,
                model=body.model,
                effort=body.effort,
            )
        )
        announce_projects_changed(user_id)
        response = agent.to_response()
        if agent.created_by is not None:
            creator = await asyncio.to_thread(require_owned, user_id, agent.created_by)
            response["announcement"] = creation_announcement(agent, creator)
        return response

    @router.get("/omni-agents/{agent_id}")
    async def get_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(require_agent, request, user_id, agent_id)
        return agent.to_response()

    @router.patch("/omni-agents/{agent_id}")
    async def update_omni_agent(
        request: Request, agent_id: str, body: UpdateOmniAgentRequest
    ) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)
        # An agent's session acts with its owner's login, so it must not rewrite the rules.
        if "instructions" in body.model_fields_set and request_from_agent(request):
            raise OmnigentError(
                "Only a person can change an agent's instructions", code=ErrorCode.FORBIDDEN
            )
        launch_changes = {
            key: getattr(body, key) for key in ("model", "effort") if key in body.model_fields_set
        }
        if launch_changes and request_from_agent(request):
            raise OmnigentError(
                "Only a person can change an agent's model or effort", code=ErrorCode.FORBIDDEN
            )
        if launch_changes:
            # Checked as the chat would be, so a value the launch can't take is refused here.
            validate_session_model_metadata(
                model_override=body.model, reasoning_effort=body.effort
            )
        saved_before: tuple[str | None, str | None] | None = None
        if launch_changes:
            try:
                saved_before = await asyncio.to_thread(saved_for_project, agent_id)
            except Exception:
                _logger.warning("Couldn't read an agent's saved defaults", exc_info=True)
        previous: list[int | None] = []
        on_board: list[bool] = []
        to_mandate: list[bool] = []

        def write() -> OmniAgent | None:
            # A Manager changes a shared agent the way its owner would.
            current = require_agent(request, user_id, agent_id, min_level=LEVEL_MANAGE)
            owner = current.project.user_id
            board = body.instructions is not None and board_is_on(request, current)
            on_board.append(board)
            # Turning the board back on keeps the stored mandate, so it takes the edit too.
            dormant = (
                body.instructions is not None and not board and has_dormant_board(request, current)
            )
            to_mandate.append(dormant)
            if (board or dormant) and (text := (body.instructions or "").strip()):
                # Checked before anything is saved, since the mandate is written last.
                validate_mandate(text)
            if "monthly_limit_micros" in body.model_fields_set:
                previous.append(current.monthly_limit_micros)
            agent = service.update(
                owner,
                current.id,
                name=body.name,
                description=body.description,
                instructions=None if board else body.instructions,
                icon=body.icon,
            )
            if agent is not None and "monthly_limit_micros" in body.model_fields_set:
                agent = service.set_monthly_limit(owner, current.id, body.monthly_limit_micros)
            if agent is not None and launch_changes:
                agent = service.set_launch_defaults(owner, current.id, launch_changes)
            return replace(agent, access=current.access) if agent is not None else None

        # The mandate goes last, so a field the block rejects leaves it untouched.
        agent = await asyncio.to_thread(write)
        if agent is not None and on_board and on_board[0]:
            await write_board_instructions(request, user_id, agent, body.instructions or "")
            agent = await asyncio.to_thread(
                require_agent, request, user_id, agent_id, min_level=LEVEL_MANAGE
            )
        elif agent is not None and to_mandate and to_mandate[0]:
            await write_mandate(request, user_id, agent, body.instructions or "")
        if agent is None:
            raise _not_found()
        watch = omni_budget.current()
        if previous and watch is not None:
            watch.schedule_limit_changed(agent.project, previous[0])
        announce_projects_changed(user_id)
        if agent.project.user_id != user_id:
            announce_projects_changed(agent.project.user_id)
        if launch_changes and saved_before is not None:
            start_unsent_chat_move(request, agent, saved_before)
        return agent.to_response()

    def refuse_agent_ownership_change(request: Request) -> None:
        # Who owns an agent, and so whose authority it runs with, is a person's call.
        if request_from_agent(request):
            raise OmnigentError(
                "Only a person can transfer an agent or take one over",
                code=ErrorCode.FORBIDDEN,
            )

    @router.post("/omni-agents/{agent_id}/transfer")
    async def transfer_omni_agent(
        request: Request, agent_id: str, body: TransferOmniAgentRequest
    ) -> dict[str, Any]:
        """Offer the agent to another person; only its owner can.

        It keeps running as the owner until the recipient sets its identity.
        """
        user_id = require_user(request, auth_provider)
        refuse_agent_ownership_change(request)
        if body.kind != "person":
            raise OmnigentError(
                "Agents can't be transferred to a service principal yet",
                code=ErrorCode.INVALID_INPUT,
            )
        factory = getattr(request.app.state, "factory", None)

        def write() -> OmniAgent:
            agent = require_agent(request, user_id, agent_id)
            if agent.project.user_id == user_id and agent.builtin != OMNI_BUILTIN:
                # The recipient sees it through a share, which only an active board has.
                activate(request, user_id, agent)
            return service.transfer(factory, user_id, agent, body.to)

        agent = await asyncio.to_thread(write)
        announce_projects_changed(user_id)
        if agent.transfer is not None:
            announce_projects_changed(agent.transfer["to"])
        return agent.to_response()

    @router.delete("/omni-agents/{agent_id}/transfer")
    async def cancel_omni_agent_transfer(request: Request, agent_id: str) -> dict[str, Any]:
        """Withdraw a transfer before its recipient sets the identity."""
        user_id = require_user(request, auth_provider)
        refuse_agent_ownership_change(request)
        factory = getattr(request.app.state, "factory", None)
        recipients: list[str] = []

        def write() -> OmniAgent:
            agent = require_agent(request, user_id, agent_id)
            if agent.transfer is not None:
                recipients.append(agent.transfer["to"])
            return service.cancel_transfer(factory, user_id, agent)

        agent = await asyncio.to_thread(write)
        announce_projects_changed(user_id)
        for recipient in recipients:
            announce_projects_changed(recipient)
        return agent.to_response()

    @router.post("/omni-agents/{agent_id}/identity")
    async def set_omni_agent_identity(request: Request, agent_id: str) -> dict[str, Any]:
        """The transfer's recipient takes the agent over, so new work runs as them."""
        user_id = require_user(request, auth_provider)
        refuse_agent_ownership_change(request)
        factory = getattr(request.app.state, "factory", None)

        def write() -> OmniAgent:
            agent = require_agent(request, user_id, agent_id)
            if factory is not None and not factory.enabled_for(user_id):
                raise OmnigentError(
                    "Omni Agents need Factory, which is off for your account",
                    code=ErrorCode.FORBIDDEN,
                )
            return service.set_identity(user_id, agent)

        agent = await asyncio.to_thread(write)
        announce_projects_changed(user_id)
        if agent.transfers:
            announce_projects_changed(agent.transfers[-1].get("from"))
        return agent.to_response()

    @router.get("/omni-agents/{agent_id}/spend")
    async def read_spend(request: Request, agent_id: str) -> dict[str, Any]:
        """This month's spend against the agent's limit, and each of its tasks' cost."""
        user_id = require_user(request, auth_provider)
        factory = getattr(request.app.state, "factory", None)

        def read() -> dict[str, Any]:
            # Spend is the owner's to manage, so its Managers see it too.
            agent = require_agent(request, user_id, agent_id, min_level=LEVEL_MANAGE)
            return agent_spend.agent_spend(factory, agent, reader=user_id)

        return await asyncio.to_thread(read)

    @router.get("/omni-agents/{agent_id}/sources")
    async def read_sources(request: Request, agent_id: str) -> dict[str, Any]:
        """The work sources the agent checks for its owner, and which are connected.

        They read as the owner's own accounts, so only the owner sees them.
        """
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(require_owned, user_id, agent_id)
        sources = await omni_sources.owner_sources(request.app.state, agent.project.user_id)
        return {"object": "list", "data": sources}

    @router.post("/omni-agents/{agent_id}/promote")
    async def promote_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Move an agent another agent made to the top level of the caller's nav."""
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(service.promote, user_id, agent_id)
        if agent is None:
            raise _not_found()
        return agent.to_response()

    def deletion(request: Request) -> AgentDeletion:
        return AgentDeletion(
            service,
            conversation_store,
            getattr(request.app.state, "scheduled_task_store", None),
            getattr(request.app.state, "factory", None),
        )

    async def stop_archived_sessions(request: Request, session_ids: list[str]) -> None:
        """Run each archived session through the usual archive, which stops its runner.

        The delete already set their archived flags, so a failure here only leaves a
        runner to idle out.
        """
        handler = getattr(request.app.state, "session_archive", None)
        if handler is None or permission_store is None:
            return
        for session_id in session_ids:
            try:
                owner = await asyncio.to_thread(get_session_owner_id, session_id, permission_store)
                if owner is not None:
                    await handler(request, owner, session_id)
            except Exception:
                _logger.warning("Stopping archived session %s failed", session_id, exc_info=True)

    def managed_agent(
        request: Request, user_id: str | None, agent_id: str, *, include_deleted: bool
    ) -> OmniAgent:
        """The agent, for its owner or a Manager it's shared with; else 404 or 403."""
        agent = service.get(user_id, agent_id, include_deleted=include_deleted)
        factory = getattr(request.app.state, "factory", None)
        if agent is None and factory is not None and factory.enabled_for(user_id):
            # A shared agent belongs to its owner, so the caller's own read misses it.
            project = factory.project(agent_id, refresh_gate=False)
            shared = OmniAgent.from_project(project) if project is not None else None
            if shared is not None and (include_deleted or shared.deleted is None):
                agent = shared
        if agent is None:
            raise _not_found()
        if agent.project.user_id == user_id:
            return agent
        # A deleted agent's board is off, which puts its shares to sleep; the stored
        # grant still says who manages it.
        level = (
            None
            if factory is None
            else factory.project_cleanup_level(agent.project, user_id)
            if agent.deleted is not None
            else agent_level(factory, agent.project, user_id)
        )
        if level is None:
            raise _not_found()
        if level < LEVEL_MANAGE:
            raise OmnigentError(
                "Only the agent's owner and Managers can delete or restore it",
                code=ErrorCode.FORBIDDEN,
            )
        return replace(agent, access=SHARED_ACCESS[LEVEL_MANAGE])

    @router.get("/omni-agents/{agent_id}/deletion")
    async def preview_deletion(request: Request, agent_id: str) -> dict[str, Any]:
        """What deleting the agent would archive, for its confirmation."""
        user_id = require_user(request, auth_provider)

        def read() -> dict[str, Any]:
            agent = managed_agent(request, user_id, agent_id, include_deleted=False)
            return deletion(request).preview(agent).to_response()

        return await asyncio.to_thread(read)

    @router.delete("/omni-agents/{agent_id}")
    async def delete_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Archive the agent and what it owns, until it's restored or deleted for good."""
        user_id = require_user(request, auth_provider)

        deleting = deletion(request)

        def delete() -> OmniAgent:
            agent = managed_agent(request, user_id, agent_id, include_deleted=False)
            return deleting.delete(user_id, agent, now=int(time.time()))

        agent = await asyncio.to_thread(delete)
        await stop_archived_sessions(request, deleting.archived_session_ids)
        announce_projects_changed(user_id)
        if agent.project.user_id != user_id:
            announce_projects_changed(agent.project.user_id)
        return agent.to_response()

    # Agents a purge is deleting, which neither restore nor a second purge may touch.
    purging: set[str] = set()
    # A warm start's claim and its discard each check, then change, the agent; holding this
    # through both means a discard never takes an agent whose first message is going out.
    warm_handoff = threading.Lock()

    @router.post("/omni-agents/{agent_id}/purge")
    async def purge_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Delete the agent for good, with everything archiving it covers; no undo.

        Archives it first if it's live, so its runners stop and a failure partway leaves
        it archived for a retry. Only its owner can, as only a session's owner deletes it.
        """
        user_id = require_user(request, auth_provider)
        await purge(request, user_id, agent_id)
        return {"id": agent_id, "object": "omni_agent.deleted", "deleted": True}

    @router.post("/omni-agents/{agent_id}/claim-warm")
    async def claim_warm_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """End a warm start as its first message goes out, so the agent is listed."""
        user_id = require_user(request, auth_provider)

        def claim() -> OmniAgent:
            with warm_handoff:
                if agent_id in purging:
                    raise OmnigentError("This agent is being deleted", code=ErrorCode.CONFLICT)
                agent = managed_agent(request, user_id, agent_id, include_deleted=False)
                return service.claim_warm(user_id, agent)

        agent = await asyncio.to_thread(claim)
        announce_projects_changed(user_id)
        return agent.to_response()

    @router.post("/omni-agents/{agent_id}/discard-warm")
    async def discard_warm_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Delete a new agent the composer started ahead of its first message, if still unused.

        ``discarded`` is false, and nothing changes, once the agent has named itself or any
        of its sessions has a person's message, so a send racing the page's exit keeps it.
        """
        user_id = require_user(request, auth_provider)
        discarded = await purge(request, user_id, agent_id, only_if_unused=True)
        if discarded:
            announce_projects_changed(user_id)
        return {"id": agent_id, "object": "omni_agent.discard_warm", "discarded": discarded}

    def _once_per_harness(model_options: Any) -> Any:
        """Wrap a host's model-options factory so each harness's rows are listed once."""
        rows: dict[str, Any] = {}

        async def listed(launch_harness: str) -> Any:
            if launch_harness not in rows:
                rows[launch_harness] = await model_options(launch_harness)
            return rows[launch_harness]

        return listed

    def start_unsent_chat_move(
        request: Request, agent: OmniAgent, before: tuple[str | None, str | None]
    ) -> None:
        """Move the agent's unsent chats to its saved defaults in the background.

        Never raises: the save has already happened, and the move must not fail the PATCH.
        """
        coroutine = move_unsent_chats(
            getattr(request.app.state, "host_registry", None),
            getattr(request.app.state, "runner_router", None),
            agent.id,
            before,
        )
        try:
            conversation_store.create_background_task(
                coroutine, name=f"omni-agent-unsent-chats-{agent.id}"
            )
        except Exception:
            coroutine.close()
            _logger.warning("Couldn't start moving an agent's unsent chats", exc_info=True)

    async def move_unsent_chats(
        host_registry: Any,
        runner_router: Any,
        agent_id: str,
        before: tuple[str | None, str | None],
    ) -> None:
        """Re-pin the agent's chats that no person has sent to, from the defaults they had.

        A chat pins the defaults it finds when it launches, and a warm start launches at
        create, before the agent's model is saved. A field the chat still holds at the
        old resolved default is moved; a field someone picked, or a chat someone sent
        to, is left alone. Each write re-reads the chat and checks it has no message.
        The live runner is told the moved fields, best effort.
        """
        try:
            from omnigent.harnesses.codex_native.timeouts import (
                SETTINGS_FORWARD_TIMEOUT_SECONDS as codex_timeout_s,
            )
            from omnigent.server.routes._sessions.common import (
                _CLAUDE_NATIVE_WRAPPER_LABEL_KEY,
                _CODEX_NATIVE_WRAPPER_LABEL_VALUE,
            )
            from omnigent.server.routes._sessions.helpers import (
                _TUI_INJECT_FORWARD_TIMEOUT_S,
                _agent_model_options,
                _forward_session_change_to_runner,
                _resolve_harness,
            )

            if host_registry is None:
                return
            after = await asyncio.to_thread(saved_for_project, agent_id)
            if after == before:
                return

            def unsent_candidates() -> list[Any]:
                found: list[Any] = []
                after_id: str | None = None
                while True:
                    ids = conversation_store.list_project_conversation_ids_page(
                        agent_id, after=after_id, limit=_UNSENT_SCAN_PAGE
                    )
                    if not ids:
                        break
                    batch = conversation_store.get_conversations(
                        ids, label_keys=(DEFAULTS_APPLIED_LABEL_KEY,)
                    )
                    for chat in batch.values():
                        if (
                            not chat.archived
                            and chat.parent_conversation_id is None
                            and chat.labels.get(DEFAULTS_APPLIED_LABEL_KEY) == DEFAULTS_APPLIED
                        ):
                            found.append(chat)
                    if len(ids) < _UNSENT_SCAN_PAGE:
                        break
                    after_id = ids[-1]
                return found

            def by_harness_and_host(chats: list[Any]) -> dict[tuple[str, str | None], list[Any]]:
                groups: dict[tuple[str, str | None], list[Any]] = {}
                for chat in chats:
                    harness = _resolve_harness(chat)
                    if harness is not None:
                        groups.setdefault((harness, chat.host_id), []).append(chat)
                return groups

            def sent_to(chat_id: str) -> bool:
                page = conversation_store.list_items(chat_id, limit=50, type="message")
                return any(getattr(i.data, "role", None) == "user" for i in page.data)

            def write_if_unsent(
                chat_id: str,
                old: tuple[str | None, str | None],
                new: tuple[str | None, str | None],
            ) -> dict[str, str]:
                fresh = conversation_store.get_conversation(chat_id)
                if fresh is None or fresh.archived or sent_to(chat_id):
                    return {}
                (old_model, old_effort), (new_model, new_effort) = old, new
                moves: dict[str, str] = {}
                model_after = fresh.model_override
                if (
                    old_model is not None
                    and fresh.model_override == old_model
                    and new_model is not None
                    and new_model != old_model
                ):
                    moves["model_override"] = new_model
                    model_after = new_model
                # Effort follows only when the chat ends up on the new resolved model.
                if (
                    old_effort is not None
                    and fresh.reasoning_effort == old_effort
                    and new_effort is not None
                    and new_effort != old_effort
                    and model_after == new_model
                ):
                    moves["reasoning_effort"] = new_effort
                if moves:
                    changes: dict[str, Any] = dict(moves)
                    conversation_store.update_conversation_with_changes(chat_id, **changes)
                return moves

            candidates = await asyncio.to_thread(unsent_candidates)
            groups = await asyncio.to_thread(by_harness_and_host, candidates)
            for (harness, host_id), chats in groups.items():
                conn = host_registry.get(host_id) if host_id else None
                if conn is None:
                    continue
                # Both resolutions read the host's rows once, so a save costs one host round trip.
                model_options = _once_per_harness(_agent_model_options(host_registry, conn))
                old = await resolve_launch_defaults(
                    agent_id, harness, model_options, host_id=host_id, saved=before
                )
                new = await resolve_launch_defaults(
                    agent_id, harness, model_options, host_id=host_id, saved=after
                )
                old_model, old_effort = old
                for chat in chats:
                    # A chat that holds no old value can't move, so skip its message read.
                    if not (
                        (old_model is not None and chat.model_override == old_model)
                        or (old_effort is not None and chat.reasoning_effort == old_effort)
                    ):
                        continue
                    try:
                        moves = await asyncio.to_thread(write_if_unsent, chat.id, old, new)
                        if not moves:
                            continue
                        codex = (
                            chat.labels.get(_CLAUDE_NATIVE_WRAPPER_LABEL_KEY)
                            == _CODEX_NATIVE_WRAPPER_LABEL_VALUE
                        )
                        timeout_s = codex_timeout_s if codex else _TUI_INJECT_FORWARD_TIMEOUT_S
                        final_effort = moves.get("reasoning_effort", chat.reasoning_effort)
                        events: list[dict[str, Any]] = []
                        if codex and "model_override" in moves:
                            # The composer sends a Codex model change with its effort in one event.
                            events.append(
                                {
                                    "type": "model_change",
                                    "model": moves["model_override"],
                                    "effort": final_effort,
                                }
                            )
                        else:
                            if "model_override" in moves:
                                events.append(
                                    {"type": "model_change", "model": moves["model_override"]}
                                )
                            if "reasoning_effort" in moves:
                                events.append(
                                    {"type": "effort_change", "effort": moves["reasoning_effort"]}
                                )
                        for event in events:
                            await _forward_session_change_to_runner(
                                chat.id, runner_router, event, timeout_s=timeout_s
                            )
                    except Exception:
                        _logger.warning(
                            "Couldn't move chat %s to the saved defaults", chat.id, exc_info=True
                        )
        except Exception:
            _logger.warning("Couldn't move an agent's unsent chats", exc_info=True)

    def unused(deleting: AgentDeletion, agent: OmniAgent) -> bool:
        """Whether *agent* is an unclaimed, unnamed warm start with no person's message."""
        if not agent.unnamed or agent.warm_at is None:
            return False
        for session_id in deleting.all_session_ids(agent):
            page = conversation_store.list_items(session_id, limit=50, type="message")
            if any(getattr(item.data, "role", None) == "user" for item in page.data):
                return False
        return True

    async def purge(
        request: Request, user_id: str | None, agent_id: str, *, only_if_unused: bool = False
    ) -> bool:
        """Purge *agent_id*; with *only_if_unused*, only while :func:`unused` holds."""
        deleting = deletion(request)
        remove_session = getattr(request.app.state, "session_delete", None)
        if remove_session is None:
            raise OmnigentError(
                "Deleting agents isn't available on this server", code=ErrorCode.INVALID_INPUT
            )

        def archive() -> list[OmniAgent] | None:
            with warm_handoff:
                agent = managed_agent(
                    request, user_id, agent_id, include_deleted=not only_if_unused
                )
                if agent.project.user_id != user_id:
                    raise OmnigentError(
                        "Only its owner can delete an agent", code=ErrorCode.FORBIDDEN
                    )
                if only_if_unused and not unused(deleting, agent):
                    return None
                if agent.deleted is None:
                    agent = deleting.delete(user_id, agent, now=int(time.time()))
            # The page sends only into a claimed agent, which a claim can no longer make this
            # one; this catches a message posted to its session some other way meanwhile.
            if only_if_unused and not unused(deleting, agent):
                deleting.restore(agent, user_id)
                return None
            return deleting.purge_targets(agent)

        if agent_id in purging:
            raise OmnigentError("This agent is already being deleted", code=ErrorCode.CONFLICT)
        purging.add(agent_id)
        try:
            targets = await asyncio.to_thread(archive)
            if targets is None:
                return False
            await stop_archived_sessions(request, deleting.archived_session_ids)
            for target in targets:
                for session_id in await asyncio.to_thread(deleting.all_session_ids, target):
                    conv = await asyncio.to_thread(conversation_store.get_conversation, session_id)
                    if conv is None:
                        continue
                    # Other people's sessions in the agent's project go too, so this
                    # skips each session's own owner check; the agent's is above.
                    try:
                        await remove_session(request, conv, user_id=user_id)
                    except OmnigentError as exc:
                        # Gone with its parent session's subtree.
                        if exc.code != ErrorCode.NOT_FOUND:
                            raise
                await asyncio.to_thread(deleting.delete_automations, target)
                await asyncio.to_thread(deleting.delete_tickets, target)
                await delete_project_and_factory_data(
                    request, service.projects, target.id, user_id
                )
        finally:
            purging.discard(agent_id)
        return True

    @router.post("/omni-agents/{agent_id}/restore")
    async def restore_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Bring back a deleted agent with its sessions, automations and board."""
        user_id = require_user(request, auth_provider)

        if agent_id in purging:
            raise OmnigentError("This agent is being deleted", code=ErrorCode.CONFLICT)

        def restore() -> OmniAgent:
            agent = managed_agent(request, user_id, agent_id, include_deleted=True)
            return deletion(request).restore(agent, user_id)

        agent = await asyncio.to_thread(restore)
        announce_projects_changed(user_id)
        if agent.project.user_id != user_id:
            announce_projects_changed(agent.project.user_id)
        return agent.to_response()

    @router.post("/omni-agents/omni/reset")
    async def reset_omni(request: Request) -> dict[str, Any]:
        """Archive the caller's Omni thread and restore Omni's defaults; Omni stays."""
        user_id = require_user(request, auth_provider)
        if request_from_agent(request):
            raise OmnigentError("Only a person can reset Omni", code=ErrorCode.FORBIDDEN)

        # Refuse before archiving anything if the mandate can't be reset with the rest.
        board_is_on(request, await asyncio.to_thread(service.ensure_omni, user_id))
        agent = await asyncio.to_thread(service.reset_omni, user_id, threads)
        if await write_board_instructions(request, user_id, agent, OMNI_INSTRUCTIONS):
            agent = await asyncio.to_thread(require_agent, request, user_id, agent.id)
        elif await asyncio.to_thread(has_dormant_board, request, agent):
            # Otherwise turning the board back on would bring back the old mandate.
            await write_mandate(request, user_id, agent, OMNI_INSTRUCTIONS)
        return agent.to_response()

    def board_is_on(request: Request, agent: OmniAgent) -> bool:
        """Whether the agent's instructions are its mandate, as ``OmniAgent`` reads them."""
        if not factory_enabled(agent.project.config):
            return False
        if getattr(request.app.state, "factory", None) is None:
            # Writing the block instead would look like a dropped edit, since reads show
            # the mandate.
            raise OmnigentError(
                "This agent's board is unavailable on this server",
                code=ErrorCode.STORAGE_UNAVAILABLE,
            )
        return True

    def has_dormant_board(request: Request, agent: OmniAgent) -> bool:
        """Whether the agent's board is off but was on before, so it keeps a mandate."""
        factory = getattr(request.app.state, "factory", None)
        return factory is not None and factory.settings.lead_exists(agent.project.id)

    async def write_board_instructions(
        request: Request, user_id: str | None, agent: OmniAgent, instructions: str
    ) -> bool:
        """Write *instructions* to the agent's mandate when its board is on.

        Its workers and chats read the mandate then, so the edit goes through the
        mandate's own write path: checked against the editor's level, kept in its
        history and carried into live sessions. ``False`` when the board is off.
        """
        if not board_is_on(request, agent):
            return False
        await write_mandate(request, user_id, agent, instructions)
        return True

    async def write_mandate(
        request: Request, user_id: str | None, agent: OmniAgent, instructions: str
    ) -> None:
        factory = request.app.state.factory
        level = await asyncio.to_thread(agent_level, factory, agent.project, user_id)
        project = await replace_mandate(
            request.app, factory, agent.id, user_id=user_id, level=level, mandate=instructions
        )
        if project is None:
            raise _not_found()

    def activate(request: Request, user_id: str | None, agent: OmniAgent) -> None:
        """Turn the agent's board on before its owner's thread chat is filed into it.

        Opening a thread is what starts an agent working, so the chat launches with
        the agent's guidance, mandate and board tools. Skipped where Factory is off.
        """
        factory = getattr(request.app.state, "factory", None)
        if factory is None or agent.project.user_id != user_id:
            return
        if not factory.enabled_for(user_id):
            return
        ensure_agent_active(
            factory,
            agent.id,
            user_id,
            host_store=getattr(request.app.state, "host_store", None),
        )

    def check_in(
        request: Request, user_id: str | None, agent: OmniAgent, thread_id: str
    ) -> ScheduledTask | None:
        """Keep the person's time zone and Omni's daily check-in on the thread.

        Never fails the request.

        :returns: A check-in just made, for :func:`arm_check_in` on the event loop.
        """
        try:
            remember_timezone(conversation_store, thread_id, request.headers.get(TIMEZONE_HEADER))
        except Exception:
            _logger.exception("Could not keep the time zone on thread %s", thread_id)
        if agent.builtin != OMNI_BUILTIN or agent.project.user_id != user_id:
            return None
        timezone = request_timezone(request.headers.get(TIMEZONE_HEADER))
        try:
            return omni_check_in.ensure_check_in(
                request.app.state, conversation_store, user_id, thread_id, timezone
            )
        except Exception:
            _logger.exception("Could not set up Omni's daily check-in for %s", agent.id)
            return None

    def arm_check_in(request: Request, task: ScheduledTask | None) -> None:
        if task is None:
            return
        try:
            omni_check_in.arm(request.app.state, task)
        except Exception:
            _logger.exception("Could not schedule Omni's daily check-in %s", task.id)

    @router.get("/omni-agents/{agent_id}/thread")
    async def get_thread(request: Request, agent_id: str, peek: bool = False) -> dict[str, Any]:
        """The caller's thread with the agent, or ``null`` when they have none yet.

        Opening the thread turns the agent on and arms its check-in; *peek* only reads it,
        for a hover card that must not change the agent.
        """
        user_id = require_user(request, auth_provider)

        made: list[ScheduledTask | None] = []
        opened: list[OmniAgent] = []

        def read() -> dict[str, Any]:
            agent = require_agent(request, user_id, agent_id)
            if not peek:
                agent = upgrade_omni_block(service, user_id, agent)
                activate(request, user_id, agent)
                service.mark_opened(user_id, agent)
                opened.append(agent)
            current = threads.current(user_id, agent)
            if current is not None and not peek:
                ensure_thread_presentation(
                    conversation_store, current, request.app.state.agent_store
                )
                made.append(check_in(request, user_id, agent, current))
            return {
                "object": "omni_agent.thread",
                "agent_id": agent.id,
                "conversation_id": current,
            }

        response = await asyncio.to_thread(read)
        arm_check_in(request, made[0] if made else None)
        if opened and opened[0].builtin == OMNI_BUILTIN:
            # Reread: activating may have just seeded the mandate from the instructions.
            try:
                agent = await asyncio.to_thread(service.get, user_id, opened[0].id)
            except Exception:  # the thread is open; an old opening can wait for next time
                _logger.exception("Could not reread Omni %s", opened[0].id)
                agent = None
            if agent is not None:
                await upgrade_omni_mandate(request.app, user_id, agent)
        return response

    @router.put("/omni-agents/{agent_id}/thread")
    async def claim_thread(
        request: Request, agent_id: str, body: ClaimThreadRequest
    ) -> dict[str, Any]:
        """Make a chat the caller's thread, unless they already have a live one.

        ``claimed`` is false when an older chat already is the thread: its id is
        returned and the given chat is archived, so two tabs opening at once end up
        in one thread.
        """
        user_id = require_user(request, auth_provider)

        made: list[ScheduledTask | None] = []

        def claim() -> dict[str, Any]:
            agent = require_agent(request, user_id, agent_id, min_level=LEVEL_EDIT)
            activate(request, user_id, agent)
            winner, claimed = threads.claim(user_id, agent, body.conversation_id)
            ensure_thread_presentation(conversation_store, winner, request.app.state.agent_store)
            made.append(check_in(request, user_id, agent, winner))
            return {
                "object": "omni_agent.thread",
                "agent_id": agent.id,
                "conversation_id": winner,
                "claimed": claimed,
            }

        response = await asyncio.to_thread(claim)
        arm_check_in(request, made[0] if made else None)
        return response

    def require_task(
        request: Request, user_id: str | None, agent: OmniAgent, ticket_id: str
    ) -> Ticket:
        """The task *ticket_id*, unless it isn't on the agent's board or the caller may not
        read it."""
        factory = getattr(request.app.state, "factory", None)
        if factory is None:
            raise OmnigentError(
                "Task chats need Factory on this server", code=ErrorCode.INVALID_INPUT
            )
        ticket = factory.tickets.get_ticket(agent.project.id, ticket_id)
        if ticket is None or (
            factory.authenticated
            and not ticket_in_scope(factory, PersonScope(agent.project.id, user_id), ticket)
        ):
            raise _not_found()
        return ticket

    @router.get("/omni-agents/{agent_id}/tasks/{ticket_id}/chat")
    async def get_task_chat(request: Request, agent_id: str, ticket_id: str) -> dict[str, Any]:
        """The caller's chat about one of their tasks, or ``null`` before its first open."""
        user_id = require_user(request, auth_provider)

        def read() -> dict[str, Any]:
            agent = require_agent(request, user_id, agent_id)
            require_task(request, user_id, agent, ticket_id)
            return {
                "object": "omni_agent.task_chat",
                "agent_id": agent.id,
                "ticket_id": ticket_id,
                "conversation_id": threads.task_chat(user_id, agent, ticket_id),
            }

        return await asyncio.to_thread(read)

    @router.put("/omni-agents/{agent_id}/tasks/{ticket_id}/chat")
    async def claim_task_chat(
        request: Request, agent_id: str, ticket_id: str, body: ClaimThreadRequest
    ) -> dict[str, Any]:
        """Make a new chat the caller's chat about the task, unless they have one.

        ``claimed`` is false when an older chat already is it: its id is returned and the
        given chat is archived, as for the thread.
        """
        user_id = require_user(request, auth_provider)

        def claim() -> dict[str, Any]:
            agent = require_agent(request, user_id, agent_id, min_level=LEVEL_EDIT)
            require_task(request, user_id, agent, ticket_id)
            winner, claimed = threads.claim_task_chat(
                user_id, agent, ticket_id, body.conversation_id
            )
            try:
                remember_timezone(conversation_store, winner, request.headers.get(TIMEZONE_HEADER))
            except Exception:
                _logger.exception("Could not keep the time zone on task chat %s", winner)
            return {
                "object": "omni_agent.task_chat",
                "agent_id": agent.id,
                "ticket_id": ticket_id,
                "conversation_id": winner,
                "claimed": claimed,
            }

        return await asyncio.to_thread(claim)

    @router.post("/omni-agents/{agent_id}/tasks/{ticket_id}/chat")
    async def open_task_chat(request: Request, agent_id: str, ticket_id: str) -> dict[str, Any]:
        """The caller's chat about the task, started as their thread with the agent is on a
        first open: its agent, model, host, folder and terminal. One request, so a first open
        doesn't wait on the thread's read, the chat's create and its claim in turn.

        ``conversation_id`` is ``null`` while the caller has no thread to start it from.
        ``launch`` names the thread's host and folder for the chat's runner, which the
        caller starts: a new chat has none yet, and an earlier one may have lost its launch.
        """
        from omnigent.runner.subagent_routing import AUTO_HARNESS_LABEL_KEY
        from omnigent.server.project_session_cleanup import project_fence_options

        # The thread's labels a task chat keeps, so it shows and routes as the thread does.
        label_keys = (UI_MODE_LABEL_KEY, WRAPPER_LABEL_KEY, AUTO_HARNESS_LABEL_KEY)
        user_id = require_user(request, auth_provider)
        factory = getattr(request.app.state, "factory", None)

        def open_chat() -> dict[str, Any]:
            # Read access brings back a chat the caller already has; starting one needs edit.
            agent = require_agent(request, user_id, agent_id, min_level=LEVEL_READ)
            ticket = require_task(request, user_id, agent, ticket_id)
            reply: dict[str, Any] = {
                "object": "omni_agent.task_chat",
                "agent_id": agent.id,
                "ticket_id": ticket_id,
                "conversation_id": threads.task_chat(user_id, agent, ticket_id),
                "created": False,
                "launch": None,
            }
            thread_id = threads.current(user_id, agent)
            thread = (
                conversation_store.get_conversation(thread_id, label_keys=label_keys)
                if thread_id is not None
                else None
            )
            if thread is None:
                return reply
            placed = bool(thread.host_id and thread.workspace)
            if placed:
                reply["launch"] = {"host_id": thread.host_id, "workspace": thread.workspace}
            if reply["conversation_id"] is not None:
                return reply
            require_agent(request, user_id, agent_id, min_level=LEVEL_EDIT)
            # Placed by its runner's launch, as the app places a new chat; a thread with
            # only one of the two gives the chat that one.
            created = conversation_store.create_conversation(
                title=ticket.title,
                agent_id=thread.agent_id,
                host_id=None if placed else thread.host_id,
                workspace=None if placed else thread.workspace,
                terminal_launch_args=thread.terminal_launch_args or None,
                project_id=thread.project_id or agent.project.id,
                inference_snapshot=thread.inference_snapshot,
                labels={key: value for key in label_keys if (value := thread.labels.get(key))}
                or None,
                reasoning_effort=thread.reasoning_effort,
                model_override=thread.model_override,
                cost_control_mode_override=thread.cost_control_mode_override,
                subagent_routing_override=thread.subagent_routing_override,
                harness_override=thread.harness_override,
                **project_fence_options(factory, user_id),
            )
            # Owned before it's claimed, as the app's create does, so the claim sees it.
            try:
                if permission_store is not None and user_id is not None:
                    permission_store.ensure_user(user_id)
                    permission_store.grant(user_id, created.id, LEVEL_OWNER)
                winner, claimed = threads.claim_task_chat(user_id, agent, ticket_id, created.id)
            except Exception:
                conversation_store.archive_conversation_if_project(
                    created.id, expected_project_id=agent.project.id
                )
                raise
            try:
                remember_timezone(conversation_store, winner, request.headers.get(TIMEZONE_HEADER))
            except Exception:
                _logger.exception("Could not keep the time zone on task chat %s", winner)
            reply["conversation_id"] = winner
            reply["created"] = claimed
            if not claimed:
                # The open that won the claim starts the chat's runner.
                reply["launch"] = None
            return reply

        return await asyncio.to_thread(open_chat)

    @router.post("/omni-agents/{agent_id}/tasks")
    async def file_task(
        request: Request, background: BackgroundTasks, agent_id: str, body: NewTaskRequest
    ) -> dict[str, Any]:
        """File a task the caller names on the agent's board, as the agent files its own.

        It carries the bookkeeping labels a task recorded from the agent's chat carries,
        and is assigned to the agent's back office, which starts a session on it. So the
        task opens in the agent's chat about it and gets worked. Returns the ticket, as
        the board's ticket create does.
        """
        from omnigent.factory.ticket_routes import run_write
        from omnigent.factory.tickets import comment_on_ticket, create_ticket
        from omnigent.omni_agents.task_source import person_source

        user_id = require_user(request, auth_provider)
        factory = require_factory(request)

        def prepare() -> tuple[FactoryCaller, list[dict[str, str]], bool]:
            agent = require_agent(request, user_id, agent_id, min_level=LEVEL_EDIT)
            activate(request, user_id, agent)
            labels = [{"key": TASK_LABEL_KEY, "value": ""}]
            if body.target_date:
                labels.append({"key": TARGET_DATE_LABEL, "value": body.target_date})
            labels.extend(person_source(user_id, when=int(time.time())).labels())
            assigned = ensure_back_office(factory, agent.project)
            ensure_auditor(factory, agent.project)
            if assigned:
                labels.append(
                    {"key": ASSIGNEE_LABEL, "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)}
                )
            level = agent_level(factory, agent.project, user_id) or 0
            return FactoryCaller(user_id, agent.project, level), labels, assigned

        caller, labels, assigned = await asyncio.to_thread(prepare)
        ticket = await run_write(
            background,
            request,
            caller,
            create_ticket,
            title=body.title.strip(),
            description=body.description.strip(),
            labels=labels,
            priority=body.priority,
        )
        if not assigned and isinstance(ticket.get("id"), str):
            # Without a back office nobody is assigned, so say why, as the agent's own filing does.
            await run_write(
                background,
                request,
                caller,
                comment_on_ticket,
                ticket["id"],
                text=BACK_OFFICE_SETUP_FAILED,
            )
        return ticket

    @router.post("/omni-agents/recovery-asks/{ask_id}/answer")
    async def answer_recovery_ask(
        request: Request, background: BackgroundTasks, ask_id: str, body: RecoveryAnswerRequest
    ) -> dict[str, Any]:
        """Run one answer to a stalled-tasks question for every task it still covers.

        The question is read again here, so only tasks still stalled are acted on. One
        answered already, or no longer stalled, is a conflict.
        """
        from omnigent.factory.global_tasks import list_tasks
        from omnigent.factory.recovery_asks import (
            NOT_STARTED_CAUSE,
            RETRY,
            STILL_DOWN_ASK_LABEL,
            board_of_ask,
            cancel_stage,
        )
        from omnigent.factory.stages import project_stages
        from omnigent.factory.sub_tasks import STUCK_LABEL
        from omnigent.factory.ticket_routes import run_write
        from omnigent.factory.tickets import update_ticket
        from omnigent.planes.project_records import factory_settings

        user_id = require_user(request, auth_provider)
        factory = require_factory(request)

        def read() -> tuple[Any, FactoryCaller, dict[str, Any]]:
            board_id = board_of_ask(ask_id)
            found = next(
                (entry for entry in factory.task_projects(user_id) if entry[0].id == board_id),
                None,
            )
            if found is None or agent_block(found[0].config) is None:
                raise _not_found()
            project, level = found
            if level < LEVEL_EDIT:
                raise OmnigentError("Only an Editor can answer this", code=ErrorCode.FORBIDDEN)
            listing = list_tasks(factory, user_id, project_id=project.id)
            ask = next((item for item in listing["recovery_asks"] if item["id"] == ask_id), None)
            if ask is None:
                raise OmnigentError("This was already answered", code=ErrorCode.CONFLICT)
            return project, FactoryCaller(user_id, project, level), ask

        project, caller, ask = await asyncio.to_thread(read)
        if body.option not in {option["id"] for option in ask["options"]}:
            raise OmnigentError("That answer isn't offered", code=ErrorCode.INVALID_INPUT)
        if body.option == RETRY:
            workers = getattr(request.app.state, "ticket_workers", None)
            # Lifting the flag ends the restart cycle, so the failure watch gives the worker
            # its restarts again; starting it here doesn't wait for the watch's next pass.
            for ref in ask["retry_ticket_ids"]:
                await run_write(
                    background,
                    request,
                    caller,
                    update_ticket,
                    ref["ticket_id"],
                    remove_labels=[STUCK_LABEL, STILL_DOWN_ASK_LABEL],
                    comment="Trying again.",
                    audience="agents",
                )
                if workers is not None:
                    await workers.reconcile(project.id, ref["ticket_id"])
        elif body.option == "start":
            workers = getattr(request.app.state, "ticket_workers", None)
            if workers is None:
                raise OmnigentError(
                    "Tasks can't start on this server", code=ErrorCode.INVALID_INPUT
                )
            # The router first, so the tasks it picks up have a session to go to.
            await workers.keep_coordinator(project)
            for ref in ask["ticket_ids"]:
                await workers.reconcile(project.id, ref["ticket_id"])
        else:
            stage = cancel_stage(project)
            # Cancel is offered only on a board with a cancelled stage, and the answer was
            # checked against the question as read just now.
            assert stage is not None
            first = project_stages(factory_settings(project.config)).initial_stage_id
            cancel_refs = ask.get("cancel_ticket_ids")
            for ref in ask["ticket_ids"] if cancel_refs is None else cancel_refs:
                ticket = await asyncio.to_thread(
                    factory.tickets.get_ticket, project.id, ref["ticket_id"]
                )
                if ticket is None or ticket.stage_id == stage.id:
                    continue
                # The router may have picked it up since the question was read.
                if ask["cause"]["kind"] == NOT_STARTED_CAUSE and ticket.stage_id != first:
                    continue
                await run_write(
                    background, request, caller, update_ticket, ref["ticket_id"], stage_id=stage.id
                )
        return {"object": "omni_agent.recovery_ask", "id": ask_id, "option": body.option}

    def require_factory(request: Request) -> Any:
        factory = getattr(request.app.state, "factory", None)
        if factory is None:
            raise OmnigentError(
                "Tasks from Slack need Factory on this server", code=ErrorCode.INVALID_INPUT
            )
        return factory

    def owner_name(user_id: str) -> str:
        if permission_store is None:
            return user_id
        return display_names_or_ids(permission_store, [user_id]).get(user_id, user_id)

    @router.post("/omni-agents/{agent_id}/slack/tags")
    async def slack_tag(request: Request, agent_id: str, body: SlackTagRequest) -> dict[str, Any]:
        """File a task from the caller's Slack tag, or say why the agent won't take it.

        A refusal is a ``200`` with ``status: "refused"``, since the bot posts its
        ``message`` in the thread as the agent's reply.
        """
        user_id = require_user(request, auth_provider)
        factory = require_factory(request)
        allowed = await asyncio.to_thread(
            slack_tags.tag_access, factory, service, user_id, agent_id, owner_name
        )
        if isinstance(allowed, str):
            return {"status": "refused", "message": allowed}
        await asyncio.to_thread(activate, request, user_id, allowed)
        return await slack_tags.record_tag(
            factory,
            threads,
            allowed,
            # pyrefly: ignore[bad-argument-type]  # no-auth servers tag the builtin Omni as None
            user_id,
            body.text,
            body.thread_url,
            request,
        )

    @router.get("/omni-agents/{agent_id}/slack/tasks/{ticket_id}")
    async def slack_task(request: Request, agent_id: str, ticket_id: str) -> dict[str, Any]:
        """The open question and the result of a task the caller filed by a Slack tag."""
        user_id = require_user(request, auth_provider)
        factory = require_factory(request)

        def read() -> dict[str, Any]:
            allowed = slack_tags.tag_access(factory, service, user_id, agent_id, owner_name)
            if isinstance(allowed, str):
                raise _not_found()
            # pyrefly: ignore[bad-argument-type]  # no-auth servers tag the builtin Omni as None
            return slack_tags.tag_status(factory, allowed, user_id, ticket_id)

        return await asyncio.to_thread(read)

    @router.post("/omni-agents/{agent_id}/tasks/{ticket_id}/prompt")
    async def answer_task_prompt(
        request: Request, agent_id: str, ticket_id: str, body: AnswerTaskPromptRequest
    ) -> dict[str, bool]:
        """Approve or deny the permission prompt a task's worker is stopped on.

        The worker runs as the agent, so the person needn't be able to open its
        session: the task's requester and the agent's Managers may answer, and nobody
        else. The answer is delivered as the session's own approval card delivers it.
        """
        from omnigent.factory.global_tasks import prompts_go_to
        from omnigent.factory.task_approvals import plain_yes_no, task_prompt
        from omnigent.server.routes.sessions.routes_elicitations import answer_elicitation
        from omnigent.server.schemas import ElicitationResult

        user_id = require_user(request, auth_provider)
        factory = require_factory(request)

        def check() -> tuple[str, Any, dict[str, Any]]:
            agent = require_agent(request, user_id, agent_id, min_level=LEVEL_EDIT)
            level = agent_level(factory, agent.project, user_id) or 0
            ticket = factory.tickets.get_ticket(agent.project.id, ticket_id)
            if ticket is None:
                raise OmnigentError("Task not found", code=ErrorCode.NOT_FOUND)
            if not prompts_go_to(agent.project, level, ticket, user_id):
                raise OmnigentError(
                    "Only the person who asked for this task, or the agent's Managers, "
                    "can answer its prompts",
                    code=ErrorCode.FORBIDDEN,
                )
            # Only the agent's own workers on this task: a session linked to it from
            # elsewhere has prompts that aren't the agent's to answer.
            found = task_prompt(factory, agent.project, ticket, body.elicitation_id)
            if found is None:
                raise OmnigentError(
                    "This prompt was already answered or replaced", code=ErrorCode.CONFLICT
                )
            _working, asking, event = found
            session = conversation_store.get_conversation(asking)
            if session is None:
                raise OmnigentError(
                    "This prompt was already answered or replaced", code=ErrorCode.CONFLICT
                )
            if not plain_yes_no(event):
                raise OmnigentError(
                    "This prompt needs more than approve or deny", code=ErrorCode.INVALID_INPUT
                )
            return asking, session, event

        session_id, session, event = await asyncio.to_thread(check)
        meta = (
            {"native_delivery_attempt": body.native_delivery_attempt}
            if body.native_delivery_attempt
            else None
        )
        return await answer_elicitation(
            session_id,
            body.elicitation_id,
            ElicitationResult.model_validate(
                {"action": body.action, "content": remember_content(body, event), "_meta": meta}
            ),
            session,
            user_id=user_id,
            runner_router=getattr(request.app.state, "runner_router", None),
            conversation_store=conversation_store,
            agent_store=request.app.state.agent_store,
            permission_store=permission_store,
            factory=factory,
        )

    # ── Standing approvals ("Don't ask again" on a task worker's prompt) ──

    def approvals_list(approvals: list[Any]) -> dict[str, Any]:
        return {"object": "list", "data": [approval.to_response() for approval in approvals]}

    @router.get("/omni-agents/{agent_id}/standing-approvals")
    async def list_standing_approvals(
        request: Request, agent_id: str, owner: Literal["me", "all"] = "me"
    ) -> dict[str, Any]:
        """The caller's standing approvals on the agent; ``owner=all`` lists everyone's,
        for the agent's Managers only."""
        from omnigent.omni_agents import standing_approvals

        user_id = require_user(request, auth_provider)
        factory = require_factory(request)

        def read() -> list[Any]:
            agent = require_agent(request, user_id, agent_id)
            if owner == "all":
                if (agent_level(factory, agent.project, user_id) or 0) < LEVEL_MANAGE:
                    raise OmnigentError(
                        "Only the agent's Managers can see everyone's standing approvals",
                        code=ErrorCode.FORBIDDEN,
                    )
                return standing_approvals.list_rules(factory, agent.id)
            if not user_id:
                return []
            return standing_approvals.list_rules(factory, agent.id, user_id)

        return approvals_list(await asyncio.to_thread(read))

    @router.delete("/omni-agents/{agent_id}/standing-approvals/{approval_id}", status_code=204)
    async def revoke_standing_approval(
        request: Request, agent_id: str, approval_id: str
    ) -> Response:
        """Revoke a standing approval: the caller's own, or anyone's for a Manager.

        Workers already running keep the rule until they end; later ones start without it.
        """
        from omnigent.omni_agents import standing_approvals

        user_id = require_user(request, auth_provider)
        factory = require_factory(request)

        def revoke() -> None:
            agent = require_agent(request, user_id, agent_id)
            found = standing_approvals.get_rule(factory, agent.id, approval_id)
            if found is None:
                raise OmnigentError("Standing approval not found", code=ErrorCode.NOT_FOUND)
            if found.owner != user_id:
                if (agent_level(factory, agent.project, user_id) or 0) < LEVEL_MANAGE:
                    # Someone else's rule is no more visible to them than a missing one.
                    raise OmnigentError("Standing approval not found", code=ErrorCode.NOT_FOUND)
            standing_approvals.revoke_rule(factory, agent.id, approval_id)

        await asyncio.to_thread(revoke)
        return Response(status_code=204)

    @router.get("/standing-approvals")
    async def list_my_standing_approvals(request: Request) -> dict[str, Any]:
        """The caller's standing approvals on every agent they can reach."""
        from omnigent.omni_agents import standing_approvals

        user_id = require_user(request, auth_provider)
        factory = require_factory(request)

        def read() -> list[Any]:
            if not user_id:
                return []
            return [
                approval
                for agent in list_agents(request, user_id)
                for approval in standing_approvals.list_rules(factory, agent.id, user_id)
            ]

        return approvals_list(await asyncio.to_thread(read))

    @router.get("/sessions/{session_id}/standing-approvals")
    async def session_standing_approvals(request: Request, session_id: str) -> dict[str, Any]:
        """The rules a task worker starts with, read by its runner at launch.

        Its task's person's rules on its agent, its project's shipping rules when the
        owner turned them on, and read-only rules when a standing job filed its task;
        none for any other session.
        """
        from omnigent.omni_agents import standing_approvals
        from omnigent.server.permissions import check_session_access

        user_id = require_user(request, auth_provider)
        factory = getattr(request.app.state, "factory", None)

        def read() -> tuple[list[Any], list[dict[str, Any]]]:
            from omnigent.factory.worker_reads import read_rules

            conversation = conversation_store.get_conversation(session_id)
            if conversation is None or (
                permission_store is not None
                and not check_session_access(
                    user_id,
                    session_id,
                    LEVEL_EDIT,
                    permission_store,
                    conversation_store,
                    conversation,
                )
            ):
                raise OmnigentError("Session not found", code=ErrorCode.NOT_FOUND)
            if factory is None:
                return [], []
            from omnigent.factory.worker_shipping import (
                SHIPPING_ISSUED_LABEL_KEY,
                rules_issued,
                shipping_rules,
            )

            shipping = shipping_rules(factory, conversation)
            # Before the runner gets them: the merge guard holds a run that has them.
            if shipping or rules_issued(conversation):
                conversation_store.set_labels(
                    conversation.id, {SHIPPING_ISSUED_LABEL_KEY: "1" if shipping else "0"}
                )
            return (
                standing_approvals.rules_for_session(factory, conversation),
                shipping + read_rules(factory, conversation),
            )

        saved, shipping = await asyncio.to_thread(read)
        listed = approvals_list(saved)
        # The project's pre-authorized pushes and merge, when its owner turned them on.
        listed["data"].extend(shipping)
        return listed

    def slack_app_response(agent: OmniAgent) -> dict[str, Any]:
        manager = agent.access in ("owner", SHARED_ACCESS[LEVEL_MANAGE])
        reason = slack_apps.unavailable_reason() if slack_apps else "Slack apps are off"
        return {
            "object": "omni_agent.slack_app",
            **agent_slack_app.public_state(agent.slack_app, manager=manager),
            "available": reason is None,
            "unavailable_reason": reason,
            "can_add": manager,
        }

    @router.get("/omni-agents/{agent_id}/slack/app")
    async def get_slack_app(request: Request, agent_id: str) -> dict[str, Any]:
        """The agent's own Slack app: none yet, waiting for an admin, or installed."""
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(require_agent, request, user_id, agent_id)
        return slack_app_response(agent)

    # One create at a time per agent, so a double-click can't make two apps.
    slack_app_locks: collections.defaultdict[str, asyncio.Lock] = collections.defaultdict(
        asyncio.Lock
    )

    @router.post("/omni-agents/{agent_id}/slack/app")
    async def add_slack_app(request: Request, agent_id: str) -> dict[str, Any]:
        """Create the agent's Slack app (Managers); an existing one is returned as it is."""
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(
            require_agent, request, user_id, agent_id, min_level=LEVEL_MANAGE
        )
        async with slack_app_locks[agent.id]:
            # Re-read under the lock: a create that just finished is returned, not repeated.
            agent = await asyncio.to_thread(
                require_agent, request, user_id, agent_id, min_level=LEVEL_MANAGE
            )
            if agent_slack_app.public_state(agent.slack_app, manager=True)["state"] != "none":
                return slack_app_response(agent)
            if slack_apps is None:
                raise OmnigentError("Slack apps are off", code=ErrorCode.CONFLICT)
            owner = agent.project.user_id
            app = await slack_apps.create(agent.id, agent.name, str(request.base_url))
            updated = await asyncio.to_thread(service.set_slack_app, owner, agent.id, app)
        if updated is None:
            await asyncio.to_thread(slack_apps.forget, agent.id)
            raise _not_found()
        return slack_app_response(replace(updated, access=agent.access))

    @router.delete("/omni-agents/{agent_id}/slack/app")
    async def reset_slack_app(request: Request, agent_id: str) -> dict[str, Any]:
        """Start over on an app still waiting for an admin (Managers)."""
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(
            require_agent, request, user_id, agent_id, min_level=LEVEL_MANAGE
        )
        if agent_slack_app.public_state(agent.slack_app, manager=True)["state"] == "installed":
            raise OmnigentError(
                "It's installed in Slack; remove the app there first", code=ErrorCode.CONFLICT
            )
        owner = agent.project.user_id
        updated = await asyncio.to_thread(service.set_slack_app, owner, agent.id, None)
        if slack_apps is not None:
            await asyncio.to_thread(slack_apps.forget, agent.id)
        if updated is None:
            raise _not_found()
        return slack_app_response(replace(updated, access=agent.access))

    @router.get("/omni-agents/slack/oauth/callback")
    async def slack_app_installed(
        request: Request, code: str = "", state: str = "", error: str = ""
    ) -> RedirectResponse:
        """Where Slack returns the admin after an install; back to the agent's page.

        The state names the agent and carries the single-use nonce stored with the
        app's credentials, so the installing admin needn't have access to the agent.
        """
        require_user(request, auth_provider)
        agent_id, _, nonce = state.partition(".")
        agent = await asyncio.to_thread(service.find, agent_id) if agent_id else None
        if agent is None:
            return RedirectResponse("/agents?slack=failed", status_code=303)
        page = f"/agents/{agent.id}"
        failed = RedirectResponse(f"{page}?slack=failed", status_code=303)
        block = agent.slack_app or {}
        waiting = agent_slack_app.public_state(block, manager=True)["state"] == "waiting"
        if error or not code or not nonce or not waiting or slack_apps is None:
            return failed
        owner = agent.project.user_id
        try:
            app, install = await slack_apps.exchange(
                agent.id, block, code, nonce, str(request.base_url)
            )
            # The agent shows installed before the link goes single-use, so a failed
            # write leaves the link working for another try.
            if await asyncio.to_thread(service.set_slack_app, owner, agent.id, app) is None:
                return failed
            await asyncio.to_thread(
                slack_apps.keep_install, agent.id, block.get("app_id"), install
            )
        except OmnigentError:
            _logger.warning("Slack app install for agent %s failed", agent.id, exc_info=True)
            return failed
        return RedirectResponse(f"{page}?slack=installed", status_code=303)

    seen_slack_events = slack_app_events.SeenEvents()
    # Event handling outlives its request; held here so it isn't collected mid-run.
    slack_event_tasks: set[asyncio.Task[None]] = set()

    @router.post("/omni-agents/{agent_id}/slack/events", include_in_schema=False)
    async def slack_app_event(request: Request, agent_id: str) -> dict[str, Any]:
        """Slack's delivery of the agent app's events; signed, not signed in.

        Answered at once, as Slack expects within seconds; the message is filed
        after. Slack's retries of an event already taken are acknowledged only.
        """
        body = await request.body()
        creds = await asyncio.to_thread(slack_apps.credentials, agent_id) if slack_apps else None
        if creds is None or not agent_slack_app.verify_signature(
            creds.signing_secret,
            request.headers.get("x-slack-request-timestamp", ""),
            body,
            request.headers.get("x-slack-signature", ""),
            now=time.time(),
        ):
            raise OmnigentError("Bad signature", code=ErrorCode.UNAUTHORIZED)
        try:
            payload = json.loads(body)
        except ValueError:
            raise OmnigentError("Bad event", code=ErrorCode.INVALID_INPUT) from None
        if not isinstance(payload, dict) or payload.get("api_app_id") not in (None, creds.app_id):
            raise OmnigentError("Bad signature", code=ErrorCode.UNAUTHORIZED)
        if payload.get("type") == "url_verification":
            return {"challenge": str(payload.get("challenge") or "")}
        team_id = creds.team_id
        if payload.get("type") != "event_callback" or not creds.bot_token or not team_id:
            return {}
        if payload.get("team_id") != team_id:
            return {}
        agent = await asyncio.to_thread(service.find, agent_id)
        block = (agent.slack_app if agent else None) or {}
        if agent is None or block.get("state") != "installed":
            return {}
        event = payload.get("event")
        message = slack_app_events.message_from(event, block.get("bot_user_id"))
        # A Slack Connect sender belongs to another workspace, whose admins set its emails.
        if (
            message is None
            or not isinstance(event, dict)
            or event.get("user_team") not in (None, team_id)
        ):
            return {}
        # Marked only once it's handed off, so a retry after a failure above still files.
        event_id = payload.get("event_id")
        if not isinstance(event_id, str) or not seen_slack_events.first_time(
            f"{agent_id}:{event_id}"
        ):
            return {}
        task = asyncio.create_task(
            answer_slack_message(request, agent_id, creds.bot_token, team_id, message)
        )
        slack_event_tasks.add(task)
        task.add_done_callback(slack_event_tasks.discard)
        return {}

    async def answer_slack_message(
        request: Request,
        agent_id: str,
        token: str,
        team_id: str,
        message: slack_app_events.AppMessage,
    ) -> None:
        assert slack_apps is not None
        try:
            reply = await slack_message_reply(request, agent_id, token, team_id, message)
        except Exception:
            _logger.exception("Couldn't file a Slack message for agent %s", agent_id)
            reply = slack_app_events.FAILED
        try:
            await slack_apps.reply(token, message.channel, message.thread_ts, reply)
        except agent_slack_app.SlackApiError:
            _logger.warning("Couldn't answer a Slack message for agent %s", agent_id)

    async def slack_message_reply(
        request: Request,
        agent_id: str,
        token: str,
        team_id: str,
        message: slack_app_events.AppMessage,
    ) -> str:
        """File *message* as its sender's task; the line the bot answers with."""
        assert slack_apps is not None
        if not message.text:
            return slack_app_events.EMPTY
        factory = getattr(request.app.state, "factory", None)
        # Slack can vouch only for an email, so only email-keyed accounts can be matched.
        if factory is None or auth_provider is None or not auth_provider.keys_accounts_by_email:
            return slack_app_events.NO_MATCHING
        user_id = await slack_apps.member_email(token, message.user, team_id)
        if user_id is None:
            return slack_app_events.NO_ACCOUNT
        if not message.in_channel and message.thread_ts != message.ts:
            # In a DM every message reaches the bot, so a reply under a task's
            # question is an answer meant for the task, not a new task.
            followed = [
                follow
                for follow in await asyncio.to_thread(slack_apps.follows, agent_id)
                if follow.get("channel") == message.channel
                and follow.get("thread_ts") == message.thread_ts
                and follow.get("user_id") == user_id
            ]
            if followed:
                return slack_app_events.answer_in_task_text(str(followed[-1].get("task_url")))
        allowed = await asyncio.to_thread(
            slack_tags.tag_access, factory, service, user_id, agent_id, owner_name
        )
        if isinstance(allowed, str):
            return slack_app_events.escape(allowed)
        await asyncio.to_thread(activate, request, user_id, allowed)
        thread_url = await slack_apps.permalink(token, message.channel, message.ts)
        filed = await slack_tags.record_tag(
            factory,
            threads,
            allowed,
            user_id,
            message.text[: slack_tags.TAG_MAX_CHARS],
            thread_url[: slack_tags.THREAD_URL_MAX_CHARS] if thread_url else None,
            request,
        )
        if filed["status"] == "refused":
            return slack_app_events.escape(str(filed.get("message") or ""))
        task = filed["task"]
        url = str(request.base_url).rstrip("/") + task["path"]
        follow = new_follow(task["id"], user_id, message.channel, message.thread_ts, url)
        try:
            await asyncio.to_thread(slack_apps.add_follow, agent_id, follow)
        except Exception:
            # The task is filed; its thread just won't hear its questions and result.
            _logger.exception("Couldn't follow agent %s's Slack-filed task", agent_id)
        return slack_app_events.filed_text(task["title"], url)

    return router


__all__ = ["OMNI_BUILTIN", "create_omni_agents_router"]
