"""Project leads work with saved agents, and Omni reaches a project's lead.

A project's Lead hands work to an agent the project's owner can use as an outside
requester: it files on the agent's board with ``project_ticket_file`` and places that
ticket under its own with ``ticket_child_place``. Boards never write to each other, so
progress comes back as messages to the project's live Lead, which moves its own ticket:

- ``project_agent_list``: for a project's Lead, the agents its owner can use, each with
  whether this project may file on it yet.
- ``project_lead_report``: for an agent's Lead, a progress report on one of its tickets
  that sits under another project's ticket, sent to that project's Lead. The report
  names only the two tickets, the stage and whether a person is needed; any note is
  fenced as untrusted text.
- ``project_lead_message``: for a person's chat with Omni, a message to a project's Lead
  for that person. Omni is a requester there, never its lead.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from omnigent.db.db_models import current_workspace_id
from omnigent.entities import Conversation, Project
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.asks import needs_human
from omnigent.factory.identities import router_identity
from omnigent.factory.instructions import WRAPPER_TAGS, defuse_tags, fenced_data
from omnigent.factory.stages import project_stages
from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents import (
    AGENT_LIST_FOR_LEAD_TOOL_NAME,
    LEAD_MESSAGE_TOOL_NAME,
    LEAD_REPORT_TOOL_NAME,
    agent_block,
)
from omnigent.omni_agents.scope import front_lead_scope
from omnigent.planes.project_records import LEAD_IDENTITY_UUID, factory_settings
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.server.omni_agents import OmniAgentService

NOTE_MAX_CHARS = 1000
MESSAGE_MAX_CHARS = 4000
#: The automatic-turn kind reports and Omni's messages are delivered as.
AUTOMATIC_KIND = "project_lead"
_LEVEL_CAP_LABEL = "omnigent.turn_level_cap"
#: Pages of the owner's shares read for agents shared with them.
_SHARED_PAGES = 10
_MESSAGE_DEDUPE_SECONDS = 300
_logger = logging.getLogger(__name__)

NOT_A_PROJECT_LEAD = "Only the project's live Lead can do this"
NOT_AN_AGENT_LEAD = "Only an agent's live Lead can report to another project"
NOT_OMNIS_CHAT = f"{LEAD_MESSAGE_TOOL_NAME} only works in a person's chat with Omni"
NO_REQUESTER = (
    "This ticket isn't placed under another project's ticket, so there's no lead to report to"
)
NO_LIVE_LEAD = "That project's Lead isn't running, so the message can't be delivered"
NOT_DELIVERED_YET = "The message couldn't be delivered yet; send it again shortly"
PROJECT_NOT_FOUND = "Project not found"


class AgentListForLead(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LeadReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: str = Field(min_length=1, max_length=64)
    note: str = Field(
        default="",
        max_length=NOTE_MAX_CHARS,
        description="One or two sentences on what changed, without private detail.",
    )
    # Agents reach for `message` (the word the other lead tools use), so it's an alias.
    message: str | None = Field(
        default=None,
        max_length=NOTE_MAX_CHARS,
        description="Another name for `note`; send one of the two, not both.",
    )

    @model_validator(mode="after")
    def _one_note(self) -> LeadReport:
        if self.message is None:
            return self
        # Two different notes would be a guess about which one the sender meant.
        if self.note and self.note != self.message:
            raise ValueError("send the note once, as `note` or `message`, not two different texts")
        self.note = self.message
        return self


class LeadMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=MESSAGE_MAX_CHARS)


_SCHEMAS = [
    {
        "name": AGENT_LIST_FOR_LEAD_TOOL_NAME,
        "description": (
            "For a project's Lead: the saved agents the project's owner can use, with id "
            "(the agent's project), name, description and `can_file`. Hand one work as an "
            "outside requester: file it with project_ticket_file(project_id=<id>), then "
            "place that ticket under yours with ticket_child_place(child_project_id=<id>), "
            "so your ticket links to the agent's work. The agent reports to you at each "
            "step; move your ticket from those reports, and read the agent's board "
            "with ticket_children or project_board_read when a report is missing. When "
            "`can_file` is false, the agent's owner must add this project to its board "
            "readers first."
        ),
        "inputSchema": AgentListForLead.model_json_schema(),
    },
    {
        "name": LEAD_REPORT_TOOL_NAME,
        "description": (
            "For an agent's Lead: report progress on one of your tickets that another "
            "project placed under its own ticket. Send one when the ticket moves stage, "
            "needs a person, or finishes. The report goes to that project's Lead, naming "
            "both tickets, the stage and whether a person is needed, with your short note "
            "in `note` (`message` works too)."
        ),
        "inputSchema": LeadReport.model_json_schema(),
    },
    {
        "name": LEAD_MESSAGE_TOOL_NAME,
        "description": (
            "In a person's chat with Omni: send a project's Lead a message for the person, "
            "such as something they want done in that project. Omni is a requester there, "
            "never its lead; the project's Lead decides and does the work. Needs the "
            "person to be an Editor of the project."
        ),
        "inputSchema": LeadMessage.model_json_schema(),
    },
]


def _error(text: str) -> dict[str, Any]:
    return {"result": {"output": text}, "isError": True}


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {"result": {"output": json.dumps(payload)}, "isError": False}


def _stable_id(*parts: str) -> str:
    return hashlib.sha256(":".join(("project-lead", *parts)).encode()).hexdigest()[:32]


def _refused(message: str) -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.FORBIDDEN)


def _capped(actor: dict[str, str] | None) -> bool:
    return (actor or {}).get("level_cap") is not None


class ProjectLeadTools:
    """The project-lead tools above, as a Factory tool provider."""

    def __init__(self, factory: FactoryRuntime, agents: OmniAgentService | None = None) -> None:
        self._factory = factory
        self._agents = agents

    def tools(self) -> list[dict[str, Any]]:
        return list(_SCHEMAS)

    def _agent_service(self) -> OmniAgentService:
        if self._agents is None:
            from omnigent.server.omni_agents import OmniAgentService

            store = self._factory.project_store
            if store is None:
                raise OmnigentError(
                    "This server has no projects, so no agents", code=ErrorCode.NOT_FOUND
                )
            self._agents = OmniAgentService(store)
        return self._agents

    async def call(
        self,
        conversation: Conversation,
        name: str,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        *,
        request: Request | None = None,
    ) -> dict[str, Any]:
        try:
            if name == AGENT_LIST_FOR_LEAD_TOOL_NAME:
                AgentListForLead.model_validate(arguments)
                listing = await to_thread_joined(self._list_agents, conversation, actor)
                return _ok(listing)
            if name == LEAD_REPORT_TOOL_NAME:
                report = LeadReport.model_validate(arguments)
                target, delivery = await to_thread_joined(
                    self._report, conversation, actor, report
                )
            elif name == LEAD_MESSAGE_TOOL_NAME:
                message = LeadMessage.model_validate(arguments)
                target, delivery = await to_thread_joined(
                    self._message, conversation, actor, message
                )
            else:
                return _error(f"Unknown project lead tool {name!r}")
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        except OmnigentError as exc:
            return _error(exc.message)
        try:
            status = await self._deliver(request, target, delivery)
        except Exception:
            _logger.warning(
                "Could not deliver to project %s's Lead", target.project_id, exc_info=True
            )
            return _error(NOT_DELIVERED_YET)
        if status == "refused":
            return _error(NO_LIVE_LEAD)
        if status == "retry":
            return _error(NOT_DELIVERED_YET)
        # Queued: saved, and the Lead's session takes it once it runs.
        return _ok(
            {"object": "project.lead_message", "project_id": target.project_id, "status": status}
        )

    async def _deliver(
        self, request: Request | None, target: _Target, delivery: _Delivery
    ) -> Literal["delivering", "queued", "retry", "refused"]:
        """Save the turn on the lead's session and start it, as other automatic turns are.

        The plane answers ``None`` both when it held a saved turn for the session's
        host to wake and when nothing was saved, so the saved input tells them apart.
        """
        from omnigent.planes.api import TurnDeliveryRequest
        from omnigent.server.startup_inputs import factory_input_saved

        plane = getattr(request.app.state, "turn_delivery", None) if request is not None else None
        if plane is None:
            return "refused"
        delivered = await plane.deliver(
            target.session_id,
            TurnDeliveryRequest(
                workspace_id=current_workspace_id(),
                project_id=target.project_id,
                user_id=delivery.user_id,
                stable_id=delivery.stable_id,
                text=delivery.text,
                automatic=AUTOMATIC_KIND,
                label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
            ),
        )
        if delivered is None:
            store = self._factory.conversation_store
            saved = store is not None and await asyncio.to_thread(
                factory_input_saved, store, target.session_id, delivery.stable_id
            )
            return "queued" if saved else "retry"
        if delivered is False:
            return "refused"
        return "queued" if delivered == "saved" else "delivering"

    # ── Checks ─────────────────────────────────────────────────────────────

    def _require_live_lead(
        self, conversation: Conversation, actor: dict[str, str] | None, message: str
    ) -> Project:
        """The project *conversation* leads: its live Lead or router session, uncapped."""
        factory = self._factory
        project = (
            factory.project(conversation.project_id, refresh_gate=False)
            if conversation.project_id
            else None
        )
        current = factory.session_conversation(conversation.id)
        if (
            project is None
            or current is None
            or current.project_id != project.id
            or current.archived
            or _capped(actor)
            or _LEVEL_CAP_LABEL in (current.labels or {})
            or not factory.project_active(project)
        ):
            raise _refused(message)
        factory.require_coordination(current.id, "Working with another project's lead")
        identity_id = factory.session_identity(current.id, project.id)
        if identity_id is None or identity_id not in {
            LEAD_IDENTITY_UUID,
            router_identity(factory, project),
        }:
            raise _refused(message)
        role = factory.identities.get_identity(project.id, identity_id)
        live = factory.live_identity_session(project, role, read_only=True) if role else None
        if live is None or live.id != current.id:
            raise _refused(message)
        return project

    def _lead_session(self, project: Project) -> Conversation:
        """*project*'s live Lead session, where reports and messages for it go."""
        factory = self._factory
        role = factory.identities.get_identity(project.id, LEAD_IDENTITY_UUID)
        live = factory.live_identity_session(project, role, read_only=True) if role else None
        if live is None:
            raise OmnigentError(NO_LIVE_LEAD, code=ErrorCode.CONFLICT)
        return live

    # ── Tools ──────────────────────────────────────────────────────────────

    def _list_agents(
        self, conversation: Conversation, actor: dict[str, str] | None
    ) -> dict[str, Any]:
        factory = self._factory
        own = self._require_live_lead(conversation, actor, NOT_A_PROJECT_LEAD)
        if agent_block(own.config) is not None:
            raise _refused(f"{AGENT_LIST_FOR_LEAD_TOOL_NAME} is for a project's Lead")
        from omnigent.server.omni_agents import OmniAgent

        # The owner's own agents, then the ones others share with them.
        agents: list[tuple[OmniAgent, int | None]] = [
            (agent, None) for agent in self._agent_service().list(own.user_id)
        ]
        after = None
        for _ in range(_SHARED_PAGES):
            page, cursor = factory.shared_projects_page(own.user_id, after=after)
            for project, level in page:
                agent = OmniAgent.from_project(project)
                if agent is not None and agent.deleted is None:
                    agents.append((agent, level))
            if cursor is None or cursor == after:
                break
            after = cursor
        rows = []
        for agent, shared_level in agents:
            readers = factory_settings(agent.project.config).get("board_readers") or []
            level = (
                shared_level
                if shared_level is not None
                else factory.project_level(agent.project, own.user_id) or 0
            )
            rows.append(
                {
                    "id": agent.id,
                    "name": agent.project.name,
                    "description": agent.description,
                    "shared": shared_level is not None,
                    "can_file": own.id in readers and level >= LEVEL_EDIT,
                }
            )
        return {"object": "list", "data": rows}

    def _report(
        self, conversation: Conversation, actor: dict[str, str] | None, report: LeadReport
    ) -> tuple[_Target, _Delivery]:
        factory = self._factory
        own = self._require_live_lead(conversation, actor, NOT_AN_AGENT_LEAD)
        if agent_block(own.config) is None:
            raise _refused(NOT_AN_AGENT_LEAD)
        ticket = factory.tickets.get_ticket(own.id, report.ticket_id)
        if ticket is None:
            raise OmnigentError("Ticket not found", code=ErrorCode.NOT_FOUND)
        family = factory.tickets.get_family(own.id, ticket.id)
        parent = family.parent if family is not None else None
        if parent is None or parent.project_id == own.id:
            raise OmnigentError(NO_REQUESTER, code=ErrorCode.NOT_FOUND)
        requester = factory.project(parent.project_id, refresh_gate=False)
        # Only while the requester may still file here, so a revoke stops its reports.
        if (
            requester is None
            or not factory.project_active(requester)
            or requester.id not in (factory_settings(own.config).get("board_readers") or [])
            or (factory.project_level(own, requester.user_id) or 0) < LEVEL_EDIT
        ):
            raise OmnigentError(NO_REQUESTER, code=ErrorCode.NOT_FOUND)
        stage = project_stages(factory_settings(own.config)).get(ticket.stage_id)
        finished = bool(stage is not None and stage.is_complete)
        status = "finished" if finished else "in progress"
        if finished and stage is not None and stage.outcome:
            status = f"finished ({stage.outcome})"
        person = needs_human(ticket.labels) is not None
        lines = [
            f"[Progress report from agent {own.id}, not from your project] Its ticket "
            f"{ticket.id}, placed under your ticket {parent.ticket_id}, is {status}."
        ]
        if person:
            lines.append("It's waiting on a person.")
        lines.append(
            f"Move your ticket {parent.ticket_id} to match, and read the agent's work with "
            "ticket_children if you need more."
        )
        # The agent's own words, its stage's name included, stay fenced as untrusted.
        stage_name = stage.name if stage is not None else ticket.stage_id
        written = f"Stage: {stage_name}" + (f"\n{report.note}" if report.note.strip() else "")
        lines.append(fenced_data("AGENT_REPORT", f"From agent {own.id}", written))
        text = "\n\n".join(lines)
        session = self._lead_session(requester)
        return (
            _Target(session.id, requester.id),
            _Delivery(
                text=text,
                # The report is the requester's own update: its owner authors it.
                user_id=requester.user_id,
                stable_id=_stable_id(
                    "report", own.id, ticket.id, ticket.stage_id, str(person), report.note
                ),
            ),
        )

    def _message(
        self, conversation: Conversation, actor: dict[str, str] | None, message: LeadMessage
    ) -> tuple[_Target, _Delivery]:
        factory = self._factory
        # Re-read the session: a cached tool conversation may predate an archive or cap.
        current = factory.session_conversation(conversation.id)
        scope = front_lead_scope(factory, current) if current is not None else None
        omni = (
            factory.project(conversation.project_id, refresh_gate=False)
            if conversation.project_id
            else None
        )
        block = agent_block(omni.config) if omni is not None else None
        if (
            _capped(actor)
            or current is None
            or current.archived
            or current.project_id != conversation.project_id
            or _LEVEL_CAP_LABEL in (current.labels or {})
            or omni is None
            or not factory.project_active(omni)
            or block is None
            or block.get("builtin") != "omni"
            or (factory.authenticated and (scope is None or scope.person is None))
        ):
            raise _refused(NOT_OMNIS_CHAT)
        person = scope.person if scope is not None else omni.user_id
        target = factory.project(message.project_id, refresh_gate=False)
        if (
            target is None
            or target.id == omni.id
            or agent_block(target.config) is not None
            or not factory_settings(target.config).get("enabled")
            or not factory.project_active(target)
            or (factory.project_level(target, person) or 0) < LEVEL_EDIT
        ):
            raise OmnigentError(PROJECT_NOT_FOUND, code=ErrorCode.NOT_FOUND)
        session = self._lead_session(target)
        text = (
            f"[Message from Omni for {person or 'the project owner'}] They asked Omni to "
            "pass this on to you, the project's Lead. Omni is a requester here; you decide "
            "and do the work on this board.\n\n" + defuse_tags(message.message, WRAPPER_TAGS)
        )
        return (
            _Target(session.id, target.id),
            _Delivery(
                text=text,
                user_id=person,
                # Retries of one send land once; the same words sent again later don't.
                stable_id=_stable_id(
                    "message",
                    conversation.id,
                    target.id,
                    str(int(time.time()) // _MESSAGE_DEDUPE_SECONDS),
                    message.message,
                ),
            ),
        )


@dataclass(frozen=True)
class _Target:
    session_id: str
    project_id: str


@dataclass(frozen=True)
class _Delivery:
    text: str
    user_id: str | None
    stable_id: str
