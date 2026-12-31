"""Journeys: a worker on an agent's board commits in its own worktree of the task's repo.

The task names a repo, or the agent has a default repo, and the person asks for a change.
The worker clones the repo once into the host's cache and commits on its own branch in a
worktree of that clone, never on the clone's main branch. What the person sees is the
commit landing on a branch of that repo.

The repo URL is a placeholder that the host's git maps to a local repo, so nothing but the
model is reached.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from omnigent.factory.worker_repos import cache_folder
from omnigent.onboarding.sandboxes.types import RepoWorkspace
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, _wait

_APP_URL = "https://git.example.com/team/app.git"
#: Made up, so the commit can only come from this task.
_LINE = "hello from the worker, harbor-quill-7"
_TASK = (
    f"Add a file named NOTES.md containing the single line '{_LINE}', commit it on your "
    "branch, and say when it's done. Don't open a pull request."
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _host_home(agent: AgentStack) -> Path:
    """The owner's host home, as :meth:`AgentStack.start_host` lays it out."""
    return agent._root / f"host-home-{OWNER.split('@')[0]}"


def _serve_repo(agent: AgentStack) -> None:
    """Stand a one-commit local repo behind :data:`_APP_URL` for the owner's host.

    Written before the host starts, into the home its git reads, so its clone of the
    placeholder URL is this repo.
    """
    repo = agent._root / "remote-app"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("app\n")
    _git(repo, "add", "README.md")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    home = _host_home(agent)
    home.mkdir(parents=True, exist_ok=True)
    (home / ".gitconfig").write_text(
        f'[url "{repo}"]\n\tinsteadOf = {_APP_URL}\n'
        "[user]\n\tname = worker\n\temail = worker@example.com\n"
    )


def _clone(agent: AgentStack) -> Path:
    cache = cache_folder(RepoWorkspace(url=_APP_URL, branch=None, repo_name="app"))
    return _host_home(agent) / cache.removeprefix("~/")


def _worker_branch(agent: AgentStack) -> str:
    """The branch of the worker's worktree of the cached clone, once it commits NOTES.md."""
    found: list[str] = []

    def committed() -> bool:
        for marker in Path(f"{_clone(agent)}-worktrees").glob("**/.git"):
            tree = marker.parent
            notes = tree / "NOTES.md"
            if notes.exists() and _LINE in notes.read_text() and "NOTES.md" in _git(
                tree, "log", "-1", "--name-only", "--format="
            ):
                found.append(_git(tree, "rev-parse", "--abbrev-ref", "HEAD"))
                return True
        return False

    _wait(committed, TASK_TIMEOUT_S, f"no worker committed NOTES.md\n{agent.stack.log_tail()}")
    return found[0]


def _set_config(agent: AgentStack, **fields: object) -> None:
    client = agent.client(OWNER)
    project = client.get(f"/v1/projects/{agent.project_id}")
    assert project.status_code == 200, project.text
    saved = client.patch(
        f"/v1/projects/{agent.project_id}",
        json={"config": {**project.json().get("config", {}), **fields}},
    )
    assert saved.status_code == 200, saved.text


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 300)
def test_a_worker_commits_in_a_worktree_of_the_repo_its_task_names(agent: AgentStack) -> None:
    _serve_repo(agent)
    task = agent.file_task(OWNER, "Add notes", f"Repo: {_APP_URL}\n\n{_TASK}")

    assert _worker_branch(agent) not in ("main", "HEAD")
    # The clone's own checkout stays on main: the work is on the worker's branch.
    assert _git(_clone(agent), "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert agent.open_ask(OWNER, task) is None


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 300)
def test_a_worker_commits_in_a_worktree_of_the_agents_default_repo(agent: AgentStack) -> None:
    _serve_repo(agent)
    _set_config(agent, repository={"url": _APP_URL})
    task = agent.file_task(OWNER, "Add notes", _TASK)

    assert _worker_branch(agent) not in ("main", "HEAD")
    assert _git(_clone(agent), "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert agent.open_ask(OWNER, task) is None
