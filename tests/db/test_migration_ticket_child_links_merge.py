"""The merge revision joins the ticket child links and pending elicitation branches."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

from omnigent.db.utils import _build_alembic_config
from tests._helpers.migrations import migration_connection, scratch_migration_engine

_PARENT = "ca0c0455121a"
_CHILD_LINKS_REVISION = "b27c1d4e5f60"
_PENDING_SINCE_REVISION = "9c27d4e8b6a1"
_MERGE_REVISION = "5175b41f2261"


def _migrate(engine: sa.Engine, step: str, target: str) -> None:
    config = _build_alembic_config(engine.url.render_as_string(hide_password=False))
    with migration_connection(engine) as connection:
        config.attributes["connection"] = connection
        getattr(command, step)(config, target)


def _versions(engine: sa.Engine) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalars()
        )


@pytest.mark.parametrize(
    "starting_revision",
    [_PARENT, _CHILD_LINKS_REVISION, _PENDING_SINCE_REVISION],
    ids=["before-both", "child-links-branch", "pending-since-branch"],
)
def test_merge_reconciles_child_links_and_pending_since_branches(
    tmp_path: Path, starting_revision: str
) -> None:
    """A database on either branch, or neither, gains both schemas and one version row."""
    root_uri = os.environ.get("OMNIGENT_TEST_DB_URI")
    if sa.engine.make_url(root_uri or "sqlite://").get_backend_name() == "cockroachdb":
        pytest.skip("CockroachDB bootstraps from metadata, not historical DDL")
    with scratch_migration_engine(
        tmp_path / "merge.db", starting_revision, root_uri=root_uri
    ) as engine:
        _migrate(engine, "upgrade", _MERGE_REVISION)

        inspector = sa.inspect(engine)
        assert {"child_refs", "parent_ref"} <= {
            c["name"] for c in inspector.get_columns("project_tickets")
        }
        assert "pending_elicitation_since" in {
            c["name"] for c in inspector.get_columns("omnigent_conversation_metadata")
        }
        assert _versions(engine) == {_MERGE_REVISION}

        _migrate(engine, "downgrade", _CHILD_LINKS_REVISION)
        assert _versions(engine) == {_CHILD_LINKS_REVISION, _PENDING_SINCE_REVISION}
