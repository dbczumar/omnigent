"""E2E: an Omni Agent's skills reach running Claude Code and Codex sessions as real files.

A real server and runner, Claude Code and Codex in tmux, and the mock LLM behind them. Skills
are written and deleted through the agent's skill routes, so each change goes through the
store and its change listener as a person's edit does. Each step checks the files
in the folders the harnesses watch, and what the CLI does with them: Claude Code loads
the skill through its Skill tool at every step, and a new Codex session names it in the
skill list it sends the model (Codex reads SKILL.md only when it uses a skill):

- a skill created while both sessions run reaches both folders, with the same terminals,
  and the running Claude Code loads it;
- an edit reaches both;
- a Claude Code or Codex session started after the edit starts with the edited skill;
- a deleted skill is gone from both, and the running Claude Code no longer loads it.

Some Codex releases build a thread's skill list once, when the thread starts, and never
send it again, so a running Codex thread may not list a skill added after it started even
though the file is in its folder. Only a new Codex session is held to listing it, and for
the same reason a deleted skill is checked in Codex's folders only, since a list built at
the thread's start may still name it.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_skill_delivery_e2e.py -v
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from dev.repro_env.runtime import write_model_config
from omnigent.harnesses.claude_native.bridge import BRIDGE_ID_LABEL_KEY, bridge_dir_for_bridge_id
from omnigent.runner.agent_skills import AGENT_SKILLS_DIRNAME
from tests._helpers.native_session import create_native_session
from tests._helpers.server_runner import ServerRunner, server_runner
from tests._helpers.session import bind_session_runner, send_user_text
from tests._helpers.system_config import (
    system_config_isolation_unavailable,
    system_config_runner_bootstrap,
)
from tests.e2e._native_tool_prompts import process_env
from tests.e2e.conftest import (
    configure_mock_llm,
    get_mock_message_requests,
    get_mock_requests,
    set_fallback_mock_llm,
)

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.skipif(
        not all(shutil.which(cli) for cli in ("claude", "codex", "tmux")),
        reason="requires Claude Code, Codex and tmux",
    ),
]

_ISOLATION_UNAVAILABLE = system_config_isolation_unavailable()

_CLAUDE_MODEL = "claude-sonnet-4-20250514"
_CODEX_MODEL = "gpt-4o"
_SKILL = "release-notes"
_TIMEOUT_S = 90.0


def _token() -> str:
    # One length for every token: the mock serves the longest token in a request, and
    # older tokens stay in the conversation, so only equal lengths let the newest win.
    return f"TOKEN_{uuid.uuid4().hex}"


@dataclass
class _Stack:
    stack: ServerRunner
    client: httpx.Client
    mock_url: str
    project_id: str

    def write_skill(self, description: str | None) -> None:
        """Create, edit (same call) or, with ``None``, delete the skill in the agent's store."""
        url = f"/v1/omni-agents/{self.project_id}/skills/{_SKILL}"
        if description is None:
            response = self.client.delete(url)
        else:
            body = {"description": description, "instructions": f"Write it. BODY_{description}"}
            response = self.client.put(url, json=body)
        assert response.status_code == 200, response.text

    def session(self, harness: str) -> str:
        created = create_native_session(
            self.client,
            self.stack.base_url,
            harness=harness,  # type: ignore[arg-type]
            model=_CODEX_MODEL if harness == "codex" else None,
            metadata={"workspace": str(self.stack.workspace), "project_id": self.project_id},
        )
        session_id = str(created["session_id"])
        bind_session_runner(
            self.client.patch, self.stack.base_url, session_id, self.stack.runner_id, timeout=180
        )
        return session_id

    def codex_state(self, session_id: str) -> dict[str, str]:
        """The Codex bridge state of *session_id*, once its launch has written it."""
        root = self.stack.runner_home / ".omnigent" / "codex-native"
        for state_file in root.glob("*/state.json"):
            try:
                state = json.loads(state_file.read_text())
            except (OSError, ValueError):
                continue
            if state.get("session_id") == session_id:
                return state
        raise AssertionError(f"no Codex state for {session_id}")

    def labels(self, session_id: str) -> dict[str, str]:
        response = self.client.get(f"/v1/sessions/{session_id}", params={"include_items": "false"})
        response.raise_for_status()
        return response.json().get("labels") or {}

    def claude_bridge(self, session_id: str) -> Path:
        return bridge_dir_for_bridge_id(
            self.labels(session_id).get(BRIDGE_ID_LABEL_KEY) or session_id
        )

    def skill_folder(self, harness: str, session_id: str) -> Path:
        if harness == "claude":
            return self.claude_bridge(session_id) / AGENT_SKILLS_DIRNAME / ".claude" / "skills"
        return Path(self.codex_state(session_id)["codex_home"]) / "skills"

    def launch_identity(self, harness: str, session_id: str) -> str:
        """What changes if the CLI is relaunched: Claude's tmux pane pid, Codex's thread."""
        if harness == "codex":
            state = self.codex_state(session_id)
            return f"{state['socket_path']} {state['thread_id']}"
        pane = json.loads((self.claude_bridge(session_id) / "tmux.json").read_text())
        return subprocess.run(
            [
                "tmux",
                "-S",
                pane["socket_path"],
                "display",
                "-p",
                "-t",
                pane["tmux_target"],
                "#{pane_pid}",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()

    def model_request_with(
        self,
        session_id: str,
        token: str,
        responses: list[dict[str, object]] | None = None,
        required_tools: list[str] | None = None,
    ) -> str:
        """Send *token* to the session; return every model request that carries it."""
        responses = responses or [{"text": f"ok {token}"}] * 4
        configure_mock_llm(self.mock_url, responses, match=token, required_tools=required_tools)
        send_user_text(self.client, session_id=session_id, text=f"Reply ok. {token}")
        deadline = time.monotonic() + _TIMEOUT_S
        settle: float | None = None
        while time.monotonic() < deadline:
            requests = [
                *get_mock_requests(self.mock_url),
                *(entry["body"] for entry in get_mock_message_requests(self.mock_url)),
            ]
            # A CLI can send side requests with the same text; the turn's own may come later.
            carrying = [text for text in map(json.dumps, requests) if token in text]
            if carrying and settle is None:
                settle = time.monotonic() + 3.0
            if settle is not None and time.monotonic() >= settle:
                return "\n".join(carrying)
            time.sleep(0.5)
        raise AssertionError(f"no model request carried {token}\n{self.stack.log_tail()}")


def _until(check: Callable[[], bool], what: str, stack: _Stack) -> None:
    deadline = time.monotonic() + _TIMEOUT_S
    while not check():
        assert time.monotonic() < deadline, (
            f"timed out waiting for {what}\n{stack.stack.log_tail()}"
        )
        time.sleep(0.25)


def _retry(stack: _Stack, check: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _TIMEOUT_S
    while not check():
        assert time.monotonic() < deadline, f"timed out: {what}\n{stack.stack.log_tail()}"
        time.sleep(2.0)


def _claude_skill_result(stack: _Stack, session_id: str) -> str:
    """Have Claude Code load the skill through its Skill tool; return what it loaded."""
    call_id = f"toolu_{uuid.uuid4().hex[:20]}"
    token = _token()
    skill_call = {"name": "Skill", "arguments": json.dumps({"skill": _SKILL}), "call_id": call_id}
    stack.model_request_with(
        session_id,
        token,
        [{"tool_calls": [skill_call]}, {"text": f"ok {token}"}],
        # Side requests such as titles carry the text too but offer no Skill tool.
        required_tools=["Skill"],
    )
    deadline = time.monotonic() + _TIMEOUT_S
    while time.monotonic() < deadline:
        for entry in get_mock_message_requests(stack.mock_url):
            messages = entry["body"].get("messages", [])
            for index, message in enumerate(messages):
                content = message.get("content")
                if isinstance(content, list) and any(
                    isinstance(block, dict) and block.get("tool_use_id") == call_id
                    for block in content
                ):
                    # Claude Code sends the loaded SKILL.md right after the tool result.
                    return json.dumps(messages[index:])
        time.sleep(0.5)
    raise AssertionError(f"Claude Code never answered the Skill call\n{stack.stack.log_tail()}")


def _claude_loads(stack: _Stack, session_id: str, description: str, *, present: bool) -> None:
    """The running Claude Code loads the skill's current text, or no longer finds it."""

    def check() -> bool:
        result = _claude_skill_result(stack, session_id)
        return (f"BODY_{description}" in result) == present

    _retry(stack, check, f"Claude {'loads' if present else 'still loads'} {description}")


def _codex_lists(stack: _Stack, session_id: str) -> None:
    """The Codex session's newest skill list names the skill; some releases omit descriptions."""

    def check() -> bool:
        request = stack.model_request_with(session_id, _token())
        newest = request.rsplit("<skills_instructions>", 1)[-1].split("</skills_instructions>")[0]
        return f"- {_SKILL}:" in newest

    _retry(stack, check, f"Codex lists {_SKILL}")


@pytest.fixture
def stack(tmp_path: Path, isolated_mock_llm_server_url: str) -> Iterator[_Stack]:
    if _ISOLATION_UNAVAILABLE:
        pytest.skip(f"needs private /etc for the CLIs: {_ISOLATION_UNAVAILABLE}")
    mock_url = isolated_mock_llm_server_url
    set_fallback_mock_llm(mock_url, key="_policy_llm_", text='{"action":"allow","reason":""}')
    config = tmp_path / "omnigent-config"
    write_model_config(config, mock_url, _CLAUDE_MODEL, _CODEX_MODEL)
    # Claude Code reaches the mock through its own ANTHROPIC_* env, as the other Claude e2e do.
    model_config = json.loads((config / "config.yaml").read_text())
    del model_config["providers"]["repro-claude"]
    (config / "config.yaml").write_text(json.dumps(model_config))
    codex_source = tmp_path / "codex-home"
    codex_source.mkdir()
    claude_config = tmp_path / "claude-config"
    claude_config.mkdir()
    env = {"OMNIGENT_CONFIG_HOME": str(config)}
    with ExitStack() as resources:
        runner_stack = resources.enter_context(
            server_runner(
                tmp_path / "stack",
                base_env=process_env(),
                server_env={
                    **env,
                    "OMNIGENT_FEATURES": "factory",
                },
            )
        )
        (claude_config / ".claude.json").write_text(
            json.dumps(
                {
                    "hasCompletedOnboarding": True,
                    "theme": "dark",
                    "projects": {str(runner_stack.workspace): {"hasTrustDialogAccepted": True}},
                }
            )
        )
        # The machine's own /etc/codex and /etc/claude-code would route both CLIs elsewhere.
        bootstrap = resources.enter_context(system_config_runner_bootstrap({}))
        runner_stack.start_runner(
            bootstrap=bootstrap,
            env={
                **env,
                "CODEX_HOME": str(codex_source),
                "CLAUDE_CONFIG_DIR": str(claude_config),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST": "1",
                "ANTHROPIC_BASE_URL": mock_url,
                "ANTHROPIC_AUTH_TOKEN": "mock-key",
                "ANTHROPIC_MODEL": _CLAUDE_MODEL,
                "DISABLE_AUTOUPDATER": "1",
                "TERM": "xterm-256color",
            },
        )
        client = resources.enter_context(
            httpx.Client(
                base_url=runner_stack.base_url,
                timeout=60,
                trust_env=False,
                headers={"x-omnigent-background-session-titles": "off"},
            )
        )
        created = client.post("/v1/omni-agents", json={"name": "Skills", "instructions": ""})
        assert created.status_code == 200, created.text
        agent = created.json()
        activated = client.post(f"/v1/omni-agents/{agent['id']}/activate")
        assert activated.status_code == 200, activated.text
        yield _Stack(
            stack=runner_stack,
            client=client,
            mock_url=mock_url,
            project_id=agent["project_id"],
        )


@pytest.mark.timeout(900)
def test_agent_skills_reach_running_sessions_and_new_ones_start_current(stack: _Stack) -> None:
    sessions = {"claude": stack.session("claude"), "codex": stack.session("codex")}
    for harness, session_id in sessions.items():
        # The first exchange proves the CLI is up before any skill exists.
        stack.model_request_with(session_id, _token())
        # The manifest beside the folder shows agent-skill delivery registered it.
        _until(
            lambda h=harness, s=session_id: (
                stack.skill_folder(h, s).parent / ".skills.omnigent-agent-skills.json"
            ).is_file(),
            harness,
            stack,
        )
        assert not (stack.skill_folder(harness, session_id) / _SKILL).exists()
    panes = {h: stack.launch_identity(h, s) for h, s in sessions.items()}

    claude = sessions["claude"]

    # Created while both run: both folders get real files; the running Claude Code uses it.
    stack.write_skill("SKILL_DESCRIPTION_V1")
    for harness, session_id in sessions.items():
        skill_md = stack.skill_folder(harness, session_id) / _SKILL / "SKILL.md"
        _until(lambda p=skill_md: p.is_file() and "V1" in p.read_text(), f"{harness} v1", stack)
        assert not skill_md.parent.is_symlink()
    _retry(
        stack,
        lambda: f"- {_SKILL}: SKILL_DESCRIPTION_V1" in stack.model_request_with(claude, _token()),
        "Claude lists the new skill",
    )
    _claude_loads(stack, claude, "SKILL_DESCRIPTION_V1", present=True)

    # Edited: both folders are rewritten; Claude Code loads the new text. Codex lists
    # names only and reads SKILL.md from its folder when it uses the skill.
    stack.write_skill("SKILL_DESCRIPTION_V2")
    for harness, session_id in sessions.items():
        skill_md = stack.skill_folder(harness, session_id) / _SKILL / "SKILL.md"
        _until(lambda p=skill_md: "V2" in p.read_text(), f"{harness} v2", stack)
        assert "V1" not in skill_md.read_text()
    _claude_loads(stack, claude, "SKILL_DESCRIPTION_V2", present=True)

    # A session started after the edit starts with it, in either harness.
    worker = stack.session("claude")
    worker_md = stack.skill_folder("claude", worker) / _SKILL / "SKILL.md"
    _until(lambda: worker_md.is_file(), "new session folder", stack)
    assert "V2" in worker_md.read_text()
    first = stack.model_request_with(worker, _token())
    assert "SKILL_DESCRIPTION_V2" in first and "SKILL_DESCRIPTION_V1" not in first
    codex_worker = stack.session("codex")
    _codex_lists(stack, codex_worker)
    codex_worker_md = stack.skill_folder("codex", codex_worker) / _SKILL / "SKILL.md"
    assert "V2" in codex_worker_md.read_text() and not codex_worker_md.parent.is_symlink()

    # Deleted: gone from every folder; the running Claude Code no longer loads it.
    stack.write_skill(None)
    folders = [stack.skill_folder(h, s) for h, s in sessions.items()]
    folders.append(stack.skill_folder("codex", codex_worker))
    for folder in folders:
        _until(lambda f=folder: not (f / _SKILL).exists(), f"{folder} delete", stack)
    _claude_loads(stack, claude, "SKILL_DESCRIPTION_V2", present=False)

    # Same terminals throughout: nothing was relaunched to deliver a change.
    assert {h: stack.launch_identity(h, s) for h, s in sessions.items()} == panes
