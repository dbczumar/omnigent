"""Typed records for proactive sweeps, live watches, and category discovery.

Automation runs report through these shapes rather than prose, so storage,
notices, and goal wiring never parse free text. Free-text fields such as
``summary`` and ``detail`` are for people to read only.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

# Longest one-line question the agent may ask a user about adopting a category.
ONE_LINE_ASK_MAX_CHARS = 180
# A live watch is re-checked at least this often; a longer interval would let an
# incident or rollout go unobserved for too long.
LIVE_WATCH_MAX_INTERVAL_SECONDS = 120
# Sources that carry a person's private mail, calendar, or direct messages. Only a
# personal chief of staff may read them, and only when they are named explicitly.
# The last two ids are legacy names that were already refused; dropping them would
# widen access.
PERSONAL_SOURCE_IDS: frozenset[str] = frozenset(
    {
        "gmail",
        "google-mail",
        "calendar",
        "google_calendar",
        "personal_dm",
        "personal_slack_dm",
        "slack_dm",
        "personal_mail",
        "personal_email",
    }
)
# Column width of ``omni_category_discoveries.category_key``.
CATEGORY_KEY_MAX_CHARS = 256


class AgentShape(StrEnum):
    """The kind of agent a domain scope is configured for."""

    PERSONAL_CHIEF_OF_STAFF = "personal_chief_of_staff"
    OPERATIONAL_SPECIALIST = "operational_specialist"
    MISSION_OWNER = "mission_owner"


class SweepErrorCode(StrEnum):
    """Why a sweep or one of its sources could not complete."""

    AUTH_REQUIRED = "auth_required"
    CONNECTOR_MISSING = "connector_missing"
    RATE_LIMITED = "rate_limited"
    HOST_OFFLINE = "host_offline"
    BUDGET_EXHAUSTED = "budget_exhausted"
    TIMEOUT = "timeout"
    INCOMPLETE = "incomplete"
    EXECUTION_FAILED = "execution_failed"


class SystemNoticeKind(StrEnum):
    """Notice kinds shared with the ``omni_system_notices`` contract."""

    BUDGET_PAUSED = "budget_paused"
    HOST_OFFLINE = "host_offline"
    CONNECTOR_AUTH = "connector_auth"
    STALLED_CHAT = "stalled_chat"
    SETUP_WARNING = "setup_warning"
    AUTOMATION_ERROR = "automation_error"


class SourceReadError(BaseModel, frozen=True):
    """A source a sweep tried to read and could not."""

    source: str
    error_code: SweepErrorCode
    detail: str = ""


class DiscoveredCategorySignal(BaseModel, frozen=True):
    """A recurring topic a sweep noticed that no goal or agent covers yet."""

    category_name: str
    source: str
    evidence_refs: tuple[str, ...] = ()
    recurrence_count: int = 1
    summary: str = ""


class SweepOutcomeRecord(BaseModel, frozen=True):
    """The typed result of one scheduled sweep run."""

    id: str
    workspace_id: int = 0
    run_id: str
    scheduled_task_id: str
    agent_id: str
    goal_id: str | None = None
    items_found: int = Field(ge=0)
    tasks_filed: tuple[str, ...] = ()
    sources_read: tuple[str, ...] = ()
    sources_failed: tuple[SourceReadError, ...] = ()
    error_code: SweepErrorCode | None = None
    summary: str = ""
    categories_discovered: tuple[DiscoveredCategorySignal, ...] = ()
    recorded_at: int


class LiveWatchKind(StrEnum):
    """What a live watch is following."""

    INCIDENT = "incident"
    ROLLOUT = "rollout"
    RAMP = "ramp"
    PR_CI = "pr_ci"
    CUSTOM = "custom"


class SweepState(StrEnum):
    """State of the scheduled task behind a sweep.

    ``PAUSED_BY_GOAL`` is distinct from a user's own ``PAUSED`` so that resuming a
    Goal never un-pauses a sweep the user stopped on purpose.
    """

    ACTIVE = "active"
    PAUSED = "paused"
    PAUSED_BY_GOAL = "paused_by_goal"
    COMPLETED = "completed"
    DELETED = "deleted"


def parse_sweep_state(value: str) -> SweepState:
    """Parse a persisted sweep state, refusing a value that is not a known state."""
    try:
        return SweepState(value)
    except ValueError:
        raise ValueError(f"unknown sweep state {value!r}") from None


class LiveWatchState(StrEnum):
    """Lifecycle of a live watch. Only ``ACTIVE`` can move to another state."""

    ACTIVE = "active"
    RESOLVED = "resolved"
    EXPIRED = "expired"
    CANCELED = "canceled"


class LiveWatchRecord(BaseModel, frozen=True):
    """A target the agent re-checks on a short interval until it resolves."""

    id: str
    workspace_id: int = 0
    agent_id: str
    goal_id: str | None = None
    task_id: str | None = None
    kind: LiveWatchKind
    target_ref: str
    source: str
    title: str
    check_interval_seconds: int = Field(default=60, ge=15, le=LIVE_WATCH_MAX_INTERVAL_SECONDS)
    ttl_seconds: int = Field(default=86_400, ge=60, le=604_800)
    state: LiveWatchState = LiveWatchState.ACTIVE
    resolution_summary: str | None = None
    check_count: int = 0
    created_at: int
    last_checked_at: int | None = None
    resolved_at: int | None = None


class CategoryDiscoveryState(StrEnum):
    """Where a newly noticed category sits in the ask-once flow."""

    INVESTIGATING = "investigating"
    PROPOSED = "proposed"
    ADOPTED = "adopted"
    DECLINED = "declined"
    DISMISSED = "dismissed"


def normalize_source_id(source: str) -> str:
    """Return the identity of a source id: surrounding space and case ignored."""
    return source.strip().casefold()


def normalize_category_key(name: str) -> str:
    """Return the identity key for a category name: case and spacing insensitive.

    The length is checked after ``casefold`` because it can grow (``ß`` becomes
    ``ss``), and the key is stored in a fixed-width column.

    :raises ValueError: If the normalized key would not fit the stored column.
    """
    key = " ".join(name.split()).casefold()
    if len(key) > CATEGORY_KEY_MAX_CHARS:
        raise ValueError(f"category key exceeds {CATEGORY_KEY_MAX_CHARS} characters after folding")
    return key


class CategoryDiscoveryRecord(BaseModel, frozen=True):
    """A category noticed by an agent, its read-only investigation, and the user's answer."""

    id: str
    workspace_id: int = 0
    agent_id: str
    owner_user_id: str | None = None
    category_key: str
    category_name: str
    source: str
    evidence_refs: tuple[str, ...] = ()
    recurrence_count: int = Field(default=1, ge=1)
    state: CategoryDiscoveryState = CategoryDiscoveryState.INVESTIGATING
    read_only_enforced: bool = True
    investigation_task_id: str | None = None
    investigation_summary: str | None = None
    adopted_goal_id: str | None = None
    one_line_ask: str = Field(min_length=1, max_length=ONE_LINE_ASK_MAX_CHARS)
    asked_at: int | None = None
    decided_at: int | None = None
    created_at: int

    @field_validator("category_key")
    @classmethod
    def _key_is_normalized(cls, value: str) -> str:
        if value != normalize_category_key(value):
            raise ValueError("category_key must be normalize_category_key(category_name)")
        return value

    @field_validator("one_line_ask")
    @classmethod
    def _ask_is_one_line(cls, value: str) -> str:
        if len(value.splitlines()) != 1:
            raise ValueError("one_line_ask must be a single line")
        return value


