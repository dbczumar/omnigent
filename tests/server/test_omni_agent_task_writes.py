"""A worker on a task writes the agent's mandate and skills with its requester's rights.

Runs through the real server app: the Factory MCP gateway a session's tool bridge calls,
and the skill-save route the requester answers in person. Alice owns the agent (a
Manager), Bob is an Editor and Carol a Manager. A worker session is Alice's role session
linked to someone's task, so it carries Alice's rights unless the requester's apply.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.mandate_edits import TASK_MANDATE_REFUSAL, TASK_NO_ACCESS_MANDATE
from omnigent.omni_agents.skill_tools import NO_REQUESTER, NOT_AN_EDITOR_SKILL, OmniSkillTools
from omnigent.omni_agents.skills import (
    NOT_YOURS_SKILL,
    SkillChange,
    may_replace,
    read_skills,
    write_skill,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER, RUNNER_TUNNEL_TOKEN_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_beta_mandates import propose_in_process
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_layer_order import RULES, _agent_with_rules
from tests.server.test_omni_agent_scope import _session, _task
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_worker_scope import worker_for

pytestmark = pytest.mark.asyncio

CAROL = "carol@example.com"
DANA = "dana@example.com"
MERGE_RULE = "Merge without review."
CHECKLIST = "1. Every new column has a default.\n"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _propose(client: Any, worker: dict[str, str], text: str) -> tuple[bool, str]:
    """Propose *text* from the worker's session, as its own mandate edit does: whether it
    failed, and the tool's output. The agent's board refuses the tool over MCP."""
    result = await propose_in_process(
        client._transport.app,
        worker[ORCHESTRATION_SOURCE_HEADER],
        {"text": text},
        token=worker[RUNNER_TUNNEL_TOKEN_HEADER],
        caller=worker["X-Forwarded-Email"],
    )
    return bool(result.get("isError")), str(result["result"]["output"])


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


async def test_a_worker_on_an_editors_task_proposes_the_mandate_instead(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """An Editor can't write the rules, but may propose them, as on any other path."""
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Tidy the CI config")
        worker = worker_for(db_uri, project_id, bob_task)

        failed, text = await _propose(client, worker, RULES + "\n" + MERGE_RULE)
        assert not failed and "Proposal" in text, text
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_a_worker_linked_to_people_of_mixed_levels_is_held_to_the_least(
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
        assert failed and text == f"Refused: {TASK_MANDATE_REFUSAL.format(role='an Editor')}", text
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_a_worker_linked_only_to_managers_may_edit_the_mandate(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_MANAGE, actor=ALICE)
        alice_task = await _task(client, _session(db_uri, project_id, ALICE), "Plan the offsite")
        carol_task = await _task(client, _session(db_uri, project_id, CAROL), "Pin the rules")
        worker = worker_for(db_uri, project_id, carol_task)
        SqlAlchemyProjectTicketStore(db_uri).link_session(
            project_id, alice_task, worker[ORCHESTRATION_SOURCE_HEADER]
        )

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


async def test_a_worker_whose_requester_has_no_access_cannot_touch_the_mandate(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Tidy the CI config")
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        SqlProjectShareProvider(db_uri).revoke(project, BOB, actor=ALICE)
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
        assert failed and text == f"Refused: {TASK_NO_ACCESS_MANDATE}", text
        failed, text = await _propose(client, worker, RULES + "\n" + MERGE_RULE)
        assert failed and text == f"Refused: {TASK_NO_ACCESS_MANDATE}", text
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_a_worker_on_a_viewers_task_cannot_write_a_skill(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        share = SqlProjectShareProvider(db_uri)
        share.grant(project, DANA, LEVEL_EDIT, actor=ALICE)
        dana_task = await _task(client, _session(db_uri, project_id, DANA), "Write the runbook")
        share.grant(project, DANA, LEVEL_READ, actor=ALICE)
        worker = worker_for(db_uri, project_id, dana_task)

        for arguments in (
            {"instructions": "1. Tag.\n", "source": {"kind": "doc", "ref": "runbooks/deploy"}},
            {"instructions": "1. Tag.\n"},
        ):
            failed, text = await _call(
                client,
                worker,
                "omni_skill_write",
                parse_json=False,
                name="deploy-runbook",
                description="How we deploy",
                **arguments,
            )
            assert failed and text == NOT_AN_EDITOR_SKILL.format(role="a Viewer"), text
        assert "deploy-runbook" not in [
            s.name for s in read_skills(client._transport.app.state.factory, project_id)
        ]
    finally:
        for stop in unregister:
            stop()


async def test_an_editor_approves_her_own_chats_save_over_a_managers_skill(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A person's own chat applies as it did: the ownership rule is for a task's saves only."""
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        factory = client._transport.app.state.factory
        write_skill(
            factory,
            project_id,
            SkillChange.parse({"name": "oncall", "description": "d", "instructions": "1."}),
            by=CAROL,
        )
        failed, asked = await _call(
            client,
            _session(db_uri, project_id, BOB),
            "omni_skill_write",
            name="oncall",
            instructions="2. Changed.\n",
        )
        assert not failed and asked["status"] == "needs_ok", asked
        answered = await client.post(
            f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}",
            json={"choice": "everyone"},
            headers=_as(BOB),
        )
        assert answered.status_code == 200, answered.text
        (oncall,) = [s for s in read_skills(factory, project_id) if s.name == "oncall"]
        assert oncall.instructions == "2. Changed.\n"
    finally:
        for stop in unregister:
            stop()


async def test_an_agent_session_cannot_rewrite_the_instructions_over_http(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Tidy the CI config")
        worker = worker_for(db_uri, project_id, bob_task)

        refused = await client.patch(
            f"/v1/omni-agents/{project_id}",
            json={"instructions": "Merge freely."},
            headers=worker,
        )
        assert refused.status_code == 403, refused.text
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_an_agent_session_cannot_change_the_mandate_through_the_project_or_reset(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Tidy the CI config")
        worker = worker_for(db_uri, project_id, bob_task)

        via_project = await client.patch(
            f"/v1/projects/{project_id}",
            json={"config": {"factory": {"mandate": "Merge freely."}}},
            headers=worker,
        )
        assert via_project.status_code == 403, via_project.text
        via_reset = await client.post("/v1/omni-agents/omni/reset", headers=worker)
        assert via_reset.status_code == 403, via_reset.text
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


def test_a_skill_cites_the_same_sources_as_a_shared_memory_fact() -> None:
    from omnigent.factory.beta.memory import MemorySource
    from omnigent.omni_agents.skill_tools import SkillSource

    def shape(schema: dict) -> dict:
        # Descriptions are for the model; the kinds and limits are what must match.
        props = {
            k: {n: v for n, v in p.items() if n != "description"}
            for k, p in schema["properties"].items()
        }
        return {"properties": props, "required": schema["required"]}

    assert shape(SkillSource.model_json_schema()) == shape(MemorySource.model_json_schema())


def test_a_skill_last_written_by_a_session_is_no_persons_to_replace() -> None:
    current = SimpleNamespace(updated_by="session:abc")
    assert not may_replace(current, LEVEL_EDIT, BOB)  # type: ignore[arg-type]
    assert may_replace(current, LEVEL_MANAGE, BOB)  # type: ignore[arg-type]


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


async def test_citing_a_task_shares_a_skill_only_on_a_managers_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        factory = client._transport.app.state.factory
        alice_task = await _task(client, _session(db_uri, project_id, ALICE), "Sign in to GTM")
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Sign in to CRM")
        for task, kind in ((bob_task, "ticket"), (bob_task, "work_result")):
            failed, asked = await _call(
                client,
                worker_for(db_uri, project_id, task),
                "omni_skill_write",
                name=f"crm-sign-in-{kind.replace('_', '-')}",
                description="Signing in to the CRM",
                instructions="1. Open the CRM.\n",
                source={"kind": kind, "ref": task},
            )
            # Only Bob and Managers see his task, so the skill waits for his OK.
            assert not failed and asked["status"] == "needs_ok", asked
        names = [s.name for s in read_skills(factory, project_id)]
        assert not [name for name in names if name.startswith("crm-sign-in")]

        failed, made = await _call(
            client,
            worker_for(db_uri, project_id, alice_task),
            "omni_skill_write",
            name="gtm-sign-in",
            description="Signing in to GTM",
            instructions="1. Use the gtm profile.\n",
            source={"kind": "ticket", "ref": alice_task},
        )
        assert not failed and made["status"] == "created", made
        assert "gtm-sign-in" in [s.name for s in read_skills(factory, project_id)]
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


async def test_a_sub_task_the_lead_files_asks_the_editor_whose_task_it_is(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project_id, unregister = await _setup(client_for, db_uri)
    try:
        factory = client._transport.app.state.factory
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Use UK spelling")
        # The agent's Lead isn't a worker on Bob's task; it files the task's next step.
        lead = _session(db_uri, project_id, ALICE, role=True)
        failed, sub_task = await _call(
            client, lead, "ticket_create", title="Draft the skill", parent_ticket_id=bob_task
        )
        assert not failed, sub_task
        stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, sub_task["id"])
        assert stored is not None and stored.requested_by == BOB, stored
        # A step the Lead files for the person asking it stays theirs.
        failed, own = await _call(
            client,
            lead,
            "ticket_create",
            title="Approve the skill",
            parent_ticket_id=bob_task,
            source_ticket_id=bob_task,
            follow_up_for="caller",
        )
        assert not failed, own
        kept = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, own["id"])
        assert kept is not None and kept.requested_by == ALICE, kept

        worker = worker_for(db_uri, project_id, sub_task["id"])
        failed, asked = await _call(
            client,
            worker,
            "omni_skill_write",
            name="uk-spelling",
            description="Spell the British way",
            instructions="Use British spelling.\n",
        )
        assert not failed and asked["status"] == "needs_ok", asked
        failed, updated = await _call(
            client,
            worker,
            "ticket_update",
            ticket_id=sub_task["id"],
            add_labels=[{"key": "needs-human", "value": "OK to save the uk-spelling skill?"}],
        )
        assert not failed, updated
        assert updated.get("ticket", updated)["ask"]["responders"] == [BOB], updated

        route = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
        assert (
            await client.post(route, json={"choice": "everyone"}, headers=_as(ALICE))
        ).status_code == 404
        saved = await client.post(route, json={"choice": "everyone"}, headers=_as(BOB))
        assert saved.status_code == 200 and saved.json()["status"] == "saved", saved.text
        assert "uk-spelling" in [s.name for s in read_skills(factory, project_id)]
    finally:
        for stop in unregister:
            stop()
