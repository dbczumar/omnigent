"""Ask-once flow for recurring categories no goal covers yet.

A newly noticed category starts a read-only investigation immediately, and the
user is asked exactly once, in one line, whether to adopt it as an ongoing Goal.
A category the user declined or dismissed is never asked about again.

The engine depends only on the protocols below, never on the factory package,
so the factory side can supply launchers and goal adopters without an import cycle.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel

from omnigent.db.db_models import current_workspace_id
from omnigent.db.utils import now_epoch
from omnigent.omni_agents.proactive.models import (
    ONE_LINE_ASK_MAX_CHARS,
    CategoryDiscoveryRecord,
    CategoryDiscoveryState,
    normalize_category_key,
)
from omnigent.omni_agents.proactive.store import ProactiveStore

logger = logging.getLogger(__name__)

_ASK_PREFIX = "I noticed recurring "
_ASK_SOURCE_LEAD = " items in "
_ASK_SUFFIX = " and started a read-only look \u2014 want me to adopt this as an ongoing Goal?"
_MIN_NAME_CHARS = 8

# Tools an investigation may call. Each is a read of the workspace or of a source; none
# writes, sends, or changes state. The launcher must enforce this list.
READ_ONLY_TOOL_ALLOWLIST: frozenset[str] = frozenset({"Read", "Glob", "Grep"})

_DECLINED_STATES = frozenset({CategoryDiscoveryState.DECLINED, CategoryDiscoveryState.DISMISSED})
# States in which the user has not yet answered the ask.
_OPEN_STATES = frozenset({CategoryDiscoveryState.INVESTIGATING, CategoryDiscoveryState.PROPOSED})

SuppressedReason = Literal[
    "already_active_goal",
    "previously_declined",
    "already_proposed",
    "already_investigating",
    "already_adopted",
]


class InvestigationLaunch(BaseModel, frozen=True):
    """What a launcher started, and whether it actually enforced read-only access."""

    task_id: str
    read_only_enforced: bool


class ReadOnlyInvestigationLauncher(Protocol):
    """Starts a read-only investigation of a category and reports what it enforced."""

    def launch_read_only_investigation(
        self,
        *,
        agent_id: str,
        category_name: str,
        source: str,
        evidence_refs: tuple[str, ...],
        read_only: Literal[True],
        allowed_tools: frozenset[str],
    ) -> InvestigationLaunch: ...


class GoalAdopter(Protocol):
    """Creates an ongoing Goal for an adopted category and returns its goal id.

    ``idempotency_key`` is the discovery id. A retried adopt with the same key must
    return the Goal it already created, never a second one.
    """

    def create_goal_for_category(
        self,
        *,
        agent_id: str,
        title: str,
        description: str,
        owner_user_id: str | None,
        idempotency_key: str,
    ) -> str: ...


def _fit(text: str, limit: int) -> str:
    """Shorten *text* to at most *limit* characters, ending with an ellipsis when cut."""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "\u2026"


def build_one_line_ask(category_name: str, source: str) -> str:
    """Return the one-line ask for a category, within ``ONE_LINE_ASK_MAX_CHARS``.

    Whitespace in the name and source is collapsed so the ask never spans lines.
    When the text is too long the source is shortened first, then the name, so
    the category itself stays recognizable.
    """
    clean_name = " ".join(category_name.split())
    clean_source = " ".join(source.split()) or "unknown source"
    if not clean_name:
        raise ValueError("category_name must not be blank")
    fixed = len(_ASK_PREFIX) + len(_ASK_SOURCE_LEAD) + len(_ASK_SUFFIX)
    budget = ONE_LINE_ASK_MAX_CHARS - fixed
    if len(clean_name) + len(clean_source) > budget:
        clean_source = _fit(clean_source, max(1, budget // 3))
        clean_name = _fit(clean_name, max(_MIN_NAME_CHARS, budget - len(clean_source)))
    return f"{_ASK_PREFIX}{clean_name}{_ASK_SOURCE_LEAD}{clean_source}{_ASK_SUFFIX}"


class CategoryDiscoveryResult(BaseModel, frozen=True):
    """Outcome of one ``discover`` call.

    ``record`` is None only when an active Goal covers the category and no
    discovery was ever stored for it, because such a category needs no ask.
    """

    record: CategoryDiscoveryRecord | None
    is_new: bool
    investigation_started: bool
    suppressed_reason: SuppressedReason | None = None


class CategoryDiscoveryEngine:
    """Notices recurring categories, investigates them read-only, and records the answer."""

    def __init__(
        self,
        store: ProactiveStore,
        *,
        investigation_launcher: ReadOnlyInvestigationLauncher | None = None,
        goal_adopter: GoalAdopter | None = None,
    ) -> None:
        self._store = store
        self._launcher = investigation_launcher
        self._adopter = goal_adopter

    @property
    def has_investigation_launcher(self) -> bool:
        """Whether a read-only launcher is wired.

        Without one, no category is read or asked about.
        """
        return self._launcher is not None

    def discover(
        self,
        *,
        agent_id: str,
        category_name: str,
        source: str,
        evidence_refs: Sequence[str] = (),
        recurrence_count: int = 1,
        active_goal_titles: Sequence[str] = (),
        owner_user_id: str | None = None,
        now: int | None = None,
    ) -> CategoryDiscoveryResult:
        """Notice *category_name* for *agent_id*, start its investigation, and ask once.

        Covered by an active Goal, declined, dismissed, or already asked: returned
        as suppressed, with no new ask. A record still ``INVESTIGATING`` has not
        been launched yet (a previous launch failed), so it is launched now.
        """
        category_key = normalize_category_key(category_name)
        stored = self._store.get_category_discovery_by_key(agent_id, category_key)
        if category_key in {normalize_category_key(t) for t in active_goal_titles}:
            return _suppressed(stored, "already_active_goal")
        if stored is not None and stored.state in _DECLINED_STATES:
            return _suppressed(stored, "previously_declined")
        if stored is not None and stored.state is not CategoryDiscoveryState.INVESTIGATING:
            return _suppressed(stored, "already_proposed")

        ts = now_epoch() if now is None else now
        if stored is None:
            candidate = CategoryDiscoveryRecord(
                id=uuid4().hex,
                workspace_id=current_workspace_id(),
                agent_id=agent_id,
                owner_user_id=owner_user_id,
                category_key=category_key,
                category_name=category_name,
                source=source,
                evidence_refs=tuple(evidence_refs),
                recurrence_count=recurrence_count,
                state=CategoryDiscoveryState.INVESTIGATING,
                read_only_enforced=True,
                one_line_ask=build_one_line_ask(category_name, source),
                created_at=ts,
            )
            record = self._store.create_category_discovery(candidate)
            if record.id != candidate.id:
                # A concurrent discovery stored this category first.
                return _suppressed(record, "already_proposed")
        else:
            record = stored

        # Fail closed: without a launcher nothing is read, so the user is not asked.
        # The record stays INVESTIGATING and the next discovery with a launcher starts it.
        if self._launcher is None:
            return _not_started(record, is_new=stored is None)

        # Launch before recording the task id, so a failed launch leaves the
        # record INVESTIGATING and the next discovery retries it.
        launch = self._launcher.launch_read_only_investigation(
            agent_id=agent_id,
            category_name=record.category_name,
            source=record.source,
            evidence_refs=record.evidence_refs,
            read_only=True,
            allowed_tools=READ_ONLY_TOOL_ALLOWLIST,
        )
        if not launch.read_only_enforced:
            logger.error("launcher did not enforce read-only access for discovery %s", record.id)
            return _not_started(record, is_new=stored is None)

        proposed = self._store.update_category_discovery(
            record.id,
            state=CategoryDiscoveryState.PROPOSED,
            investigation_task_id=launch.task_id,
            asked_at=ts,
        )
        return CategoryDiscoveryResult(record=proposed, is_new=True, investigation_started=True)

    def resolve(
        self,
        *,
        discovery_id: str,
        decision: Literal["adopt", "decline", "dismiss"],
        goal_title: str | None = None,
        goal_description: str = "",
        now: int | None = None,
    ) -> CategoryDiscoveryRecord:
        """Record the user's answer to the ask.

        Repeating the recorded decision returns the stored record unchanged. A
        different decision after one is recorded is refused. ``adopt`` needs a
        goal adopter, so a category is never marked adopted without a Goal.

        :raises KeyError: If the discovery does not exist in the bound workspace.
        :raises ValueError: If the decision conflicts with the recorded one, or
            ``adopt`` is requested without a goal adopter.
        """
        record = self._store.get_category_discovery(discovery_id)
        if record is None:
            raise KeyError(discovery_id)
        target = {
            "adopt": CategoryDiscoveryState.ADOPTED,
            "decline": CategoryDiscoveryState.DECLINED,
            "dismiss": CategoryDiscoveryState.DISMISSED,
        }[decision]
        if record.state is target:
            return record
        if record.state in _DECLINED_STATES or record.state is CategoryDiscoveryState.ADOPTED:
            raise ValueError(f"discovery is already {record.state.value}")

        goal_id: str | None = None
        if decision == "adopt":
            if self._adopter is None:
                raise ValueError("adopting a category needs a goal adopter")
            goal_id = self._adopter.create_goal_for_category(
                agent_id=record.agent_id,
                title=goal_title or record.category_name,
                description=goal_description or _default_goal_description(record),
                owner_user_id=record.owner_user_id,
                idempotency_key=record.id,
            )
        ts = now_epoch() if now is None else now
        return self._store.update_category_discovery(
            discovery_id,
            state=target,
            adopted_goal_id=goal_id,
            decided_at=ts,
        )


def _default_goal_description(record: CategoryDiscoveryRecord) -> str:
    return f"Ongoing ownership of recurring {record.category_name} items from {record.source}."


def _not_started(record: CategoryDiscoveryRecord, *, is_new: bool) -> CategoryDiscoveryResult:
    return CategoryDiscoveryResult(record=record, is_new=is_new, investigation_started=False)


def _suppressed(
    record: CategoryDiscoveryRecord | None, reason: SuppressedReason
) -> CategoryDiscoveryResult:
    return CategoryDiscoveryResult(
        record=record, is_new=False, investigation_started=False, suppressed_reason=reason
    )


__all__ = [
    "CategoryDiscoveryEngine",
    "CategoryDiscoveryResult",
    "GoalAdopter",
    "ReadOnlyInvestigationLauncher",
    "build_one_line_ask",
]
