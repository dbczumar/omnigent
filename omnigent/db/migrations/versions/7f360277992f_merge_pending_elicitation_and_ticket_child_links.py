"""Merge the pending-elicitation and ticket child-link schema branches.

Revision ID: 7f360277992f
Revises: 9c27d4e8b6a1, b27c1d4e5f60

Both parent revisions remain unchanged. Upgrade and downgrade only reconcile
Alembic's version rows; the merge itself changes no application schema or data.
"""

from __future__ import annotations

revision: str = "7f360277992f"
down_revision: tuple[str, ...] = ("9c27d4e8b6a1", "b27c1d4e5f60")
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    """Join the independently applied parent revisions."""


def downgrade() -> None:
    """Restore both parent version markers without undoing either schema."""
