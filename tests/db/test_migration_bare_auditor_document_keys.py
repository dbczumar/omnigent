"""The auditor's beta documents move between prefixed and bare keys."""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import Engine

from omnigent.db.beta_factory_models import SqlBetaFactoryDoc
from omnigent.db.utils import _get_current_db_revision
from tests.db.test_migration_beta_events_purge_index import _migrate
from tests.db.test_migration_beta_events_purge_index import engine as engine

_PREVIOUS = "c5a8d2f7e1b6"
_REVISION = "b7d3f1a9c2e4"
_ACTION, _BLOCK, _APPROVAL = 161, 162, 160
_ACTION_ID, _FINGERPRINT = "a" * 32, "b" * 64

_DOCS = SqlBetaFactoryDoc.__table__


@pytest.fixture
def project() -> str:
    return uuid.uuid4().hex


def _row(project: str, kind: int, key: bytes, payload: dict[str, object]) -> dict[str, object]:
    return {
        "workspace_id": 0,
        "project_id": project,
        "kind": kind,
        "doc_key": key,
        "payload": payload,
        "updated_at": 42,
        "expires_day": None,
    }


def _stored(engine: Engine, project: str) -> dict[tuple[int, bytes], dict[str, object]]:
    with engine.connect() as connection:
        rows = connection.execute(
            sa.select(_DOCS.c.kind, _DOCS.c.doc_key, _DOCS.c.payload).where(
                _DOCS.c.project_id == project
            )
        ).all()
    return {(row.kind, bytes(row.doc_key)): row.payload for row in rows}


def _seed(engine: Engine, *rows: dict[str, object]) -> None:
    with engine.begin() as connection:
        connection.execute(_DOCS.insert(), list(rows))


def test_upgrade_strips_the_prefixes_and_downgrade_restores_them(
    db_uri: str, engine: Engine, project: str
) -> None:
    _migrate(db_uri, engine, command.downgrade, _PREVIOUS)
    # A standing approval whose key happens to start like a history key is not touched.
    other_key = b"action:" + b"c" * 32
    _seed(
        engine,
        _row(project, _ACTION, f"action:{_ACTION_ID}".encode(), {"v": 1, "id": _ACTION_ID}),
        _row(project, _BLOCK, f"blocked:{_FINGERPRINT}".encode(), {"v": 1, "by": "a"}),
        _row(project, _APPROVAL, other_key, {"v": 1}),
    )
    prefixed = _stored(engine, project)

    _migrate(db_uri, engine, command.upgrade, _REVISION)
    assert _get_current_db_revision(engine) == _REVISION
    assert _stored(engine, project) == {
        (_ACTION, _ACTION_ID.encode()): {"v": 1, "id": _ACTION_ID},
        (_BLOCK, _FINGERPRINT.encode()): {"v": 1, "by": "a"},
        (_APPROVAL, other_key): {"v": 1},
    }

    _migrate(db_uri, engine, command.downgrade, _PREVIOUS)
    assert _get_current_db_revision(engine) == _PREVIOUS
    assert _stored(engine, project) == prefixed


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_a_key_already_in_the_target_form_wins_so_a_rerun_is_safe(
    db_uri: str, engine: Engine, project: str, direction: str
) -> None:
    upgrading = direction == "upgrade"
    start = _PREVIOUS if upgrading else _REVISION
    _migrate(db_uri, engine, command.downgrade, _PREVIOUS)
    _migrate(db_uri, engine, command.upgrade, start)
    bare, prefixed = _FINGERPRINT.encode(), f"blocked:{_FINGERPRINT}".encode()
    target, source = (bare, prefixed) if upgrading else (prefixed, bare)
    # A retried run finds the key in both forms: the copy already rewritten is kept.
    _seed(
        engine,
        _row(project, _BLOCK, target, {"v": 1, "copy": "rewritten"}),
        _row(project, _BLOCK, source, {"v": 1, "copy": "original"}),
    )
    if upgrading:
        _migrate(db_uri, engine, command.upgrade, _REVISION)
    else:
        _migrate(db_uri, engine, command.downgrade, _PREVIOUS)
    assert _stored(engine, project) == {(_BLOCK, target): {"v": 1, "copy": "rewritten"}}
