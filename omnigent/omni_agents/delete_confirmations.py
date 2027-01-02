"""Non-blocking confirmations for an Omni Agent's destructive deletes.

``sys_goal_delete`` and ``sys_skill_delete`` never delete in a person's chat or task. They
record a :attr:`~.models.NeedsYouItemKind.DELETE_CONFIRMATION` item for the person and
return at once with ``status: "pending_user_confirmation"``, so the agent's turn goes on
with the rest of the work instead of waiting on a prompt. The person approves or keeps it
from Needs you or from the chat card; only :meth:`DeleteConfirmations.decide`, called in
person, deletes anything.

A skill deletion is also held as a skill save (:func:`~.skills.ask_person`), which stays
the source of truth: its answer, from either card or from the reconciliation that follows
an Undo, settles the Needs you item, whose id is the save's.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.models import (
    NeedsYouFeed,
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
)
from omnigent.util.uuid import nonsecret_uuid4_hex, parse_uuid

if TYPE_CHECKING:
    from omnigent.omni_agents.goal_routes import GoalAccessResolver
    from omnigent.omni_agents.goals import GoalStore
    from omnigent.omni_agents.memory import DocStore

_logger = logging.getLogger(__name__)

#: The ``status`` a delete tool returns while the person hasn't answered.
PENDING_USER_CONFIRMATION = "pending_user_confirmation"
#: The chat card a pending goal deletion renders from the tool result.
CONFIRMATION_CARD_TYPE = "omni_delete_confirmation"
#: What the agent is told to do after asking, so the rest of its turn isn't held up.
KEEP_WORKING = (
    "Nothing is deleted yet and nothing waits on it: finish the rest of the request now. "
    "The person approves or keeps it from Needs you or the card in this chat."
)

_PAGE = 100
#: Most pages of a person's Needs you one scan for open confirmations reads.
_MAX_SCAN_PAGES = 10


class DeleteTarget(StrEnum):
    GOAL = "goal"
    SKILL = "skill"


class DeleteDecision(StrEnum):
    APPROVE = "approve"
    DENY = "deny"


class DeleteOutcome(StrEnum):
    PENDING = "pending"
    DELETED = "deleted"
    KEPT = "kept"
    #: Settled without the person's answer, e.g. the goal or skill is already gone.
    WITHDRAWN = "withdrawn"


#: A held skill save's answer, as the confirmation's outcome.
_SKILL_ANSWER_OUTCOMES: Mapping[str, DeleteOutcome] = {
    "deleted": DeleteOutcome.DELETED,
    "discarded": DeleteOutcome.KEPT,
    "undone": DeleteOutcome.WITHDRAWN,
    "saved": DeleteOutcome.WITHDRAWN,
}

_CHOICES = (
    {"id": DeleteDecision.APPROVE.value, "label": "Delete"},
    {"id": DeleteDecision.DENY.value, "label": "Keep it"},
)


class ConfirmationStore(Protocol):
    """The Needs you reads and writes confirmations need."""

    def create_or_update_needs_you_item(self, item: NeedsYouItem) -> NeedsYouItem: ...

    def get_needs_you_item(self, item_id: str) -> NeedsYouItem | None: ...

    def answer_needs_you_item(self, item_id: str, answer: Any) -> NeedsYouItem | None: ...

    def list_needs_you_feed(
        self,
        owner_user_id: str,
        *,
        status: NeedsYouStatus = NeedsYouStatus.OPEN,
        limit: int = 100,
        cursor: str | None = None,
    ) -> NeedsYouFeed: ...


@dataclass(frozen=True)
class DeleteConfirmation:
    """One pending or settled deletion the person was asked to confirm."""

    id: str
    owner_user_id: str
    target: DeleteTarget
    target_id: str
    name: str
    outcome: DeleteOutcome
    created_at: int
    agent_id: str | None = None
    session_id: str | None = None

    def view(self) -> dict[str, Any]:
        """The JSON shape routes and cards read."""
        return {
            "id": self.id,
            "target": self.target.value,
            "target_id": self.target_id,
            "name": self.name,
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "status": self.outcome.value,
            "created_at": self.created_at,
        }


def confirmation_from_item(item: NeedsYouItem) -> DeleteConfirmation | None:
    """*item* as a confirmation; ``None`` for any other Needs you item."""
    if item.item_kind is not NeedsYouItemKind.DELETE_CONFIRMATION:
        return None
    options = item.options if isinstance(item.options, Mapping) else {}
    try:
        target = DeleteTarget(options.get("target"))
    except ValueError:
        return None
    target_id, name = options.get("target_id"), options.get("name")
    if not isinstance(target_id, str) or not isinstance(name, str):
        return None
    outcome = DeleteOutcome.PENDING
    if item.status is not NeedsYouStatus.OPEN:
        answer = item.answer if isinstance(item.answer, Mapping) else {}
        try:
            outcome = DeleteOutcome(answer.get("outcome"))
        except ValueError:
            outcome = DeleteOutcome.WITHDRAWN
        if outcome is DeleteOutcome.PENDING:
            outcome = DeleteOutcome.WITHDRAWN
    return DeleteConfirmation(
        id=item.id,
        owner_user_id=item.owner_user_id,
        target=target,
        target_id=target_id,
        name=name,
        outcome=outcome,
        created_at=item.created_at,
        agent_id=item.agent_id,
        session_id=item.session_id,
    )


def _open_confirmations(store: ConfirmationStore, owner: str) -> list[DeleteConfirmation]:
    found: list[DeleteConfirmation] = []
    cursor: str | None = None
    for _ in range(_MAX_SCAN_PAGES):
        feed = store.list_needs_you_feed(owner, limit=_PAGE, cursor=cursor)
        found.extend(
            confirmation
            for item in feed.items
            if (confirmation := confirmation_from_item(item)) is not None
        )
        cursor = feed.next_cursor
        if cursor is None:
            break
    return found


def _copy(target: DeleteTarget, name: str) -> tuple[str, str]:
    if target is DeleteTarget.GOAL:
        return (
            f"Delete the goal “{name}”?",
            "Your agent asked to delete this goal. Its tasks, projects and automations are "
            "kept and only unlinked from it.",
        )
    return (
        f"Delete the skill “{name}” for everyone?",
        "Your agent asked to delete this skill for everyone who uses the agent. A deleted "
        "skill has no history to restore it from.",
    )


def request_delete_confirmation(
    store: ConfirmationStore,
    *,
    owner: str,
    target: DeleteTarget,
    target_id: str,
    name: str,
    agent_id: str | None,
    session_id: str | None,
    item_id: str | None = None,
    now: Callable[[], float] = time.time,
) -> DeleteConfirmation:
    """Ask *owner* to confirm deleting *target_id*; an open ask for it is reused.

    :param item_id: The item's id, e.g. a held skill save's, so its answer finds the item.
    """
    for existing in _open_confirmations(store, owner):
        if existing.target is target and existing.target_id == target_id:
            return existing
    title, body = _copy(target, name)
    created = int(now())
    session = parse_uuid(session_id) if session_id else None
    item = NeedsYouItem(
        id=item_id or nonsecret_uuid4_hex(),
        owner_user_id=owner,
        item_kind=NeedsYouItemKind.DELETE_CONFIRMATION,
        status=NeedsYouStatus.OPEN,
        title=title,
        body=body,
        created_at=created,
        updated_at=created,
        agent_id=agent_id,
        session_id=session,
        requester_session_id=session,
        prompt_ref=target_id,
        options={
            "target": target.value,
            "target_id": target_id,
            "name": name,
            "choices": [dict(choice) for choice in _CHOICES],
        },
    )
    saved = confirmation_from_item(store.create_or_update_needs_you_item(item))
    assert saved is not None
    return saved


def confirmation_card(confirmation: DeleteConfirmation) -> dict[str, Any]:
    return {
        "type": CONFIRMATION_CARD_TYPE,
        "confirmation": confirmation.id,
        "target": confirmation.target.value,
        "name": confirmation.name,
    }


def pending_result(
    *,
    confirmation_id: str,
    target: DeleteTarget,
    target_id: str,
    name: str,
    card: Mapping[str, Any],
    reply: str,
) -> dict[str, Any]:
    """What a delete tool returns: the ask is recorded and nothing waits on it."""
    return {
        "status": PENDING_USER_CONFIRMATION,
        "confirmation_id": confirmation_id,
        "target": target.value,
        "target_id": target_id,
        "name": name,
        "deleted": False,
        "blocking": False,
        "card": dict(card),
        "reply": reply,
        "next_step": KEEP_WORKING,
    }


# ── Carrying out an answer ─────────────────────────────────────────────────


class GoalDeletes(Protocol):
    def exists(self, goal_id: str) -> bool: ...

    def existing(self, goal_ids: Collection[str]) -> set[str]:
        """The subset of *goal_ids* that still exist, read in one query."""
        ...

    def delete(self, user_id: str | None, goal_id: str) -> None:
        """Delete as *user_id*, checking their rights now.

        :raises OmnigentError: ``NOT_FOUND`` when the goal is gone, ``FORBIDDEN`` without rights.
        """
        ...


class SkillDeletes(Protocol):
    def answers(self, saves: Collection[tuple[str, str]]) -> dict[tuple[str, str], str | None]:
        """:meth:`answer` for each ``(agent_id, save_id)``, read in bulk."""
        ...

    def answer(self, agent_id: str, save_id: str) -> str | None:
        """The held save's answer, or ``None`` while it waits; ``"undone"`` when it's gone."""
        ...

    def decide(self, user_id: str | None, agent_id: str, save_id: str, *, approve: bool) -> str:
        """Answer the held save as *user_id*; its new status."""
        ...


class StoreGoalDeletes:
    """Deletes goals through :class:`~.goals.GoalStore`, with the person's current rights."""

    def __init__(self, goal_store: GoalStore, resolver: GoalAccessResolver | None) -> None:
        self._goals = goal_store
        self._resolver = resolver

    def exists(self, goal_id: str) -> bool:
        return self._goals.get_goal(goal_id, include_counts=False) is not None

    def existing(self, goal_ids: Collection[str]) -> set[str]:
        return set(self._goals.get_goals_by_ids(list(goal_ids)))

    def delete(self, user_id: str | None, goal_id: str) -> None:
        from omnigent.omni_agents.goal_models import require_goal_write_access

        goal = self._goals.get_goal(goal_id, include_counts=False)
        if goal is None:
            raise OmnigentError("Goal not found", code=ErrorCode.NOT_FOUND)
        if goal.agent_id is None or self._resolver is not None:
            access = (
                self._resolver.resolve_agent(user_id, goal.agent_id)
                if goal.agent_id is not None and self._resolver is not None
                else None
            )
            require_goal_write_access(goal, user_id=user_id, agent_access=access)
        self._goals.delete_goal(goal_id, expected_agent_id=goal.agent_id)


