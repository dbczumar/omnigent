"""Add the goals table and nullable goal_id logical FK columns.

Revision ID: f4c8e2a91b3d
Revises: 9c27d4e8b6a1

Adds the ``goals`` table (agent-scoped and personal cross-agent goals) and
nullable indexed ``goal_id`` columns on ``project_tickets``, ``projects``, and
``scheduled_tasks``. No database-level foreign keys are added (Rule R032);
unlinking on goal deletion is application-owned.

Deploy the schema before the application writer or any reader that selects
``goals`` or ``goal_id``. Older servers never name the new table or columns,
but an older binary may refuse startup when its revision check does not
recognize this revision.
To roll back, stop servers running the goal-aware build, downgrade to
9c27d4e8b6a1 with this migration-aware build, then start the older release.
Downgrade drops the ``goals`` table, the ``goal_id`` columns, and their goal
links, except on Cloudflare D1: D1 keeps the ``goal_id`` columns and their
CHECKs because a table rebuild is not atomic, and older code never names them.
The ``goals`` table and the goal indexes are dropped on every dialect.
Each direction inspects the schema first, so committed, unstamped DDL can be retried.

Migrations must not import live model classes, so the UUID column type is
declared here.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "f4c8e2a91b3d"
down_revision: str | None = "9c27d4e8b6a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_D1 = "cloudflare_d1"
_SQLITE_FAMILY = frozenset({"sqlite", _D1})

_GOAL_ID_TABLES: tuple[tuple[str, str, list[str]], ...] = (
    (
        "project_tickets",
        "ix_project_tickets_goal",
        ["workspace_id", "goal_id", "project_id", "created_at", "id"],
    ),
    (
        "projects",
        "ix_projects_goal",
        ["workspace_id", "goal_id", "created_at", "id"],
    ),
    (
        "scheduled_tasks",
        "ix_scheduled_tasks_goal",
        ["workspace_id", "goal_id", "id"],
    ),
)

# SQLite and D1 enforce neither declared lengths nor column types, so these
# mirror ``sqlite_value_checks`` in the models: same names, same semantics.
_GOAL_SQLITE_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "ck_goals_owner_user_id_bytes",
        "owner_user_id IS NULL OR length(CAST(owner_user_id AS BLOB)) <= 512",
    ),
    ("ck_goals_title_bytes", "title IS NULL OR length(CAST(title AS BLOB)) <= 1024"),
    ("ck_goals_id_uuid", "id IS NULL OR length(CAST(id AS BLOB)) = 16"),
    ("ck_goals_agent_id_uuid", "agent_id IS NULL OR length(CAST(agent_id AS BLOB)) = 16"),
    ("ck_goals_workspace_id_integer", "workspace_id IS NULL OR typeof(workspace_id) = 'integer'"),
    ("ck_goals_status_integer", "status IS NULL OR typeof(status) = 'integer'"),
    ("ck_goals_priority_integer", "priority IS NULL OR typeof(priority) = 'integer'"),
    ("ck_goals_target_date_integer", "target_date IS NULL OR typeof(target_date) = 'integer'"),
    ("ck_goals_created_by_integer", "created_by IS NULL OR typeof(created_by) = 'integer'"),
    ("ck_goals_created_at_integer", "created_at IS NULL OR typeof(created_at) = 'integer'"),
    ("ck_goals_updated_at_integer", "updated_at IS NULL OR typeof(updated_at) = 'integer'"),
)


def _uuid16_type() -> sa.LargeBinary:
    """Return the 16-byte id column type: BLOB, or fixed BINARY(16) on MySQL."""
    return sa.LargeBinary().with_variant(mysql.BINARY(16), "mysql")


def _goal_id_check_name(table: str) -> str:
    return f"ck_{table}_goal_id_uuid"


def _has_table(table: str) -> bool:
    return table in set(sa.inspect(op.get_bind()).get_table_names())


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def _has_index(table: str, index_name: str) -> bool:
    return any(i["name"] == index_name for i in sa.inspect(op.get_bind()).get_indexes(table))


def _has_check(table: str, check_name: str) -> bool:
    return any(
        c["name"] == check_name for c in sa.inspect(op.get_bind()).get_check_constraints(table)
    )


def upgrade() -> None:
    """Create ``goals`` and add indexed ``goal_id`` columns."""
    sqlite_family = op.get_bind().dialect.name in _SQLITE_FAMILY
    if not _has_table("goals"):
        sqlite_checks = (
            [sa.CheckConstraint(expr, name=name) for name, expr in _GOAL_SQLITE_CHECKS]
            if sqlite_family
            else []
        )
        op.create_table(
            "goals",
            sa.Column("workspace_id", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("id", _uuid16_type(), nullable=False),
            sa.Column("agent_id", _uuid16_type(), nullable=True),
            sa.Column("owner_user_id", sa.String(128), nullable=True),
            sa.Column("title", sa.String(256), nullable=False),
            sa.Column("description", sa.LargeBinary(), nullable=True),
            sa.Column("status", sa.SmallInteger(), nullable=False, server_default="1"),
            sa.Column("priority", sa.SmallInteger(), nullable=False, server_default="3"),
            sa.Column("target_date", sa.BigInteger(), nullable=True),
            sa.Column("created_by", sa.SmallInteger(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.BigInteger(), nullable=False),
            sa.Column("updated_at", sa.BigInteger(), nullable=False),
            sa.CheckConstraint("status IN (1, 2, 3, 4)", name="ck_goals_status"),
            sa.CheckConstraint("priority IN (1, 2, 3, 4)", name="ck_goals_priority"),
            sa.CheckConstraint("created_by IN (1, 2)", name="ck_goals_created_by"),
            *sqlite_checks,
            sa.PrimaryKeyConstraint("workspace_id", "id"),
        )
    if not _has_index("goals", "ix_goals_agent"):
        op.create_index(
            "ix_goals_agent",
            "goals",
            ["workspace_id", "agent_id", "status", "updated_at", "id"],
            unique=False,
        )
    if not _has_index("goals", "ix_goals_owner"):
        op.create_index(
            "ix_goals_owner",
            "goals",
            ["workspace_id", "owner_user_id", "agent_id", "status", "updated_at", "id"],
            unique=False,
        )

    for table, index_name, index_cols in _GOAL_ID_TABLES:
        if not _has_column(table, "goal_id"):
            if sqlite_family:
                op.execute(
                    f"ALTER TABLE {table} ADD COLUMN goal_id BLOB "
                    f"CONSTRAINT {_goal_id_check_name(table)} "
                    "CHECK (goal_id IS NULL OR "
                    "(typeof(goal_id) = 'blob' AND length(goal_id) = 16))"
                )
            else:
                op.add_column(table, sa.Column("goal_id", _uuid16_type(), nullable=True))
        if not _has_index(table, index_name):
            op.create_index(index_name, table, index_cols, unique=False)


def downgrade() -> None:
    """Drop ``goal_id`` columns/indexes and the ``goals`` table."""
    bind = op.get_bind()
    for table, index_name, _ in reversed(_GOAL_ID_TABLES):
        if _has_index(table, index_name):
            op.drop_index(index_name, table_name=table)
        # D1 keeps the column: a table rebuild is not atomic, and no older code names it.
        if bind.dialect.name == _D1 or not _has_column(table, "goal_id"):
            continue
        if bind.dialect.name == "sqlite" and not getattr(
            bind.connection.driver_connection, "in_transaction", False
        ):
            # Keep the batch table rebuild and the version stamp in one transaction.
            bind.exec_driver_sql("BEGIN")
        with op.batch_alter_table(table) as batch_op:
            if bind.dialect.name in _SQLITE_FAMILY and _has_check(
                table, _goal_id_check_name(table)
            ):
                batch_op.drop_constraint(_goal_id_check_name(table), type_="check")
            batch_op.drop_column("goal_id")

    if _has_table("goals"):
        if _has_index("goals", "ix_goals_owner"):
            op.drop_index("ix_goals_owner", table_name="goals")
        if _has_index("goals", "ix_goals_agent"):
            op.drop_index("ix_goals_agent", table_name="goals")
        op.drop_table("goals")
