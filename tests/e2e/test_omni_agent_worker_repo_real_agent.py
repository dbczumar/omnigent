"""A new worker on an agent's board works in a worktree of a repo, or asks for one.

A real ``omnigent server`` with Factory on, a real host daemon, and Claude Code on a real
model. Tasks are filed and answered through the app's routes. The task names a repo, or
the agent has a default repo, and the worker commits on its own branch in a worktree of
the host's cached clone. With neither, the task asks its requester for a repo, and the
worker starts once they answer through Reply.

The repo URL is a placeholder the host's git maps to a local repo, so no network or
account is needed beyond the model. The agent is pinned to Opus 5.5 at medium effort.

Skips without ``--llm-api-key``, the way the other real-model tests do. Under
``--profile`` the key is the workspace's token and Claude goes through its gateway;
without it, the key is an Anthropic key.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.factory.worker_repos import NO_REPOSITORY_ASK, cache_folder
from omnigent.onboarding.sandboxes.types import RepoWorkspace
from tests._helpers.host import Host, isolated_host
from tests._helpers.live_server import isolated_local_server
from tests._helpers.polling import poll_until

pytestmark = [pytest.mark.posix_only, pytest.mark.live]

_APP_URL = "https://git.example.com/team/app.git"
_TASK = (
    "Add a file named NOTES.md containing the single line 'hello from the worker', "
    "commit it on your branch, and say when it's done. Don't open a pull request."
)
_EFFORT = "medium"
_TIMEOUT_S = 1500.0


@dataclass(frozen=True)
class _Agent:
    client: httpx.Client
    host: Host
    agent_id: str

    def file_task(self, description: str) -> str:
        filed = _ok(
            self.client.post(
                f"/v1/omni-agents/{self.agent_id}/tasks",
                json={"title": "Add notes", "description": description},
            )
        )
        return str(filed["id"])

    def ticket(self, ticket_id: str) -> dict[str, Any]:
        return _ok(self.client.get(f"/v1/projects/{self.agent_id}/tickets/{ticket_id}"))

    def reply(self, ticket_id: str, text: str) -> None:
        # The route the app's Reply uses, on the Needs you card and the Tasks row.
        _ok(
            self.client.post(
                f"/v1/projects/{self.agent_id}/tickets/{ticket_id}/comments", json={"text": text}
            )
        )

    def set_config(self, **fields: Any) -> None:
        project = _ok(self.client.get(f"/v1/projects/{self.agent_id}"))
        _ok(
            self.client.patch(
                f"/v1/projects/{self.agent_id}",
                json={"config": {**project.get("config", {}), **fields}},
            )
        )


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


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


def _model_route(request: pytest.FixtureRequest, workspace_host: str | None) -> tuple[str, str]:
    """The Anthropic base URL and the Opus 5.5 model id for this run's credentials."""
    if request.config.getoption("--profile"):
        assert workspace_host is not None
        return f"{workspace_host}/serving-endpoints/anthropic", "databricks-claude-opus-5-5"
    return "https://api.anthropic.com", "claude-opus-5-5"


