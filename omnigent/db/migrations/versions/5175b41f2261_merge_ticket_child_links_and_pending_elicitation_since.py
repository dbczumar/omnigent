"""Merge the ticket child links and pending elicitation period schema branches.

Revision ID: 5175b41f2261
Revises: b27c1d4e5f60, 9c27d4e8b6a1

Both parent revisions remain unchanged. Upgrade and downgrade only reconcile
Alembic's version rows; the merge itself changes no application schema or data.
"""

from __future__ import annotations

revision: str = "5175b41f2261"
down_revision: tuple[str, ...] = ("b27c1d4e5f60", "9c27d4e8b6a1")
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    """Join the independently applied parent revisions."""


def downgrade() -> None:
    """Restore both parent version markers without undoing either schema."""
