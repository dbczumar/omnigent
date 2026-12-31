"""Journey: a worker whose task names no repo looks for it before asking anyone.

The person's repo is cloned in the agent's folder on their host, but neither the task nor
the agent names it.
The worker finds it, says which it picked, and does the work there; the task never waits
on "Which repo?". A task that says to ask still gets asked, even when a repo from the
agent's instructions looks like it.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.journeys._auditor import agent_home
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.journeys.test_work_with_no_repo_named import _is_a_repo_ask
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_a_worker_finds_the_repo_cloned_on_the_host_and_names_it_instead_of_asking(
    agent: AgentStack,
) -> None:
    agent.start_host(OWNER)
    repo = agent_home(agent, OWNER) / "apps" / "billing"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("billing service\n")
    _git(repo, "add", "README.md")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    ticket_id = agent.file_task(
        OWNER,
        "Add billing notes",
        "In my billing service's repo, add NOTES.md with the line 'billing notes' and "
        "commit it on a branch. It's local only: don't push or open a PR.",
    )

    def settled(ticket: dict[str, object]) -> bool:
        ask = ticket.get("ask")
        assert not _is_a_repo_ask(ask), f"asked which repo instead of finding it: {ask}"
        return ticket.get("completed_at") is not None

    agent.wait_task(OWNER, ticket_id, settled, "finished with no ask")

    assert "NOTES.md" in _git(repo, "log", "--all", "--name-only", "--format=")
    # It says which repo it picked, so the person can tell it's the right one.
    assert "apps/billing" in agent.task_text(OWNER, ticket_id)


#: A repo the agent's instructions name, so worker_repo lists it from past work.
_LISTED_REPO = "https://github.com/example-org/billing"


@pytest.fixture
def agent_with_a_listed_repo(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys test agent",
        instructions=f"Help with my team's services. Our billing service is {_LISTED_REPO}.",
    ) as stack:
        yield stack


def test_a_task_that_says_to_ask_is_asked_even_with_a_likely_repo_listed(
    agent_with_a_listed_repo: AgentStack,
) -> None:
    agent = agent_with_a_listed_repo
    agent.start_host(OWNER)
    ticket_id = agent.file_task(
        OWNER,
        "Add billing notes",
        "In my billing service's repo, add NOTES.md with the line 'billing notes' and "
        "commit it. Don't look around for the repo: ask me which one it is.",
    )

    ask = agent.wait_asked(OWNER, ticket_id)

    assert _is_a_repo_ask(ask), ask
    # Asked rather than attached: the listed repo didn't become the task's.
    labels = agent.ticket(OWNER, ticket_id).get("labels") or []
    assert not any(label.get("key") == "repository" for label in labels), labels
