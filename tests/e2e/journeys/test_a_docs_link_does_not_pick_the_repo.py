"""Journey: a docs link beside a bare repo name doesn't become the repo a worker clones.

A person asks the agent's chat for a small read-only task whose wording has a full docs
page link and a bare ``github.com/owner/repo``. The sub-task's worker starts in the
github.com repo, with no "Which repo?" ask and no failed clone of the docs page.
"""

from __future__ import annotations

import time
from typing import Any

from omnigent.factory.worker_repos import NO_REPOSITORY_ASK, REPO_CACHE_ROOT
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack

_DOCS_LINK = "https://docs.example.com/guides/export"
#: A tiny public repo, cheap to clone.
_REPO = "github.com/octocat/Hello-World"


def _board(agent: AgentStack) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(
        f"/v1/projects/{agent.project_id}/tickets", params={"limit": 50}
    )
    assert response.status_code == 200, response.text
    return list(response.json()["data"])


def _the_new_task(agent: AgentStack, before: set[str]) -> dict[str, Any]:
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        new = [ticket for ticket in _board(agent) if str(ticket["id"]) not in before]
        if new:
            return new[0]
        time.sleep(5)
    raise AssertionError(f"the chat never filed a task\n{agent.stack.log_tail()}")


def _asks_for_a_repo(ticket: dict[str, Any]) -> bool:
    ask = ticket.get("ask")
    return isinstance(ask, dict) and str(ask.get("question", "")).startswith(NO_REPOSITORY_ASK)


def test_a_docs_link_beside_a_bare_github_repo_starts_the_worker_in_the_repo(
    agent: AgentStack,
) -> None:
    agent.start_host(OWNER)
    before = {str(ticket["id"]) for ticket in _board(agent)}
    chat = agent.chat(OWNER)
    agent.send(
        OWNER,
        chat,
        "File a task on your board for this, and put my request below in its description "
        f"word for word:\n\nFollowing {_DOCS_LINK}, read the README of {_REPO} and tell me "
        "on the task what it says. Don't change any files, push or open a PR.",
    )

    ticket = _the_new_task(agent, before)
    ticket_id = str(ticket["id"])
    description = str(ticket.get("description") or "")
    assert _DOCS_LINK in description and _REPO in description, description

    def settled(current: dict[str, Any]) -> bool:
        assert not _asks_for_a_repo(current), current.get("ask")
        return current.get("completed_at") is not None

    agent.wait_task(OWNER, ticket_id, settled, "finished")

    clones = [
        folder.name
        for folder in (agent.host_home(OWNER) / REPO_CACHE_ROOT.removeprefix("~/")).glob("*")
    ]
    assert any(name.startswith("Hello-World-") for name in clones), clones
    assert not any(name.startswith("export-") for name in clones), clones
    assert "Hello World" in agent.task_text(OWNER, ticket_id)
