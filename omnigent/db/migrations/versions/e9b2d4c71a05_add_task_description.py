"""Add nullable description column to omni_task_lifecycles.

Revision ID: e9b2d4c71a05
Revises: f4c8e2a91b3d

Stores the task's original description ("What done looks like" / acceptance
criteria) separately from ``change_summary``, so lifecycle transitions such as
budget pauses and unblocks do not overwrite the task instructions before a
worker runs.

Deploy the schema before the application writer or any reader that selects
``omni_task_lifecycles.description``. Older servers never name this column,
though an older binary may refuse startup if its revision check does not
recognize this revision.
To roll back, stop servers running this build, downgrade to ``f4c8e2a91b3d``
with this migration-aware build, then start the older release. Downgrade drops
``description`` on SQLite, PostgreSQL, and MySQL; on Cloudflare D1 it keeps the
column because a table rebuild is not atomic and older code never names it.
Each direction inspects the schema first, so committed, unstamped DDL can be
retried.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "e9b2d4c71a05"
down_revision: str | None = "f4c8e2a91b3d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_D1 = "cloudflare_d1"
_SQLITE_FAMILY = frozenset({"sqlite", _D1})
_TABLE = "omni_task_lifecycles"
_COLUMN = "description"
_MAX_BYTES = 20_480
_CHECK_NAME = "ck_omni_task_lifecycles_description_bytes"


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return False
    return any(col["name"] == column for col in inspector.get_columns(table))


def _has_check(table: str, name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return False
    return any(ck.get("name") == name for ck in inspector.get_check_constraints(table))


def _binary_type() -> sa.types.TypeEngine[bytes]:
    if op.get_bind().dialect.name == "mysql":
        return mysql.VARBINARY(_MAX_BYTES)
    return sa.LargeBinary()


def upgrade() -> None:
    """Add nullable ``description`` column to ``omni_task_lifecycles``."""
    if _has_column(_TABLE, _COLUMN):
        return
    if op.get_bind().dialect.name in _SQLITE_FAMILY:
        op.execute(
            f"ALTER TABLE {_TABLE} ADD COLUMN {_COLUMN} BLOB "
            f"CONSTRAINT {_CHECK_NAME} "
            f"CHECK ({_COLUMN} IS NULL OR length(CAST({_COLUMN} AS BLOB)) <= {_MAX_BYTES})"
        )
    else:
        op.add_column(_TABLE, sa.Column(_COLUMN, _binary_type(), nullable=True))


def downgrade() -> None:
    """Drop ``description`` from ``omni_task_lifecycles``."""
    bind = op.get_bind()
    if bind.dialect.name == _D1 or not _has_column(_TABLE, _COLUMN):
        return
    if bind.dialect.name == "sqlite" and not getattr(
        bind.connection.driver_connection, "in_transaction", False
    ):
        # Keep the batch table rebuild and the version stamp in one transaction.
        bind.exec_driver_sql("BEGIN")
    with op.batch_alter_table(_TABLE) as batch_op:
        if bind.dialect.name in _SQLITE_FAMILY and _has_check(_TABLE, _CHECK_NAME):
            batch_op.drop_constraint(_CHECK_NAME, type_="check")
        batch_op.drop_column(_COLUMN)
