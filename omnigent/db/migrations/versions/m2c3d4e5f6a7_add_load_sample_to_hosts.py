"""add load_sample to hosts

Revision ID: m2c3d4e5f6a7
Revises: 7c3e9a1d4b20
Create Date: 2026-12-30 00:00:00.000000

Adds ``hosts.load_sample`` and ``hosts.load_sample_at``: the host's latest load
report, written on the tunnel heartbeat. Owned-host placement runs on whichever
replica serves the request, so it reads the stored sample for a host whose
tunnel lives on another replica. NULL means the host has never reported load.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "m2c3d4e5f6a7"
down_revision: str | None = "7c3e9a1d4b20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the nullable ``load_sample`` and ``load_sample_at`` columns to ``hosts``.

    Batch mode so the DDL runs on SQLite too, as the project's migration-safety
    test requires.
    """
    with op.batch_alter_table("hosts") as batch_op:
        batch_op.add_column(sa.Column("load_sample", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("load_sample_at", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    """Drop ``load_sample_at`` and ``load_sample`` from ``hosts``."""
    with op.batch_alter_table("hosts") as batch_op:
        batch_op.drop_column("load_sample_at")
        batch_op.drop_column("load_sample")
