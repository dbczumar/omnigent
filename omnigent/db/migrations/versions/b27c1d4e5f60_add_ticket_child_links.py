"""Add ordered child tickets and their parent back-link to project tickets.

Revision ID: b27c1d4e5f60
Revises: ca0c0455121a

Adds two nullable bounded binary columns to ``project_tickets``:

- ``child_refs``: a parent's ordered child tickets, on any project, each packed as
  its project id then ticket id (32 raw bytes), at most 64 of them.
- ``parent_ref``: a child's back-link to its parent, packed the same way.

Children don't store their own position: the parent's list is the order, so a
reorder rewrites one row. Neither column has a default or an index; both are read
by primary key. SQLite-family checks bound their sizes and match
``sqlite_value_checks``. Every step checks the schema, so an interrupted attempt can
be retried.

Deployment order: the columns are new and nullable, and the models leave them out of
inserts when unset, so this schema can deploy before the code that reads them, and
older servers keep working. Rollback keeps the columns and their values; a later
migration can drop them once they are known to be unused.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import VARBINARY

revision: str = "b27c1d4e5f60"
down_revision: str | None = "ca0c0455121a"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None

_TABLE = "project_tickets"
_COLUMNS = {"child_refs": 2_048, "parent_ref": 32}
_SQLITE_FAMILY = frozenset({"sqlite", "cloudflare_d1"})


def _publish_schema_changes() -> None:
    """Commit each CockroachDB schema step before starting the next one."""
    bind = op.get_bind()
    if bind.dialect.name == "cockroachdb":
        bind.commit()
        bind.execute(sa.text("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"))


def upgrade() -> None:
    _publish_schema_changes()
    for column, max_bytes in _COLUMNS.items():
        existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}
        if column in existing:
            continue
        if op.get_bind().dialect.name in _SQLITE_FAMILY:
            # Inline checks preserve the table and match sqlite_value_checks.
            op.execute(
                f"ALTER TABLE {_TABLE} ADD COLUMN {column} BLOB "
                f"CONSTRAINT ck_{_TABLE}_{column}_bytes "
                f"CHECK ({column} IS NULL OR length(CAST({column} AS BLOB)) <= {max_bytes})"
            )
        else:
            op.add_column(
                _TABLE,
                sa.Column(
                    column,
                    sa.LargeBinary().with_variant(VARBINARY(max_bytes), "mysql"),
                    nullable=True,
                ),
            )
        _publish_schema_changes()


def downgrade() -> None:
    # Compatibility rollback retains additive schema and data until staged cleanup.
    pass
