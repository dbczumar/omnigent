"""Tests for the hosts load-sample migration (m2c3d4e5f6a7).

Verifies that the migration follows its parent, adds nullable
``load_sample`` and ``load_sample_at`` columns to ``hosts`` at head, and that
downgrading removes them again without touching the rest of the row.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Engine

from omnigent.db.utils import (
    _build_alembic_config,
    clear_engine_cache,
    get_or_create_engine,
)

_REVISION = "m2c3d4e5f6a7"
_PREVIOUS = "7c3e9a1d4b20"


@pytest.fixture
def db_engine(tmp_path: Path) -> Iterator[Engine]:
    """Fresh SQLite database with the full migration chain applied."""
    engine = get_or_create_engine(f"sqlite:///{tmp_path / 'load.db'}")
    try:
        yield engine
    finally:
        clear_engine_cache()


def test_migration_follows_its_parent(tmp_path: Path) -> None:
    config = _build_alembic_config(f"sqlite:///{tmp_path / 'heads.db'}")
    assert ScriptDirectory.from_config(config).get_revision(_REVISION).down_revision == _PREVIOUS


def test_load_sample_columns_exist_at_head(db_engine: Engine) -> None:
    columns = {column["name"]: column for column in sa.inspect(db_engine).get_columns("hosts")}
    assert isinstance(columns["load_sample"]["type"], sa.Text)
    assert columns["load_sample"]["nullable"]
    assert isinstance(columns["load_sample_at"]["type"], sa.Integer)
    assert columns["load_sample_at"]["nullable"]


def test_downgrade_removes_the_columns_and_upgrade_restores_them(tmp_path: Path) -> None:
    uri = f"sqlite:///{tmp_path / 'roundtrip.db'}"
    engine = get_or_create_engine(uri)
    config = _build_alembic_config(uri)
    try:
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.downgrade(config, _PREVIOUS)
        names = {column["name"] for column in sa.inspect(engine).get_columns("hosts")}
        assert "load_sample" not in names
        assert "load_sample_at" not in names
        assert "configured_harnesses" in names

        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
        names = {column["name"] for column in sa.inspect(engine).get_columns("hosts")}
        assert {"load_sample", "load_sample_at"} <= names
    finally:
        engine.dispose()
        clear_engine_cache()
