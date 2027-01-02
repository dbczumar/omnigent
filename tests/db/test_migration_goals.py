"""Tests for the goals migration (f4c8e2a91b3d).

Covers the single-head guard, the upgrade shape, the SQLite CHECK constraints
that stand in for declared lengths and types, idempotent re-runs of both
directions, and a clean downgrade to the prior revision followed by a re-upgrade.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from types import ModuleType

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from omnigent.db.utils import _build_alembic_config, clear_engine_cache

_REVISION = "f4c8e2a91b3d"
_PARENT_REVISION = "a7c4e91f2b30"
_GOAL_ID_TABLES = {
    "project_tickets": "ix_project_tickets_goal",
    "projects": "ix_projects_goal",
    "scheduled_tasks": "ix_scheduled_tasks_goal",
}


def _upgrade(uri: str, engine: sa.Engine, revision: str) -> None:
    config = _build_alembic_config(uri)
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, revision)


def _downgrade(uri: str, engine: sa.Engine, revision: str) -> None:
    config = _build_alembic_config(uri)
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, revision)


def _revision_module() -> ModuleType:
    script = ScriptDirectory.from_config(_build_alembic_config("sqlite://"))
    module = script.get_revision(_REVISION).module
    assert isinstance(module, ModuleType)
    return module


def _call_step(engine: sa.Engine, step: str) -> None:
    """Run ``upgrade()`` or ``downgrade()`` directly, outside the revision chain.

    Alembic only runs each revision once, so this is how the re-run idempotency
    of the step itself is exercised.
    """
    module = _revision_module()
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(module, step)()


def _column_names(inspector: sa.Inspector, table: str) -> set[str]:
    return {c["name"] for c in inspector.get_columns(table)}


def _index_names(inspector: sa.Inspector, table: str) -> set[str]:
    return {i["name"] for i in inspector.get_indexes(table)}


def test_single_alembic_head() -> None:
    script = ScriptDirectory.from_config(_build_alembic_config("sqlite://"))
    heads = script.get_heads()
    assert len(heads) == 1, f"expected a single head, got {heads!r}"
    lineage = {revision.revision for revision in script.iterate_revisions(heads[0], "base")}
    assert _REVISION in lineage, f"{_REVISION!r} is not an ancestor of head {heads[0]!r}"


def test_upgrade_head_creates_goals_and_goal_id(tmp_path: Path) -> None:
    uri = f"sqlite:///{tmp_path / 'goals.db'}"
    engine = sa.create_engine(uri)
    _upgrade(uri, engine, "head")

    inspector = sa.inspect(engine)
    assert "goals" in inspector.get_table_names()
    assert {
        "workspace_id",
        "id",
        "agent_id",
        "owner_user_id",
        "title",
        "description",
        "status",
        "priority",
        "target_date",
        "created_by",
        "created_at",
        "updated_at",
    } <= _column_names(inspector, "goals")
    pk = set(inspector.get_pk_constraint("goals")["constrained_columns"])
    assert pk == {"workspace_id", "id"}
    assert {"ix_goals_agent", "ix_goals_owner"} <= _index_names(inspector, "goals")

    for table, index_name in _GOAL_ID_TABLES.items():
        assert "goal_id" in _column_names(inspector, table), table
        assert index_name in _index_names(inspector, table), table
        goal_index = next(i for i in inspector.get_indexes(table) if i["name"] == index_name)
        assert goal_index["column_names"][:2] == ["workspace_id", "goal_id"], table

    engine.dispose()
    clear_engine_cache()


def test_sqlite_checks_reject_out_of_range_values(tmp_path: Path) -> None:
    uri = f"sqlite:///{tmp_path / 'goals_checks.db'}"
    engine = sa.create_engine(uri)
    _upgrade(uri, engine, "head")

    goal_insert = sa.text(
        "INSERT INTO goals (workspace_id, id, title, status, priority, target_date, "
        "created_by, created_at, updated_at) VALUES "
        "(0, :id, 'g', 1, 3, :target_date, 1, 1, 1)"
    )
    with engine.begin() as conn:
        conn.execute(goal_insert, {"id": uuid.uuid4().bytes, "target_date": 1_800_000_000})
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(goal_insert, {"id": uuid.uuid4().bytes, "target_date": "2027-03-01"})

    ticket_insert = sa.text(
        "INSERT INTO project_tickets (workspace_id, project_id, id, title, description, "
        "stage_id, tags, latest_update, comment_count, next_event_position, created_at, "
        "updated_at, goal_id) VALUES (0, :project_id, :id, :empty, :empty, 'todo', :empty, "
        ":empty, 0, 0, 1, 1, :goal_id)"
    )
    params = {"project_id": uuid.uuid4().bytes, "id": uuid.uuid4().bytes, "empty": b""}
    with engine.begin() as conn:
        conn.execute(ticket_insert, {**params, "id": uuid.uuid4().bytes, "goal_id": b"x" * 16})
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(ticket_insert, {**params, "goal_id": b"short"})

    engine.dispose()
    clear_engine_cache()


def test_step_reruns_are_idempotent_and_downgrade_is_clean(tmp_path: Path) -> None:
    uri = f"sqlite:///{tmp_path / 'goals_roundtrip.db'}"
    engine = sa.create_engine(uri)
    _upgrade(uri, engine, "head")

    # Re-running upgrade() on an already-migrated schema must be a no-op.
    _call_step(engine, "upgrade")
    inspector = sa.inspect(engine)
    assert "goals" in inspector.get_table_names()
    for table in _GOAL_ID_TABLES:
        assert "goal_id" in _column_names(inspector, table)

    _downgrade(uri, engine, _PARENT_REVISION)
    inspector = sa.inspect(engine)
    assert "goals" not in inspector.get_table_names()
    for table, index_name in _GOAL_ID_TABLES.items():
        assert "goal_id" not in _column_names(inspector, table), table
        assert index_name not in _index_names(inspector, table), table

    # Re-running downgrade() at the parent revision must also be a no-op.
    _call_step(engine, "downgrade")
    assert "goals" not in sa.inspect(engine).get_table_names()

    _upgrade(uri, engine, "head")
    inspector = sa.inspect(engine)
    assert "goals" in inspector.get_table_names()
    for table in _GOAL_ID_TABLES:
        assert "goal_id" in _column_names(inspector, table)

    engine.dispose()
    clear_engine_cache()
