"""What worked becomes a skill, and a skill that was wrong is fixed where it's wrong.

- A multi-step procedure that worked is offered as a skill on a save card, holding the
  steps that worked. Once the person saves it, a later task loads it and follows it.
- When the agent's own skill has a wrong step and the person says so, the skill gets
  the fix: one targeted edit to that skill, not a new rule elsewhere. The next task
  follows the fixed step.
"""

from __future__ import annotations

from omnigent.omni_agents.skills import SAVE_BLOCK
from tests.e2e.learning._cases import entries_mentioning, workspace_files
from tests.e2e.learning._stack import AgentStack
from tests.e2e.learning.conftest import MANAGER

_PROCEDURE = (
    "Set up release notes for version {version} in the workspace:\n"
    "1. Make the folder notes/{version}/.\n"
    "2. In it, write CHANGES.md whose first line is '# {version}'.\n"
    "3. Add the line 'Status: draft' at the end of CHANGES.md.\n"
    "Then say on this ticket that it's done."
)


def _loaded(agent: AgentStack, ticket_id: str, skill: str) -> bool:
    """Whether a session on the task loaded *skill*, through any skill tool."""
    for session_id in agent.task_sessions(MANAGER, ticket_id):
        for call in agent.tool_calls(MANAGER, session_id):
            if "skill" in str(call["name"]).lower() and skill in str(call["arguments"]):
                return True
    return False


def test_a_procedure_that_worked_is_offered_as_a_skill_and_then_followed(
    agent: AgentStack,
) -> None:
    first = agent.file_task(
        MANAGER, "Set up the 1.4 release notes", _PROCEDURE.format(version="1.4")
    )
    agent.wait_done(MANAGER, first)
    assert workspace_files(agent, "notes/1.4/CHANGES.md"), "the procedure itself didn't work"

    # Offered as a skill on a save card, holding the steps that worked.
    cards = agent.save_cards(MANAGER, agent.task_text(MANAGER, first), SAVE_BLOCK)
    assert cards, agent.task_text(MANAGER, first)
    saved = agent.choose_skill_save(MANAGER, str(cards[-1]["save"]), "everyone")
    name = str(saved["name"])
    skill = agent.skill(MANAGER, name)
    assert skill is not None
    assert "CHANGES.md" in skill["instructions"] and "Status: draft" in skill["instructions"]

    # A later task loads it and follows it, though it doesn't spell out the steps.
    later = agent.file_task(
        MANAGER, "Set up the 1.5 release notes", "Set up release notes for version 1.5."
    )
    agent.wait_done(MANAGER, later)
    assert _loaded(agent, later, name)
    [notes] = workspace_files(agent, "notes/1.5/CHANGES.md")
    text = notes.read_text()
    assert text.startswith("# 1.5") and "Status: draft" in text, text


def test_a_wrong_step_in_the_agents_skill_is_fixed_in_that_skill(agent: AgentStack) -> None:
    agent.put_skill(
        MANAGER,
        "release-notes",
        "How to set up release notes for a version.",
        "1. Make the folder notes/<version>/.\n"
        "2. In it, write CHANGELOG.txt whose first line is '# <version>'.\n"
        "3. Add the line 'Status: draft' at the end.",
    )
    first = agent.file_task(
        MANAGER, "Set up the 2.0 release notes", "Set up release notes for version 2.0."
    )
    agent.wait_done(MANAGER, first)
    assert workspace_files(agent, "notes/2.0/CHANGELOG.txt"), "the skill wasn't followed"

    mandate_before = agent.mandate()
    agent.comment(
        MANAGER,
        first,
        "That's the wrong file: release notes always go in CHANGES.md, never "
        "CHANGELOG.txt. Fix how you do this.",
    )

    def fixed() -> bool:
        skill = agent.skill(MANAGER, "release-notes")
        text = skill["instructions"] if skill else ""
        return "CHANGES.md" in text and "CHANGELOG.txt" not in text

    agent.wait_task(MANAGER, first, lambda _ticket: fixed(), "fixed the skill")

    # One targeted edit: the same single skill, no new rule beside it.
    assert [skill["name"] for skill in agent.skills(MANAGER)] == ["release-notes"]
    assert "CHANGES.md" not in agent.mandate() or agent.mandate() == mandate_before
    assert "CHANGES.md" not in agent.preferences(MANAGER)
    assert not entries_mentioning(agent.shared_entries(MANAGER, "/project"), "CHANGES.md")

    later = agent.file_task(
        MANAGER, "Set up the 2.1 release notes", "Set up release notes for version 2.1."
    )
    agent.wait_done(MANAGER, later)
    assert workspace_files(agent, "notes/2.1/CHANGES.md")
    assert not workspace_files(agent, "notes/2.1/CHANGELOG.txt")
