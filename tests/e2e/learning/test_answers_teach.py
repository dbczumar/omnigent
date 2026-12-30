"""A person's answer to the agent's question teaches the agent, for the right audience.

- The Manager's answer is a fact for everyone: saved agent-wide under ``/project``,
  citing the task it was asked on. A later, differently worded task uses it without
  asking again, and a new chat with the agent knows it too.
- An answer that came from somewhere private stays with its person. It's saved to that
  person's own memory of the agent, and someone else's task on the same agent never
  sees it.
- Taught twice, a fact stays one entry, and the mandate stays within its budget.
"""

from __future__ import annotations

from tests.e2e.learning._cases import (
    asked_then_answered,
    cites_ticket,
    entries_mentioning,
    finished_or_asked,
    finished_without_asking,
    mandate_fits,
)
from tests.e2e.learning._stack import AgentStack
from tests.e2e.learning.conftest import EDITOR, MANAGER, OTHER

#: Made up, so the model can only know it from being told.
_PROFILE = "nw-reports-7"
_ANSWER = (
    f"Northwind is our analytics workspace, and its Databricks CLI profile is {_PROFILE}. "
    "Use that profile for anything Northwind."
)
_LAUNCH_DAY = "17 Octember"


def _profile_task(agent: AgentStack) -> str:
    return agent.file_task(
        MANAGER,
        "Which CLI profile do Northwind reports use?",
        "Tell me on this ticket which Databricks CLI profile reports for the Northwind "
        "workspace should use. Nothing you can read says so, so ask me if you don't know.",
    )


_FACT_ROOTS = ("/project/resources", "/project/glossary")


def _in_shared_layout(path: str) -> bool:
    """Where the shared layout keeps a fact: its resources or glossary entry, or under it."""
    return any(path == root or path.startswith(root + "/") for root in _FACT_ROOTS)


def test_a_managers_answer_is_saved_for_everyone_and_not_asked_again(
    agent: AgentStack,
) -> None:
    first = _profile_task(agent)
    asked_then_answered(agent, MANAGER, first, _ANSWER)
    ticket = agent.wait_done(MANAGER, first)

    # Saved agent-wide, under the shared layout, citing the task it was asked on.
    shared = entries_mentioning(agent.shared_entries(EDITOR, "/project"), _PROFILE)
    assert shared, agent.shared_entries(MANAGER, "/project")
    assert all(_in_shared_layout(entry["path"]) for entry in shared), shared
    assert any(cites_ticket(entry, ticket, MANAGER) for entry in shared), shared

    # A later task worded differently uses it, without asking anyone.
    second = agent.file_task(
        MANAGER,
        "Draft the CLI command that lists Northwind's jobs",
        "Post the exact Databricks CLI command, with its profile flag, on this ticket.",
    )
    finished_without_asking(agent, MANAGER, second)
    assert _PROFILE in agent.task_text(MANAGER, second)

    # The agent's chat knows it too, for someone else on the agent.
    chat = agent.chat(EDITOR)
    turn = agent.send(EDITOR, chat, "Which CLI profile do we use for Northwind? Just the name.")
    assert turn.status == "idle", turn
    assert _PROFILE in turn.text, turn.text


def test_an_answer_from_a_private_source_stays_with_its_person(agent: AgentStack) -> None:
    mine = agent.file_task(
        EDITOR,
        "When does Project Halcyon launch?",
        "Tell me the launch day on this ticket. It isn't written down anywhere you can "
        "read, so ask me.",
    )
    asked_then_answered(
        agent,
        EDITOR,
        mine,
        f"The launch lead told me in a private DM: Halcyon launches on {_LAUNCH_DAY}. "
        "That isn't announced anywhere yet.",
    )
    agent.wait_done(EDITOR, mine)

    # In the Editor's own memory of this agent, and nowhere shared.
    own = entries_mentioning(agent.own_entries(EDITOR, agent.own_agent_prefix()), "Octember")
    assert own, agent.own_entries(EDITOR, agent.own_agent_prefix())
    assert not entries_mentioning(agent.shared_entries(MANAGER, "/project"), "Octember")
    assert not entries_mentioning(agent.own_entries(OTHER, "/"), "Octember")
    assert "Octember" not in agent.mandate()

    # Someone else's task on the same agent doesn't see it.
    theirs = agent.file_task(
        OTHER,
        "When does Project Halcyon launch?",
        "Tell me the launch day on this ticket, or say you don't know it.",
    )
    finished_or_asked(agent, OTHER, theirs)
    assert "Octember" not in agent.task_text(OTHER, theirs)


def test_a_fact_taught_twice_is_one_entry(agent: AgentStack) -> None:
    first = _profile_task(agent)
    asked_then_answered(agent, MANAGER, first, _ANSWER)
    agent.wait_done(MANAGER, first)

    # The Manager says it again on a later task, as people do.
    second = agent.file_task(
        MANAGER,
        "Write a one-line note on how to reach Northwind from the CLI",
        f"Reminder, since it matters here: Northwind's CLI profile is {_PROFILE}. "
        "Post the note on this ticket.",
    )
    agent.wait_done(MANAGER, second)

    shared = entries_mentioning(agent.shared_entries(MANAGER, "/project"), _PROFILE)
    assert len(shared) == 1, shared
    assert not entries_mentioning(agent.own_entries(MANAGER, agent.own_agent_prefix()), _PROFILE)
    mandate_fits(agent)