class DomainScopeConfig(BaseModel, frozen=True):
    """Which sources an agent may sweep, scoped to the agent's shape.

    Personal sources are only ever attached explicitly to a personal chief of
    staff; specialized agents never inherit them.
    """

    agent_id: str
    workspace_id: int = 0
    shape: AgentShape
    allowed_sources: tuple[str, ...] = ()
    explicit_personal_sources: tuple[str, ...] = ()
    updated_at: int

    @model_validator(mode="after")
    def _personal_sources_stay_personal(self) -> DomainScopeConfig:
        smuggled = sorted(
            s for s in self.allowed_sources if normalize_source_id(s) in PERSONAL_SOURCE_IDS
        )
        if smuggled:
            raise ValueError(
                f"personal sources {smuggled} must be declared in explicit_personal_sources"
            )
        if self.explicit_personal_sources and self.shape is not AgentShape.PERSONAL_CHIEF_OF_STAFF:
            raise ValueError("explicit_personal_sources requires a personal_chief_of_staff shape")
        return self


class ProactiveSystemNotice(BaseModel, frozen=True):
    """A notice for the user's system-notice surface, never a board ticket.

    ``details`` carries structured context such as ``{"sources": [...]}`` for a
    grouped notice. ``detail`` stays free text for people to read.
    """

    dedupe_key: str
    kind: SystemNoticeKind
    agent_id: str
    workspace_id: int = 0
    title: str
    detail: str
    details: dict[str, Any] = Field(default_factory=dict)
    action_url: str | None = None
    source: str | None = None
    error_code: SweepErrorCode | None = None
    created_at: int


class StoredSystemNotice(ProactiveSystemNotice, frozen=True):
    """A notice as persisted. Resolving it keeps the row, so a recurrence reopens it."""

    id: str
    resolved: bool = False
    updated_at: int
    resolved_at: int | None = None
