"""Key the auditor's beta documents by bare id.

Revision ID: b7d3f1a9c2e4
Revises: c5a8d2f7e1b6

The auditor's self-edit history (beta kind 161) was keyed ``action:<id>`` and its
do-not-redo blocks (kind 162) ``blocked:<fingerprint>``. The kind already tells the
two apart, so the keys drop the prefix and hold only the id. Upgrade rewrites those two
kinds' keys in ``beta_factory_docs``; downgrade adds the prefixes back. Payloads are
sealed independently of their key, so they are left untouched.

Stop servers running an older build before upgrading: they read and write the prefixed
keys, and would not find the rewritten documents. To roll back, stop servers running
this build, downgrade to ``c5a8d2f7e1b6``, then start the older release. Both directions
skip keys already in the target form, so an interrupted run can be retried. When a key
exists in both forms, the one already in the target form is kept and the other dropped:
an action id is never reused, and two blocks of one fingerprint are the same block.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7d3f1a9c2e4"
down_revision: str | None = "c5a8d2f7e1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Beta kind code -> the key prefix its documents had before this revision.
AUDITOR_KEY_PREFIXES: dict[int, bytes] = {161: b"action:", 162: b"blocked:"}
_BATCH = 500

_docs = sa.table(
    "beta_factory_docs",
    sa.column("workspace_id"),
    sa.column("project_id"),
    sa.column("kind"),
    sa.column("doc_key", sa.LargeBinary()),
)


def _rewrite_keys(kind: int, rewrite: Callable[[bytes], bytes | None]) -> None:
    """Rewrite each *kind* key *rewrite* maps to a new key; ``None`` keeps it."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.select(_docs.c.workspace_id, _docs.c.project_id, _docs.c.doc_key).where(
            _docs.c.kind == kind
        )
    ).all()
    existing = {(row.workspace_id, bytes(row.project_id), bytes(row.doc_key)) for row in rows}
    updates: list[dict[str, object]] = []
    deletes: list[dict[str, object]] = []
    for row in rows:
        old_key = bytes(row.doc_key)
        new_key = rewrite(old_key)
        if new_key is None:
            continue
        params = {
            "w": row.workspace_id,
            "p": row.project_id,
            "old": old_key,
            "new": new_key,
        }
        if (row.workspace_id, bytes(row.project_id), new_key) in existing:
            deletes.append(params)
        else:
            updates.append(params)
    match = sa.and_(
        _docs.c.workspace_id == sa.bindparam("w"),
        _docs.c.project_id == sa.bindparam("p"),
        _docs.c.kind == kind,
        _docs.c.doc_key == sa.bindparam("old", type_=sa.LargeBinary()),
    )
    for batch_start in range(0, len(deletes), _BATCH):
        bind.execute(sa.delete(_docs).where(match), deletes[batch_start : batch_start + _BATCH])
    update = (
        sa.update(_docs).where(match).values(doc_key=sa.bindparam("new", type_=sa.LargeBinary()))
    )
    for batch_start in range(0, len(updates), _BATCH):
        bind.execute(update, updates[batch_start : batch_start + _BATCH])


def upgrade() -> None:
    """Drop the ``action:``/``blocked:`` prefix from the auditor's document keys."""
    for kind, prefix in AUDITOR_KEY_PREFIXES.items():
        _rewrite_keys(
            kind,
            lambda key, prefix=prefix: (
                key.removeprefix(prefix) if key.startswith(prefix) else None
            ),
        )


def downgrade() -> None:
    """Put the ``action:``/``blocked:`` prefix back on the auditor's document keys."""
    for kind, prefix in AUDITOR_KEY_PREFIXES.items():
        _rewrite_keys(
            kind, lambda key, prefix=prefix: None if key.startswith(prefix) else prefix + key
        )
