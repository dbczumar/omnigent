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

_COLUMNS = (("load_sample", sa.Text()), ("load_sample_at", sa.BigInteger()))


def _hosts_columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("hosts")}


def upgrade() -> None:
    """Add the nullable ``load_sample`` and ``load_sample_at`` columns to ``hosts``.

    Batch mode so the DDL runs on SQLite too, as the project's migration-safety
    test requires. Skips columns that exist, since tests re-stamp
    ``alembic_version`` back past this revision on a head schema.
    """
    missing = [(name, type_) for name, type_ in _COLUMNS if name not in _hosts_columns()]
    if not missing:
        return
    with op.batch_alter_table("hosts") as batch_op:
        for name, type_ in missing:
            batch_op.add_column(sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    """Drop ``load_sample_at`` and ``load_sample`` from ``hosts`` where present."""
    present = [name for name, _ in reversed(_COLUMNS) if name in _hosts_columns()]
    if not present:
        return
    with op.batch_alter_table("hosts") as batch_op:
        for name in present:
            batch_op.drop_column(name)
