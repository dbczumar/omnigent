"""Archiving an Omni Agent sets aside what it owns until it's unarchived or deleted.

Archiving (the ``DELETE`` route, kept for older clients) hard-deletes nothing. It:

- archives its live sessions, labeling each so a restore brings back only those;
- pauses its active automations and schedules;
- turns Factory off for its project, which stops its board and takes its tickets off
  the Tasks list; its memory stays in the project, unread until it's restored;
- does the same for the private agents it created that haven't been shared or promoted.

What was archived is kept in the agent's ``omni_agent.deleted`` block, which also hides
the agent from the Agents list and pickers. Deleting for good (:meth:`AgentDeletion.purge_targets`
and the stores' deletes) removes the same things. Omni can't be archived or deleted, only reset.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.activation import ensure_agent_active
from omnigent.planes.project_records import factory_enabled
from omnigent.server.auth import RESERVED_USER_LOCAL
from omnigent.server.omni_agents import OMNI_BUILTIN, OmniAgent, OmniAgentService

if TYPE_CHECKING:
    from omnigent.entities import ScheduledTask
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.scheduled_task_store import ScheduledTaskStore

_logger = logging.getLogger(__name__)

#: On each session a delete archived: the deletion's ``at``, so restore unarchives only those.
ARCHIVED_BY_DELETE_LABEL_KEY = "omni_agent.deleted_at"
_SCAN_PAGE = 256


@dataclass(frozen=True)
class DeletionPreview:
    """What deleting an agent would archive, for its confirmation."""

    sessions: int
    automations: int
    agents: list[OmniAgent]

    def to_response(self) -> dict[str, Any]:
        return {
            "object": "omni_agent.deletion",
            "sessions": self.sessions,
            "automations": self.automations,
            "agents": [{"id": agent.id, "name": agent.project.name} for agent in self.agents],
        }


class AgentDeletion:
    """Delete and restore agents; blocking, so call it from a worker thread.

    :param factory: The server's Factory runtime, or ``None`` where it's not mounted.

    A delete sets each session's archived flag and lists it in
    :attr:`archived_session_ids`, for the caller to stop its runner through the
    sessions lifecycle.
    """

    def __init__(
        self,
        service: OmniAgentService,
        conversations: ConversationStore,
        scheduled_tasks: ScheduledTaskStore | None,
        factory: FactoryRuntime | None,
    ) -> None:
        self._service = service
        self._conversations = conversations
        self._tasks = scheduled_tasks
        self._factory = factory
        self.archived_session_ids: list[str] = []

    # ── Reads ─────────────────────────────────────────────────────

    def _session_ids(
        self, agent: OmniAgent, *, archived: bool, label: str | None = None
    ) -> list[str]:
        found: list[str] = []
        after: str | None = None
        while True:
            ids = self._conversations.list_project_conversation_ids_page(
                agent.id, after=after, limit=_SCAN_PAGE
            )
            if not ids:
                break
            batch = self._conversations.get_conversations(
                ids, label_keys=(ARCHIVED_BY_DELETE_LABEL_KEY,)
            )
            found.extend(
                conversation.id
                for conversation in batch.values()
                if conversation.archived is archived
                and conversation.project_id == agent.id
                and (
                    label is None or conversation.labels.get(ARCHIVED_BY_DELETE_LABEL_KEY) == label
                )
            )
            if len(ids) < _SCAN_PAGE:
                break
            after = ids[-1]
        return found

    def _active_tasks(self, agent: OmniAgent) -> list[ScheduledTask]:
        if self._tasks is None:
            return []
        owner = agent.project.user_id
        # Single-user mode files projects under "local" but tasks under no owner.
        tasks = self._tasks.list(owner_user_id=None if owner == RESERVED_USER_LOCAL else owner)
        return [task for task in tasks if task.project_id == agent.id and task.state == "active"]

    def _is_shared(self, agent: OmniAgent) -> bool:
        if self._factory is None:
            return False
        return bool(self._factory.project_grants(agent.project, after=None, limit=1).items)

    def _children(self, agent: OmniAgent) -> list[OmniAgent]:
        """The private agents that go with *agent*: those it made, and those they made,
        that aren't shared, promoted or deleted already."""
        owned = self._service.owned(agent.project.user_id)
        going = {agent.id}
        found: list[OmniAgent] = []
        grew = True
        while grew:
            grew = False
            for child in owned:
                if (
                    child.id not in going
                    and child.created_by in going
                    and not child.promoted
                    and child.deleted is None
                    and not self._is_shared(child)
                ):
                    going.add(child.id)
                    found.append(child)
                    grew = True
        return found

    def preview(self, agent: OmniAgent) -> DeletionPreview:
        targets = [agent, *(children := self._children(agent))]
        return DeletionPreview(
            sessions=sum(len(self._session_ids(target, archived=False)) for target in targets),
            automations=sum(len(self._active_tasks(target)) for target in targets),
            agents=children,
        )

    # ── Delete and restore ────────────────────────────────────────

    def delete(self, actor_id: str | None, agent: OmniAgent, *, now: int) -> OmniAgent:
        """Archive *agent* and the private agents it made; returns the deleted agent."""
        if agent.builtin == OMNI_BUILTIN:
            raise OmnigentError(
                "Omni can't be deleted. Reset it instead.", code=ErrorCode.INVALID_INPUT
            )
        children = self._children(agent)
        # Every record is written before anything is archived, so a delete that fails
        # partway leaves agents that are deleted and restorable, never half-live.
        plans = [
            self._mark(actor_id, agent, now=now, extra={"agent_ids": [c.id for c in children]})
        ]
        plans.extend(
            self._mark(actor_id, child, now=now, extra={"with": agent.id}) for child in children
        )
        self._hand_offs(actor_id, [target for target, _tasks in plans], restore=False)
        for target, tasks in plans:
            self._archive(target, tasks, now=now)
        return plans[0][0]

    def _hand_offs(self, actor_id: str | None, agents: list[OmniAgent], *, restore: bool) -> None:
        """Cancel, or on restore bring back, the hand-offs *agents* filed on other boards,
        while their own boards are on. A failure is logged: the delete goes on."""
        factory = self._factory
        boards = {agent.id for agent in agents if "factory" in agent.project.config}
        if factory is None or not boards or not factory.tables_ready():
            return
        from omnigent.factory.sub_tasks import (
            cancel_hand_offs_of_boards,
            restore_hand_offs_of_boards,
        )

        change = restore_hand_offs_of_boards if restore else cancel_hand_offs_of_boards
        try:
            change(factory, actor_id, boards)
        except Exception:
            _logger.warning("Couldn't update the hand-offs of %s", sorted(boards), exc_info=True)

    def _mark(
        self, actor_id: str | None, agent: OmniAgent, *, now: int, extra: dict[str, Any]
    ) -> tuple[OmniAgent, list[ScheduledTask]]:
        """Record *agent* as deleted, naming the automations its delete will pause."""
        tasks = self._active_tasks(agent)
        record = {
            "at": now,
            "by": actor_id,
            "paused_task_ids": [task.id for task in tasks],
            "board_was_on": factory_enabled(agent.project.config),
            **extra,
        }
        return self._service.set_deleted(agent.project.user_id, agent, record), tasks

    def _archive(self, agent: OmniAgent, tasks: list[ScheduledTask], *, now: int) -> None:
        stamp = str(now)
        for conversation_id in self._session_ids(agent, archived=False):
            self._conversations.set_labels(conversation_id, {ARCHIVED_BY_DELETE_LABEL_KEY: stamp})
            self._conversations.update_conversation(conversation_id, archived=True)
            self.archived_session_ids.append(conversation_id)
        for task in tasks:
            assert self._tasks is not None
            self._tasks.update(task.id, state="paused")
        if factory_enabled(agent.project.config) and self._factory is not None:
            updated = self._factory.settings.update(
                agent.id, actor_user_id=agent.project.user_id, changes={"enabled": False}
            )
            if updated is not None:
                self._factory.refresh_project_gate(agent.id, updated)
        _logger.info("Deleted Omni Agent %s", agent.id)

    # ── Delete for good ───────────────────────────────────────────

    def purge_targets(self, agent: OmniAgent) -> list[OmniAgent]:
        """The archived *agent* and the agents archived with it, those it made first."""
        if agent.deleted is None:
            raise OmnigentError("Archive the agent first", code=ErrorCode.INVALID_INPUT)
        if agent.deleted_with is not None:
            raise OmnigentError(
                "This agent was archived with the agent that made it. Delete that one.",
                code=ErrorCode.INVALID_INPUT,
            )
        owner_id = agent.project.user_id
        children = [
            child
            for child_id in agent.deleted.get("agent_ids") or []
            if (child := self._service.get(owner_id, child_id, include_deleted=True)) is not None
            and child.deleted_with == agent.id
        ]
        return [*children, agent]

    def all_session_ids(self, agent: OmniAgent) -> list[str]:
        return [
            *self._session_ids(agent, archived=True),
            *self._session_ids(agent, archived=False),
        ]

    def delete_automations(self, agent: OmniAgent) -> None:
        if self._tasks is None:
            return
        owner = agent.project.user_id
        tasks = self._tasks.list(owner_user_id=None if owner == RESERVED_USER_LOCAL else owner)
        for task in tasks:
            if task.project_id == agent.id:
                self._tasks.delete(task.id)

    def delete_tickets(self, agent: OmniAgent) -> None:
        """Remove the agent's board tickets, which must go before its project can."""
        factory = self._factory
        if factory is None or not factory.tables_ready() or "factory" not in agent.project.config:
            return
        while True:
            batch = factory.tickets.delete_project_ticket_batch(agent.id)
            # A batch that removes nothing would loop forever; the project delete then
            # refuses, so the person can retry.
            if not batch["remaining"] or not batch["deleted"]:
                break
        factory.ticket_activity_hinted(agent.id)

    def restore(self, agent: OmniAgent, actor_id: str | None = None) -> OmniAgent:
        """Bring back a deleted agent and everything its delete archived; the hand-offs
        its delete cancelled come back as far as *actor_id* may edit them."""
        if agent.deleted is None:
            return agent
        if agent.deleted_with is not None:
            raise OmnigentError(
                "This agent was deleted with the agent that made it. Restore that one.",
                code=ErrorCode.INVALID_INPUT,
            )
        owner_id = agent.project.user_id
        restored: list[OmniAgent] = []
        for child_id in (agent.deleted or {}).get("agent_ids") or []:
            child = self._service.get(owner_id, child_id, include_deleted=True)
            if child is not None and child.deleted_with == agent.id:
                restored.append(self._unarchive(child))
        restored.append(self._unarchive(agent))
        if actor_id is not None:
            self._hand_offs(actor_id, restored, restore=True)
        return restored[-1]

    def _unarchive(self, agent: OmniAgent) -> OmniAgent:
        record = agent.deleted or {}
        owner_id = agent.project.user_id
        for conversation_id in self._session_ids(
            agent, archived=True, label=str(record.get("at"))
        ):
            self._conversations.update_conversation(conversation_id, archived=False)
        for task_id in record.get("paused_task_ids") or []:
            task = self._tasks.get(task_id) if self._tasks is not None else None
            if (
                self._tasks is not None
                and task is not None
                and task.project_id == agent.id
                and task.state == "paused"
            ):
                self._tasks.update(task_id, state="active")
        restored = self._service.set_deleted(owner_id, agent, None)
        factory = self._factory
        if record.get("board_was_on") and factory is not None and factory.enabled_for(owner_id):
            ensure_agent_active(factory, agent.id, owner_id)
        _logger.info("Restored Omni Agent %s", agent.id)
        return restored
