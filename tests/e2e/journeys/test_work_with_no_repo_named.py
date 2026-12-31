"""Journeys: a task that names no repo starts its worker without asking "Which repo?".

The agent has no default repo either. A read-only analysis just runs and finishes; a job
to build a new local repo makes one and commits in it. Only a worker that needs an
existing repo it can't find asks, and a local path in the reply gets it going.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


_REPO_WORD = re.compile(r"\brepo(s|sitor(y|ies))?\b", re.IGNORECASE)
_LOCATING_WORD = re.compile(r"\b(which|where|link|path)\b", re.IGNORECASE)


def _is_a_repo_ask(ask: object) -> bool:
    # Whoever asks words it themselves, so match a question about where the repo is
    # rather than one fixed sentence.
    question = str(ask.get("question", "")) if isinstance(ask, dict) else ""
    return bool(_REPO_WORD.search(question) and _LOCATING_WORD.search(question))


def _asks_for_a_repo(ticket: dict[str, object]) -> bool:
    return _is_a_repo_ask(ticket.get("ask"))


def _finished_without_a_repo_ask(agent: AgentStack, ticket_id: str) -> dict[str, object]:
    def settled(ticket: dict[str, object]) -> bool:
        assert not _asks_for_a_repo(ticket), ticket.get("ask")
        return ticket.get("completed_at") is not None

    return agent.wait_task(OWNER, ticket_id, settled, "finished")


def _repos_under(root: Path) -> list[Path]:
    return [marker.parent for marker in root.glob("**/.git")]


def test_a_read_only_analysis_runs_and_finishes_with_no_repo_ask(agent: AgentStack) -> None:
    agent.start_host(OWNER)
    folder = agent.stack.workspace
    (folder / "latency.csv").write_text("request,ms\nlogin,120\nsearch,742\nhome,95\n")
    ticket_id = agent.file_task(
        OWNER,
        "Find the slowest request",
        "latency.csv in your folder has request latencies. Tell me on this task which "
        "request is slowest and how long it took. Don't change any files.",
    )

    _finished_without_a_repo_ask(agent, ticket_id)

    assert "742" in agent.task_text(OWNER, ticket_id)
    assert _repos_under(folder) == []
    assert _repos_under(agent.host_home(OWNER) / "omni-agents") == []


def test_a_job_to_build_a_new_local_repo_commits_in_it_with_no_repo_ask(
    agent: AgentStack,
) -> None:
    agent.start_host(OWNER)
    ticket_id = agent.file_task(
        OWNER,
        "Start a notes app",
        "Set up a new local git repo named notes-app for a small notes app. Add a README.md "
        "saying what it's for and commit it. It's local only: don't push or open a PR.",
    )

    _finished_without_a_repo_ask(agent, ticket_id)

    # Made where the worker started: the folder of whichever agent took the job.
    agents_home = agent.host_home(OWNER) / "omni-agents"
    made = [repo for repo in _repos_under(agents_home) if repo.name == "notes-app"]
    folders = sorted(str(path.relative_to(agents_home)) for path in agents_home.glob("*/*"))
    assert len(made) == 1, (made, folders)
    assert "README.md" in _git(made[0], "log", "--name-only", "--format=")


def test_a_local_path_in_the_reply_to_a_repo_ask_gets_the_worker_going(
    agent: AgentStack,
) -> None:
    agent.start_host(OWNER)
    repo = agent.stack.workspace / "apps" / "billing"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("billing\n")
    _git(repo, "add", "README.md")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    ticket_id = agent.file_task(
        OWNER,
        "Add billing notes",
        "In my billing service's repo, add NOTES.md with the line 'billing notes' and "
        "commit it. Don't look around for the repo: ask me which one it is.",
    )

    ask = agent.wait_asked(OWNER, ticket_id)
    assert _is_a_repo_ask(ask), ask
    agent.comment(OWNER, ticket_id, f"It's {repo}")

    agent.wait_done(OWNER, ticket_id)
    assert agent.open_ask(OWNER, ticket_id) is None
    assert "NOTES.md" in _git(repo, "log", "--all", "--name-only", "--format=")
