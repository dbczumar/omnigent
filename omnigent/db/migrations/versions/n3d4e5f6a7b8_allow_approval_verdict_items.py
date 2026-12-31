"""Allow the approval_verdict conversation item type.

Revision ID: n3d4e5f6a7b8
Revises: m2c3d4e5f6a7

``type`` 12 records a person's answer to an approval card, so the chat keeps
what was approved or declined after a reload.

Deployment order: run this migration first. Servers already running keep
working, since they never write type 12 and the wider check accepts what they
write. Rollback: a build from before this migration can't decode a type-12
row, so going back to one needs this downgrade, which refuses while such a row
remains.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision: str = "n3d4e5f6a7b8"
down_revision: str | None = "m2c3d4e5f6a7"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None

_APPROVAL_VERDICT = 12
_OLD_CHECK = "ck_conversation_items_type"
_NEW_CHECK = "ck_conversation_items_item_type"
_ITEMS = sa.table("conversation_items", sa.column("type"))
_VERDICT_EXISTS = sa.select(_ITEMS.c.type).where(_ITEMS.c.type == _APPROVAL_VERDICT).limit(1)


def _publish_earlier_schema_changes() -> None:
    """Commit pending schema changes on CockroachDB, which can't drop a check it is adding.

    Offline SQL has no connection to commit, so a generated script keeps one transaction.
    """
    if context.is_offline_mode():
        return
    bind = op.get_bind()
    if bind.dialect.name == "cockroachdb":
        bind.commit()
        bind.execute(sa.text("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"))


def _item_checks() -> set[str] | None:
    """Name the item table's checks, or None offline, where every step runs as written.

    Tests re-stamp ``alembic_version`` back past this revision on a head schema, and
    CockroachDB test setups build the table without checks, so either name may be absent.
    """
    if context.is_offline_mode():
        return None
    inspector = sa.inspect(op.get_bind())
    checks = inspector.get_check_constraints("conversation_items")
    return {check["name"] for check in checks if check["name"] is not None}


def upgrade() -> None:
    """Replace the item type check so it also accepts approval verdicts."""
    checks = _item_checks()
    if checks is not None and _NEW_CHECK in checks:
        return
    _publish_earlier_schema_changes()
    with op.batch_alter_table("conversation_items") as batch:
        # A distinct name lets CockroachDB replace the check in one transaction.
        if checks is None or _OLD_CHECK in checks:
            batch.drop_constraint(_OLD_CHECK, type_="check")
        batch.create_check_constraint(
            _NEW_CHECK,
            "type IN (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)",
        )


def downgrade() -> None:
    """Restore the previous item type check only when no approval verdict exists."""
    if context.is_offline_mode():
        raise RuntimeError("Downgrade requires a live connection to check item types")
    if op.get_bind().execute(_VERDICT_EXISTS).first():
        raise RuntimeError("Delete approval_verdict conversation items before downgrading")
    checks = _item_checks()
    if checks is not None and _OLD_CHECK in checks:
        return
    _publish_earlier_schema_changes()
    with op.batch_alter_table("conversation_items") as batch:
        if checks is None or _NEW_CHECK in checks:
            batch.drop_constraint(_NEW_CHECK, type_="check")
        batch.create_check_constraint(
            _OLD_CHECK,
            "type IN (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11)",
        )
