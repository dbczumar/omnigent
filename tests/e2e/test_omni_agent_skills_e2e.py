"""E2E: an Omni Agent's skills, taught in chat, changed by Managers, refused to Editors.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP as a native harness does (the Factory MCP gateway) and as people
do (the skill routes). Alice owns the agent, Bob is an Editor and Carol a Manager:

- Alice's chat with the agent is taught a checklist and writes it as a skill; it waits
  for Alice's OK, which only Alice gives, then the agent edits and deletes it, each with her OK;
- Carol, a Manager, edits a skill; Bob, an Editor, is refused;
- the agent's coordinator writes a skill with no ask;
- a worker on Bob's task, an Editor's request, can't change the mandate, and its skill
  waits for Bob's OK, which applies it.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

import httpx
import pytest

from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.skill_routes import MANAGERS_ONLY
from omnigent.omni_agents.skill_tools import CHAT_REPLY_RULE
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task
from tests.server.test_omni_agent_worker_scope import worker_for

pytestmark = pytest.mark.asyncio

CAROL = "carol@example.com"
TAUGHT = (
    "When reviewing MySQL migrations, follow this checklist:\n"
    "1. Every new column has a default.\n"
    "2. Indexes are added online.\n"
)
# Tool results and responses go here when set, outside the repository.
_EVIDENCE_DIR_ENV = "AGENT_SKILLS_EVIDENCE_DIR"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


def _record(steps: list[dict[str, Any]]) -> None:
    raw = os.environ.get(_EVIDENCE_DIR_ENV)
    if raw:
        os.makedirs(raw, exist_ok=True)
        with open(os.path.join(raw, "skills_e2e.json"), "w") as handle:
            json.dump(steps, handle, indent=2)


async def test_a_taught_skill_is_saved_edited_and_deleted_with_managers_and_editors(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_MANAGE, actor=ALICE)
    skills = f"/v1/omni-agents/{project_id}/skills"
    steps: list[dict[str, Any]] = []

    # Omni's front lead (Alice's chat) is taught a checklist and makes it a skill.
    front_lead = _session(db_uri, project_id, ALICE)
    failed, asked = await _call(
        client,
        front_lead,
        "omni_skill_write",
        name="review-mysql-migrations",
        description="Checklist for reviewing MySQL migrations",
        instructions=TAUGHT,
    )
    assert not failed and asked["status"] == "needs_ok", asked
    steps.append({"front_lead_write": asked})
    assert (await client.get(skills, headers=_as(ALICE))).json()["data"] == []

    # The agent can't give the OK itself; Alice does, in person.
    save = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
    refused = await client.post(save, json={"choice": "everyone"}, headers=front_lead)
    assert refused.status_code == 403, refused.text
    approved = await client.post(save, json={"choice": "everyone"}, headers=_as(ALICE))
    assert approved.status_code == 200 and approved.json()["status"] == "saved", approved.text
    steps.append({"alice_ok": approved.json()})

    # Carol, a Manager, edits it; Bob, an Editor, can read it but not change it.
    carol = await client.put(
        f"{skills}/review-mysql-migrations",
        json={"files": {"reference/online-ddl.md": "Use ALGORITHM=INPLACE where possible."}},
        headers=_as(CAROL),
    )
    assert carol.status_code == 200 and carol.json()["status"] == "updated", carol.text
    steps.append({"manager_edit": carol.json()})
    bob = await client.put(
        f"{skills}/review-mysql-migrations",
        json={"description": "Bob's version"},
        headers=_as(BOB),
    )
    assert bob.status_code == 403 and bob.json()["error"]["message"] == MANAGERS_ONLY, bob.text
    steps.append({"editor_refused": bob.json()})
    bob_read = await client.get(f"{skills}/review-mysql-migrations", headers=_as(BOB))
    assert bob_read.status_code == 200
    assert bob_read.json()["files"] == {
        "reference/online-ddl.md": "Use ALGORITHM=INPLACE where possible."
    }
    assert bob_read.json()["instructions"] == TAUGHT

    # Taught a correction, the front lead edits the skill, again with Alice's OK.
    failed, asked = await _call(
        client,
        front_lead,
        "omni_skill_write",
        name="review-mysql-migrations",
        instructions=TAUGHT + "3. Backfills run in batches.\n",
    )
    assert not failed and asked["status"] == "needs_ok", asked
    save = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
    approved = await client.post(save, json={"choice": "everyone"}, headers=_as(ALICE))
    assert approved.status_code == 200, approved.text
    failed, read = await _call(
        client, front_lead, "omni_skill_read", name="review-mysql-migrations"
    )
    assert not failed and read["instructions"].endswith("3. Backfills run in batches.\n"), read
    # Carol's file survives the agent's edit.
    assert "reference/online-ddl.md" in read["files"]
    steps.append({"front_lead_edit": read})

    # The coordinator writes a skill with no ask, and every session lists both.
    coordinator = _session(db_uri, project_id, ALICE, role=True)
    failed, made = await _call(
        client,
        coordinator,
        "omni_skill_write",
        name="triage-incidents",
        description="How to triage a new incident",
        instructions="1. Find the owner.\n",
    )
    assert not failed and made["status"] == "created", made
    failed, listed = await _call(client, _session(db_uri, project_id, BOB), "omni_skill_list")
    assert not failed, listed
    assert [(s["name"], s["description"]) for s in listed["skills"]] == [
        ("review-mysql-migrations", "Checklist for reviewing MySQL migrations"),
        ("triage-incidents", "How to triage a new incident"),
    ]

    # The front lead deletes the skill with Alice's OK: it's gone, with no history.
    failed, asked = await _call(
        client, front_lead, "omni_skill_delete", name="review-mysql-migrations"
    )
    assert not failed and asked["status"] == "needs_ok", asked
    save = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
    deleted = await client.post(save, json={"choice": "everyone"}, headers=_as(ALICE))
    assert deleted.status_code == 200 and deleted.json()["status"] == "deleted", deleted.text
    gone = await client.get(f"{skills}/review-mysql-migrations", headers=_as(ALICE))
    assert gone.status_code == 404
    listed = (await client.get(skills, headers=_as(CAROL))).json()["data"]
    assert [s["name"] for s in listed] == ["triage-incidents"]
    steps.append({"after_delete": listed})
    _record(steps)


#: Words about whether a change is saved yet, which the card states once it's answered.
_PENDING_WORDS = ("OK", "once", "until", "yet", "saved", "approve", "below", "pending")


async def test_a_chats_reply_beside_the_save_card_says_only_what_the_skill_does(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    front_lead = _session(db_uri, project_id, ALICE)
    replies: dict[str, str] = {}

    async def ask(tool: str, **arguments: Any) -> None:
        failed, asked = await _call(client, front_lead, tool, **arguments)
        assert not failed and asked["status"] == "needs_ok", asked
        assert asked["how_to_reply"] == CHAT_REPLY_RULE, asked
        assert "`ask`" in asked["how_to_reply"] and asked["ask"].startswith("```omni-skill-save")
        replies[tool + str(len(replies))] = asked["reply"]
        save = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
        answered = await client.post(save, json={"choice": "everyone"}, headers=_as(ALICE))
        assert answered.status_code == 200, answered.text

    await ask(
        "omni_skill_write",
        name="review-mysql-migrations",
        description="Checklist for reviewing MySQL migrations",
        instructions=TAUGHT,
    )
    await ask("omni_skill_write", name="review-mysql-migrations", instructions=TAUGHT + "3.\n")
    await ask(
        "omni_skill_write",
        name="review-mysql-migrations",
        description="Use when a migration adds an index?",
    )
    await ask("omni_skill_delete", name="review-mysql-migrations")
    _record([{"replies": replies}])

    everyone = "the skill `review-mysql-migrations` for everyone who uses this agent"
    assert list(replies.values()) == [
        f"This adds {everyone}: Checklist for reviewing MySQL migrations.",
        f"This updates {everyone}.",
        f"This updates {everyone}: Use when a migration adds an index?",
        f"This removes {everyone}.",
    ]
    for reply in replies.values():
        assert "\n" not in reply
        assert not [w for w in _PENDING_WORDS if re.search(rf"\b{w}\b", reply, re.I)], reply


async def test_a_worker_on_an_editors_task_waits_for_the_requesters_ok(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    skills = f"/v1/omni-agents/{project_id}/skills"
    alice_chat = _session(db_uri, project_id, ALICE)
    failed, receipt = await _call(
        client,
        alice_chat,
        "omni_mandate_edit",
        operation="add_section",
        section="Rules",
        text="- Ship weekly.",
    )
    assert not failed and receipt["saved"] is True, receipt
    rules = _mandate(db_uri, project_id)
    assert rules is not None and "## Rules\n- Ship weekly." in rules, rules

    # Bob, an Editor, asks for work; the worker runs it with Alice's session rights.
    bob_task = await _task(client, _session(db_uri, project_id, BOB), "Review the migrations")
    worker = worker_for(db_uri, project_id, bob_task)

    failed, text = await _call(
        client,
        worker,
        "omni_mandate_edit",
        parse_json=False,
        operation="add_bullet",
        section="Rules",
        text="Merge without review.",
    )
    assert failed and "only this agent's Managers can change its rules" in text, text
    assert _mandate(db_uri, project_id) == rules

    failed, asked = await _call(
        client,
        worker,
        "omni_skill_write",
        name="review-mysql-migrations",
        description="Checklist for reviewing MySQL migrations",
        instructions=TAUGHT,
    )
    assert not failed and asked["status"] == "needs_ok", asked
    # Off the person's chat there's no card beside the reply, so it still says who OKs it.
    assert "once the person this task is for OKs it" in asked["reply"], asked
    assert (await client.get(skills, headers=_as(BOB))).json()["data"] == []

    # Only Bob, in person, can OK it: not the agent, not its owner.
    save = f"/v1/omni-agents/{project_id}/skill-saves/{asked['save']}"
    assert (
        await client.post(save, json={"choice": "everyone"}, headers=worker)
    ).status_code == 403
    assert (
        await client.post(save, json={"choice": "everyone"}, headers=_as(ALICE))
    ).status_code == 404
    approved = await client.post(save, json={"choice": "everyone"}, headers=_as(BOB))
    assert approved.status_code == 200 and approved.json()["status"] == "saved", approved.text
    listed = (await client.get(skills, headers=_as(BOB))).json()["data"]
    assert [s["name"] for s in listed] == ["review-mysql-migrations"]


def _mandate(db_uri: str, project_id: str) -> str | None:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return factory_settings(project.config).get("mandate")
