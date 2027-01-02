"""SQLAlchemy tables for proactive sweep outcomes, live watches, category discoveries, and scopes.

Columns mirror the field names of the pydantic records in ``models.py``, so a
row converts back to its record without a field map. The notice table is the
exception: its ``summary`` and ``details_json`` columns map to ``detail`` and
``details``, which the store converts. Tables are created only through
``ProactiveBase.metadata``, never mixed into the main schema.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class ProactiveBase(DeclarativeBase):
    """Metadata for the proactive tables, kept apart from the main schema."""


class SqlSweepOutcome(ProactiveBase):
    __tablename__ = "omni_sweep_outcomes"
    __table_args__ = (
        UniqueConstraint("workspace_id", "run_id", name="uq_omni_sweep_outcomes_run"),
        Index("ix_omni_sweep_outcomes_agent", "workspace_id", "agent_id", "recorded_at"),
        Index("ix_omni_sweep_outcomes_task", "workspace_id", "scheduled_task_id", "recorded_at"),
        Index("ix_omni_sweep_outcomes_goal", "workspace_id", "goal_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[str] = mapped_column(String(128))
    scheduled_task_id: Mapped[str] = mapped_column(String(128))
    agent_id: Mapped[str] = mapped_column(String(128))
    goal_id: Mapped[str | None] = mapped_column(String(128))
    items_found: Mapped[int] = mapped_column(Integer)
    tasks_filed: Mapped[list[Any]] = mapped_column(JSON)
    sources_read: Mapped[list[Any]] = mapped_column(JSON)
    sources_failed: Mapped[list[Any]] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(Text)
    categories_discovered: Mapped[list[Any]] = mapped_column(JSON)
    recorded_at: Mapped[int] = mapped_column(BigInteger)


class SqlLiveWatch(ProactiveBase):
    __tablename__ = "omni_live_watches"
    __table_args__ = (
        Index("ix_omni_live_watches_agent", "workspace_id", "agent_id", "state"),
        Index("ix_omni_live_watches_goal", "workspace_id", "goal_id", "state"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[int] = mapped_column(Integer)
    agent_id: Mapped[str] = mapped_column(String(128))
    goal_id: Mapped[str | None] = mapped_column(String(128))
    task_id: Mapped[str | None] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(32))
    target_ref: Mapped[str] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(256))
    check_interval_seconds: Mapped[int] = mapped_column(Integer)
    ttl_seconds: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(32))
    resolution_summary: Mapped[str | None] = mapped_column(Text)
    check_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[int] = mapped_column(BigInteger)
    last_checked_at: Mapped[int | None] = mapped_column(BigInteger)
    resolved_at: Mapped[int | None] = mapped_column(BigInteger)


class SqlCategoryDiscovery(ProactiveBase):
    __tablename__ = "omni_category_discoveries"
    __table_args__ = (
        UniqueConstraint("workspace_id", "agent_id", "category_key", name="uq_omni_category_key"),
        Index("ix_omni_category_discoveries_state", "workspace_id", "agent_id", "state"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[int] = mapped_column(Integer)
    agent_id: Mapped[str] = mapped_column(String(128))
    owner_user_id: Mapped[str | None] = mapped_column(String(128))
    category_key: Mapped[str] = mapped_column(String(256))
    category_name: Mapped[str] = mapped_column(String(256))
    source: Mapped[str] = mapped_column(String(128))
    evidence_refs: Mapped[list[Any]] = mapped_column(JSON)
    recurrence_count: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(32))
    read_only_enforced: Mapped[bool] = mapped_column(Boolean)
    investigation_task_id: Mapped[str | None] = mapped_column(String(128))
    investigation_summary: Mapped[str | None] = mapped_column(Text)
    adopted_goal_id: Mapped[str | None] = mapped_column(String(128))
    one_line_ask: Mapped[str] = mapped_column(String(256))
    asked_at: Mapped[int | None] = mapped_column(BigInteger)
    decided_at: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger)


class SqlSystemNotice(ProactiveBase):
    """A user-visible notice. Rows are upserted by dedupe key and resolved in place."""

    __tablename__ = "omni_proactive_notices"
    __table_args__ = (
        UniqueConstraint("workspace_id", "dedupe_key", name="uq_omni_proactive_notices_key"),
        Index("ix_omni_proactive_notices_agent", "workspace_id", "agent_id", "resolved"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[int] = mapped_column(Integer)
    dedupe_key: Mapped[str] = mapped_column(String(512))
    agent_id: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(256))
    summary: Mapped[str] = mapped_column(Text)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    action_url: Mapped[str | None] = mapped_column(String(2048))
    source: Mapped[str | None] = mapped_column(String(128))
    error_code: Mapped[str | None] = mapped_column(String(64))
    resolved: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)
    resolved_at: Mapped[int | None] = mapped_column(BigInteger)


class SqlDomainScope(ProactiveBase):
    __tablename__ = "omni_agent_domain_scopes"

    workspace_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    shape: Mapped[str] = mapped_column(String(64))
    allowed_sources: Mapped[list[Any]] = mapped_column(JSON)
    explicit_personal_sources: Mapped[list[Any]] = mapped_column(JSON)
    updated_at: Mapped[int] = mapped_column(BigInteger)