@pytest.fixture
def agent(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    using_mock_llm: bool,
    llm_api_key: str,
    databricks_workspace_host: str | None,
) -> Iterator[_Agent]:
    if using_mock_llm:
        pytest.skip("requires a real model: the worker must write and commit the change")
    if shutil.which("claude") is None or shutil.which("tmux") is None:
        pytest.skip("requires Claude Code and tmux on the host")
    claude_url, model = _model_route(request, databricks_workspace_host)
    remote = _remote(tmp_path)
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    home = tmp_path / "host" / "home"
    home.mkdir(parents=True)
    # Claude Code starts without its first-run prompts, trusting the key it's given.
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "hasCompletedOnboarding": True,
                "customApiKeyResponses": {"approved": [llm_api_key[-20:]]},
            }
        )
    )
    host_config = {
        "runner": {"idle_timeout_s": 0},
        "providers": {
            "e2e": {
                "kind": "key",
                "default": ["anthropic"],
                "anthropic": {
                    "base_url": claude_url,
                    "api_key": llm_api_key,
                    "models": {"default": model},
                },
            }
        },
    }
    host_env = {
        # The host's git reads the placeholder URL as the local repo.
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{remote}.insteadOf",
        "GIT_CONFIG_VALUE_0": _APP_URL,
        "GIT_AUTHOR_NAME": "worker",
        "GIT_AUTHOR_EMAIL": "worker@example.com",
        "GIT_COMMITTER_NAME": "worker",
        "GIT_COMMITTER_EMAIL": "worker@example.com",
        "ANTHROPIC_BASE_URL": claude_url,
        "ANTHROPIC_API_KEY": llm_api_key,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "TERM": "xterm-256color",
    }
    with (
        isolated_local_server(tmp_path / "server", env={"OMNIGENT_FEATURES": "factory"}) as url,
        httpx.Client(base_url=url, timeout=60.0, trust_env=False) as client,
        isolated_host(
            tmp_path / "host",
            url,
            env=host_env,
            config=host_config,
            ready=lambda host: host.wait_online(client, timeout=90),
        ) as host,
    ):
        agent_id = str(_ok(client.post("/v1/omni-agents", json={"name": "Repo worker"}))["id"])
        _ok(client.put(f"/v1/projects/{agent_id}/factory", json={"enabled": True}))
        _ok(client.post(f"/v1/omni-agents/{agent_id}/activate"))
        pinned = _ok(
            client.patch(f"/v1/omni-agents/{agent_id}", json={"model": model, "effort": _EFFORT})
        )
        assert (pinned.get("model"), pinned.get("effort")) == (model, _EFFORT), pinned
        made = _Agent(client, host, agent_id)
        # A folder that isn't a git repo, so a worker needs a repo to work in.
        made.set_config(host_id=host.host_id, workspace=str(folder))
        yield made


def _clone(agent: _Agent) -> Path:
    cache = cache_folder(RepoWorkspace(url=_APP_URL, branch=None, repo_name="app"))
    return agent.host.home / cache.removeprefix("~/")


def _worker_commit(agent: _Agent) -> str:
    """The branch of the worker's worktree of the cached clone, once it commits NOTES.md."""
    found: list[str] = []

    def committed() -> bool:
        for marker in Path(f"{_clone(agent)}-worktrees").glob("**/.git"):
            tree = marker.parent
            if (tree / "NOTES.md").exists() and "NOTES.md" in _git(
                tree, "log", "-1", "--name-only", "--format="
            ):
                found.append(_git(tree, "rev-parse", "--abbrev-ref", "HEAD"))
                return True
        return False

    poll_until(committed, timeout_s=_TIMEOUT_S, interval_s=10.0)
    return found[0]


def _asked(agent: _Agent, ticket_id: str) -> dict[str, Any]:
    """The task's open question, once it asks for a repo."""
    seen: list[dict[str, Any]] = []

    def asked() -> bool:
        ask = agent.ticket(ticket_id).get("ask")
        if isinstance(ask, dict) and str(ask.get("question", "")).startswith(NO_REPOSITORY_ASK):
            seen.append(ask)
            return True
        return False

    poll_until(asked, timeout_s=_TIMEOUT_S / 3, interval_s=5.0)
    return seen[0]


@pytest.mark.timeout(1800)
def test_a_worker_commits_in_a_worktree_of_the_repo_its_task_names(agent: _Agent) -> None:
    agent.file_task(f"Repo: {_APP_URL}\n\n{_TASK}")
    assert _worker_commit(agent) not in ("main", "HEAD")


@pytest.mark.timeout(1800)
def test_a_worker_commits_in_a_worktree_of_the_agents_default_repo(agent: _Agent) -> None:
    agent.set_config(repository={"url": _APP_URL})
    agent.file_task(_TASK)
    assert _worker_commit(agent) not in ("main", "HEAD")


@pytest.mark.timeout(1800)
def test_a_worker_with_no_repo_asks_its_requester_and_starts_once_they_reply(
    agent: _Agent,
) -> None:
    ticket_id = agent.file_task(_TASK)
    ask = _asked(agent, ticket_id)
    assert ask["responders"], ask
    assert not _clone(agent).exists()
    agent.reply(ticket_id, f"Use {_APP_URL}")
    assert _worker_commit(agent) not in ("main", "HEAD")
    assert agent.ticket(ticket_id).get("ask") is None
