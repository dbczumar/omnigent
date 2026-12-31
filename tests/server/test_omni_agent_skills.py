"""An Omni Agent's skills: the store, the tools, Manager and Editor access, the person's OK.

Runs through the real server app: the Factory MCP gateway a native harness reaches over
its tool bridge, and the skill routes people call. Alice owns the agent, Bob is an
Editor and Carol a Manager.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory.beta.kinds import AGENT_SKILL_MAX_BYTES
from omnigent.factory.beta.store import PAGE_MAX
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.skill_routes import MANAGERS_ONLY
from omnigent.omni_agents.skill_tools import (
    NOT_AN_AGENT,
    OmniSkillTools,
)
from omnigent.omni_agents.skills import (
    SAVE_KIND,
    SKILL_FILE,
    SKILL_INDEX_MAX_BYTES,
    SKILLS_GUIDANCE,
    AgentSkill,
    SkillChange,
    add_skills_listener,
    delete_skill,
    read_skills,
    skills_index,
    write_skill,
)
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.server.session_instructions import (
    current_session_instructions,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    NATIVE_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call, _rpc
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio

CAROL = "carol@example.com"
DAVE = "dave@example.com"
CHECKLIST = "1. Every new column has a default.\n2. Indexes are added online.\n"


def _setup(client: Any) -> list[Any]:
    """Register the providers as server startup does; these test apps skip startup."""
    factory = client._transport.app.state.factory
    return [
        *_register(client),
        factory.register_tool_provider(OmniSkillTools(factory)),
    ]


async def _shared_agent(client: Any, db_uri: str) -> str:
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    shares = SqlProjectShareProvider(db_uri)
    shares.grant(project, BOB, LEVEL_EDIT, actor=ALICE)
    shares.grant(project, CAROL, LEVEL_MANAGE, actor=ALICE)
    return project_id


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


@pytest.fixture
def app_client(client_for: Any) -> Any:  # noqa: F811
    client = client_for("factory")
    unregister = _setup(client)
    yield client
    for stop in unregister:
        stop()


async def test_the_agents_team_sessions_create_edit_and_delete_skills_freely(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    coordinator = _session(db_uri, project_id, ALICE, role=True)
    changed: list[str] = []
    stop = add_skills_listener(changed.append)
    try:
        failed, made = await _call(
            client,
            coordinator,
            "omni_skill_write",
            name="review-migrations",
            description="Checklist for reviewing database migrations",
            instructions=CHECKLIST,
            files={"scripts/check.sh": "#!/bin/sh\necho ok\n"},
        )
        assert not failed, made
        assert made["status"] == "created" and made["name"] == "review-migrations"

        # An edit gives only what changes; null removes a file.
        failed, edited = await _call(
            client,
            coordinator,
            "omni_skill_write",
            name="review-migrations",
            instructions=CHECKLIST + "3. Backfills run in batches.\n",
            files={"scripts/check.sh": None, "reference/locks.md": "Lock notes"},
        )
        assert not failed and edited["status"] == "updated", edited
        failed, read = await _call(
            client, coordinator, "omni_skill_read", name="review-migrations"
        )
        assert not failed, read
        assert read["description"] == "Checklist for reviewing database migrations"
        assert read["instructions"].endswith("3. Backfills run in batches.\n")
        assert read["files"] == {"reference/locks.md": "Lock notes"}

        # The store hands delivery the whole folder, SKILL.md with its front matter.
        factory = client._transport.app.state.factory
        (skill,) = read_skills(factory, project_id)
        assert set(skill.files) == {SKILL_FILE, "reference/locks.md"}
        assert skill.files[SKILL_FILE].startswith(
            '---\nname: review-migrations\ndescription: "Checklist for reviewing database '
            'migrations"\n---\n'
        )
        assert skill.updated_by == f"session:{coordinator[ORCHESTRATION_SOURCE_HEADER]}"

        failed, listed = await _call(client, coordinator, "omni_skill_list")
        assert not failed and [s["name"] for s in listed["skills"]] == ["review-migrations"]

        failed, deleted = await _call(
            client, coordinator, "omni_skill_delete", name="review-migrations"
        )
        assert not failed, deleted
        assert read_skills(factory, project_id) == []
        # No history: it's gone.
        failed, text = await _call(
            client, coordinator, "omni_skill_read", parse_json=False, name="review-migrations"
        )
        assert failed and "No skill named" in text
        assert changed == [project_id] * 3
    finally:
        stop()


async def test_bad_skills_are_refused(app_client: Any, db_uri: str) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    coordinator = _session(db_uri, project_id, ALICE, role=True)
    cases = [
        ({"name": "Review Migrations", "description": "d", "instructions": "i"}, "lowercase"),
        ({"name": "x", "description": "d"}, "needs a description and instructions"),
        ({"name": "x", "description": " ", "instructions": "i"}, "needs a description"),
        (
            {"name": "x", "description": "d", "instructions": "i", "files": {"../evil": "x"}},
            "relative path",
        ),
        (
            {"name": "x", "description": "d", "instructions": "i", "files": {"/abs": "x"}},
            "relative path",
        ),
        (
            {"name": "x", "description": "d", "instructions": "i", "files": {SKILL_FILE: "x"}},
            "instructions",
        ),
        (
            {"name": "x", "description": "d", "instructions": "a" * (AGENT_SKILL_MAX_BYTES + 1)},
            "at most",
        ),
    ]
    for arguments, expected in cases:
        failed, text = await _call(
            client, coordinator, "omni_skill_write", parse_json=False, **arguments
        )
        assert failed and expected in text, (arguments, text)
    assert read_skills(client._transport.app.state.factory, project_id) == []


async def test_skill_tools_refuse_outside_an_agent(app_client: Any, db_uri: str) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    # The same active Factory project, no longer an agent's.
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get_for_access([project_id])[project_id]
    config = {key: value for key, value in project.config.items() if key != "omni_agent"}
    projects.update(project_id, user_id=ALICE, config=config)
    factory = client._transport.app.state.factory
    factory.project(project_id, refresh_gate=True)
    session = _session(db_uri, project_id, ALICE, role=True)
    failed, text = await _call(client, session, "omni_skill_list", parse_json=False)
    assert failed and text == NOT_AN_AGENT, text
    assert read_skills(factory, project_id) == []


async def test_a_write_from_a_persons_chat_waits_for_their_ok(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    bob_chat = _session(db_uri, project_id, BOB)
    factory = client._transport.app.state.factory

    failed, asked = await _call(
        client,
        bob_chat,
        "omni_skill_write",
        name="release-checklist",
        description="Steps before tagging a release",
        instructions="1. Changelog updated.\n",
    )
    assert not failed, asked
    assert asked["status"] == "needs_ok"
    assert f'"save": "{asked["save"]}"' in asked["ask"]
    assert read_skills(factory, project_id) == []

    route = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
    # The agent can't approve it, even as Bob, and nobody else can answer for him.
    refused = await client.post(route, json={"choice": "everyone"}, headers=bob_chat)
    assert refused.status_code == 403, refused.text
    for other in (ALICE, CAROL):
        response = await client.post(route, json={"choice": "everyone"}, headers=_as(other))
        assert response.status_code == 404, response.text
    assert read_skills(factory, project_id) == []

    saved = await client.post(route, json={"choice": "everyone"}, headers=_as(BOB))
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "saved"
    assert [skill.name for skill in read_skills(factory, project_id)] == ["release-checklist"]
    reloaded = (await client.get(route, headers=_as(BOB))).json()
    assert (reloaded["status"], reloaded["name"]) == ("saved", "release-checklist"), reloaded
    # Answered once only.
    again = await client.post(route, json={"choice": "everyone"}, headers=_as(BOB))
    assert again.status_code == 404

    # Discarding drops the change.
    failed, asked = await _call(
        client,
        bob_chat,
        "omni_skill_write",
        name="release-checklist",
        description="Something else entirely",
    )
    assert not failed and asked["status"] == "needs_ok", asked
    route = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
    discarded = await client.post(route, json={"choice": "discard"}, headers=_as(BOB))
    assert discarded.status_code == 200 and discarded.json()["status"] == "discarded"
    (skill,) = read_skills(factory, project_id)
    assert skill.description == "Steps before tagging a release"

    # A delete from his chat waits for his OK too.
    failed, asked = await _call(client, bob_chat, "omni_skill_delete", name="release-checklist")
    assert not failed and asked["status"] == "needs_ok", asked
    assert [skill.name for skill in read_skills(factory, project_id)] == ["release-checklist"]
    route = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
    refused = await client.post(route, json={"choice": "everyone"}, headers=bob_chat)
    assert refused.status_code == 403, refused.text
    deleted = await client.post(route, json={"choice": "everyone"}, headers=_as(BOB))
    assert deleted.status_code == 200 and deleted.json()["status"] == "deleted", deleted.text
    assert read_skills(factory, project_id) == []
    reloaded = (await client.get(route, headers=_as(BOB))).json()
    assert (reloaded["status"], reloaded["action"]) == ("deleted", "delete"), reloaded


async def test_only_the_person_asked_can_read_a_pending_skill_save(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    bob_chat = _session(db_uri, project_id, BOB)
    failed, asked = await _call(
        client,
        bob_chat,
        "omni_skill_write",
        name="release-checklist",
        description="Steps before tagging a release",
        instructions="1. Changelog updated.\n",
        files={"notes.md": "Tag from main."},
    )
    assert not failed and asked["status"] == "needs_ok", asked
    route = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"

    shown = await client.get(route, headers=_as(BOB))
    assert shown.status_code == 200, shown.text
    assert shown.json() == {
        "id": asked["save"],
        "name": "release-checklist",
        "action": "save",
        "description": "Steps before tagging a release",
        "instructions": "1. Changelog updated.\n",
        "files": ["notes.md"],
        "removed_files": [],
    }
    # The agent can't read its own ask back, and nobody else sees it at all.
    assert (await client.get(route, headers=bob_chat)).status_code == 403
    for other in (ALICE, CAROL):
        assert (await client.get(route, headers=_as(other))).status_code == 404
    missing = f"/v1/omni-agents/{project_id}/skill-saves/{uuid.uuid4().hex}"
    assert (await client.get(missing, headers=_as(BOB))).status_code == 404

    answered = await client.post(route, json={"choice": "discard"}, headers=_as(BOB))
    assert answered.status_code == 200, answered.text
    # Once answered, its card still reads the answer after a reload; it can't be answered again.
    after = await client.get(route, headers=_as(BOB))
    assert after.status_code == 200, after.text
    assert after.json()["status"] == "discarded"
    for other in (ALICE, CAROL):
        assert (await client.get(route, headers=_as(other))).status_code == 404
    again = await client.post(route, json={"choice": "everyone"}, headers=_as(BOB))
    assert again.status_code == 404, again.text


async def test_a_viewer_cannot_ok_a_skill_for_everyone_from_their_chat(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, DAVE, LEVEL_READ, actor=ALICE)
    factory = client._transport.app.state.factory
    failed, asked = await _call(
        client,
        _session(db_uri, project_id, DAVE),
        "omni_skill_write",
        name="release-checklist",
        description="Steps before tagging a release",
        instructions="1. Changelog updated.\n",
    )
    assert not failed and asked["status"] == "needs_ok", asked
    route = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"

    refused = await client.post(route, json={"choice": "everyone"}, headers=_as(DAVE))
    assert refused.status_code == 403, refused.text
    assert read_skills(factory, project_id) == []
    # The ask stays for them to discard.
    discarded = await client.post(route, json={"choice": "discard"}, headers=_as(DAVE))
    assert discarded.status_code == 200, discarded.text


async def test_a_refused_approval_keeps_the_pending_change(app_client: Any, db_uri: str) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    bob_chat = _session(db_uri, project_id, BOB)
    factory = client._transport.app.state.factory
    write_skill(
        factory,
        project_id,
        SkillChange.parse(
            {"name": "deploys", "description": "How we deploy", "instructions": "1."}
        ),
        by=ALICE,
    )
    failed, asked = await _call(
        client, bob_chat, "omni_skill_write", name="deploys", instructions="1. Tag.\n"
    )
    assert not failed and asked["status"] == "needs_ok", asked
    # Deleted meanwhile, the edit can't apply; Bob still holds his change.
    assert delete_skill(factory, project_id, "deploys")
    route = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
    failed_ok = await client.post(route, json={"choice": "everyone"}, headers=_as(BOB))
    assert failed_ok.status_code == 400, failed_ok.text
    discarded = await client.post(route, json={"choice": "discard"}, headers=_as(BOB))
    assert discarded.status_code == 200 and discarded.json()["status"] == "discarded"
    malformed = await client.post(route, content=b"{", headers=_as(BOB))
    assert malformed.status_code == 400, malformed.text


def test_a_skill_near_the_cap_stays_readable() -> None:
    by = "session:" + "x" * 60
    base = {"name": "big", "description": "d", "instructions": ""}
    room = AGENT_SKILL_MAX_BYTES - len(
        json.dumps({**SkillChange.parse(base).applied(None, by=None)}, separators=(",", ":"))
    )
    # Fits without its author, not with it: refused rather than stored unreadable.
    change = SkillChange.parse({**base, "instructions": "a" * (room - 10)})
    change.applied(None, by=None)
    with pytest.raises(OmnigentError):
        change.applied(None, by=by)


def test_a_case_variant_of_skill_md_is_refused() -> None:
    for path in ("skill.md", "Skill.MD", "SKILL.md"):
        with pytest.raises(OmnigentError):
            SkillChange.parse({"name": "x", "files": {path: "text"}})


async def test_managers_change_skills_and_editors_are_refused(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    base = f"/v1/omni-agents/{project_id}/skills"
    body = {"description": "On-call handoff steps", "instructions": "1. Page the next shift."}

    for manager in (ALICE, CAROL):
        made = await client.put(f"{base}/handoff", json=body, headers=_as(manager))
        assert made.status_code == 200, made.text
    edited = await client.put(
        f"{base}/handoff", json={"description": "On-call handoff"}, headers=_as(CAROL)
    )
    assert edited.status_code == 200 and edited.json()["status"] == "updated", edited.text

    # Bob, an Editor, reads them but can't change them.
    listed = await client.get(base, headers=_as(BOB))
    assert listed.status_code == 200
    assert [(s["name"], s["description"]) for s in listed.json()["data"]] == [
        ("handoff", "On-call handoff")
    ]
    read = await client.get(f"{base}/handoff", headers=_as(BOB))
    assert read.status_code == 200 and read.json()["instructions"] == "1. Page the next shift."
    for method in ("put", "delete"):
        kwargs: dict[str, Any] = {"json": body} if method == "put" else {}
        refused = await getattr(client, method)(f"{base}/handoff", headers=_as(BOB), **kwargs)
        assert refused.status_code == 403, refused.text
        assert refused.json()["error"]["message"] == MANAGERS_ONLY

    # Someone without access sees no agent at all.
    stranger = await client.get(base, headers=_as("dave@example.com"))
    assert stranger.status_code == 404
    # The agent changes skills with its tools, never through a person's route.
    coordinator = _session(db_uri, project_id, ALICE, role=True)
    from_agent = await client.put(f"{base}/handoff", json=body, headers=coordinator)
    assert from_agent.status_code == 403

    deleted = await client.delete(f"{base}/handoff", headers=_as(CAROL))
    assert deleted.status_code == 200, deleted.text
    missing = await client.get(f"{base}/handoff", headers=_as(ALICE))
    assert missing.status_code == 404


async def test_new_sessions_list_each_skills_name_and_description(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    factory = client._transport.app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)

    def text_for(headers: dict[str, str]) -> str:
        conversation = conversations.get_conversation(headers[ORCHESTRATION_SOURCE_HEADER])
        assert conversation is not None
        return current_session_instructions(conversation) or ""

    first = text_for(_session(db_uri, project_id, ALICE))
    assert SKILLS_GUIDANCE in first and "This agent has no skills yet." in first

    write_skill(
        factory,
        project_id,
        SkillChange.parse(
            {
                "name": "review-migrations",
                "description": "Checklist for reviewing database migrations",
                "instructions": CHECKLIST,
            }
        ),
        by=ALICE,
    )
    for headers in (
        _session(db_uri, project_id, BOB),
        _session(db_uri, project_id, ALICE, role=True),
    ):
        text = text_for(headers)
        assert "- `review-migrations`: Checklist for reviewing database migrations" in text
        # The index names skills; their bodies are read on demand.
        assert CHECKLIST not in text


def _skill(name: str, description: str) -> AgentSkill:
    return AgentSkill(name, description, {SKILL_FILE: ""}, 0, None)


def test_the_index_stays_within_its_budget() -> None:
    skills = [_skill(f"skill-{n:03d}", "d" * 500) for n in range(100)]
    index = skills_index(skills)
    lines = index.splitlines()
    assert len(index.encode("utf-8")) <= SKILL_INDEX_MAX_BYTES
    assert lines[-1].startswith("- …and ") and "omni_skill_list" in lines[-1]
    assert all(len(line) < 230 for line in lines)


def test_a_change_merges_into_the_current_folder() -> None:
    current = {
        "name": "x",
        "description": "old",
        "instructions": "steps",
        "files": {"a.md": "A", "b.md": "B"},
    }
    change = SkillChange.parse({"name": "x", "files": {"a.md": None, "c/d.md": "D"}})
    applied = change.applied(current, by=None)
    assert applied["files"] == {"b.md": "B", "c/d.md": "D"}
    assert applied["description"] == "old" and applied["instructions"] == "steps"
    with pytest.raises(OmnigentError):
        SkillChange.parse({"name": "x"}).applied(None, by=None)


async def _first_chat(client: Any, db_uri: str) -> tuple[str, dict[str, str]]:
    """Alice's just-made agent and the headers of her first chat with it."""
    created = await client.post("/v1/omni-agents", json={"name": "Release desk"}, headers=HEADERS)
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    chat = await client.post(
        "/v1/sessions",
        json={
            "project_id": agent_id,
            "agent_id": NATIVE_AGENT_ID,
            "labels": {THREAD_LABEL_KEY: agent_id},
        },
        headers=HEADERS,
    )
    assert chat.status_code == 201, chat.text
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(
        chat.json()["id"], token_bound_runner_id(token)
    )
    return agent_id, {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: chat.json()["id"],
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


async def test_a_new_agents_first_chat_saves_skills_and_rules_with_its_own_tools(
    app_client: Any, db_uri: str
) -> None:
    """Guards that the first chat the composer files into a just-made agent gets the skill
    and rule tools, so "save this as a skill" lands in the agent, not in a file the harness
    writes."""
    client = app_client
    agent_id, session = await _first_chat(client, db_uri)

    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        session[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    assert SKILLS_GUIDANCE in (current_session_instructions(conversation) or "")

    listed = await _rpc(client, session, "tools/list")
    assert listed.status_code == 200, listed.text
    names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert {"omni_skill_write", "omni_skill_list", "omni_mandate_edit"} <= names, names

    failed, made = await _call(
        client,
        session,
        "omni_skill_write",
        name="release-notes",
        description="How to write the weekly release notes",
        instructions=CHECKLIST,
    )
    # A person's chat asks them first, through the agent's own save card.
    assert not failed and made["status"] == "needs_ok", made
    saved = await client.post(
        f"/v1/omni-agents/{agent_id}/skill-saves/{made['save']}",
        json={"choice": "everyone"},
        headers=HEADERS,
    )
    assert saved.status_code == 200, saved.text
    assert [
        skill.name for skill in read_skills(client._transport.app.state.factory, agent_id)
    ] == ["release-notes"]

    failed, receipt = await _call(
        client,
        session,
        "omni_mandate_edit",
        operation="add_section",
        section="Rules",
        text="- Ship on Fridays only after a dry run.",
    )
    assert not failed and receipt["saved"] is True, receipt
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    assert "- Ship on Fridays only after a dry run." in (
        factory_settings(project.config).get("mandate") or ""
    )


def _mandate(db_uri: str, agent_id: str) -> str:
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    return factory_settings(project.config).get("mandate") or ""


async def test_the_mandate_never_names_a_skill_so_a_discard_or_delete_leaves_no_stale_rule(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    agent_id, session = await _first_chat(client, db_uri)
    factory = client._transport.app.state.factory
    assert "Never name a skill in the mandate" in SKILLS_GUIDANCE
    assert "Tell them with the tool's one-line `reply`" in SKILLS_GUIDANCE

    failed, made = await _call(
        client,
        session,
        "omni_skill_write",
        name="release-notes",
        description="How to write the weekly release notes",
        instructions=CHECKLIST,
    )
    assert not failed and made["status"] == "needs_ok", made
    # While the card waits, a rule pointing at the skill is refused.
    failed, text = await _call(
        client,
        session,
        "omni_mandate_edit",
        parse_json=False,
        operation="add_section",
        section="Release notes",
        text="- Follow the `release-notes` skill every time.",
    )
    assert failed and "don't name a skill" in text, text
    # Written plainly, the waiting skill's name is still known, in a new heading too.
    failed, text = await _call(
        client,
        session,
        "omni_mandate_edit",
        parse_json=False,
        operation="add_section",
        section="Release notes skill",
        text="- Follow it every time.",
    )
    assert failed and "don't name a skill" in text, text
    route = f"/v1/omni-agents/{agent_id}/skill-saves/{made['save']}"
    discarded = await client.post(route, json={"choice": "discard"}, headers=HEADERS)
    assert discarded.status_code == 200 and discarded.json()["status"] == "discarded"
    assert read_skills(factory, agent_id) == []
    assert "release-notes" not in _mandate(db_uri, agent_id)

    # Saved, it's still refused by name, written any way.
    failed, made = await _call(
        client,
        session,
        "omni_skill_write",
        name="release-notes",
        description="How to write the weekly release notes",
        instructions=CHECKLIST,
    )
    assert not failed, made
    route = f"/v1/omni-agents/{agent_id}/skill-saves/{made['save']}"
    saved = await client.post(route, json={"choice": "everyone"}, headers=HEADERS)
    assert saved.status_code == 200 and saved.json()["status"] == "saved", saved.text
    failed, text = await _call(
        client,
        session,
        "omni_mandate_edit",
        parse_json=False,
        operation="add_section",
        section="Release notes",
        text="- Before tagging, run release-notes; that skill has the steps.",
    )
    assert failed and "don't name a skill" in text, text
    # The rule itself, without the skill's name, is saved.
    failed, receipt = await _call(
        client,
        session,
        "omni_mandate_edit",
        operation="add_section",
        section="Release notes",
        text="- Put breaking changes first.",
    )
    assert not failed and receipt["saved"] is True, receipt

    failed, asked = await _call(client, session, "omni_skill_delete", name="release-notes")
    assert not failed and asked["status"] == "needs_ok", asked
    route = f"/v1/omni-agents/{agent_id}/skill-saves/{asked['save']}"
    deleted = await client.post(route, json={"choice": "everyone"}, headers=HEADERS)
    assert deleted.status_code == 200 and deleted.json()["status"] == "deleted", deleted.text
    assert read_skills(factory, agent_id) == []
    mandate = _mandate(db_uri, agent_id)
    assert "- Put breaking changes first." in mandate
    assert "release-notes" not in mandate and "skill" not in mandate.lower()


async def test_a_waiting_skill_is_known_by_name_past_many_answered_saves(
    app_client: Any, db_uri: str
) -> None:
    """Guards that answered saves, which are kept, can't hide a waiting one's name."""
    client = app_client
    agent_id, session = await _first_chat(client, db_uri)
    factory = client._transport.app.state.factory
    # Keys sort first, so the waiting save lands past the first page. The write limit is
    # lifted only while seeding: it's per second, and months of answered saves aren't.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(factory.beta, "_take_write", lambda *_: None)
        for index in range(PAGE_MAX + 20):
            factory.beta.put_doc(
                agent_id,
                SAVE_KIND,
                f"{index:032x}",
                {
                    "v": 1,
                    "person": ALICE,
                    "session_id": session[ORCHESTRATION_SOURCE_HEADER],
                    "change": {"name": f"old-{index}", "description": "Old", "instructions": "x"},
                    "answered": "discarded",
                },
            )
    failed, made = await _call(
        client,
        session,
        "omni_skill_write",
        name="release-notes",
        description="How to write the weekly release notes",
        instructions=CHECKLIST,
    )
    assert not failed and made["status"] == "needs_ok", made
    failed, text = await _call(
        client,
        session,
        "omni_mandate_edit",
        parse_json=False,
        operation="add_section",
        section="Release notes",
        text="- Follow the release-notes skill every time.",
    )
    assert failed and "don't name a skill" in text, text
    assert "release-notes" not in _mandate(db_uri, agent_id)
