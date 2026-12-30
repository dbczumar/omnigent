"""add build_commit to hosts

Revision ID: 7c3e9a1d4b20
Revises: 5175b41f2261
Create Date: 2026-12-30 00:00:00.000000

Adds ``hosts.build_commit``, the commit a host reported in its last
``host.hello`` frame. Every replica reads it from the row, so a replica
that doesn't hold the host's tunnel can still report the host's build.
NULL means the host has not reported one since its latest connect.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7c3e9a1d4b20"
down_revision: str | None = "5175b41f2261"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the nullable ``build_commit`` column to ``hosts``.

    Batch mode so the DDL runs on SQLite too, and so the project's
    migration-safety test (which requires every schema change to go
    through ``batch_alter_table``) passes.
    """
    with op.batch_alter_table("hosts") as batch_op:
        batch_op.add_column(sa.Column("build_commit", sa.String(64), nullable=True))


def downgrade() -> None:
    """Drop the ``build_commit`` column from ``hosts``.

    Batch mode so ``DROP COLUMN`` works on SQLite.
    """
    with op.batch_alter_table("hosts") as batch_op:
        batch_op.drop_column("build_commit")
