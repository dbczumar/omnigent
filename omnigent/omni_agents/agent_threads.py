"""Per-person conversation threads and task chats for Omni Agents.

Each person has at most one live thread per agent (a conversation in the agent's
project carrying ``omni_agent_thread = <agent_id>``) and at most one live chat
per ``(agent_id, ticket_id)`` pair (carrying ``omni_agent_task_chat = <ticket_id>``).
Concurrent claims converge deterministically on the oldest live conversation and
archive any duplicate.
"""

from __future__ import annotations

import datetime
import math
from typing import TYPE_CHECKING, Any

from omnigent.entities import Conversation
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.agent_service import TASK_CHAT_LABEL_KEY, THREAD_LABEL_KEY
from omnigent.server.routes._auth_helpers import get_session_owner_id

if TYPE_CHECKING:
    from omnigent.stores.agent_store import AgentStore
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.permission_store import PermissionStore

__all__ = ["OmniAgentThreads"]

_THREAD_SCAN_PAGE = 200
_THREAD_SCAN_MAX_PAGES = 10
_MICROS_PER_USD = 1_000_000


def _finite_non_negative_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval) or fval < 0:
        return None
    return fval


def _extract_session_cost_micros(usage: Any) -> tuple[int, bool]:
    """Return ``(micro_usd, is_unpriced)`` from a conversation's ``session_usage`` blob."""
    if not isinstance(usage, dict) or not usage:
        return 0, False
    total = _finite_non_negative_float(usage.get("total_cost_usd"))
    if total is not None:
        return round(total * _MICROS_PER_USD), False

    by_model = usage.get("by_model")
    if isinstance(by_model, dict):
        summed = 0.0
        saw_priced = False
        for bucket in by_model.values():
            if not isinstance(bucket, dict):
                continue
            cost = _finite_non_negative_float(
                bucket.get("total_cost_usd")
                if "total_cost_usd" in bucket
                else bucket.get("cost_usd")
            )
            if cost is not None:
                summed += cost
                saw_priced = True
        if saw_priced:
            return round(summed * _MICROS_PER_USD), False

    has_tokens = any(
        (_finite_non_negative_float(usage.get(k)) or 0.0) > 0
        for k in ("input_tokens", "output_tokens", "total_tokens")
    )
    return 0, has_tokens


