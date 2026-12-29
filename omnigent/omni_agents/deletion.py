"""Deleting an Omni Agent archives what it owns, so it can be restored for a while.

Nothing is hard-deleted. Deleting an agent:

- archives its live sessions, labeling each so a restore brings back only those;
- pauses its active automations and schedules;
- turns Factory off for its project, which stops its board and takes its tickets off
  the Tasks list; its memory stays in the project, unread until it's restored;
- does the same for the private agents it created that haven't been shared or promoted.

What was archived is kept in the agent's ``omni_agent.deleted`` block, which also hides
the agent from the Agents list and pickers. Omni can't be deleted, only reset.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.project_settings import factory_enabled
from omnigent.omni_agents.activation import ensure_agent_active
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
    :param archive_session: Archives one session through the sessions lifecycle, which
        also stops its runner; ``None`` sets the stored flag only.
    """

    def __init__(
        self,
        service: OmniAgentService,
        conversations: ConversationStore,
        scheduled_tasks: ScheduledTaskStore | None,
        factory: FactoryRuntime | None,
        *,
        archive_session: Callable[[str], None] | None = None,
    ) -> None:
        self._service = service
        self._conversations = conversations
        self._tasks = scheduled_tasks
        self._factory = factory
        self._archive_session = archive_session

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
        """The private agents *agent* made that go with it: not shared, promoted or deleted."""
        return [
            child
            for child in self._service.owned(agent.project.user_id)
            if child.created_by == agent.id
            and not child.promoted
            and child.deleted is None
            and not self._is_shared(child)
        ]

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
        for child in children:
            self._archive(actor_id, child, now=now, extra={"with": agent.id})
        return self._archive(
            actor_id, agent, now=now, extra={"agent_ids": [child.id for child in children]}
        )

    def _archive(
        self, actor_id: str | None, agent: OmniAgent, *, now: int, extra: dict[str, Any]
    ) -> OmniAgent:
        owner_id = agent.project.user_id
        stamp = str(now)
        for conversation_id in self._session_ids(agent, archived=False):
            self._conversations.set_labels(conversation_id, {ARCHIVED_BY_DELETE_LABEL_KEY: stamp})
            self._archive_one(conversation_id)
        paused: list[str] = []
        for task in self._active_tasks(agent):
            assert self._tasks is not None
            self._tasks.update(task.id, state="paused")
            paused.append(task.id)
        board_was_on = factory_enabled(agent.project.config)
        if board_was_on and self._factory is not None:
            updated = self._factory.settings.update(
                agent.id, actor_user_id=owner_id, changes={"enabled": False}
            )
            if updated is not None:
                self._factory.refresh_project_gate(agent.id, updated)
        record = {
            "at": now,
            "by": actor_id,
            "paused_task_ids": paused,
            "board_was_on": board_was_on,
            **extra,
        }
        _logger.info("Deleted Omni Agent %s", agent.id)
        return self._service.set_deleted(owner_id, agent, record)

    def _archive_one(self, conversation_id: str) -> None:
        if self._archive_session is not None:
            try:
                self._archive_session(conversation_id)
                return
            except Exception:
                _logger.warning(
                    "Archiving session %s the usual way failed; setting its flag only",
                    conversation_id,
                    exc_info=True,
                )
        self._conversations.update_conversation(conversation_id, archived=True)

    def restore(self, agent: OmniAgent, *, now: int) -> OmniAgent:
        """Bring back a deleted agent and everything its delete archived."""
        if agent.deleted is None:
            return agent
        if agent.deleted_with is not None:
            raise OmnigentError(
                "This agent was deleted with the agent that made it. Restore that one.",
                code=ErrorCode.INVALID_INPUT,
            )
        if (agent.restore_until or 0) <= now:
            raise OmnigentError(
                "This agent was deleted too long ago to restore", code=ErrorCode.INVALID_INPUT
            )
        owner_id = agent.project.user_id
        for child_id in (agent.deleted or {}).get("agent_ids") or []:
            child = self._service.get(owner_id, child_id, include_deleted=True)
            if child is not None and child.deleted_with == agent.id:
                self._unarchive(child)
        return self._unarchive(agent)

    def _unarchive(self, agent: OmniAgent) -> OmniAgent:
        record = agent.deleted or {}
        owner_id = agent.project.user_id
        for conversation_id in self._session_ids(
            agent, archived=True, label=str(record.get("at"))
        ):
            self._conversations.update_conversation(conversation_id, archived=False)
        for task_id in record.get("paused_task_ids") or []:
            task = self._tasks.get(task_id) if self._tasks is not None else None
            if task is not None and task.project_id == agent.id and task.state == "paused":
                self._tasks.update(task_id, state="active")
        restored = self._service.set_deleted(owner_id, agent, None)
        factory = self._factory
        if record.get("board_was_on") and factory is not None and factory.enabled_for(owner_id):
            ensure_agent_active(factory, agent.id, owner_id)
        _logger.info("Restored Omni Agent %s", agent.id)
        return restored
