"""An Omni Agent's auditor, through the real server app.

Activation adds the auditor beside the back office, on every agent and on Omni's first visit.
The auditor is listed for review passes, can't be made into an agent, and its last pass is
recorded only through the server's own compare-and-set.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    SqlAlchemyProjectIdentityStore,
)
from omnigent.factory.project_settings import AUDIT_LAST_PASS_SETTING
from omnigent.factory.ticket_store import EventActor
from omnigent.omni_agents import auditor_passes
from omnigent.omni_agents.activation import ensure_agent_active
from omnigent.omni_agents.auditor import AUDITOR_IDENTITY_UUID
from omnigent.omni_agents.tools import BOARD_ROLES_STAY, OmniTaskTools
from omnigent.planes.project_records import AUDITOR_NAME, BACK_OFFICE_NAME
from omnigent.server.omni_agents import OmniAgentService
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    HEADERS,
    PROJECT_AGENT_ID,
    client_for,
)

pytestmark = pytest.mark.asyncio


def _agent_project(db_uri: str) -> str:
    project = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex,
        name="Omni",
        user_id=ALICE,
        config={
            "omni_agent": {"v": 1, "instructions": "Help Alice ship code.", "builtin": "omni"},
            "agent_id": PROJECT_AGENT_ID,
            "workspace": "/work/omni",
        },
    )
    return project.id


async def test_activation_adds_the_auditor_once_beside_the_back_office(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = _agent_project(db_uri)
    for _ in range(2):
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    names = sorted(
        identity.name for identity in identities.list_identities(project_id, limit=50).items
    )
    assert names == sorted([AUDITOR_NAME, BACK_OFFICE_NAME, "Lead"])
    assert identities.identity_exists(project_id, AUDITOR_IDENTITY_UUID)

    # Like the back office, an agent activated before there was an auditor gets one on a visit.
    assert identities.delete_identity(project_id, AUDITOR_IDENTITY_UUID, actor_user_id=ALICE)
    again = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert again.status_code == 200, again.text
    assert identities.identity_exists(project_id, AUDITOR_IDENTITY_UUID)


async def test_omni_gets_an_auditor_on_its_first_visit(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    factory = app.state.factory
    omni = OmniAgentService(SqlAlchemyProjectStore(db_uri)).ensure_omni(ALICE)
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    assert not identities.identity_exists(omni.id, AUDITOR_IDENTITY_UUID)
    # The visit that opens Omni's thread activates its board, as this does.
    ensure_agent_active(factory, omni.id, ALICE)
    assert identities.identity_exists(omni.id, AUDITOR_IDENTITY_UUID)
    assert identities.identity_exists(omni.id, BACK_OFFICE_IDENTITY_UUID)


async def test_the_auditor_cannot_be_made_into_an_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    project = factory.project(project_id)
    assert project is not None
    with pytest.raises(OmnigentError) as refused:
        OmniTaskTools(factory)._convertible_role(project, AUDITOR_IDENTITY_UUID)
    assert refused.value.message == BOARD_ROLES_STAY
    assert refused.value.code == ErrorCode.INVALID_INPUT


async def test_the_last_pass_is_recorded_only_against_the_one_it_saw(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    settings = factory.settings
    assert settings.record_audit_pass(project_id, expected=None, at=100)
    assert not settings.record_audit_pass(project_id, expected=None, at=150)
    assert settings.record_audit_pass(project_id, expected=100, at=200)
    assert not settings.record_audit_pass(project_id, expected=100, at=300)
    project = factory.project(project_id)
    assert project is not None
    assert project.config["factory"][AUDIT_LAST_PASS_SETTING] == 200
    # A person can't set it through the settings API: it isn't a setting a write may name.
    with pytest.raises(OmnigentError) as refused:
        settings.update(
            project_id,
            actor_user_id=ALICE,
            changes={AUDIT_LAST_PASS_SETTING: 5},
        )
    assert refused.value.code == ErrorCode.INVALID_INPUT


async def test_the_pass_loop_seeds_then_passes_an_activated_auditor(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert any(
        pid == project_id
        for _, pid in factory.identities.projects_with_identity_page(
            AUDITOR_IDENTITY_UUID, after=None, limit=1000
        )
    )

    clock = {"now": 1_700_000_000.0}
    delivered: list[tuple[str, Any]] = []

    class Delivery:
        async def deliver(self, session_id: str, request: Any) -> bool:
            delivered.append((session_id, request))
            return True

    async def start_role(project: Any, identity_id: str) -> str:
        assert identity_id == AUDITOR_IDENTITY_UUID
        return "auditor-session"

    loops = auditor_passes.AuditorPasses(
        factory,
        Delivery(),  # type: ignore[arg-type]
        start_role,
        interval_s=900,
        tick_s=30,
        clock=lambda: clock["now"],
    )
    await loops.check_once()
    assert delivered == []
    # A pass runs only when something changed since the last one, so the agent gets a ticket.
    factory.tickets.create_ticket(
        project_id,
        title="Check the deploy",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id="open",
    )
    clock["now"] += 900
    await loops.check_once()
    assert len(delivered) == 1
    session_id, request = delivered[0]
    assert session_id == "auditor-session"
    assert request.project_id == project_id
    assert request.text.startswith("Audit pass (scheduled):")
