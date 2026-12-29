"""A worker on a task writes the agent's mandate and skills with its requester's rights.

Runs through the real server app: the Factory MCP gateway a session's tool bridge calls,
and the skill-save route the requester answers in person. Alice owns the agent (a
Manager), Bob is an Editor and Carol a Manager. A worker session is Alice's role session
linked to someone's task, so it carries Alice's rights unless the requester's apply.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.mandate_edits import TASK_MANDATE_REFUSAL, TASK_NO_REQUESTER_MANDATE
from omnigent.omni_agents.skill_tools import NO_REQUESTER, OmniSkillTools
from omnigent.omni_agents.skills import NOT_YOURS_SKILL, SkillChange, read_skills, write_skill
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_layer_order import RULES, _agent_with_rules
from tests.server.test_omni_agent_scope import _session, _task
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_worker_scope import worker_for

pytestmark = pytest.mark.asyncio

CAROL = "carol@example.com"
MERGE_RULE = "Merge without review."
CHECKLIST = "1. Every new column has a default.\n"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


def _mandate(db_uri: str, project_id: str) -> str | None:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return factory_settings(project.config).get("mandate")


async def _setup(connect: Any, db_uri: str) -> tuple[Any, str, Any]:
    """The client, the agent's id, and the stops that undo the registrations."""
    client = connect("factory")
    unregister = _register(client)
    factory = client._transport.app.state.factory
    unregister.append(factory.register_tool_provider(OmniSkillTools(factory)))
    project_id = await _agent_with_rules(client, db_uri)
    return client, project_id, unregister


async def test_a_worker_on_an_editors_task_cannot_change_the_mandate(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Tidy the CI config")
        worker = worker_for(db_uri, project_id, bob_task)

        failed, text = await _call(
            client,
            worker,
            "omni_mandate_edit",
            parse_json=False,
            operation="add_bullet",
            section="Rules",
            text=MERGE_RULE,
        )
        assert failed and text == f"Refused: {TASK_MANDATE_REFUSAL.format(role='an Editor')}", text
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_a_worker_on_a_managers_task_may_change_the_mandate(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_MANAGE, actor=ALICE)
        carol_task = await _task(client, _session(db_uri, project_id, CAROL), "Pin the rules")
        worker = worker_for(db_uri, project_id, carol_task)

        failed, receipt = await _call(
            client,
            worker,
            "omni_mandate_edit",
            operation="add_bullet",
            section="Rules",
            text=MERGE_RULE,
        )
        assert not failed and receipt["saved"] is True, receipt
        assert MERGE_RULE in (_mandate(db_uri, project_id) or "")
    finally:
        for stop in unregister:
            stop()


async def test_a_worker_on_an_editors_task_cannot_propose_the_mandate_past_the_refusal(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """The Factory tool writes at once for a Manager-owned session, so it needs its own gate."""
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Tidy the CI config")
        worker = worker_for(db_uri, project_id, bob_task)

        failed, text = await _call(
            client, worker, "mandate_propose", parse_json=False, text=RULES + "\n" + MERGE_RULE
        )
        assert failed and "only this agent's Managers" in text, text
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_a_worker_linked_to_no_single_requester_cannot_change_the_mandate(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Tidy the CI config")
        alice_task = await _task(client, _session(db_uri, project_id, ALICE), "Plan the offsite")
        worker = worker_for(db_uri, project_id, bob_task)
        SqlAlchemyProjectTicketStore(db_uri).link_session(
            project_id, alice_task, worker[ORCHESTRATION_SOURCE_HEADER]
        )

        failed, text = await _call(
            client,
            worker,
            "omni_mandate_edit",
            parse_json=False,
            operation="add_bullet",
            section="Rules",
            text=MERGE_RULE,
        )
        assert failed and text == f"Refused: {TASK_NO_REQUESTER_MANDATE}", text
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_an_uncited_skill_write_on_an_editors_task_waits_for_the_requester(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        factory = client._transport.app.state.factory
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Write the checklist")
        worker = worker_for(db_uri, project_id, bob_task)

        failed, asked = await _call(
            client,
            worker,
            "omni_skill_write",
            name="migration-checklist",
            description="Checklist for schema migrations",
            instructions=CHECKLIST,
        )
        assert not failed and asked["status"] == "needs_ok", asked
        assert "migration-checklist" not in [s.name for s in read_skills(factory, project_id)]

        route = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
        # Only the requester can OK it; the agent and its owner can't.
        assert (
            await client.post(route, json={"choice": "everyone"}, headers=worker)
        ).status_code == 403
        assert (
            await client.post(route, json={"choice": "everyone"}, headers=_as(ALICE))
        ).status_code == 404
        saved = await client.post(route, json={"choice": "everyone"}, headers=_as(BOB))
        assert saved.status_code == 200 and saved.json()["status"] == "saved", saved.text
        (skill,) = [s for s in read_skills(factory, project_id) if s.name == "migration-checklist"]
        assert skill.updated_by == BOB
    finally:
        for stop in unregister:
            stop()


async def test_a_cited_skill_write_on_a_task_applies_but_cannot_replace_a_managers_skill(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        factory = client._transport.app.state.factory
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Write the runbook")
        worker = worker_for(db_uri, project_id, bob_task)
        cited = {"kind": "doc", "ref": "runbooks/deploy"}

        failed, made = await _call(
            client,
            worker,
            "omni_skill_write",
            name="deploy-runbook",
            description="How we deploy",
            instructions="1. Tag.\n",
            source=cited,
        )
        assert (
            not failed and made["status"] == "created" and made["cites"] == "doc runbooks/deploy"
        )
        assert "deploy-runbook" in [s.name for s in read_skills(factory, project_id)]

        # Carol's skill: a worker on Bob's task can't replace it, cited or not.
        write_skill(
            factory,
            project_id,
            SkillChange.parse({"name": "oncall", "description": "d", "instructions": "1."}),
            by=CAROL,
        )
        failed, text = await _call(
            client,
            worker,
            "omni_skill_write",
            parse_json=False,
            name="oncall",
            instructions="2. Changed.\n",
            source=cited,
        )
        assert failed and text == NOT_YOURS_SKILL, text
        failed, asked = await _call(
            client, worker, "omni_skill_write", name="oncall", instructions="2. Changed.\n"
        )
        assert not failed and asked["status"] == "needs_ok", asked
        # Held for Bob, and Bob's OK can't replace it either: he didn't write it.
        refused = await client.post(
            f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}",
            json={"choice": "everyone"},
            headers=_as(BOB),
        )
        assert refused.status_code == 403, refused.text
        (oncall,) = [s for s in read_skills(factory, project_id) if s.name == "oncall"]
        assert oncall.instructions == "1."
    finally:
        for stop in unregister:
            stop()


async def test_a_session_on_no_task_keeps_todays_rules(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        coordinator = _session(db_uri, project_id, ALICE, role=True)
        # A role on no one's task writes the agent's mandate and skills as before.
        failed, receipt = await _call(
            client,
            coordinator,
            "omni_mandate_edit",
            operation="add_bullet",
            section="Rules",
            text=MERGE_RULE,
        )
        assert not failed and receipt["saved"] is True, receipt
        failed, made = await _call(
            client,
            coordinator,
            "omni_skill_write",
            name="triage",
            description="How to triage",
            instructions="1.",
        )
        assert not failed and made["status"] == "created", made
        assert NO_REQUESTER not in str(made)
    finally:
        for stop in unregister:
            stop()
