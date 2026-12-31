"""A new worker on an agent's board works in a worktree of a repo, or asks for one.

A real Omni agent on a real server, host and model; the person's side goes through the
app API. The task names a repo, or the agent has a default repo, and the worker commits
on its own branch in a worktree of the host's cached clone. With neither, the worker
asks on the task for a repo and starts once a person replies with one.

The repo URLs are placeholders the host's git maps to local repos, so no network or
account is needed beyond the model.

Runs only on a real model, through the learning suite's harness: pass ``--llm-api-key``
and ``--profile``, from a scrubbed environment. Without them, or until that harness is on
this branch, the test skips. The agent is pinned to Opus 5.5 at medium effort.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnigent.factory.worker_repos import NO_REPOSITORY_ASK, cache_folder
from omnigent.onboarding.sandboxes.types import RepoWorkspace

_stack = pytest.importorskip("tests.e2e.learning._stack")

pytestmark = [pytest.mark.posix_only, pytest.mark.live]

MANAGER = "worker-repo-manager@example.com"
_APP_URL = "https://git.example.com/team/app.git"
_TASK = (
    "Add a file named NOTES.md containing the single line 'hello from the worker', "
    "commit it on your branch, and say when it's done. Don't open a pull request."
)
_MODEL = "databricks-claude-opus-5-5"
_EFFORT = "medium"
_TIMEOUT_S = 1800.0


@pytest.fixture(scope="module")
def gateway(request: pytest.FixtureRequest) -> object:
    found = _stack.gateway_from_options(
        request.config.getoption("--profile"),
        request.config.getoption("--llm-api-key"),
        # Set explicitly: this journey runs on the app's model, whatever --model says.
        _MODEL,
    )
    if found is None:
        pytest.skip("the worker-repo e2e needs a real model: pass --llm-api-key and --profile")
    return found


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _remote(root: Path) -> Path:
    """A local repo with one commit, standing in for the repo behind :data:`_APP_URL`."""
    repo = root / "remote-app"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("app\n")
    _git(repo, "add", "README.md")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    return repo


@pytest.fixture
def agent(gateway: object, tmp_path: Path) -> Iterator[object]:
    remote = _remote(tmp_path)
    with _stack.agent_stack(tmp_path / "stack", gateway, {"manager": MANAGER}) as stack:
        agent_info = stack.client(MANAGER).get(f"/v1/omni-agents/{stack.agent_id}").json()
        assert (agent_info.get("model"), agent_info.get("effort")) == (_MODEL, _EFFORT)
        # The host's git reads the placeholder URL as the local repo. Set before the
        # host starts, which the first task does.
        stack._env.update(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{remote}.insteadOf",
                "GIT_CONFIG_VALUE_0": _APP_URL,
            }
        )
        yield stack


def _set_default_repo(agent: object, url: str) -> None:
    client = agent.client(MANAGER)
    project = client.get(f"/v1/projects/{agent.project_id}")
    assert project.status_code == 200, project.text
    config = {**project.json().get("config", {}), "repository": {"url": url}}
    saved = client.patch(f"/v1/projects/{agent.project_id}", json={"config": config})
    assert saved.status_code == 200, saved.text


def _wait_commit(agent: object) -> tuple[Path, str]:
    """The worker's worktree of the cached clone, once it holds a commit with NOTES.md."""
    cache = cache_folder(RepoWorkspace(url=_APP_URL, branch=None, repo_name="app"))
    relative = cache.removeprefix("~/")
    deadline = time.monotonic() + _TIMEOUT_S
    while time.monotonic() < deadline:
        for clone in agent._root.glob(f"**/{relative}"):
            for worktree in Path(f"{clone}-worktrees").glob("**/.git"):
                tree = worktree.parent
                if (tree / "NOTES.md").exists() and "NOTES.md" in _git(
                    tree, "log", "-1", "--name-only", "--format="
                ):
                    return tree, _git(tree, "rev-parse", "--abbrev-ref", "HEAD")
        time.sleep(10)
    raise AssertionError(f"no worker committed in a worktree of {cache}\n{agent.stack.log_tail()}")


def _wait_ask(agent: object, ticket_id: str) -> dict:
    deadline = time.monotonic() + _TIMEOUT_S / 3
    while time.monotonic() < deadline:
        for comment in agent.comments(MANAGER, ticket_id):
            if str(comment.get("text", "")).startswith(NO_REPOSITORY_ASK):
                return comment
        time.sleep(5)
    raise AssertionError(f"the worker never asked for a repo\n{agent.stack.log_tail()}")


def test_a_worker_commits_in_a_worktree_of_the_repo_its_task_names(agent: object) -> None:
    ticket_id = agent.file_task(MANAGER, "Add notes", f"Repo: {_APP_URL}\n\n{_TASK}")
    tree, branch = _wait_commit(agent)
    assert branch not in ("main", "HEAD")
    assert agent.task_sessions(MANAGER, ticket_id)


def test_a_worker_commits_in_a_worktree_of_the_agents_default_repo(agent: object) -> None:
    _set_default_repo(agent, _APP_URL)
    agent.file_task(MANAGER, "Add notes", _TASK)
    _tree, branch = _wait_commit(agent)
    assert branch not in ("main", "HEAD")


def test_a_worker_with_no_repo_asks_for_one_and_starts_once_told(agent: object) -> None:
    ticket_id = agent.file_task(MANAGER, "Add notes", _TASK)
    _wait_ask(agent, ticket_id)
    assert not agent.task_sessions(MANAGER, ticket_id)
    agent.comment(MANAGER, ticket_id, f"Use {_APP_URL}")
    _tree, branch = _wait_commit(agent)
    assert branch not in ("main", "HEAD")
