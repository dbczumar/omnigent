"""Tests for the approval_verdict item type migration (n3d4e5f6a7b8).

The migration is the single head, admits item type 12 at head, and its
downgrade refuses while a verdict row exists, then restores the narrower check.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory

from omnigent.db.utils import _build_alembic_config, clear_engine_cache, get_or_create_engine
from omnigent.entities import ApprovalVerdictData, NewConversationItem
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_REVISION = "n3d4e5f6a7b8"
_PREVIOUS = "m2c3d4e5f6a7"


def _verdict() -> NewConversationItem:
    return NewConversationItem(
        type="approval_verdict",
        response_id="elicit_e1",
        data=ApprovalVerdictData(
            elicitation_id="e1",
            action="accept",
            request={"type": "response.elicitation_request", "elicitation_id": "e1"},
        ),
    )


def test_migration_is_the_single_head(tmp_path: Path) -> None:
    config = _build_alembic_config(f"sqlite:///{tmp_path / 'heads.db'}")
    assert ScriptDirectory.from_config(config).get_heads() == [_REVISION]


def test_verdicts_persist_at_head_and_block_the_downgrade_until_removed(tmp_path: Path) -> None:
    uri = f"sqlite:///{tmp_path / 'verdicts.db'}"
    engine = get_or_create_engine(uri)
    config = _build_alembic_config(uri)
    try:
        store = SqlAlchemyConversationStore(uri)
        conv = store.create_conversation()
        store.append(conv.id, [_verdict()])
        [item] = [i for i in store.list_items(conv.id).data if i.type == "approval_verdict"]
        assert isinstance(item.data, ApprovalVerdictData)
        assert item.data.action == "accept"

        with engine.begin() as conn:
            config.attributes["connection"] = conn
            with pytest.raises(RuntimeError, match="approval_verdict"):
                command.downgrade(config, _PREVIOUS)
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM conversation_items WHERE type = 12"))

        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.downgrade(config, _PREVIOUS)
        with pytest.raises(sa.exc.IntegrityError):
            store.append(conv.id, [_verdict()])

        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
        store.append(conv.id, [_verdict()])
    finally:
        engine.dispose()
        clear_engine_cache()
