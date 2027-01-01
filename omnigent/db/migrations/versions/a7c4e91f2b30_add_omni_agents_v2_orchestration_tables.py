"""Add the Omni Agents orchestration tables.

Revision ID: a7c4e91f2b30
Revises: 9c27d4e8b6a1

Adds four isolated tables for typed orchestration records:

- ``omni_task_lifecycles``: one row per unit of agent work and its lifecycle state.
- ``omni_handoffs``: work one agent's task handed to another agent.
- ``omni_system_notices``: grouped system conditions, never filed as work tickets.
- ``omni_needs_you_items``: the indexed rows behind a user's "Needs you" feed.

No foreign keys and no SQL defaults; ``workspace_id`` leads every primary key, and
closed-set columns are ``SMALLINT`` codes from ``omnigent.db.omni_agents_models``.
No existing table changes.

Deployment order: nothing reads the tables until the orchestration code ships, so
this schema can deploy first. An older server started after it refuses the
revision it doesn't know.

Rollback: stop the servers that have this revision, then downgrade to
``9c27d4e8b6a1``, which drops the four tables and their orchestration records.
Each step checks for the table or index first, so committed, unstamped DDL can
be retried.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import VARBINARY
from sqlalchemy.dialects.mysql import VARCHAR as MySQLVarchar
from sqlalchemy.sql.schema import SchemaItem

from omnigent.db.db_models import Uuid16

revision: str = "a7c4e91f2b30"
down_revision: str | None = "9c27d4e8b6a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SQLITE_FAMILY = frozenset({"sqlite", "cloudflare_d1"})


def _binary(max_bytes: int) -> sa.types.TypeEngine[bytes]:
    """A BLOB on PostgreSQL and SQLite, and a VARBINARY of exactly the cap on MySQL."""
    return sa.LargeBinary().with_variant(VARBINARY(max_bytes), "mysql")


def _exact_string(max_chars: int) -> sa.types.TypeEngine[str]:
    """A string that MySQL compares byte for byte rather than ignoring case and accents."""
    return sa.String(max_chars).with_variant(
        MySQLVarchar(max_chars, charset="utf8mb4", collation="utf8mb4_0900_bin"), "mysql"
    )


def _column(name: str, type_: sa.types.TypeEngine[Any], nullable: bool) -> sa.Column[Any]:
    return sa.Column(name, type_, nullable=nullable)


def _uuid(name: str, *, nullable: bool = False) -> sa.Column[Any]:
    return _column(name, Uuid16(), nullable)


def _int(name: str, *, nullable: bool = False, small: bool = False) -> sa.Column[Any]:
    return _column(name, sa.SmallInteger() if small else sa.BigInteger(), nullable)


def _sqlite_checks(
    table: str,
    *,
    text_chars: dict[str, int],
    binary_bytes: dict[str, int],
    uuids: tuple[str, ...],
    integers: tuple[str, ...],
) -> list[sa.CheckConstraint]:
    """CHECKs bounding what SQLite and D1 store, which enforce neither lengths nor types."""
    if op.get_bind().dialect.name not in _SQLITE_FAMILY:
        return []
    bounds = [
        *(
            (column, f"length(CAST({column} AS BLOB)) <= {chars * 4}", "bytes")
            for column, chars in text_chars.items()
        ),
        *(
            (column, f"length(CAST({column} AS BLOB)) <= {limit}", "bytes")
            for column, limit in binary_bytes.items()
        ),
        *((column, f"length(CAST({column} AS BLOB)) = 16", "uuid") for column in uuids),
        *((column, f"typeof({column}) = 'integer'", "integer") for column in integers),
    ]
    return [
        sa.CheckConstraint(
            f"{column} IS NULL OR {condition}", name=f"ck_{table}_{column}_{suffix}"
        )
        for column, condition, suffix in bounds
    ]


def _task_lifecycles() -> list[SchemaItem]:
    return [
        _int("workspace_id"),
        _uuid("id"),
        _uuid("agent_id"),
        _uuid("project_id"),
        _uuid("ticket_id", nullable=True),
        _uuid("parent_task_id", nullable=True),
        _uuid("goal_id", nullable=True),
        _column("owner_user_id", _exact_string(256), False),
        _int("state", small=True),
        _int("priority", small=True),
        _int("form_factor", small=True),
        _int("execution_mode", small=True),
        _column("title", _binary(1_024), False),
        _column("change_summary", _binary(2_048), False),
        _column("result_summary", _binary(4_096), True),
        _int("source_kind", nullable=True, small=True),
        _column("source_url", _binary(1_024), True),
        _uuid("requester_session_id", nullable=True),
        _uuid("worker_session_id", nullable=True),
        _uuid("host_id", nullable=True),
        _column("blocker_group_key", _exact_string(128), True),
        _column("last_card_hash", _binary(32), True),
        _int("stall_restart_count", small=True),
        _int("last_progress_at"),
        _int("created_at"),
        _int("updated_at"),
        sa.PrimaryKeyConstraint("workspace_id", "id"),
        *_sqlite_checks(
            "omni_task_lifecycles",
            text_chars={"owner_user_id": 256, "blocker_group_key": 128},
            binary_bytes={
                "title": 1_024,
                "change_summary": 2_048,
                "result_summary": 4_096,
                "source_url": 1_024,
                "last_card_hash": 32,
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
    ]


def _handoffs() -> list[SchemaItem]:
    return [
        _int("workspace_id"),
        _uuid("id"),
        _uuid("source_task_id"),
        _uuid("source_agent_id"),
        _uuid("target_agent_id"),
        _uuid("target_ticket_id", nullable=True),
        _int("state", small=True),
        _int("dispatched_at"),
        _int("last_heartbeat_at"),
        _column("retry_count", sa.Integer(), False),
        _column("result_summary", _binary(4_096), True),
        _int("updated_at"),
        sa.PrimaryKeyConstraint("workspace_id", "id"),
        *_sqlite_checks(
            "omni_handoffs",
            text_chars={},
            binary_bytes={"result_summary": 4_096},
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
    ]


def _system_notices() -> list[SchemaItem]:
    return [
        _int("workspace_id"),
        _uuid("id"),
        _column("owner_user_id", _exact_string(256), False),
        _uuid("agent_id", nullable=True),
        _int("notice_kind", small=True),
        _column("group_key", _exact_string(128), False),
        _int("severity", small=True),
        _int("status", small=True),
        _column("title", _binary(1_024), False),
        _column("message", _binary(4_096), False),
        _int("action_kind", nullable=True, small=True),
        _column("metadata_json", _binary(4_096), False),
        _int("created_at"),
        _int("updated_at"),
        _int("resolved_at", nullable=True),
        sa.PrimaryKeyConstraint("workspace_id", "id"),
        *_sqlite_checks(
            "omni_system_notices",
            text_chars={"owner_user_id": 256, "group_key": 128},
            binary_bytes={"title": 1_024, "message": 4_096, "metadata_json": 4_096},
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
    ]


def _needs_you_items() -> list[SchemaItem]:
    return [
        _int("workspace_id"),
        _uuid("id"),
        _column("owner_user_id", _exact_string(256), False),
        _uuid("agent_id", nullable=True),
        _uuid("task_id", nullable=True),
        _uuid("session_id", nullable=True),
        _uuid("requester_session_id", nullable=True),
        _int("item_kind", small=True),
        _column("group_key", _exact_string(128), True),
        _int("status", small=True),
        _column("prompt_ref", _exact_string(128), True),
        _column("title", _binary(1_024), False),
        _column("body", _binary(4_096), False),
        _column("options_json", _binary(4_096), False),
        _column("answer_json", _binary(4_096), True),
        _int("created_at"),
        _int("updated_at"),
        _int("resolved_at", nullable=True),
        sa.PrimaryKeyConstraint("workspace_id", "id"),
        *_sqlite_checks(
            "omni_needs_you_items",
            text_chars={"owner_user_id": 256, "group_key": 128, "prompt_ref": 128},
            binary_bytes={
                "title": 1_024,
                "body": 4_096,
                "options_json": 4_096,
                "answer_json": 4_096,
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
    ]


# Each table's definition and its secondary indexes, in creation order.
_TABLES: dict[str, tuple[Callable[[], list[SchemaItem]], dict[str, list[str]]]] = {
    "omni_task_lifecycles": (
        _task_lifecycles,
        {
            "ix_omni_task_lifecycles_ws_owner_updated": [
                "workspace_id",
                "owner_user_id",
                "updated_at",
                "id",
            ],
            "ix_omni_task_lifecycles_ws_owner_state": [
                "workspace_id",
                "owner_user_id",
                "state",
                "updated_at",
                "id",
            ],
            "ix_omni_task_lifecycles_ws_agent_state": [
                "workspace_id",
                "agent_id",
                "state",
                "updated_at",
                "id",
            ],
            "ix_omni_task_lifecycles_ws_goal": [
                "workspace_id",
                "goal_id",
                "state",
                "updated_at",
                "id",
            ],
            "ix_omni_task_lifecycles_ws_worker": ["workspace_id", "worker_session_id", "id"],
            "ix_omni_task_lifecycles_ws_blocker": [
                "workspace_id",
                "owner_user_id",
                "blocker_group_key",
                "state",
                "id",
            ],
            "ix_omni_task_lifecycles_ws_group_state": [
                "workspace_id",
                "blocker_group_key",
                "state",
                "id",
            ],
            "ix_omni_task_lifecycles_ws_parent": ["workspace_id", "parent_task_id", "id"],
            "ix_omni_task_lifecycles_ws_state_progress": [
                "workspace_id",
                "state",
                "last_progress_at",
                "id",
            ],
        },
    ),
    "omni_handoffs": (
        _handoffs,
        {
            "ix_omni_handoffs_ws_source_task": ["workspace_id", "source_task_id", "state", "id"],
            "ix_omni_handoffs_ws_target_agent": ["workspace_id", "target_agent_id", "state", "id"],
        },
    ),
    "omni_system_notices": (
        _system_notices,
        {
            "ix_omni_system_notices_ws_owner_status": [
                "workspace_id",
                "owner_user_id",
                "status",
                "updated_at",
                "id",
            ],
            "ix_omni_system_notices_ws_group": [
                "workspace_id",
                "owner_user_id",
                "group_key",
                "status",
                "id",
            ],
        },
    ),
    "omni_needs_you_items": (
        _needs_you_items,
        {
            "ix_omni_needs_you_ws_owner_status": [
                "workspace_id",
                "owner_user_id",
                "status",
                "created_at",
                "id",
            ],
            "ix_omni_needs_you_ws_task": ["workspace_id", "task_id", "status", "id"],
            "ix_omni_needs_you_ws_session": ["workspace_id", "session_id", "status", "id"],
            "ix_omni_needs_you_ws_group": [
                "workspace_id",
                "owner_user_id",
                "group_key",
                "status",
                "id",
            ],
        },
    ),
}


def _index_names(table: str) -> set[str]:
    indexes = sa.inspect(op.get_bind()).get_indexes(table)
    return {name for index in indexes if (name := index["name"]) is not None}


def upgrade() -> None:
    """Create each missing orchestration table and index."""
    for table, (definition, indexes) in _TABLES.items():
        if not sa.inspect(op.get_bind()).has_table(table):
            op.create_table(table, *definition())
        existing = _index_names(table)
        for name, columns in indexes.items():
            if name not in existing:
                op.create_index(name, table, columns, unique=False)


def downgrade() -> None:
    """Drop the orchestration tables and every record in them."""
    for table, (_definition, indexes) in reversed(_TABLES.items()):
        if not sa.inspect(op.get_bind()).has_table(table):
            continue
        existing = _index_names(table)
        for name in indexes:
            if name in existing:
                op.drop_index(name, table_name=table)
        op.drop_table(table)