class DocSkillDeletes:
    """Answers held skill deletions through :func:`~.skills.decide_save`."""

    def __init__(self, docs: DocStore, level: Callable[[str, str | None], int | None]) -> None:
        self._docs = docs
        self._level = level

    def answer(self, agent_id: str, save_id: str) -> str | None:
        from omnigent.omni_agents.skills import read_save

        pending = read_save(self._docs, agent_id, save_id)
        return "undone" if pending is None else pending.answered

    def answers(self, saves: Collection[tuple[str, str]]) -> dict[tuple[str, str], str | None]:
        from omnigent.omni_agents.skills import read_saves

        by_agent: dict[str, set[str]] = {}
        for agent_id, save_id in saves:
            by_agent.setdefault(agent_id, set()).add(save_id)
        found: dict[tuple[str, str], str | None] = {}
        for agent_id, save_ids in by_agent.items():
            held = read_saves(self._docs, agent_id, save_ids)
            for save_id in save_ids:
                pending = held.get(save_id)
                found[(agent_id, save_id)] = "undone" if pending is None else pending.answered
        return found

    def decide(self, user_id: str | None, agent_id: str, save_id: str, *, approve: bool) -> str:
        from omnigent.omni_agents.skills import decide_save

        status, _skill = decide_save(
            self._docs,
            agent_id,
            save_id,
            person=user_id,
            choice="everyone" if approve else "discard",
            level=self._level(agent_id, user_id),
        )
        return status


