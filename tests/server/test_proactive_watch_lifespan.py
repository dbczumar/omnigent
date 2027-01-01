"""The app lifespan re-arms active live watches on startup and stops their timers on shutdown."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.omni_agents.proactive.live_watch import LiveWatchManager
from omnigent.omni_agents.proactive.models import LiveWatchKind, LiveWatchRecord, LiveWatchState
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore


def _active_watch(watch_id: str) -> LiveWatchRecord:
    return LiveWatchRecord(
        id=watch_id,
        agent_id="agent-1",
        kind=LiveWatchKind.INCIDENT,
        target_ref=f"incident:{watch_id}",
        source="pagerduty",
        title=f"Watch {watch_id}",
        check_interval_seconds=120,
        ttl_seconds=3600,
        created_at=int(time.time()),
    )


def test_the_app_lifespan_rearms_watches_on_startup_and_stops_them_on_shutdown(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> None:
    artifacts = LocalArtifactStore(str(tmp_path / "artifacts"))
    app: FastAPI = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifacts,
        agent_cache=AgentCache(artifact_store=artifacts, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
    )
    store: ProactiveStore = app.state.omni_proactive_store
    manager: LiveWatchManager = app.state.omni_proactive_watch_manager
    store.create_live_watch(_active_watch("survivor"))

    with TestClient(app):
        assert manager.armed_watch_ids == {"survivor"}

    assert manager.armed_watch_ids == frozenset()
    survivor = store.get_live_watch("survivor")
    assert survivor is not None and survivor.state is LiveWatchState.ACTIVE
