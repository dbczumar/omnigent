"""Journeys: a worker on an agent's board commits in its own worktree of the task's repo.

The task names a repo, or the agent has a default repo, and the person asks for a change.
The worker clones the repo once into the host's cache and commits on its own branch in a
worktree of that clone, never on the clone's main branch. What the person sees is the
commit landing on a branch of that repo.

The repo URL is a placeholder that the host's git maps to a local repo, so nothing but the
model is reached.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from tests._helpers.polling import poll_until
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack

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


def _serve_repo(agent: AgentStack, root: Path) -> Path:
    """Stand a one-commit local repo behind :data:`_APP_URL` for the owner's host.

    Written before the host starts, into the home its git reads, so its clone of the
    placeholder URL is this repo. Returns the repo.
    """
    repo = root / "remote-app"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("app\n")
    _git(repo, "add", "README.md")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    home = agent.host_home(OWNER)
    home.mkdir(parents=True, exist_ok=True)
    (home / ".gitconfig").write_text(
        f'[url "{repo}"]\n\tinsteadOf = {_APP_URL}\n'
        "[user]\n\tname = worker\n\temail = worker@example.com\n"
    )
    return repo


def _clone(agent: AgentStack) -> Path:
    # Spelled out, not imported, so the case still runs on a server from before repo clones.
    digest = hashlib.sha256(_APP_URL.encode()).hexdigest()[:10]
    return agent.host_home(OWNER) / "omni-agents" / ".repos" / f"app-{digest}"


def _committed_on_main(clone: Path) -> bool:
    """Whether NOTES.md is in the history of the shared clone's own main branch."""
    if not (clone / ".git").exists():
        return False
    log = subprocess.run(
        ["git", "log", "main", "--name-only", "--format="],
        cwd=clone,
        capture_output=True,
        text=True,
    )
    return log.returncode == 0 and "NOTES.md" in log.stdout.split()


def _worker_branch(agent: AgentStack) -> str:
    """The branch of the worker's worktree of the cached clone, once it commits NOTES.md."""
    found: list[str] = []
    on_main: list[bool] = []

    def committed() -> bool:
        if _committed_on_main(_clone(agent)):
            # Stops the wait at once: nothing later undoes a commit on the shared main.
            on_main.append(True)
            return True
        for marker in Path(f"{_clone(agent)}-worktrees").glob("**/.git"):
            tree = marker.parent
            notes = tree / "NOTES.md"
            if (
                notes.exists()
                and _LINE in notes.read_text()
                and "NOTES.md" in _git(tree, "log", "-1", "--name-only", "--format=")
            ):
                found.append(_git(tree, "rev-parse", "--abbrev-ref", "HEAD"))
                return True
        return False

    try:
        poll_until(committed, timeout_s=TASK_TIMEOUT_S, interval_s=2.0)
    except AssertionError as error:
        raise AssertionError(f"no worker committed NOTES.md\n{agent.stack.log_tail()}") from error
    assert not on_main, f"the worker committed on main in the shared clone {_clone(agent)}"
    return found[0]


def _assert_main_untouched(agent: AgentStack, repo: Path) -> None:
    """The shared clone's checkout and main are as cloned: the work is on the worker's branch."""
    clone = _clone(agent)
    assert _git(clone, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert _git(clone, "rev-parse", "main") == _git(repo, "rev-parse", "main"), (
        "the shared clone's main moved off the seed repo's"
    )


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
def test_a_worker_commits_in_a_worktree_of_the_repo_its_task_names(
    agent: AgentStack, tmp_path: Path
) -> None:
    repo = _serve_repo(agent, tmp_path)
    task = agent.file_task(OWNER, "Add notes", f"Repo: {_APP_URL}\n\n{_TASK}")

    assert _worker_branch(agent) not in ("main", "HEAD")
    _assert_main_untouched(agent, repo)
    assert agent.open_ask(OWNER, task) is None


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 300)
def test_a_worker_commits_in_a_worktree_of_the_agents_default_repo(
    agent: AgentStack, tmp_path: Path
) -> None:
    repo = _serve_repo(agent, tmp_path)
    _set_config(agent, repository={"url": _APP_URL})
    task = agent.file_task(OWNER, "Add notes", _TASK)

    assert _worker_branch(agent) not in ("main", "HEAD")
    _assert_main_untouched(agent, repo)
    assert agent.open_ask(OWNER, task) is None