class DeleteConfirmations:
    """Reads, reconciles and answers a person's delete confirmations."""

    def __init__(
        self,
        store: ConfirmationStore,
        *,
        goals: GoalDeletes | None = None,
        skills: SkillDeletes | None = None,
    ) -> None:
        self._store = store
        self._goals = goals
        self._skills = skills

    def list_open(self, owner: str) -> list[DeleteConfirmation]:
        """*owner*'s confirmations still waiting, newest first, after reconciling each."""
        open_items = [
            item
            for item in _open_confirmations(self._store, owner)
            if item.outcome is DeleteOutcome.PENDING
        ]
        goal_ids, saves = self._reconcile_lookups(open_items)
        settled = (self._reconcile(item, goal_ids, saves) for item in open_items)
        return [item for item in settled if item.outcome is DeleteOutcome.PENDING]

    def get(self, owner: str, confirmation_id: str) -> DeleteConfirmation:
        """*owner*'s confirmation; any other's answers the same 404 as a missing one."""
        return self._reconcile(self._owned(owner, confirmation_id))

    def decide(
        self, owner: str, user_id: str | None, confirmation_id: str, decision: DeleteDecision
    ) -> DeleteConfirmation:
        """Carry out *owner*'s answer; answering a settled confirmation changes nothing."""
        confirmation = self.get(owner, confirmation_id)
        if confirmation.outcome is not DeleteOutcome.PENDING:
            return confirmation
        approve = decision is DeleteDecision.APPROVE
        if confirmation.target is DeleteTarget.GOAL:
            outcome = DeleteOutcome.KEPT
            if approve:
                goals = self._require(self._goals)
                try:
                    goals.delete(user_id, confirmation.target_id)
                    outcome = DeleteOutcome.DELETED
                except OmnigentError as error:
                    if error.code != ErrorCode.NOT_FOUND:
                        raise
                    outcome = DeleteOutcome.WITHDRAWN
            return self._settle(confirmation, outcome, decision)
        skills = self._require(self._skills)
        agent_id = confirmation.agent_id or ""
        try:
            status = skills.decide(user_id, agent_id, confirmation.target_id, approve=approve)
        except OmnigentError as error:
            if error.code != ErrorCode.NOT_FOUND:
                raise
            # Answered or reconciled meanwhile: settle from the save's own answer.
            status = skills.answer(agent_id, confirmation.target_id) or "undone"
        return self._settle(
            confirmation, _SKILL_ANSWER_OUTCOMES.get(status, DeleteOutcome.WITHDRAWN), decision
        )

    def settle_skill_save(self, agent_id: str, save_id: str, person: str, answer: str) -> None:
        """Settle the Needs you copy of a held skill deletion once the save is answered."""
        item = self._store.get_needs_you_item(save_id)
        confirmation = confirmation_from_item(item) if item is not None else None
        if (
            confirmation is None
            or confirmation.target is not DeleteTarget.SKILL
            or confirmation.owner_user_id != person
            or confirmation.agent_id != agent_id
        ):
            return
        self._settle(confirmation, _SKILL_ANSWER_OUTCOMES.get(answer, DeleteOutcome.WITHDRAWN))

    def _owned(self, owner: str, confirmation_id: str) -> DeleteConfirmation:
        item_id = parse_uuid(confirmation_id)
        item = self._store.get_needs_you_item(item_id) if item_id is not None else None
        confirmation = confirmation_from_item(item) if item is not None else None
        if confirmation is None or confirmation.owner_user_id != owner:
            raise OmnigentError("Confirmation not found", code=ErrorCode.NOT_FOUND)
        return confirmation

    def _reconcile_lookups(
        self, confirmations: Sequence[DeleteConfirmation]
    ) -> tuple[set[str] | None, dict[tuple[str, str], str | None] | None]:
        """Read every referenced goal and held save at once, for reconciling many rows."""
        goal_ids = {c.target_id for c in confirmations if c.target is DeleteTarget.GOAL}
        saves = {
            (c.agent_id, c.target_id)
            for c in confirmations
            if c.target is DeleteTarget.SKILL and c.agent_id is not None
        }
        try:
            existing = self._goals.existing(goal_ids) if self._goals and goal_ids else None
            answers = self._skills.answers(saves) if self._skills and saves else None
        except OmnigentError:
            _logger.warning("Couldn't reconcile delete confirmations in bulk")
            return None, None
        return existing, answers

    def _reconcile(
        self,
        confirmation: DeleteConfirmation,
        existing_goals: set[str] | None = None,
        skill_answers: dict[tuple[str, str], str | None] | None = None,
    ) -> DeleteConfirmation:
        """Settle a waiting confirmation whose goal or held save was settled elsewhere.

        With the bulk lookups from :meth:`list_open` no storage is read per row; a single
        confirmation (``get``) reads its own goal or save.
        """
        if confirmation.outcome is not DeleteOutcome.PENDING:
            return confirmation
        try:
            if confirmation.target is DeleteTarget.GOAL:
                if existing_goals is not None:
                    gone = confirmation.target_id not in existing_goals
                else:
                    gone = self._goals is not None and not self._goals.exists(
                        confirmation.target_id
                    )
                if gone and (self._goals is not None):
                    return self._settle(confirmation, DeleteOutcome.WITHDRAWN)
            elif self._skills is not None and confirmation.agent_id is not None:
                key = (confirmation.agent_id, confirmation.target_id)
                answer = (
                    skill_answers.get(key)
                    if skill_answers is not None
                    else self._skills.answer(*key)
                )
                if answer is not None:
                    outcome = _SKILL_ANSWER_OUTCOMES.get(answer, DeleteOutcome.WITHDRAWN)
                    return self._settle(confirmation, outcome)
        except OmnigentError:
            _logger.warning("Couldn't reconcile delete confirmation %s", confirmation.id)
        return confirmation

    def _settle(
        self,
        confirmation: DeleteConfirmation,
        outcome: DeleteOutcome,
        decision: DeleteDecision | None = None,
    ) -> DeleteConfirmation:
        answer: dict[str, Any] = {"outcome": outcome.value}
        if decision is not None:
            answer["decision"] = decision.value
        item = self._store.answer_needs_you_item(confirmation.id, answer)
        settled = confirmation_from_item(item) if item is not None else None
        return settled or confirmation

    @staticmethod
    def _require[T](handler: T | None) -> T:
        if handler is None:
            raise OmnigentError(
                "This server can't carry out that deletion", code=ErrorCode.STORAGE_UNAVAILABLE
            )
        return handler


__all__ = [
    "CONFIRMATION_CARD_TYPE",
    "PENDING_USER_CONFIRMATION",
    "ConfirmationStore",
    "DeleteConfirmation",
    "DeleteConfirmations",
    "DeleteDecision",
    "DeleteOutcome",
    "DeleteTarget",
    "DocSkillDeletes",
    "StoreGoalDeletes",
    "confirmation_card",
    "confirmation_from_item",
    "pending_result",
    "request_delete_confirmation",
]
