"""A real Omni Agent on a real server, host and model, driven the way people drive it.

The stack behind the learning suite, kept free of learning specifics so other real-agent
e2e suites can reuse it:

- a real ``omnigent server`` with Factory and memory on and header sign-in, and a real
  host daemon per person, each signed in as them and running Claude Code against the
  model gateway named on the pytest command line;
- a throwaway agent owned by its own throwaway person, never the developer's install:
  every process gets a fresh HOME, config home and Claude config, and only the
  allowlisted ambient variables (``process_env``);
- the person's side driven through the routes the web app calls: file a task, comment
  on it, answer an ask, chat with the agent, choose on a save card; and the outcome
  read back through the same routes, as that person.

The model is never scripted. A turn's text is whatever the model wrote, so checks read
saved state (memory entries and their cited source, the mandate, skills) and what the
agent then does, never its wording.

Base-revision runs reuse the compat knobs: point ``OMNIGENT_COMPAT_SERVER_PYTHON`` and
``OMNIGENT_COMPAT_RUNNER_PYTHON`` at a venv built from the base revision, and the same
cases run against that server, host and runners.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
import yaml

from omnigent.cli_auth import DATABRICKS_EXTRA_HEADERS_ENV_VAR
from omnigent.databricks_ai_gateway import ci_gateway_base_url
from omnigent.factory.assignees import ASSIGNEE_LABEL
from omnigent.host.identity_env import HOST_ID_ENV_VAR, HOST_NAME_ENV_VAR
from tests._helpers.native_session import create_native_session
from tests._helpers.server_runner import ServerRunner, server_runner
from tests._helpers.system_config import system_config_module_bootstrap
from tests.e2e._native_tool_prompts import process_env
from tests.e2e.helpers import model_base_url
from tests.e2e.learning._fake_mcp import FakeMcp, FakeMcpService, fake_mcp

#: Slow real-model turns; a whole task can take several.
#: The model and effort the app's agents run on. Every real-agent case runs on the same
#: pair, so a pass means what it would on the app; a different ``--model`` fails fast.
APP_MODEL = "databricks-claude-opus-5-5"
APP_EFFORT = "medium"

#: ``OMNIGENT_CI_PIPELINE`` in the workflow that must run these cases on a real model.
REAL_AGENT_PIPELINE = "real-agent-e2e"

TURN_TIMEOUT_S = 600.0
TASK_TIMEOUT_S = 1800.0
_POLL_S = 2.0


@dataclass(frozen=True)
class ModelGateway:
    """Where the real model is: a Databricks workspace host, a key and model id.

    Built from ``--profile`` (the host only), the key and ``--model``. When ``relay`` is
    set, ``api_key`` is the relay's placeholder and the URLs point at the relay, which
    alone holds the real key (see :mod:`._key_relay`).
    """

    host: str
    api_key: str
    model: str
    relay: str = ""

    def _via_relay(self, url: str) -> str:
        return f"{self.relay}{urlparse(url).path}" if self.relay else url

    def anthropic_url(self) -> str:
        # The gateway's route locally too. Behind the relay the URL is loopback http, so
        # the harness skips what it adds only for an https gateway URL: attribution
        # headers and the advisor-tool kill switch (moot: no advisor model is set). The
        # relay adds the CI request tags itself.
        return self._via_relay(ci_gateway_base_url(self.host, "anthropic"))

    def openai_url(self) -> str:
        return self._via_relay(model_base_url(self.host, "codex/v1"))

    def __repr__(self) -> str:  # Keeps the key out of assertion messages and reprs.
        return f"ModelGateway(host={self.host!r}, model={self.model!r})"


@dataclass
class Person:
    """A throwaway person: their sign-in header, HTTP client and own host."""

    email: str
    client: httpx.Client
    host_id: str | None = None
    #: The running host daemon, and how to start it again after :meth:`AgentStack.drop_host`.
    host_process: subprocess.Popen[bytes] | None = None
    host_launch: Callable[[], subprocess.Popen[bytes]] | None = None


@dataclass
class Turn:
    """One finished chat turn: its status and the assistant's text.

    ``approvals`` holds the approval cards the turn left for the person, if it stopped on
    them; :meth:`AgentStack.approve` answers them.
    """

    status: str
    text: str
    items: list[dict[str, Any]]
    approvals: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class AgentStack:
    """A running stack and the throwaway agent on it. Build one with :func:`agent_stack`."""

    stack: ServerRunner
    gateway: ModelGateway
    people: dict[str, Person]
    owner: str
    agent_id: str = ""
    project_id: str = ""
    #: Holds the model key: kept out of the repr that failed assertions print.
    _env: dict[str, str] = field(default_factory=dict, repr=False)
    _root: Path = field(default_factory=Path)
    _resources: ExitStack | None = None
    #: The canned outside accounts passed as ``mcp_services``, if any.
    mcp: FakeMcp | None = None
    #: Files each host's Claude Code and Codex see under ``/etc``, as ``system_files``.
    system_files: Mapping[str, str] = field(default_factory=dict)

    # -- people and hosts -------------------------------------------------------------

    def client(self, who: str) -> httpx.Client:
        return self.people[who].client

    def share(self, who: str, level: Literal["viewer", "editor", "manager"] = "editor") -> None:
        """Share the agent with *who* at *level*, as its owner does from Sharing."""
        response = self.client(self.owner).put(
            f"/v1/projects/{self.project_id}/factory/shares/{who}", json={"level": level}
        )
        assert response.status_code in (200, 201, 204), response.text

    def host_home(self, who: str) -> Path:
        """The home *who*'s host runs with; files put there before it starts are its own."""
        return self._root / f"host-home-{who.split('@')[0]}"

    def start_host(self, who: str) -> str:
        """Start *who*'s own host, signed in as them; return its id once online."""
        person = self.people[who]
        if person.host_id is not None:
            return person.host_id
        assert self._resources is not None
        name = who.split("@")[0]
        home = self.host_home(who)
        config_home = home / "omnigent-config"
        claude_config = home / "claude-config"
        workspace = self.stack.workspace
        _write_model_config(config_home, self.gateway)
        _write_claude_config(claude_config, workspace)
        host_id = secrets.token_hex(16)
        env = {
            **self._env,
            "OMNIGENT_CONFIG_HOME": str(config_home),
            "CLAUDE_CONFIG_DIR": str(claude_config),
            DATABRICKS_EXTRA_HEADERS_ENV_VAR: json.dumps({"X-Forwarded-Email": who}),
            HOST_ID_ENV_VAR: host_id,
            HOST_NAME_ENV_VAR: f"learning-{name}",
        }
        # The machine's own /etc/claude-code would route Claude Code off the gateway.
        # On the stack's own resources, ahead of the host, so teardown runs in reverse:
        # stop the host, reap what it left under its home, then remove the /etc overlay.
        bootstrap = self.stack._resources.enter_context(
            system_config_module_bootstrap(
                self.system_files,
                "omnigent.host._daemon_entry",
                ("--server", self.stack.base_url),
            )
        )
        self.stack._resources.callback(_reap_home, home)
        person.host_launch = lambda: self.stack._spawn(
            f"host-{name}", ["-c", bootstrap], home, env, cwd=workspace
        )
        person.host_process = person.host_launch()
        _wait(
            lambda: _host_online(person.client, host_id),
            TURN_TIMEOUT_S / 5,
            f"{who}'s host never came online\n{self.stack.log_tail()}",
        )
        person.host_id = host_id
        return host_id

    def drop_host(self, who: str) -> None:
        """Kill *who*'s host outright, as a crash or a lost machine does; wait until offline."""
        import psutil

        person = self.people[who]
        assert person.host_process is not None and person.host_id is not None, who
        root = psutil.Process(person.host_process.pid)
        tree = [*root.children(recursive=True), root]
        for process in tree:
            with contextlib.suppress(psutil.NoSuchProcess):
                process.kill()
        psutil.wait_procs(tree, timeout=10)
        host_id = person.host_id
        _wait(
            lambda: not _host_online(person.client, host_id),
            TURN_TIMEOUT_S / 5,
            f"{who}'s host still shows online after it was killed",
        )

    def replace_host(self, who: str) -> str:
        """Bring *who* back on a new host after :meth:`drop_host`, as a replaced machine does.

        The dropped host never returns, so whatever is still bound to it stays bound to a
        host that is gone. Returns the new host's id once it's online.
        """
        person = self.people[who]
        assert person.host_id is not None, who
        person.host_id = None
        person.host_process = None
        return self.start_host(who)

    def restart_host(self, who: str) -> None:
        """Start *who*'s dropped host again, same id and config; wait until it's online."""
        person = self.people[who]
        assert person.host_launch is not None and person.host_id is not None, who
        person.host_process = person.host_launch()
        host_id = person.host_id
        _wait(
            lambda: _host_online(person.client, host_id),
            TURN_TIMEOUT_S / 5,
            f"{who}'s host never came back online\n{self.stack.log_tail()}",
        )

    # -- the agent's chat --------------------------------------------------------------

    def chat(self, who: str) -> str:
        """A new Claude Code chat of *who*'s with the agent, on their own host."""
        host_id = self.start_host(who)
        created = create_native_session(
            self.client(who),
            self.stack.base_url,
            harness="claude",
            metadata={
                "project_id": self.project_id,
                "host_id": host_id,
                "workspace": str(self.stack.workspace),
            },
        )
        return str(created["session_id"])

    def send(self, who: str, session_id: str, text: str) -> Turn:
        """Send *text* as *who* and wait for the agent's turn to finish."""
        client = self.client(who)
        before = len(_items(client, session_id))
        response = client.post(
            f"/v1/sessions/{session_id}/events",
            json={
                "type": "message",
                "data": {"role": "user", "content": [{"type": "input_text", "text": text}]},
            },
        )
        # 202 while the session's runner is still starting: the message waits for it.
        assert response.status_code in (200, 202), response.text
        return self.wait_turn(who, session_id, after=before)

    def wait_turn(self, who: str, session_id: str, *, after: int = 0) -> Turn:
        """Wait until *session_id* is idle with assistant output past item *after*.

        A turn that has replied and is held on an approval card returns too, as the person
        would then see it, with the cards in :attr:`Turn.approvals`.
        """
        client = self.client(who)
        deadline = time.monotonic() + TURN_TIMEOUT_S
        seen_running = False
        while time.monotonic() < deadline:
            snapshot = client.get(f"/v1/sessions/{session_id}", params={"include_items": "false"})
            snapshot.raise_for_status()
            status = snapshot.json().get("status")
            approvals = list(snapshot.json().get("pending_elicitations") or [])
            seen_running = seen_running or status in ("running", "waiting")
            items = _items(client, session_id)[after:]
            text = assistant_text(items)
            if status == "failed" or (status == "idle" and (seen_running or text)):
                return Turn(status=str(status), text=text, items=items)
            if approvals and text:
                return Turn(status=str(status), text=text, items=items, approvals=approvals)
            time.sleep(_POLL_S)
        raise AssertionError(f"turn in {session_id} never finished\n{self.stack.log_tail()}")

    def approve(self, who: str, session_id: str, turn: Turn) -> Turn:
        """Accept every approval card *turn* left, as *who*, and wait for the turn to go on."""
        client = self.client(who)
        before = len(_items(client, session_id))
        for card in turn.approvals:
            elicitation_id = card.get("elicitation_id") or (card.get("params") or {}).get(
                "elicitation_id"
            )
            assert elicitation_id, card
            response = client.post(
                f"/v1/sessions/{session_id}/elicitations/{elicitation_id}/resolve",
                json={"action": "accept"},
            )
            assert response.status_code in (200, 202), response.text
        return self.wait_turn(who, session_id, after=before)

    # -- tasks -------------------------------------------------------------------------

    def file_task(self, who: str, title: str, description: str = "") -> str:
        """File a task on the agent as *who*, from the Tasks page; return its ticket id."""
        self.start_host(self.owner)
        response = self.client(who).post(
            f"/v1/omni-agents/{self.agent_id}/tasks",
            json={"title": title, "description": description},
        )
        assert response.status_code == 200, response.text
        return str(response.json()["id"])

    def file_ticket(
        self, who: str, title: str, description: str = "", *, assignee: str | None = None
    ) -> str:
        """File a ticket straight on the board as *who*, as an agent or automation does.

        Unlike :meth:`file_task`, nothing starts a worker for it: whoever *assignee* names
        (an ``assignee`` label value) is the one to take it up.
        """
        self.start_host(self.owner)
        labels = [{"key": ASSIGNEE_LABEL, "value": assignee}] if assignee else []
        response = self.client(who).post(
            f"/v1/projects/{self.project_id}/tickets",
            json={"title": title, "description": description, "labels": labels},
        )
        assert response.status_code in (200, 201), response.text
        return str(response.json()["id"])

    def ticket(self, who: str, ticket_id: str) -> dict[str, Any]:
        response = self.client(who).get(f"/v1/projects/{self.project_id}/tickets/{ticket_id}")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def comments(self, who: str, ticket_id: str) -> list[dict[str, Any]]:
        """The ticket's comments, oldest first, read from its activity as the board does.

        Each is the comment event's fields with its payload (``text`` and so on) merged in.
        """
        found: list[dict[str, Any]] = []
        after: str | None = None
        while True:
            response = self.client(who).get(
                f"/v1/projects/{self.project_id}/tickets/{ticket_id}/events",
                params={"limit": 100, **({"after": after} if after else {})},
            )
            assert response.status_code == 200, response.text
            body = response.json()
            for event in body.get("data", []):
                if event.get("kind") == "comment":
                    rest = {k: v for k, v in event.items() if k != "payload"}
                    found.append({**rest, **(event.get("payload") or {})})
            after = body.get("next_cursor")
            if not after:
                return found

    def comment(self, who: str, ticket_id: str, text: str) -> dict[str, Any]:
        """Comment on a ticket as *who*; also how a person answers the agent's ask."""
        response = self.client(who).post(
            f"/v1/projects/{self.project_id}/tickets/{ticket_id}/comments", json={"text": text}
        )
        assert response.status_code in (200, 201), response.text
        return dict(response.json())

    def open_ask(self, who: str, ticket_id: str) -> dict[str, Any] | None:
        return self.ticket(who, ticket_id).get("ask")

    def wait_task(
        self,
        who: str,
        ticket_id: str,
        until: Callable[[dict[str, Any]], bool],
        what: str,
        timeout: float = TASK_TIMEOUT_S,
    ) -> dict[str, Any]:
        """Wait until the ticket, read as *who*, satisfies *until*."""
        deadline = time.monotonic() + timeout
        ticket: dict[str, Any] = {}
        while time.monotonic() < deadline:
            ticket = self.ticket(who, ticket_id)
            if until(ticket):
                return ticket
            time.sleep(_POLL_S * 5)
        raise AssertionError(
            f"ticket {ticket_id} never {what}: stage={ticket.get('stage_id')} "
            f"labels={ticket.get('labels')}\n{self.stack.log_tail()}"
        )

    def wait_asked(self, who: str, ticket_id: str) -> dict[str, Any]:
        """Wait for the task's worker to ask a person; return the ask."""
        ticket = self.wait_task(who, ticket_id, lambda t: bool(t.get("ask")), "asked anyone")
        return dict(ticket["ask"])

    def wait_done(self, who: str, ticket_id: str) -> dict[str, Any]:
        """Wait for the task to reach an end stage."""
        return self.wait_task(
            who, ticket_id, lambda t: t.get("completed_at") is not None, "finished"
        )

    def task_sessions(self, who: str, ticket_id: str) -> list[str]:
        """The sessions working or linked to *ticket_id*, oldest first."""
        return [str(link["session_id"]) for link in self.task_session_links(who, ticket_id)]

    def task_session_links(self, who: str, ticket_id: str) -> list[dict[str, Any]]:
        """*ticket_id*'s session links, oldest first, each with its ``involvement``."""
        response = self.client(who).get(
            f"/v1/projects/{self.project_id}/tickets/{ticket_id}/sessions"
        )
        assert response.status_code == 200, response.text
        return sorted(response.json().get("data", []), key=lambda link: link["created_at"])

    def task_text(self, who: str, ticket_id: str) -> str:
        """Everything the task's sessions wrote and every comment on it, as *who* reads it."""
        parts = [str(comment.get("text", "")) for comment in self.comments(who, ticket_id)]
        for session_id in self.task_sessions(who, ticket_id):
            parts.append(assistant_text(_items(self.client(who), session_id)))
        return "\n".join(parts)

    def session_text(self, who: str, session_id: str) -> str:
        """What the model wrote in a session so far: its assistant messages, joined."""
        return assistant_text(_items(self.client(who), session_id))

    def tool_calls(self, who: str, session_id: str) -> list[dict[str, Any]]:
        """The tool calls a session made, each as ``{"name", "arguments"}``."""
        calls = []
        for item in _items(self.client(who), session_id):
            data = item.get("data") if isinstance(item.get("data"), dict) else item
            if item.get("type") == "function_call":
                calls.append({"name": data.get("name"), "arguments": data.get("arguments")})
        return calls

    # -- save cards --------------------------------------------------------------------

    def save_cards(self, who: str, text: str, fence: str) -> list[dict[str, Any]]:
        """The save cards of kind *fence* in *text*, as the web app parses them."""
        cards = []
        for body in re.findall(rf"```{re.escape(fence)}\n(.+?)\n```", text, re.DOTALL):
            try:
                card = json.loads(body)
            except json.JSONDecodeError:
                continue
            if isinstance(card, dict):
                cards.append(card)
        return cards

    def choose_skill_save(self, who: str, save_id: str, choice: str) -> dict[str, Any]:
        """Answer a skill save card as *who*: ``"everyone"`` or ``"discard"``."""
        response = self.client(who).post(
            f"/v1/omni-agents/{self.agent_id}/skill-saves/{save_id}", json={"choice": choice}
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    def choose_memory_save(self, who: str, save_id: str, choice: str) -> dict[str, Any]:
        """Answer a memory save card as *who*: ``"everyone"`` or ``"mine"``."""
        response = self.client(who).post(
            f"/v1/projects/{self.project_id}/memory/saves/{save_id}", json={"choice": choice}
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    def put_skill(self, who: str, name: str, description: str, instructions: str) -> None:
        """Write one of the agent's own skills as *who*, from its Skills page."""
        response = self.client(who).put(
            f"/v1/omni-agents/{self.agent_id}/skills/{name}",
            json={"description": description, "instructions": instructions},
        )
        assert response.status_code == 200, response.text

    def skill(self, who: str, name: str) -> dict[str, Any] | None:
        response = self.client(who).get(f"/v1/omni-agents/{self.agent_id}/skills/{name}")
        if response.status_code == 404:
            return None
        assert response.status_code == 200, response.text
        return dict(response.json())

    # -- what was learned, read back as each person ------------------------------------

    def shared_entry(self, who: str, path: str) -> dict[str, Any] | None:
        """An agent-wide memory entry, as *who* sees it, or ``None``."""
        response = self.client(who).get(
            f"/v1/projects/{self.project_id}/memory/entry", params={"path": path}
        )
        if response.status_code in (403, 404):
            return None
        assert response.status_code == 200, response.text
        return dict(response.json())

    def shared_entries(self, who: str, prefix: str) -> list[dict[str, Any]]:
        """Every agent-wide entry under *prefix* that *who* can read, with its text."""
        entries: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            params = {"path_prefix": prefix.rstrip("/") or "/"}
            if token:
                params["page_token"] = token
            response = self.client(who).get(
                f"/v1/projects/{self.project_id}/memory/entries", params=params
            )
            assert response.status_code == 200, response.text
            body = response.json()
            for listed in body.get("entries", []):
                entry = self.shared_entry(who, str(listed["path"]))
                if entry is not None:
                    entries.append(entry)
            token = body.get("next_page_token")
            if not token:
                return entries

    def own_entry(self, who: str, path: str) -> dict[str, Any] | None:
        """An entry in *who*'s own memory, read as them, or ``None``."""
        response = self.client(who).get("/v1/memory/entry", params={"path": path})
        if response.status_code == 404:
            return None
        assert response.status_code == 200, response.text
        return dict(response.json())

    def own_entries(self, who: str, prefix: str) -> list[dict[str, Any]]:
        prefix = prefix.rstrip("/")
        response = self.client(who).get("/v1/memory/entries", params={"prefix": prefix})
        assert response.status_code == 200, response.text
        paths = [str(e["path"]) for e in response.json()["entries"]]
        found = (
            self.own_entry(who, path)
            for path in paths
            if path == prefix or path.startswith(prefix + "/")
        )
        return [entry for entry in found if entry is not None]

    def own_agent_prefix(self) -> str:
        """Where a person's memory about this agent lives in their own memory."""
        return f"/agents/{self.project_id}"

    def preferences(self, who: str) -> str:
        entry = self.own_entry(who, f"/agents/{self.project_id}/preferences")
        return entry_text(entry)

    def mandate(self) -> str:
        response = self.client(self.owner).get(f"/v1/omni-agents/{self.agent_id}")
        assert response.status_code == 200, response.text
        return str(response.json().get("instructions") or "")

    def skills(self, who: str) -> list[dict[str, Any]]:
        response = self.client(who).get(f"/v1/omni-agents/{self.agent_id}/skills")
        assert response.status_code == 200, response.text
        body = response.json()
        return list(body.get("data", body.get("skills", [])))


def entry_text(entry: dict[str, Any] | None) -> str:
    """An entry's text: shared entries carry ``text`` and personal ones ``content``."""
    if not entry:
        return ""
    return str(entry.get("text", entry.get("content", "")))


def assistant_text(items: list[dict[str, Any]]) -> str:
    """The assistant's visible text across *items*, in order."""
    parts = []
    for item in items:
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        if item.get("type") != "message" or data.get("role") != "assistant":
            continue
        for block in data.get("content") or []:
            if isinstance(block, dict) and block.get("type") in ("output_text", "text"):
                parts.append(str(block.get("text", "")))
    return "\n".join(parts)


def _items(client: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/v1/sessions/{session_id}")
    response.raise_for_status()
    return list(response.json().get("items", []))


def _host_online(client: httpx.Client, host_id: str) -> bool:
    response = client.get("/v1/hosts")
    if response.status_code != 200:
        return False
    return any(
        host.get("host_id", host.get("id")) == host_id and host.get("status") == "online"
        for host in response.json().get("hosts", [])
    )


def _wait(check: Callable[[], bool], timeout: float, message: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(_POLL_S)
    raise AssertionError(message)


def _reap_home(home: Path) -> None:
    """Stop every process still running with *home* as HOME: tmux, Claude Code, runners.

    The host daemon's own shutdown should leave none; this catches detached ones, which
    would otherwise keep running on the real model after the case ends.
    """
    import psutil

    needle = str(home)
    left = []
    for process in psutil.process_iter():
        with contextlib.suppress(psutil.Error, OSError):
            if process.pid != os.getpid() and process.environ().get("HOME") == needle:
                left.append(process)
    for process in left:
        with contextlib.suppress(psutil.Error, OSError):
            process.terminate()
    _, alive = psutil.wait_procs(left, timeout=10)
    for process in alive:
        with contextlib.suppress(psutil.Error, OSError):
            process.kill()
    _, survivors = psutil.wait_procs(alive, timeout=5)
    assert not survivors, f"processes outlived the stack under {home}: {survivors}"


def _write_model_config(config_home: Path, gateway: ModelGateway) -> None:
    """The host's providers: Claude Code on the gateway, nothing from the developer."""
    config_home.mkdir(parents=True, exist_ok=True)
    config = {
        "runner": {"idle_timeout_s": 0},
        "providers": {
            "learning-gateway": {
                "kind": "key",
                "default": ["anthropic"],
                "anthropic": {
                    "base_url": gateway.anthropic_url(),
                    "api_key": gateway.api_key,
                    "models": {"default": gateway.model},
                },
            }
        },
    }
    path = config_home / "config.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    path.chmod(0o600)


def _write_claude_config(claude_config: Path, workspace: Path) -> None:
    claude_config.mkdir(parents=True, exist_ok=True)
    (claude_config / ".claude.json").write_text(
        json.dumps(
            {
                "hasCompletedOnboarding": True,
                "theme": "dark",
                "projects": {str(workspace): {"hasTrustDialogAccepted": True}},
            }
        )
    )


def _base_env(gateway: ModelGateway) -> dict[str, str]:
    """What every process gets on top of the allowlisted ambient variables."""
    return {
        "OMNIGENT_FEATURES": "factory,memory",
        "OMNIGENT_AUTH_PROVIDER": "header",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
        # Server-side classifiers use the same gateway as the agents.
        "OPENAI_BASE_URL": gateway.openai_url(),
        "OPENAI_API_KEY": gateway.api_key,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "TERM": "xterm-256color",
    }


@contextmanager
def agent_stack(
    root: Path,
    gateway: ModelGateway,
    people: Mapping[str, str],
    *,
    agent_name: str | None = "Learning test agent",
    instructions: str = "",
    mcp_services: Sequence[FakeMcpService] = (),
    system_files: Mapping[str, str] | None = None,
    features: Sequence[str] = (),
) -> Iterator[AgentStack]:
    """Boot a server, create a throwaway agent owned by the first person, and yield it.

    :param root: An empty directory for every process's home, config and logs.
    :param gateway: The real model to run on.
    :param people: Role name to throwaway email, the owner first, e.g.
        ``{"manager": "manager@example.com", "editor": "editor@example.com"}``.
    :param agent_name: The agent's name, or None for a new agent made from the person's
        first message, which names itself.
    :param instructions: The agent's starting mandate.
    :param mcp_services: Outside accounts to fake in the operator's MCP catalog, such as
        Slack, so a run can reach them with no real account (see :mod:`._fake_mcp`).
    :param system_files: Files the hosts' Claude Code and Codex see in place of the
        machine's own ``/etc/claude-code`` and ``/etc/codex``, by path under ``/etc``, such
        as ``{"claude-code/CLAUDE.md": ...}``. By default they see none.
    :param features: Server features to turn on beyond the stack's own, such as
        ``one_time_automations``.
    """
    env = _base_env(gateway)
    if features:
        env["OMNIGENT_FEATURES"] = ",".join([env["OMNIGENT_FEATURES"], *features])
    emails = list(people.values())
    owner = emails[0]
    try:
        with ExitStack() as resources:
            mcp = (
                resources.enter_context(fake_mcp(root / "mcp", mcp_services))
                if mcp_services
                else None
            )
            server_env = {**env, "OMNIGENT_MCP_REGISTRY": str(mcp.registry_path)} if mcp else env
            stack = resources.enter_context(
                server_runner(root / "stack", base_env=process_env(), server_env=server_env)
            )
            clients = {
                email: resources.enter_context(
                    httpx.Client(
                        base_url=stack.base_url,
                        headers={"X-Forwarded-Email": email},
                        timeout=60,
                        trust_env=False,
                    )
                )
                for email in emails
            }
            built = AgentStack(
                stack=stack,
                gateway=gateway,
                people={email: Person(email, clients[email]) for email in emails},
                owner=owner,
                _env=env,
                _root=root,
                _resources=resources,
                mcp=mcp,
                system_files=dict(system_files or {}),
            )
            body: dict[str, str] = {"instructions": instructions}
            if agent_name is not None:
                body["name"] = agent_name
            created = clients[owner].post("/v1/omni-agents", json=body)
            assert created.status_code == 200, created.text
            built.agent_id = str(created.json()["id"])
            built.project_id = str(created.json()["project_id"])
            activated = clients[owner].post(f"/v1/omni-agents/{built.agent_id}/activate")
            assert activated.status_code == 200, activated.text
            pin_app_model(clients[owner], built.agent_id, gateway)
            yield built
    finally:
        # Runs even when teardown raised: nothing the processes wrote may hold the key.
        if gateway.relay:
            from tests.e2e.learning._key_relay import files_holding_key

            leaked = files_holding_key(gateway.relay, root)
            assert not leaked, f"the model key was written to {[str(p) for p in leaked]}"
            print(f"[real-agent] key scan: no copy in {root}", flush=True)


def pin_app_model(client: httpx.Client, agent_id: str, gateway: ModelGateway) -> None:
    """Start the agent's chats and workers on the app's model and effort, and say so.

    Reads the agent back so a pin the server dropped fails here, not as a model-dependent
    miss later. ``client`` is a person who can change the agent's model.
    """
    saved = client.patch(
        f"/v1/omni-agents/{agent_id}", json={"model": gateway.model, "effort": APP_EFFORT}
    )
    assert saved.status_code == 200, saved.text
    agent = client.get(f"/v1/omni-agents/{agent_id}")
    assert agent.status_code == 200, agent.text
    model, effort = agent.json().get("model"), agent.json().get("effort")
    assert (model, effort) == (gateway.model, APP_EFFORT), (
        f"agent {agent_id} runs on {model!r} at {effort!r},"
        f" not {gateway.model!r} at {APP_EFFORT!r}"
    )
    print(f"[real-agent] agent {agent_id}: model={model} effort={effort}", flush=True)


def gateway_from_options(profile: str, api_key: str | None, model: str) -> ModelGateway | None:
    """The gateway the command line names, or ``None`` when no real model was given."""
    from tests.e2e.helpers import lookup_databricks_host

    if not profile or not api_key or api_key == "mock-key":
        return None
    host = lookup_databricks_host(profile)
    if host is None:
        return None
    return ModelGateway(host=host, api_key=api_key, model=model)


def real_model_gateway(config: Any, suite: str) -> ModelGateway:
    """The real model a suite runs on, or skip: a mocked model can't show behavior.

    Call it from a session fixture with ``request.config``. It also skips when the CLIs
    the host runs, or a private ``/etc`` for them, are missing.
    """
    import shutil

    import pytest

    from tests._helpers.system_config import system_config_isolation_unavailable

    found = gateway_from_options(
        config.getoption("--profile"), _model_key(config), config.getoption("--model")
    )
    if found is not None and found.model != APP_MODEL:
        pytest.fail(
            f"the {suite} suite runs on the app's model: pass --model {APP_MODEL}"
            f" (got {found.model!r})"
        )
    if found is None:
        missing = f"the {suite} suite needs a real model: pass --llm-api-key and --profile"
        if os.environ.get("OMNIGENT_CI_PIPELINE") == REAL_AGENT_PIPELINE:
            # A green skip would hide that the real-agent workflow never ran a case. The
            # ordinary e2e gate has no model and skips these cases.
            pytest.fail(f"{missing} (CI gave none: check its model gateway secrets)")
        pytest.skip(missing)
    for cli in ("claude", "tmux"):
        if shutil.which(cli) is None:
            pytest.skip(f"the {suite} suite needs {cli} on PATH")
    unavailable = system_config_isolation_unavailable()
    if unavailable:
        pytest.skip(f"needs private /etc for the CLIs: {unavailable}")
    return _relayed(config, found)


#: The running relay per pytest session, so every suite in one run shares it.
_RELAYS: dict[int, ModelGateway] = {}


def _model_key(config: Any) -> str | None:
    """The real key from stdin (``--llm-api-key-stdin``) or ``--llm-api-key``, read once."""
    from tests.e2e.learning._key_relay import read_key_from_stdin

    if not config.getoption("--llm-api-key-stdin"):
        return config.getoption("--llm-api-key")
    import pytest

    if config.getoption("capture") != "no":
        raise pytest.UsageError("--llm-api-key-stdin needs -s: capture hides stdin")
    if hasattr(config, "workerinput"):
        raise pytest.UsageError("--llm-api-key-stdin can't run under -n: workers get no stdin")
    if not hasattr(config, "_model_key_from_stdin"):
        config._model_key_from_stdin = read_key_from_stdin()
    return config._model_key_from_stdin.value


def _relayed(config: Any, gateway: ModelGateway) -> ModelGateway:
    """Front *gateway* with a relay so no process the stack starts gets the real key."""
    from tests.e2e.learning._key_relay import PLACEHOLDER_KEY, ModelKey, key_relay

    if id(config) not in _RELAYS:
        relay = ExitStack()
        base = relay.enter_context(key_relay(gateway.host, ModelKey(gateway.api_key)))
        config.add_cleanup(relay.close)
        config.add_cleanup(lambda: _RELAYS.pop(id(config), None))
        _RELAYS[id(config)] = ModelGateway(
            host=gateway.host, api_key=PLACEHOLDER_KEY, model=gateway.model, relay=base
        )
    return _RELAYS[id(config)]


def scrubbed() -> bool:
    """Whether this test process itself started from ``env -i`` with an allowlist."""
    return not any(key in os.environ for key in ("SSH_AUTH_SOCK", "XDG_SESSION_ID"))