class OmniAgentThreads:
    """Resolve, claim, and archive per-person threads and task chats for an agent."""

    def __init__(
        self,
        conversation_store: ConversationStore,
        permission_store: PermissionStore | None = None,
        agent_store: AgentStore | None = None,
    ) -> None:
        self._conversations = conversation_store
        self._permissions = permission_store
        self._agents = agent_store

    def _project_live_conversations(
        self,
        *,
        agent_id: str,
        user_id: str | None,
    ) -> list[Conversation]:
        results: list[Conversation] = []
        cursor: str | None = None
        for _ in range(_THREAD_SCAN_MAX_PAGES):
            ids = self._conversations.list_project_conversation_ids_page(
                agent_id, after=cursor, limit=_THREAD_SCAN_PAGE
            )
            if not ids:
                break
            by_id = self._conversations.get_conversations(ids)
            for cid in ids:
                conv = by_id.get(cid)
                if conv is None or conv.archived:
                    continue
                if user_id is not None and self._permissions is not None:
                    owner = get_session_owner_id(conv.id, self._permissions)
                    if owner != user_id:
                        continue
                results.append(conv)
            if len(ids) < _THREAD_SCAN_PAGE:
                break
            cursor = ids[-1]
        results.sort(key=lambda conv: (conv.created_at, conv.id))
        return results

    def _find_labeled(
        self,
        *,
        agent_id: str,
        user_id: str | None,
        label_key: str,
        label_value: str,
    ) -> list[Conversation]:
        return [
            conv
            for conv in self._project_live_conversations(agent_id=agent_id, user_id=user_id)
            if conv.labels.get(label_key) == label_value
        ]

    def _dedupe_oldest(self, matches: list[Conversation]) -> Conversation | None:
        if not matches:
            return None
        winner = matches[0]
        for duplicate in matches[1:]:
            self._conversations.update_conversation(duplicate.id, archived=True)
        return winner

    def _require_owned_agent_conversation(
        self,
        *,
        agent_id: str,
        user_id: str | None,
        conversation_id: str,
    ) -> Conversation:
        conv = self._conversations.get_conversation(conversation_id)
        if conv is None or conv.archived or conv.project_id != agent_id:
            raise OmnigentError("Conversation not found", code=ErrorCode.NOT_FOUND)
        if user_id is not None and self._permissions is not None:
            owner = get_session_owner_id(conv.id, self._permissions)
            if owner != user_id:
                raise OmnigentError("Conversation not found", code=ErrorCode.NOT_FOUND)
        return conv

    def _unlabeled_thread_candidates(
        self,
        *,
        agent_id: str,
        user_id: str | None,
    ) -> list[Conversation]:
        return [
            conv
            for conv in self._project_live_conversations(agent_id=agent_id, user_id=user_id)
            if TASK_CHAT_LABEL_KEY not in conv.labels
        ]

    def _is_hollow_unbound_thread(self, conv: Conversation) -> bool:
        """True for empty, never-bound conversations left over from pre-created threads."""
        if conv.host_id is not None or conv.runner_id is not None or conv.workspace is not None:
            return False
        return len(self._conversations.list_items(conv.id, limit=1).data) == 0

    def get_thread(self, agent_id: str, user_id: str | None, *, peek: bool = False) -> str | None:
        """Return the caller's live thread id for *agent_id*, or ``None``.

        If no conversation carries ``omni_agent_thread``, falls back to the
        oldest live non-task-chat conversation in *agent_id* (labeling it when
        ``peek`` is ``False``) so manually started agent conversations are never
        lost on reselect. Empty conversations with no bound host/runner/workspace
        are treated as hollow leftovers and skipped (archived when ``peek`` is
        ``False``) so callers rebind to a live host-backed session.
        """
        matches = self._find_labeled(
            agent_id=agent_id,
            user_id=user_id,
            label_key=THREAD_LABEL_KEY,
            label_value=agent_id,
        )
        live_matches: list[Conversation] = []
        for conv in matches:
            if self._is_hollow_unbound_thread(conv):
                if not peek:
                    self._conversations.update_conversation(conv.id, archived=True)
                continue
            live_matches.append(conv)
        if live_matches:
            if peek:
                return live_matches[0].id
            winner = self._dedupe_oldest(live_matches)
            return winner.id if winner is not None else None

        candidates = [
            conv
            for conv in self._unlabeled_thread_candidates(agent_id=agent_id, user_id=user_id)
            if not self._is_hollow_unbound_thread(conv)
        ]
        if not candidates:
            return None
        chosen = candidates[0]
        if not peek:
            self._conversations.set_labels(chosen.id, {THREAD_LABEL_KEY: agent_id})
        return chosen.id

    def claim_thread(
        self,
        agent_id: str,
        user_id: str | None,
        conversation_id: str,
    ) -> tuple[str, bool]:
        """Claim *conversation_id* as the caller's thread for *agent_id*.

        Returns ``(winning_conversation_id, claimed_by_this_call)``. If another
        live thread already exists for this caller and agent, that thread wins
        and *conversation_id* is archived.
        """
        self._require_owned_agent_conversation(
            agent_id=agent_id,
            user_id=user_id,
            conversation_id=conversation_id,
        )

        labeled = self._find_labeled(
            agent_id=agent_id,
            user_id=user_id,
            label_key=THREAD_LABEL_KEY,
            label_value=agent_id,
        )
        winner = self._dedupe_oldest(labeled)
        if winner is not None and winner.id != conversation_id:
            self._conversations.update_conversation(conversation_id, archived=True)
            return winner.id, False

        self._conversations.set_labels(conversation_id, {THREAD_LABEL_KEY: agent_id})
        return conversation_id, True

    def archive_thread(self, agent_id: str, user_id: str | None) -> None:
        """Archive the caller's live thread for *agent_id* (used by Omni reset)."""
        matches = self._find_labeled(
            agent_id=agent_id,
            user_id=user_id,
            label_key=THREAD_LABEL_KEY,
            label_value=agent_id,
        )
        for conv in matches:
            self._conversations.update_conversation(conv.id, archived=True)

    def get_task_chat(self, agent_id: str, ticket_id: str, user_id: str | None) -> str | None:
        """Return the caller's live task-chat id for *(agent_id, ticket_id)*."""
        matches = self._find_labeled(
            agent_id=agent_id,
            user_id=user_id,
            label_key=TASK_CHAT_LABEL_KEY,
            label_value=ticket_id,
        )
        winner = self._dedupe_oldest(matches)
        return winner.id if winner is not None else None

    def claim_task_chat(
        self,
        agent_id: str,
        ticket_id: str,
        user_id: str | None,
        conversation_id: str,
    ) -> tuple[str, bool]:
        """Claim *conversation_id* as the caller's chat for *ticket_id*."""
        self._require_owned_agent_conversation(
            agent_id=agent_id,
            user_id=user_id,
            conversation_id=conversation_id,
        )

        existing = self.get_task_chat(agent_id, ticket_id, user_id)
        if existing is not None and existing != conversation_id:
            self._conversations.update_conversation(conversation_id, archived=True)
            return existing, False

        self._conversations.set_labels(conversation_id, {TASK_CHAT_LABEL_KEY: ticket_id})
        return conversation_id, True

    def open_task_chat(self, agent_id: str, ticket_id: str, user_id: str | None) -> dict[str, Any]:
        """Open (or return) the caller's chat for *ticket_id* on *agent_id*."""
        existing = self.get_task_chat(agent_id, ticket_id, user_id)
        if existing is not None:
            return {
                "agent_id": agent_id,
                "ticket_id": ticket_id,
                "conversation_id": existing,
                "created": False,
                "launch": None,
            }

        thread_id = self.get_thread(agent_id, user_id)
        if thread_id is None:
            return {
                "agent_id": agent_id,
                "ticket_id": ticket_id,
                "conversation_id": None,
                "created": False,
                "launch": None,
            }

        thread_conv = self._conversations.get_conversation(thread_id)
        launch = (
            {"host_id": thread_conv.host_id, "workspace": thread_conv.workspace}
            if thread_conv is not None
            and isinstance(thread_conv.host_id, str)
            and thread_conv.host_id
            and isinstance(thread_conv.workspace, str)
            and thread_conv.workspace
            else None
        )
        return {
            "agent_id": agent_id,
            "ticket_id": ticket_id,
            "conversation_id": thread_id,
            "created": False,
            "launch": launch,
        }

    def count_agent_sessions(self, agent_id: str, user_id: str | None) -> int:
        """Count non-archived sessions belonging to *agent_id* for deletion preview."""
        return len(self._project_live_conversations(agent_id=agent_id, user_id=user_id))

    def monthly_spend(
        self,
        agent_id: str,
        *,
        limit_micros: int | None,
        now: datetime.datetime | None = None,
    ) -> dict[str, Any]:
        """Compute this UTC month's spend for *agent_id* from its project sessions.

        Archived sessions updated or created during the current UTC month still count
        toward the monthly total so archiving a chat cannot bypass a spend cap.
        """
        resolved_now = (
            now.astimezone(datetime.UTC)
            if now is not None
            else datetime.datetime.now(datetime.UTC)
        )
        month = resolved_now.strftime("%Y-%m")
        month_start_ts = datetime.datetime(
            resolved_now.year, resolved_now.month, 1, tzinfo=datetime.UTC
        ).timestamp()

        by_task: dict[str, int] = {}
        coordination_micros = 0
        approximation_reasons: list[str] = []
        saw_unpriced = False
        truncated = False
        cursor: str | None = None

        for page_index in range(_THREAD_SCAN_MAX_PAGES):
            ids = self._conversations.list_project_conversation_ids_page(
                agent_id, after=cursor, limit=_THREAD_SCAN_PAGE
            )
            if not ids:
                break
            by_id = self._conversations.get_conversations(ids)
            for cid in ids:
                conv = by_id.get(cid)
                if conv is None:
                    continue
                activity_ts = max(conv.updated_at or 0, conv.created_at or 0)
                if activity_ts < month_start_ts:
                    continue
                micros, is_unpriced = _extract_session_cost_micros(conv.session_usage)
                if is_unpriced:
                    saw_unpriced = True
                task_id = (
                    conv.labels.get(TASK_CHAT_LABEL_KEY) if isinstance(conv.labels, dict) else None
                )
                if isinstance(task_id, str) and task_id:
                    by_task[task_id] = by_task.get(task_id, 0) + micros
                else:
                    coordination_micros += micros
            if len(ids) < _THREAD_SCAN_PAGE:
                break
            if page_index == _THREAD_SCAN_MAX_PAGES - 1:
                truncated = True
            cursor = ids[-1]

        if saw_unpriced:
            approximation_reasons.append("unpriced_sessions")
        if truncated:
            approximation_reasons.append("truncated_session_scan")

        spent_micros = coordination_micros + sum(by_task.values())
        remaining_micros = None if limit_micros is None else max(0, limit_micros - spent_micros)
        over_limit = limit_micros is not None and spent_micros >= limit_micros

        return {
            "object": "omni_agent.spend",
            "agent_id": agent_id,
            "unit": "micro_usd",
            "month": month,
            "tracked": True,
            "spent_micros": spent_micros,
            "approximation_reasons": approximation_reasons,
            "limit_micros": limit_micros,
            "remaining_micros": remaining_micros,
            "over_limit": over_limit,
            "tasks": {
                "status": "ready",
                "days": resolved_now.day,
                "by_task": by_task,
                "coordination_micros": coordination_micros,
            },
        }
