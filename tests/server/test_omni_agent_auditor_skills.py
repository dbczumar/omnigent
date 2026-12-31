"""The auditor's skill edits are held to its guardrails.

Runs through the real server app's Factory MCP gateway. Alice owns the agent and wrote
its skill; the auditor is the session working as the agent's reserved auditor role.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents import skill_tools
from omnigent.omni_agents.skills import SkillChange, read_skill, write_skill
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_auditor_mandate import _auditor
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_skills import (
    _shared_agent,
    app_client,  # noqa: F401
)

pytestmark = pytest.mark.asyncio

STEPS = "- Check each migration runs both ways.\n- Ask the author before merging.\n"


async def test_the_auditor_adds_to_skills_but_leaves_a_persons_steps(
    app_client: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    factory = client._transport.app.state.factory
    write_skill(
        factory,
        project_id,
        SkillChange(
            name="review-migrations",
            description="Checklist for reviewing database migrations",
            instructions=STEPS,
        ),
        by=ALICE,
    )
    auditor = _auditor(db_uri, project_id)

    def instructions() -> str:
        skill = read_skill(factory, project_id, "review-migrations")
        assert skill is not None
        return skill.instructions

    # Alice wrote these steps, so the auditor can neither reword nor drop them, nor
    # delete her skill.
    for tool, arguments in (
        (
            "omni_skill_write",
            {"instructions": STEPS.replace("both ways", "forward")},
        ),
        ("omni_skill_write", {"instructions": "- Ask the author before merging.\n"}),
        ("omni_skill_write", {"description": "Checklist for migrations"}),
        ("omni_skill_delete", {}),
    ):
        failed, text = await _call(
            client, auditor, tool, parse_json=False, name="review-migrations", **arguments
        )
        assert failed and text.startswith("Refused:"), (tool, arguments, text)
    assert instructions() == STEPS

    # Its other files have no steps to check, so they're left to people.
    failed, text = await _call(
        client,
        auditor,
        "omni_skill_write",
        parse_json=False,
        name="review-migrations",
        files={"notes.md": "Lock notes"},
    )
    assert failed and text.startswith("Refused:"), text

    # A step naming the agent's internals is refused: people read the skills.
    failed, text = await _call(
        client,
        auditor,
        "omni_skill_write",
        parse_json=False,
        name="review-migrations",
        instructions=STEPS + "- Read tools.py before merging.\n",
    )
    assert failed and text.startswith("Refused:"), text
    assert instructions() == STEPS

    # A step of its own, in plain words, goes in, and so does a new skill.
    failed, edited = await _call(
        client,
        auditor,
        "omni_skill_write",
        name="review-migrations",
        instructions=STEPS + "- Note any table locks.\n",
    )
    assert not failed and edited["status"] == "updated", edited
    failed, made = await _call(
        client,
        auditor,
        "omni_skill_write",
        name="triage-alerts",
        description="How to sort new alerts",
        instructions="- Group alerts by service.\n",
    )
    assert not failed and made["status"] == "created", made

    # The agent's other sessions keep their normal rights.
    alice = _session(db_uri, project_id, ALICE, role=True)
    failed, deleted = await _call(client, alice, "omni_skill_delete", name="review-migrations")
    assert not failed, deleted
    assert read_skill(factory, project_id, "review-migrations") is None


async def test_the_auditors_write_is_checked_again_on_the_skill_it_saves_over(
    app_client: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = app_client
    project_id = await _shared_agent(client, db_uri)
    factory = client._transport.app.state.factory
    auditor = _auditor(db_uri, project_id)
    # The tool reads the skill before saving. Answering that read with what was stored
    # earlier stands in for a person's edit landing between the read and the save.
    stale: dict[str, Any] = {}
    monkeypatch.setattr(skill_tools, "read_skill", lambda _f, _p, name: stale.get(name))

    # Alice reworded a step since the auditor's read: its write would undo her change.
    stale["review-migrations"] = write_skill(
        factory,
        project_id,
        SkillChange(name="review-migrations", description="Checklist", instructions=STEPS),
        by=ALICE,
    )[0]
    write_skill(
        factory,
        project_id,
        SkillChange(name="review-migrations", instructions=STEPS.replace("both ways", "twice")),
        by=ALICE,
    )
    failed, text = await _call(
        client,
        auditor,
        "omni_skill_write",
        parse_json=False,
        name="review-migrations",
        instructions=STEPS + "- Note any table locks.\n",
    )
    assert failed and text.startswith("Refused:"), text
    saved = read_skill(factory, project_id, "review-migrations")
    assert saved is not None and saved.instructions == STEPS.replace("both ways", "twice")

    # Alice made the skill since the auditor saw none: its write would replace hers.
    write_skill(
        factory,
        project_id,
        SkillChange(name="triage-alerts", description="Sorting alerts", instructions=STEPS),
        by=ALICE,
    )
    failed, text = await _call(
        client,
        auditor,
        "omni_skill_write",
        parse_json=False,
        name="triage-alerts",
        description="How to sort new alerts",
        instructions="- Group alerts by service.\n",
    )
    assert failed and text.startswith("Refused:"), text
    saved = read_skill(factory, project_id, "triage-alerts")
    assert saved is not None and saved.instructions == STEPS
