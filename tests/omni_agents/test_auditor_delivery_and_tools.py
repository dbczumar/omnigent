"""Live-app tests for per-session Omni skill tools, skills index, and AuditorPassDelivery."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from omnigent.entities import Conversation
from omnigent.omni_agents.auditor import AUDITOR_IDENTITY_UUID
from omnigent.omni_agents.auditor_delivery import (
    AUDITOR_PASS_AUTOMATIC,
    AuditorPassDelivery,
    auditor_pass_stable_id,
)
from omnigent.omni_agents.skill_tools import LIST_TOOL, WRITE_TOOL
from omnigent.omni_agents.skills import SkillChange, write_skill
from omnigent.planes.api import TurnDeliveryRequest
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.memory_store.sqlalchemy_store import SqlAlchemyMemoryStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.omni_agents.test_live_app_learning_wiring import (
    OWNER,
    _build_app,
    _new_project,
)


def _live_app(tmp_path: Path) -> tuple[Any, str]:
    db_uri = f"sqlite:///{tmp_path / 'omni.db'}"
    memory = SqlAlchemyMemoryStore(db_uri)
    app = _build_app(db_uri, tmp_path, memory)
    return app, db_uri


def _create_session(
    db_uri: str, project_id: str, owner: str = OWNER, *, role: str | None = None
) -> Conversation:
    labels = {PROJECT_IDENTITY_LABEL_KEY: role} if role else None
    conv = SqlAlchemyConversationStore(db_uri).create_conversation(
        project_id=project_id, labels=labels
    )
    SqlAlchemyPermissionStore(db_uri).grant(owner, conv.id, LEVEL_OWNER)
    return conv


def test_skill_tools_advertised_only_for_active_omni_agent_sessions(tmp_path: Path) -> None:
    app, db_uri = _live_app(tmp_path)
    with TestClient(app) as client:
        agent_id = _new_project(client, db_uri, opted_in=True)
        conv = _create_session(db_uri, agent_id)

        # Gate closed by default: non-Omni Factory sessions must not see omni_skill_* tools.
        closed_names = {t["name"] for t in app.state.factory.tool_schemas(conv)}
        assert LIST_TOOL not in closed_names
        assert WRITE_TOOL not in closed_names

        # Open the Omni Agent sessions gate for this project: skill tools appear.
        app.state.omni_agent_sessions_gate = lambda pid: pid == agent_id
        open_names = {t["name"] for t in app.state.factory.tool_schemas(conv)}
        assert LIST_TOOL in open_names
        assert WRITE_TOOL in open_names

        # Unrelated project stays hidden.
        other_agent_id = _new_project(client, db_uri, opted_in=True)
        other = _create_session(db_uri, other_agent_id)
        other_names = {t["name"] for t in app.state.factory.tool_schemas(other)}
        assert LIST_TOOL not in other_names


def test_skills_index_provider_injects_saved_skills_between_guidance_and_preferences(
    tmp_path: Path,
) -> None:
    app, db_uri = _live_app(tmp_path)
    with TestClient(app) as client:
        agent_id = _new_project(client, db_uri, opted_in=True)
        conv = _create_session(db_uri, agent_id)
        app.state.omni_agent_sessions_gate = lambda pid: pid == agent_id
        write_skill(
            app.state.omni_learning.docs,
            agent_id,
            SkillChange(
                name="weekly-brief",
                description="Write the Friday executive brief",
                instructions="Collect top 3 highlights and open risks.",
            ),
            by=OWNER,
        )
        text = current_session_instructions(conv) or ""
        assert "weekly-brief" in text
        assert "Write the Friday executive brief" in text


def test_auditor_pass_delivery_ensures_identity_and_delivers_turn(tmp_path: Path) -> None:
    app, db_uri = _live_app(tmp_path)
    delivered: list[tuple[str, TurnDeliveryRequest]] = []

    class _FakeTurnDelivery:
        async def deliver(self, session_id: str, request: TurnDeliveryRequest) -> bool:
            delivered.append((session_id, request))
            return True

    with TestClient(app) as client:
        agent_id = _new_project(client, db_uri, opted_in=True)
        app.state.turn_delivery = _FakeTurnDelivery()
        delivery = AuditorPassDelivery(app, app.state.factory)

        # First call provisions the Auditor identity, but has no live session yet -> False.
        first = asyncio.run(delivery(agent_id, "pass-1", "Run 15m self-audit"))
        assert first is False
        assert app.state.factory.identities.identity_exists(agent_id, AUDITOR_IDENTITY_UUID)

        # Attach a live session to the auditor identity and verify delivery succeeds.
        conv = _create_session(db_uri, agent_id, role=AUDITOR_IDENTITY_UUID)
        app.state.factory.identities.set_active_session(agent_id, AUDITOR_IDENTITY_UUID, conv.id)
        second = asyncio.run(delivery(agent_id, "pass-2", "Run 2m trouble-signal audit"))
        assert second is True
        assert len(delivered) == 1
        session_id, req = delivered[0]
        assert session_id == conv.id
        assert req.project_id == agent_id
        assert req.user_id == OWNER
        assert req.automatic == AUDITOR_PASS_AUTOMATIC
        assert req.stable_id == auditor_pass_stable_id(agent_id, "pass-2")
        assert req.text == "Run 2m trouble-signal audit"


def test_auditor_pass_delivery_respects_app_state_override(tmp_path: Path) -> None:
    app, _db_uri = _live_app(tmp_path)
    seen: list[tuple[str, str, str]] = []

    async def _override(project_id: str, key: str, text: str) -> bool:
        seen.append((project_id, key, text))
        return True

    with TestClient(app):
        app.state.omni_auditor_deliver = _override
        delivery = AuditorPassDelivery(app, app.state.factory)
        assert asyncio.run(delivery("proj-x", "k-1", "hello")) is True
        assert seen == [("proj-x", "k-1", "hello")]


def test_persistent_omni_agent_without_factory_opt_in_reaches_learning_routes(
    tmp_path: Path,
) -> None:
    """Agents created via POST /v1/omni-agents reach skills & audit routes before scale-up."""
    app, _db_uri = _live_app(tmp_path)
    headers = {"X-Forwarded-Email": OWNER}
    with TestClient(app) as client:
        created = client.post(
            "/v1/omni-agents",
            headers=headers,
            json={"name": "Triage Bot", "description": "Persistent Omni Agent"},
        )
        assert created.status_code in (200, 201), created.text
        agent_id = str(created.json()["id"])

        put_skill = client.put(
            f"/v1/omni-agents/{agent_id}/skills/triage-checklist",
            headers=headers,
            json={
                "description": "Triage checklist",
                "instructions": "1. Reproduce. 2. Check logs. 3. Route.",
            },
        )
        assert put_skill.status_code == 200, put_skill.text

        listed = client.get(f"/v1/omni-agents/{agent_id}/skills", headers=headers)
        assert listed.status_code == 200, listed.text
        assert any(s["name"] == "triage-checklist" for s in listed.json()["data"])

        audits = client.get(f"/v1/omni-agents/{agent_id}/audit-actions", headers=headers)
        assert audits.status_code == 200, audits.text

        # Soft-deleting the agent closes its learning routes (404).
        deleted = client.delete(f"/v1/omni-agents/{agent_id}", headers=headers)
        assert deleted.status_code == 200, deleted.text
        after_delete = client.get(f"/v1/omni-agents/{agent_id}/skills", headers=headers)
        assert after_delete.status_code == 404, after_delete.text
