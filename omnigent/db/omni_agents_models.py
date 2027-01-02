"""SQLAlchemy models for the Omni Agents orchestration tables.

Four tables hold the typed orchestration records: task lifecycles, hand-offs
between agents, system notices, and the items in a user's "Needs you" feed. The
tables have no foreign keys (Rule R032); ``omnigent.omni_agents.store`` keeps the
relationships with bounded application operations and is the only reader and
writer.

Closed-set columns (states, kinds, statuses) are ``SMALLINT`` codes. The name
to code tables below are the single translation point; their codes are stable
and append-only, so never renumber or reuse a shipped code.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import BigInteger, Index, Integer, SmallInteger, String
from sqlalchemy.dialects.mysql import VARCHAR as MySQLVarchar
from sqlalchemy.orm import Mapped, mapped_column

from omnigent.db.bounded_binary import BoundedBinary
from omnigent.db.db_models import OmnigentBase, Uuid16, current_workspace_id, sqlite_value_checks
from omnigent.db.envelope import FACTORY_ENVELOPE_DOMAIN, EnvelopedJSON, EnvelopedText

# Task records sit beside project tickets, so they share the tickets' cipher domain.
OMNI_AGENTS_ENVELOPE_DOMAIN = FACTORY_ENVELOPE_DOMAIN

# Byte caps for each enveloped column, envelope framing included.
OMNI_TITLE_MAX_STORED_BYTES = 1_024
OMNI_DESCRIPTION_MAX_STORED_BYTES = 20_480
OMNI_CHANGE_SUMMARY_MAX_STORED_BYTES = 2_048
OMNI_RESULT_SUMMARY_MAX_STORED_BYTES = 4_096
OMNI_SOURCE_URL_MAX_STORED_BYTES = 1_024
OMNI_STEP_KEY_MAX_STORED_BYTES = 512
OMNI_MESSAGE_MAX_STORED_BYTES = 4_096
OMNI_JSON_MAX_STORED_BYTES = 4_096
# A SHA-256 digest, stored as its raw bytes.
OMNI_CARD_HASH_BYTES = 32
# Same length as ``project_tickets.owner_id``, the owner these records mirror.
OMNI_OWNER_ID_MAX_CHARS = 256
# Group keys are code-built ("budget:<agent id>"); writers reject longer keys.
OMNI_GROUP_KEY_MAX_CHARS = 128
OMNI_PROMPT_REF_MAX_CHARS = 128

TASK_STATE_CODES: dict[str, int] = {
    "queued": 1,
    "running": 2,
    "waiting_on_user": 3,
    "waiting_on_dependency": 4,
    "paused_budget": 5,
    "stuck": 6,
    "done": 7,
    "canceled": 8,
}
TASK_PRIORITY_CODES: dict[str, int] = {"low": 1, "normal": 2, "high": 3, "urgent": 4}
TASK_FORM_FACTOR_CODES: dict[str, int] = {"task": 1, "plan": 2, "project": 3}
EXECUTION_MODE_CODES: dict[str, int] = {"direct_worker": 1, "delegated_handoff": 2, "scheduled": 3}
TASK_SOURCE_KIND_CODES: dict[str, int] = {
    "user": 1,
    "agent": 2,
    "schedule": 3,
    "handoff": 4,
    "external": 5,
}
HANDOFF_STATE_CODES: dict[str, int] = {
    "dispatched": 1,
    "accepted": 2,
    "running": 3,
    "completed": 4,
    "failed": 5,
    "canceled": 6,
}
SYSTEM_NOTICE_KIND_CODES: dict[str, int] = {
    "budget_exhausted": 1,
    "auth_expired": 2,
    "host_offline": 3,
    "rate_limited": 4,
    "harness_unavailable": 5,
}
SYSTEM_NOTICE_SEVERITY_CODES: dict[str, int] = {"info": 1, "warning": 2, "critical": 3}
SYSTEM_NOTICE_STATUS_CODES: dict[str, int] = {"active": 1, "resolved": 2, "dismissed": 3}
NOTICE_ACTION_KIND_CODES: dict[str, int] = {
    "bulk_unblock": 1,
    "reauthenticate": 2,
    "open_settings": 3,
}
NEEDS_YOU_ITEM_KIND_CODES: dict[str, int] = {
    "question": 1,
    "approval": 2,
    "elicitation": 3,
    "review": 4,
    "systemic_blocker": 5,
    "delete_confirmation": 6,
}
NEEDS_YOU_STATUS_CODES: dict[str, int] = {"open": 1, "answered": 2, "cleared": 3}


def _exact_string(max_chars: int) -> String:
    # MySQL's default collation ignores case and accents, so one owner or group
    # filter could match several keys; compare these bytes exactly.
    return String(max_chars).with_variant(
        MySQLVarchar(max_chars, charset="utf8mb4", collation="utf8mb4_0900_bin"), "mysql"
    )


def _workspace_column() -> Mapped[int]:
    # Tenant partition key: workspace id owning this row (0 = default). Leads the PK.
    return mapped_column(
        BigInteger, primary_key=True, nullable=False, default=current_workspace_id
    )


def _text(max_bytes: int) -> EnvelopedText:
    return EnvelopedText(max_bytes, domain=OMNI_AGENTS_ENVELOPE_DOMAIN)


def _json(max_bytes: int) -> EnvelopedJSON:
    return EnvelopedJSON(max_bytes, domain=OMNI_AGENTS_ENVELOPE_DOMAIN)


class SqlOmniTaskLifecycle(OmnigentBase):
    """
    One unit of agent work and its typed lifecycle state.

    :param ticket_id: The project ticket the task mirrors, or NULL for a plain task.
    :param parent_task_id: The task this one is a step of, or NULL for a top-level task.
    :param step_key: The step's key, unique among its parent's steps; NULL for a top-level
        task or a step filed before steps carried keys.
    :param goal_id: The goal the task advances, or NULL when it has none.
    :param result_summary: NULL until the task or one of its hand-offs reports a result.
    :param source_kind: Code of what created the task, or NULL when unknown.
    :param source_url: Link to the external origin, or NULL.
    :param requester_session_id: Session that receives progress cards, or NULL.
    :param worker_session_id: The ephemeral worker running the task, NULL until dispatched.
    :param host_id: Host running the worker, NULL until dispatched.
    :param blocker_group_key: The systemic blocker pausing the task, NULL when not blocked.
    :param last_card_hash: SHA-256 of the last emitted progress card, NULL before the first.
    """

    __tablename__ = "omni_task_lifecycles"

    workspace_id: Mapped[int] = _workspace_column()
    id: Mapped[str] = mapped_column(Uuid16(), primary_key=True)
    agent_id: Mapped[str] = mapped_column(Uuid16(), nullable=False)
    project_id: Mapped[str] = mapped_column(Uuid16(), nullable=False)
    ticket_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    parent_task_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    step_key: Mapped[str | None] = mapped_column(
        _text(OMNI_STEP_KEY_MAX_STORED_BYTES), nullable=True
    )
    goal_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    owner_user_id: Mapped[str] = mapped_column(
        _exact_string(OMNI_OWNER_ID_MAX_CHARS), nullable=False
    )
    state: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    form_factor: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    execution_mode: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    title: Mapped[str] = mapped_column(_text(OMNI_TITLE_MAX_STORED_BYTES), nullable=False)
    description: Mapped[str | None] = mapped_column(
        _text(OMNI_DESCRIPTION_MAX_STORED_BYTES), nullable=True
    )
    change_summary: Mapped[str] = mapped_column(
        _text(OMNI_CHANGE_SUMMARY_MAX_STORED_BYTES), nullable=False
    )
    result_summary: Mapped[str | None] = mapped_column(
        _text(OMNI_RESULT_SUMMARY_MAX_STORED_BYTES), nullable=True
    )
    source_kind: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    source_url: Mapped[str | None] = mapped_column(
        _text(OMNI_SOURCE_URL_MAX_STORED_BYTES), nullable=True
    )
    requester_session_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    worker_session_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    host_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    blocker_group_key: Mapped[str | None] = mapped_column(
        _exact_string(OMNI_GROUP_KEY_MAX_CHARS), nullable=True
    )
    last_card_hash: Mapped[bytes | None] = mapped_column(
        BoundedBinary(OMNI_CARD_HASH_BYTES), nullable=True
    )
    # Automatic restarts after a stall; survives server restarts so a task restarts once.
    stall_restart_count: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Unix epoch seconds.
    last_progress_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)

    __table_args__ = (
        *sqlite_value_checks(
            "omni_task_lifecycles",
            text_chars={
                "owner_user_id": OMNI_OWNER_ID_MAX_CHARS,
                "blocker_group_key": OMNI_GROUP_KEY_MAX_CHARS,
            },
            binary_bytes={
                "title": OMNI_TITLE_MAX_STORED_BYTES,
                "description": OMNI_DESCRIPTION_MAX_STORED_BYTES,
                "change_summary": OMNI_CHANGE_SUMMARY_MAX_STORED_BYTES,
                "result_summary": OMNI_RESULT_SUMMARY_MAX_STORED_BYTES,
                "source_url": OMNI_SOURCE_URL_MAX_STORED_BYTES,
                "step_key": OMNI_STEP_KEY_MAX_STORED_BYTES,
                "last_card_hash": OMNI_CARD_HASH_BYTES,
            },
            uuids=(
                "id",
                "agent_id",
                "project_id",
                "ticket_id",
                "parent_task_id",
                "goal_id",
                "requester_session_id",
                "worker_session_id",
                "host_id",
            ),
            integers=(
                "workspace_id",
                "state",
                "priority",
                "form_factor",
                "execution_mode",
                "source_kind",
                "stall_restart_count",
                "last_progress_at",
                "created_at",
                "updated_at",
            ),
        ),
        # An owner's tasks across agents, most recently updated first.
        Index(
            "ix_omni_task_lifecycles_ws_owner_updated",
            "workspace_id",
            "owner_user_id",
            "updated_at",
            "id",
        ),
        # An owner's tasks in one state, most recently updated first.
        Index(
            "ix_omni_task_lifecycles_ws_owner_state",
            "workspace_id",
            "owner_user_id",
            "state",
            "updated_at",
            "id",
        ),
        # One agent's tasks in one state, most recently updated first.
        Index(
            "ix_omni_task_lifecycles_ws_agent_state",
            "workspace_id",
            "agent_id",
            "state",
            "updated_at",
            "id",
        ),
        # One goal's tasks in one state, most recently updated first.
        Index(
            "ix_omni_task_lifecycles_ws_goal",
            "workspace_id",
            "goal_id",
            "state",
            "updated_at",
            "id",
        ),
        # The task a worker session reports for.
        Index("ix_omni_task_lifecycles_ws_worker", "workspace_id", "worker_session_id", "id"),
        # An owner's tasks one systemic blocker paused, for the banner and bulk unblock.
        Index(
            "ix_omni_task_lifecycles_ws_blocker",
            "workspace_id",
            "owner_user_id",
            "blocker_group_key",
            "state",
            "id",
        ),
        # All tasks paused by a host/systemic blocker group across owners (host reconnect).
        Index(
            "ix_omni_task_lifecycles_ws_group_state",
            "workspace_id",
            "blocker_group_key",
            "state",
            "id",
        ),
        # A task's steps.
        Index("ix_omni_task_lifecycles_ws_parent", "workspace_id", "parent_task_id", "id"),
        # Running tasks without recent progress, oldest first, for the reconciler.
        Index(
            "ix_omni_task_lifecycles_ws_state_progress",
            "workspace_id",
            "state",
            "last_progress_at",
            "id",
        ),
    )


class SqlOmniHandoff(OmnigentBase):
    """
    Work one agent's task handed to another agent.

    :param target_ticket_id: The ticket the target agent works under, or NULL.
    :param retry_count: Times the hand-off was dispatched again after its first dispatch.
    :param result_summary: NULL until the target agent reports a result.
    """

    __tablename__ = "omni_handoffs"

    workspace_id: Mapped[int] = _workspace_column()
    id: Mapped[str] = mapped_column(Uuid16(), primary_key=True)
    source_task_id: Mapped[str] = mapped_column(Uuid16(), nullable=False)
    source_agent_id: Mapped[str] = mapped_column(Uuid16(), nullable=False)
    target_agent_id: Mapped[str] = mapped_column(Uuid16(), nullable=False)
    target_ticket_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    state: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Unix epoch seconds.
    dispatched_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_heartbeat_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False)
    result_summary: Mapped[str | None] = mapped_column(
        _text(OMNI_RESULT_SUMMARY_MAX_STORED_BYTES), nullable=True
    )
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)

    __table_args__ = (
        *sqlite_value_checks(
            "omni_handoffs",
            binary_bytes={"result_summary": OMNI_RESULT_SUMMARY_MAX_STORED_BYTES},
            uuids=(
                "id",
                "source_task_id",
                "source_agent_id",
                "target_agent_id",
                "target_ticket_id",
            ),
            integers=(
                "workspace_id",
                "state",
                "dispatched_at",
                "last_heartbeat_at",
                "retry_count",
                "updated_at",
            ),
        ),
        # A task's outgoing hand-offs, for result propagation and cancel cascades.
        Index("ix_omni_handoffs_ws_source_task", "workspace_id", "source_task_id", "state", "id"),
        # The hand-offs waiting on one agent.
        Index(
            "ix_omni_handoffs_ws_target_agent", "workspace_id", "target_agent_id", "state", "id"
        ),
    )


class SqlOmniSystemNotice(OmnigentBase):
    """
    A typed system condition shown to an owner, never filed as a work ticket.

    :param agent_id: The agent the condition affects, or NULL when it spans agents.
    :param group_key: Collapses every report of one condition into one active notice.
    :param action_kind: Code of the one-click remedy, or NULL when there is none.
    :param resolved_at: NULL while the notice is active.
    """

    __tablename__ = "omni_system_notices"

    workspace_id: Mapped[int] = _workspace_column()
    id: Mapped[str] = mapped_column(Uuid16(), primary_key=True)
    owner_user_id: Mapped[str] = mapped_column(
        _exact_string(OMNI_OWNER_ID_MAX_CHARS), nullable=False
    )
    agent_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    notice_kind: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    group_key: Mapped[str] = mapped_column(_exact_string(OMNI_GROUP_KEY_MAX_CHARS), nullable=False)
    severity: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    title: Mapped[str] = mapped_column(_text(OMNI_TITLE_MAX_STORED_BYTES), nullable=False)
    message: Mapped[str] = mapped_column(_text(OMNI_MESSAGE_MAX_STORED_BYTES), nullable=False)
    action_kind: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        _json(OMNI_JSON_MAX_STORED_BYTES), nullable=False
    )
    # Unix epoch seconds.
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    resolved_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = (
        *sqlite_value_checks(
            "omni_system_notices",
            text_chars={
                "owner_user_id": OMNI_OWNER_ID_MAX_CHARS,
                "group_key": OMNI_GROUP_KEY_MAX_CHARS,
            },
            binary_bytes={
                "title": OMNI_TITLE_MAX_STORED_BYTES,
                "message": OMNI_MESSAGE_MAX_STORED_BYTES,
                "metadata_json": OMNI_JSON_MAX_STORED_BYTES,
            },
            uuids=("id", "agent_id"),
            integers=(
                "workspace_id",
                "notice_kind",
                "severity",
                "status",
                "action_kind",
                "created_at",
                "updated_at",
                "resolved_at",
            ),
        ),
        # An owner's notices in one status, most recently updated first.
        Index(
            "ix_omni_system_notices_ws_owner_status",
            "workspace_id",
            "owner_user_id",
            "status",
            "updated_at",
            "id",
        ),
        # The notice one condition collapses into.
        Index(
            "ix_omni_system_notices_ws_group",
            "workspace_id",
            "owner_user_id",
            "group_key",
            "status",
            "id",
        ),
    )


class SqlOmniNeedsYouItem(OmnigentBase):
    """
    One thing an owner must answer or act on, indexed for the unified feed.

    :param agent_id: The asking agent, or NULL for a system item.
    :param task_id: The task waiting on the answer, or NULL.
    :param session_id: The session holding the prompt, or NULL.
    :param requester_session_id: The session the item bubbles up to, or NULL.
    :param group_key: Collapses related items into one banner, or NULL for a lone item.
    :param prompt_ref: The harness's id for the pending prompt, or NULL.
    :param answer_json: NULL until the owner answers.
    :param resolved_at: NULL while the item is open.
    """

    __tablename__ = "omni_needs_you_items"

    workspace_id: Mapped[int] = _workspace_column()
    id: Mapped[str] = mapped_column(Uuid16(), primary_key=True)
    owner_user_id: Mapped[str] = mapped_column(
        _exact_string(OMNI_OWNER_ID_MAX_CHARS), nullable=False
    )
    agent_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    task_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    session_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    requester_session_id: Mapped[str | None] = mapped_column(Uuid16(), nullable=True)
    item_kind: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    group_key: Mapped[str | None] = mapped_column(
        _exact_string(OMNI_GROUP_KEY_MAX_CHARS), nullable=True
    )
    status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    prompt_ref: Mapped[str | None] = mapped_column(
        _exact_string(OMNI_PROMPT_REF_MAX_CHARS), nullable=True
    )
    title: Mapped[str] = mapped_column(_text(OMNI_TITLE_MAX_STORED_BYTES), nullable=False)
    body: Mapped[str] = mapped_column(_text(OMNI_MESSAGE_MAX_STORED_BYTES), nullable=False)
    options_json: Mapped[Any] = mapped_column(_json(OMNI_JSON_MAX_STORED_BYTES), nullable=False)
    answer_json: Mapped[Any] = mapped_column(_json(OMNI_JSON_MAX_STORED_BYTES), nullable=True)
    # Unix epoch seconds.
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    resolved_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = (
        *sqlite_value_checks(
            "omni_needs_you_items",
            text_chars={
                "owner_user_id": OMNI_OWNER_ID_MAX_CHARS,
                "group_key": OMNI_GROUP_KEY_MAX_CHARS,
                "prompt_ref": OMNI_PROMPT_REF_MAX_CHARS,
            },
            binary_bytes={
                "title": OMNI_TITLE_MAX_STORED_BYTES,
                "body": OMNI_MESSAGE_MAX_STORED_BYTES,
                "options_json": OMNI_JSON_MAX_STORED_BYTES,
                "answer_json": OMNI_JSON_MAX_STORED_BYTES,
            },
            uuids=("id", "agent_id", "task_id", "session_id", "requester_session_id"),
            integers=(
                "workspace_id",
                "item_kind",
                "status",
                "created_at",
                "updated_at",
                "resolved_at",
            ),
        ),
        # An owner's feed: items in one status, newest first.
        Index(
            "ix_omni_needs_you_ws_owner_status",
            "workspace_id",
            "owner_user_id",
            "status",
            "created_at",
            "id",
        ),
        # A task's open items, cleared when the task ends.
        Index("ix_omni_needs_you_ws_task", "workspace_id", "task_id", "status", "id"),
        # A session's open items.
        Index("ix_omni_needs_you_ws_session", "workspace_id", "session_id", "status", "id"),
        # The items one group collapses into a banner, cleared by bulk unblock.
        Index(
            "ix_omni_needs_you_ws_group",
            "workspace_id",
            "owner_user_id",
            "group_key",
            "status",
            "id",
        ),
    )
