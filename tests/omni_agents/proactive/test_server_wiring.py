"""The proactive REST surface mounted on a real FastAPI app, alone and via ``create_app``."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from omnigent.db.db_models import workspace_scope
from omnigent.errors import OmnigentError
from omnigent.omni_agents.agent_service import OMNI_AGENT_CONFIG_KEY
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager
from omnigent.omni_agents.proactive.notices import PersistentSystemNoticeSink
from omnigent.omni_agents.proactive.server_wiring import mount_proactive
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.auth import AuthProvider
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.inbox_item_store.sqlalchemy_store import SqlAlchemyInboxItemStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.proactive_agent_settings_store import ProactiveAgentSettingsStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

AGENT = "agent-1"
BASE = f"/v1/omni-agents/{AGENT}/proactive"


class HeaderAuthProvider(AuthProvider):
    """Treats the ``X-User`` header as the authenticated user."""

    def get_user_id(self, request) -> str | None:
        return request.headers.get("X-User")


def _with_error_handler(app: FastAPI) -> FastAPI:
    @app.exception_handler(OmnigentError)
    async def _omnigent_error(request: Request, exc: OmnigentError) -> JSONResponse:
        # The server's own handler maps every OmnigentError; this is the status path alone.
        return JSONResponse(status_code=exc.http_status, content={"detail": str(exc)})

    return app


def _bare_app(storage_location: str, auth_provider: AuthProvider | None = None) -> FastAPI:
    app = FastAPI()
    _with_error_handler(app)
    mount_proactive(app, storage_location=storage_location, auth_provider=auth_provider)
    return app


def _outcome(run_id: str = "run-1") -> dict:
    return {
        "run_id": run_id,
        "scheduled_task_id": "task-1",
        "items_found": 3,
        "tasks_filed": ["t-1"],
        "sources_read": ["jira"],
    }


def _watch() -> dict:
    return {
        "kind": "incident",
        "target_ref": "incident:123",
        "source": "pagerduty",
        "title": "Checkout incident",
    }


def test_package_import_loads_neither_fastapi_nor_the_server() -> None:
    probe = (
        "import ast, pathlib, sys\n"
        "import omnigent.omni_agents.proactive as proactive\n"
        "pkg = 'omnigent.omni_agents.proactive'\n"
        "assert f'{pkg}.routes' not in sys.modules, 'routes was imported'\n"
        "assert f'{pkg}.server_wiring' not in sys.modules, 'server_wiring was imported'\n"
        "pkg_dir = pathlib.Path(proactive.__file__).parent\n"
        "for path in sorted(pkg_dir.glob('*.py')):\n"
        "    if path.name in {'routes.py', 'server_wiring.py'}:\n"
        "        continue\n"
        "    tree = ast.parse(path.read_text())\n"
        "    for node in ast.walk(tree):\n"
        "        if isinstance(node, ast.Import):\n"
        "            names = [a.name for a in node.names]\n"
        "        elif isinstance(node, ast.ImportFrom) and node.module:\n"
        "            names = [node.module]\n"
        "        else:\n"
        "            continue\n"
        "        for name in names:\n"
        "            top = name.split('.')[0]\n"
        "            assert top != 'fastapi', f'{path.name} imports {name}'\n"
        "            assert not name.startswith('omnigent.server'), f'{path.name}: {name}'\n"
        "assert proactive.ProactiveStore is not None\n"
    )
    subprocess.run([sys.executable, "-c", probe], check=True)


def test_mount_exposes_services_on_app_state(tmp_path: Path) -> None:
    app = FastAPI()
    store = mount_proactive(app, storage_location=f"sqlite:///{tmp_path / 'p.db'}")

    assert isinstance(store, ProactiveStore)
    assert app.state.omni_proactive_store is store
    assert isinstance(app.state.omni_proactive_notice_sink, PersistentSystemNoticeSink)
    assert isinstance(app.state.omni_proactive_watch_manager, LiveWatchManager)
    assert app.state.omni_proactive_discovery_engine is not None


def test_round_trip_through_the_mounted_routes(tmp_path: Path) -> None:
    client = TestClient(_bare_app(f"sqlite:///{tmp_path / 'p.db'}"))

    posted = client.post(f"{BASE}/outcomes", json=_outcome())
    assert posted.status_code == 201
    listed = client.get(f"{BASE}/outcomes").json()
    assert listed["count"] == 1
    assert listed["outcomes"][0]["run_id"] == "run-1"

    watch = client.post(f"{BASE}/watches", json=_watch())
    assert watch.status_code == 201
    watch_id = watch.json()["watch"]["id"]
    resolved = client.post(f"{BASE}/watches/{watch_id}/resolve", json={"state": "resolved"})
    assert resolved.status_code == 200
    assert resolved.json()["watch"]["state"] == "resolved"
    assert client.get(f"{BASE}/watches").json()["count"] == 1

    scope = {"shape": "operational_specialist", "allowed_sources": ["pagerduty"]}
    assert client.put(f"{BASE}/domain-scope", json=scope).status_code == 200
    fetched = client.get(f"{BASE}/domain-scope").json()
    assert fetched["allowed_sources"] == ["pagerduty"]
    assert fetched["shape"] == "operational_specialist"


def test_unauthenticated_caller_gets_401_when_auth_is_configured(tmp_path: Path) -> None:
    client = TestClient(
        _bare_app(f"sqlite:///{tmp_path / 'p.db'}", auth_provider=HeaderAuthProvider())
    )

    assert client.get(f"{BASE}/outcomes").status_code == 401
    assert client.post(f"{BASE}/outcomes", json=_outcome()).status_code == 401
    assert client.put(f"{BASE}/domain-scope", json={"shape": "mission_owner"}).status_code == 401


def test_authenticated_caller_gets_200_when_auth_is_configured(tmp_path: Path) -> None:
    client = TestClient(
        _bare_app(f"sqlite:///{tmp_path / 'p.db'}", auth_provider=HeaderAuthProvider())
    )
    headers = {"X-User": "alice"}

    assert client.post(f"{BASE}/outcomes", json=_outcome(), headers=headers).status_code == 201
    assert client.get(f"{BASE}/outcomes", headers=headers).status_code == 200


OWNED_AGENT = "a" * 32
UNKNOWN_AGENT = "b" * 32


@pytest.fixture
def acl_app(db_uri: str, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    # The test conftest marks the run as a single-user local server, which skips the ACL.
    monkeypatch.delenv("OMNIGENT_LOCAL_SINGLE_USER", raising=False)
    agents = SqlAlchemyAgentStore(db_uri)
    permissions = SqlAlchemyPermissionStore(db_uri)
    agents.create_user_agent(OWNED_AGENT, "owned", f"{OWNED_AGENT}/bundle", owner="alice")
    permissions.ensure_user("root", is_admin=True)
    app = FastAPI()
    _with_error_handler(app)
    mount_proactive(
        app,
        storage_location=db_uri,
        auth_provider=HeaderAuthProvider(),
        permission_store=permissions,
        agent_store=agents,
    )
    return app


def test_only_the_agent_owner_or_an_admin_may_use_its_proactive_routes(acl_app: FastAPI) -> None:
    client = TestClient(acl_app)
    path = f"/v1/omni-agents/{OWNED_AGENT}/proactive/outcomes"

    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-User": "bob"}).status_code == 403
    assert client.get(path, headers={"X-User": "alice"}).status_code == 200
    assert client.get(path, headers={"X-User": "root"}).status_code == 200


def test_an_unknown_agent_is_refused_to_non_admins(acl_app: FastAPI) -> None:
    client = TestClient(acl_app)
    path = f"/v1/omni-agents/{UNKNOWN_AGENT}/proactive/outcomes"

    assert client.get(path, headers={"X-User": "alice"}).status_code == 403
    assert client.get(path, headers={"X-User": "root"}).status_code == 200


OMNI_AGENT_PROJECT = "d" * 32


@pytest.fixture
def omni_acl_app(db_uri: str, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.delenv("OMNIGENT_LOCAL_SINGLE_USER", raising=False)
    projects = SqlAlchemyProjectStore(db_uri)
    permissions = SqlAlchemyPermissionStore(db_uri)
    # An Omni Agent lives in the project store, not the legacy agent store.
    projects.create(
        OMNI_AGENT_PROJECT, "helper", user_id="alice", config={OMNI_AGENT_CONFIG_KEY: {}}
    )
    permissions.ensure_user("root", is_admin=True)
    app = FastAPI()
    _with_error_handler(app)
    mount_proactive(
        app,
        storage_location=db_uri,
        auth_provider=HeaderAuthProvider(),
        permission_store=permissions,
        agent_store=SqlAlchemyAgentStore(db_uri),
        project_store=projects,
    )
    return app


def test_an_omni_agent_owner_is_authorized_and_another_user_is_refused(
    omni_acl_app: FastAPI,
) -> None:
    client = TestClient(omni_acl_app)
    path = f"/v1/omni-agents/{OMNI_AGENT_PROJECT}/proactive/outcomes"

    assert client.get(path, headers={"X-User": "alice"}).status_code == 200
    assert client.get(path, headers={"X-User": "bob"}).status_code == 403
    assert client.get(path, headers={"X-User": "root"}).status_code == 200


def test_workspaces_are_isolated_over_http(tmp_path: Path) -> None:
    app = _bare_app(f"sqlite:///{tmp_path / 'p.db'}")

    @app.middleware("http")
    async def _scope_to_header_workspace(request: Request, call_next):
        with workspace_scope(int(request.headers.get("X-Workspace", "0"))):
            return await call_next(request)

    client = TestClient(app)
    one = {"X-Workspace": "1"}
    two = {"X-Workspace": "2"}

    assert client.post(f"{BASE}/outcomes", json=_outcome(), headers=one).status_code == 201
    assert client.get(f"{BASE}/outcomes", headers=one).json()["count"] == 1
    assert client.get(f"{BASE}/outcomes", headers=two).json()["count"] == 0
    assert client.post(f"{BASE}/outcomes", json=_outcome(), headers=two).status_code == 201


@pytest.fixture
def full_app(db_uri: str, tmp_path: Path) -> FastAPI:
    artifacts = LocalArtifactStore(str(tmp_path / "artifacts"))
    return create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifacts,
        agent_cache=AgentCache(artifact_store=artifacts, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        inbox_item_store=SqlAlchemyInboxItemStore(db_uri),
        proactive_agent=lambda: True,
        proactive_agent_settings_store=ProactiveAgentSettingsStore(db_uri),
    )


def test_create_app_mounts_proactive_routes_and_state(full_app: FastAPI) -> None:
    # Included routers are wrapped by this FastAPI version, so probe the surface over HTTP.
    # An unmounted route answers "Not Found"; an unset domain scope answers its own detail.
    assert isinstance(full_app.state.omni_proactive_store, ProactiveStore)
    client = TestClient(full_app)
    for suffix in ("outcomes", "watches", "discoveries", "domain-scope", "notices"):
        response = client.get(f"{BASE}/{suffix}")
        if suffix == "domain-scope" and response.status_code == 404:
            assert response.json()["detail"] == "no domain scope configured"
        else:
            assert response.status_code == 200, suffix


def test_create_app_without_a_project_store_mounts_no_proactive_routes(
    db_uri: str, tmp_path: Path
) -> None:
    artifacts = LocalArtifactStore(str(tmp_path / "artifacts"))
    app = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifacts,
        agent_cache=AgentCache(artifact_store=artifacts, cache_dir=tmp_path / "cache"),
    )

    assert not hasattr(app.state, "omni_proactive_store")
    assert not [r for r in app.routes if "/proactive/" in (getattr(r, "path", "") or "")]
