"""The import dedupe lookup adds only a reversible index to existing metadata."""

from importlib import import_module

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_conversation_external_session_index_preserves_existing_rows() -> None:
    migration = import_module(
        "omnigent.db.migrations.versions.89be0c49b417_index_conversations_by_external_session"
    )
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        connection.execute(
            sa.text(
                "CREATE TABLE omnigent_conversation_metadata "
                "(workspace_id INTEGER, id BLOB, external_session_id VARCHAR(128), "
                "PRIMARY KEY (workspace_id, id))"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO omnigent_conversation_metadata VALUES (0, X'01', 'harness-session-1')"
            )
        )
        migration.upgrade()
        assert sa.inspect(connection).get_table_names() == ["omnigent_conversation_metadata"]
        indexes = sa.inspect(connection).get_indexes("omnigent_conversation_metadata")
        assert indexes == [
            {
                "name": "ix_conversation_metadata_external_session_id",
                "column_names": ["workspace_id", "external_session_id", "id"],
                "unique": 0,
                "dialect_options": {},
            }
        ]
        migration.downgrade()
        assert sa.inspect(connection).get_indexes("omnigent_conversation_metadata") == []
        assert (
            connection.execute(
                sa.text("SELECT count(*) FROM omnigent_conversation_metadata")
            ).scalar()
            == 1
        )
    engine.dispose()
