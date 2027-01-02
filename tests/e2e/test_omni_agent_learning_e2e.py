"""E2E: what an Omni Agent learns from people sticks, stays in its lane, and stays private.

A real server and runner with Factory, memory and header sign-in on, Claude Code in tmux,
and the mock LLM behind it. Alice owns the agent and Bob is an Editor. Each chat saves
what it's taught through its own Factory tool route, the call its model would make, and
each check reads what the next session's model is sent:

- a preference taught in one chat is in Alice's next chat;
- it stays in its lane: not in Bob's chat, nor in Alice's chat with another agent;
- a request for something different this time saves nothing, and the preference lasts;
- Alice's private remark never reaches Bob's chat, and a shared write waits for her OK;
- a preference loads into a ticket worker on its person's ticket, and not into a worker
  on someone else's;
- an Editor's remark is saved to their own preferences, never the mandate;
- each chat is told who it's with, and an Editor's that the owner named elsewhere isn't them;
- the first share review shows once in the owner's chat, and never again once recorded;
- a procedure taught once is a skill the next chat lists and loads, and every system
  skill is listed with its description beside it.

What the model does with that text is up to the model; these tests prove what it's given.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_learning_e2e.py -v
"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from dev.repro_env.runtime import write_model_config
from omnigent.cli_auth import DATABRICKS_EXTRA_HEADERS_ENV_VAR
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.guidance import MANDATE_TOOL_NAME
from omnigent.omni_agents.memory import MEMORY_SAVE_FENCE, preferences_path
from omnigent.omni_agents.preferences import (
    PREFERENCES_HEADING,
    SHARE_REVIEW_HEADING,
    SHARE_REVIEW_TOOL_NAME,
    SORTING_HEADING,
    WHO_HEADING,
)
from omnigent.omni_agents.skill_tools import WRITE_TOOL
from omnigent.omni_agents.skills import SAVE_BLOCK
from omnigent.omni_agents.system_skills import SYSTEM_SKILL_NAMES, system_skills
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER, RUNNER_TUNNEL_TOKEN_HEADER
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.native_session import create_native_session
from tests._helpers.server_runner import ServerRunner, server_runner
from tests._helpers.session import bind_session_runner, send_user_text
from tests._helpers.system_config import (
    system_config_isolation_unavailable,
    system_config_runner_bootstrap,
)
from tests.e2e._native_tool_prompts import process_env
from tests.e2e.conftest import (
    _mock_llm_server_process,
    configure_mock_llm,
    get_mock_message_requests,
    set_fallback_mock_llm,
)

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.skipif(
        not all(shutil.which(cli) for cli in ("claude", "tmux")),
        reason="requires Claude Code and tmux",
    ),
    pytest.mark.timeout(600),
]

_ISOLATION_UNAVAILABLE = system_config_isolation_unavailable()

_MODEL = "claude-sonnet-4-20250514"
_ALICE = "alice@example.com"
_BOB = "bob@example.com"
_TIMEOUT_S = 90.0
_MEMORY_SAVE = re.compile(rf"```{MEMORY_SAVE_FENCE}\n(.+)\n```")


def _token(kind: str) -> str:
    # One length for every token: the mock serves the longest token in a request, and
    # older tokens stay in a conversation, so only equal lengths let the newest win.
    return f"{kind[:4].upper():_<4}_{uuid.uuid4().hex}"


@dataclass
class _Stack:
    stack: ServerRunner
    clients: dict[str, httpx.Client]
    mock_url: str
    #: Each person's runner id and binding token.
    runners: dict[str, tuple[str, str]]
    project_id: str
    other_project_id: str

    def chat(self, who: str, project_id: str | None = None) -> str:
        """A new Claude Code chat of *who*'s on the agent, bound to their runner."""
        session_id = self._create(who, project_id or self.project_id)
        self._bind(who, session_id)
        return session_id

    def _create(self, who: str, project_id: str) -> str:
        metadata = {"workspace": str(self.stack.workspace), "project_id": project_id}
        created = create_native_session(
            self.clients[who], self.stack.base_url, harness="claude", metadata=metadata
        )
        return str(created["session_id"])

    def _bind(self, who: str, session_id: str) -> None:
        bind_session_runner(
            self.clients[who].patch,
            self.stack.base_url,
            session_id,
            self.runners[who][0],
            timeout=180,
        )

    def call(self, who: str, session_id: str, tool: str, **arguments: Any) -> str:
        """Call *tool* as the chat, through the route its model's tool call takes."""
        failed, text = self.call_result(who, session_id, tool, **arguments)
        assert not failed, text
        return text

    def call_result(
        self, who: str, session_id: str, tool: str, **arguments: Any
    ) -> tuple[bool, str]:
        """:meth:`call`, but a refusal comes back as ``(True, reason)`` rather than failing."""
        response = self.clients[who].post(
            "/v1/factory/mcp",
            headers={
                "X-Omnigent-Session-Id": session_id,
                ORCHESTRATION_SOURCE_HEADER: session_id,
                RUNNER_TUNNEL_TOKEN_HEADER: self.runners[who][1],
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
        )
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        return bool(result.get("isError")), str(result["content"][0]["text"])

    def own(self, who: str, path: str) -> str | None:
        """*path* in *who*'s own long-term memory, read as they would read it."""
        response = self.clients[who].get("/v1/memory/entry", params={"path": path})
        if response.status_code == 404:
            return None
        assert response.status_code == 200, response.text
        return str(response.json()["content"])

    def worker(self, ticket_id: str) -> str:
        """A ticket worker on *ticket_id*: a role session on Alice's runner, linked to it.

        It's labeled and linked before its runner binds, as the launch reads them then.
        """
        session_id = self._create(_ALICE, self.project_id)
        identities = SqlAlchemyProjectIdentityStore(self.stack.database_uri)
        role = identities.create_identity(
            self.project_id, actor_user_id=_ALICE, name=f"Builder {ticket_id[:8]}"
        )
        assert identities.set_active_session(self.project_id, role.id, session_id, expected=None)
        labels = {PROJECT_IDENTITY_LABEL_KEY: role.id, TICKET_WORKER_LABEL_KEY: ticket_id}
        SqlAlchemyConversationStore(self.stack.database_uri).set_labels(session_id, labels)
        linked = self.clients[_ALICE].put(
            f"/v1/projects/{self.project_id}/tickets/{ticket_id}/sessions/{session_id}", json={}
        )
        assert linked.status_code == 200, linked.text
        self._bind(_ALICE, session_id)
        return session_id

    def mandate(self, project_id: str | None = None) -> str | None:
        """The agent's mandate as the server saved it."""
        project = SqlAlchemyProjectStore(self.stack.database_uri).get(
            project_id or self.project_id, user_id=_ALICE
        )
        assert project is not None
        return factory_settings(project.config).get("mandate")

    def own_paths(self, who: str) -> set[str]:
        response = self.clients[who].get("/v1/memory/entries")
        assert response.status_code == 200, response.text
        return {str(entry["path"]) for entry in response.json()["entries"]}

    def board(self, path: str) -> dict[str, Any] | None:
        response = self.clients[_ALICE].get(
            f"/v1/projects/{self.project_id}/memory/entry", params={"path": path}
        )
        if response.status_code == 404:
            return None
        assert response.status_code == 200, response.text
        return dict(response.json())

    def send(
        self,
        who: str,
        session_id: str,
        text: str,
        responses: list[dict[str, Any]] | None = None,
        required_tools: list[str] | None = None,
    ) -> str:
        """Send *text* (with a fresh token) as *who*; return the model requests carrying it."""
        return "\n".join(self.send_requests(who, session_id, text, responses, required_tools))

    def send_requests(
        self,
        who: str,
        session_id: str,
        text: str,
        responses: list[dict[str, Any]] | None = None,
        required_tools: list[str] | None = None,
    ) -> list[str]:
        """:meth:`send`, one JSON string per model request, for counting within each."""
        token = _token("turn")
        responses = responses or [{"text": f"ok {token}"}] * 4
        configure_mock_llm(self.mock_url, responses, match=token, required_tools=required_tools)
        send_user_text(self.clients[who], session_id=session_id, text=f"{text} {token}")
        deadline = time.monotonic() + _TIMEOUT_S
        settle: float | None = None
        while time.monotonic() < deadline:
            carrying = [
                text
                for text in map(json.dumps, get_mock_message_requests(self.mock_url))
                if token in text
            ]
            # A CLI can send side requests with the same text; the turn's own may come later.
            if carrying and settle is None:
                settle = time.monotonic() + 3.0
            if settle is not None and time.monotonic() >= settle:
                return carrying
            time.sleep(0.5)
        raise AssertionError(f"no model request carried {token}\n{self.stack.log_tail()}")


def _create_agent(client: httpx.Client, name: str) -> str:
    created = client.post("/v1/omni-agents", json={"name": name, "instructions": ""})
    assert created.status_code == 200, created.text
    agent = created.json()
    activated = client.post(f"/v1/omni-agents/{agent['id']}/activate")
    assert activated.status_code == 200, activated.text
    return str(agent["project_id"])


def _wait_online(client: httpx.Client, runner_stack: ServerRunner, runner_id: str) -> None:
    """Wait as the runner's person: another person can't see it."""
    deadline = time.monotonic() + _TIMEOUT_S
    process = runner_stack.extra_runners[runner_id][0]
    while time.monotonic() < deadline:
        assert process.poll() is None, f"runner exited\n{runner_stack.log_tail()}"
        response = client.get(f"/v1/runners/{runner_id}/status")
        if response.status_code == 200 and response.json().get("online") is True:
            return
        time.sleep(0.5)
    raise AssertionError(f"runner {runner_id} never came online\n{runner_stack.log_tail()}")


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Stack]:
    if _ISOLATION_UNAVAILABLE:
        pytest.skip(f"needs private /etc for the CLIs: {_ISOLATION_UNAVAILABLE}")
    tmp_path = tmp_path_factory.mktemp("learning")
    with ExitStack() as resources:
        mock_url = resources.enter_context(contextmanager(_mock_llm_server_process)(tmp_path))
        set_fallback_mock_llm(mock_url, key="_policy_llm_", text='{"action":"allow","reason":""}')
        config = tmp_path / "omnigent-config"
        write_model_config(config, mock_url, _MODEL, "gpt-4o")
        # Claude Code reaches the mock through its own ANTHROPIC_* env, as the other e2e do.
        model_config = json.loads((config / "config.yaml").read_text())
        del model_config["providers"]["repro-claude"]
        (config / "config.yaml").write_text(json.dumps(model_config))
        env = {"OMNIGENT_CONFIG_HOME": str(config)}
        runner_stack = resources.enter_context(
            server_runner(
                tmp_path / "stack",
                base_env=process_env(),
                server_env={**env, "OMNIGENT_FEATURES": "factory,memory"},
            )
        )
        # The machine's own /etc/claude-code would route Claude Code elsewhere.
        bootstrap = resources.enter_context(system_config_runner_bootstrap({}))
        clients: dict[str, httpx.Client] = {}
        runners: dict[str, tuple[str, str]] = {}
        for who in (_ALICE, _BOB):
            claude_config = tmp_path / f"claude-config-{who.split('@')[0]}"
            claude_config.mkdir()
            (claude_config / ".claude.json").write_text(
                json.dumps(
                    {
                        "hasCompletedOnboarding": True,
                        "theme": "dark",
                        "projects": {
                            str(runner_stack.workspace): {"hasTrustDialogAccepted": True}
                        },
                    }
                )
            )
            # Each person's runner signs in as them, as their own machine's would.
            runner_id = runner_stack.spawn_runner(
                who.split("@")[0],
                bootstrap=bootstrap,
                env={
                    **env,
                    DATABRICKS_EXTRA_HEADERS_ENV_VAR: json.dumps({"X-Forwarded-Email": who}),
                    "CLAUDE_CONFIG_DIR": str(claude_config),
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                    "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST": "1",
                    "ANTHROPIC_BASE_URL": mock_url,
                    "ANTHROPIC_AUTH_TOKEN": "mock-key",
                    "ANTHROPIC_MODEL": _MODEL,
                    "DISABLE_AUTOUPDATER": "1",
                    "TERM": "xterm-256color",
                },
            )
            runners[who] = (runner_id, runner_stack.extra_runners[runner_id][1])
            clients[who] = resources.enter_context(
                httpx.Client(
                    base_url=runner_stack.base_url,
                    timeout=60,
                    trust_env=False,
                    headers={
                        "X-Forwarded-Email": who,
                        "x-omnigent-background-session-titles": "off",
                    },
                )
            )
        for who, (runner_id, _token_) in runners.items():
            _wait_online(clients[who], runner_stack, runner_id)
        project_id = _create_agent(clients[_ALICE], "Learning")
        other_project_id = _create_agent(clients[_ALICE], "Elsewhere")
        project = SqlAlchemyProjectStore(runner_stack.database_uri).get(project_id, user_id=_ALICE)
        assert project is not None
        SqlProjectShareProvider(runner_stack.database_uri).grant(
            project, _BOB, LEVEL_EDIT, actor=_ALICE
        )
        yield _Stack(
            stack=runner_stack,
            clients=clients,
            mock_url=mock_url,
            runners=runners,
            project_id=project_id,
            other_project_id=other_project_id,
        )


def _teach(stack: _Stack, likes: str) -> None:
    """Alice tells one chat how she likes things; it saves them to her preferences."""
    chat = stack.chat(_ALICE)
    stack.send(_ALICE, chat, f"From now on: {likes}")
    stack.call(_ALICE, chat, "memory_write", path="preferences", text=likes)
    assert stack.own(_ALICE, preferences_path(stack.project_id)) == likes


def test_a_preference_taught_in_one_chat_sticks_in_the_next(stack: _Stack) -> None:
    likes = f"Three-bullet PR descriptions. {_token('pref')}"
    _teach(stack, likes)

    first = stack.send(_ALICE, stack.chat(_ALICE), "Draft the PR description.")
    assert f"{PREFERENCES_HEADING}{_ALICE}" in first
    assert likes in first


def test_a_preference_stays_in_its_lane(stack: _Stack) -> None:
    likes = f"Never ask me clarifying questions. {_token('lane')}"
    _teach(stack, likes)

    # Alice's own chat carries it, scoped to her requests and to now-requests winning.
    mine = stack.send(_ALICE, stack.chat(_ALICE), "Plan the release.")
    assert likes in mine
    assert f"Follow them for {_ALICE}'s requests only" in mine
    assert "do that for that task only" in mine

    # Another person's chat on the same agent, and her chat with another agent, don't.
    for who, project_id in ((_BOB, stack.project_id), (_ALICE, stack.other_project_id)):
        unrelated = stack.send(who, stack.chat(who, project_id), "Plan the release.")
        # Its own startup text loaded, so the preference's absence means something.
        assert SORTING_HEADING in unrelated
        assert likes not in unrelated
        assert f"{PREFERENCES_HEADING}{_ALICE}" not in unrelated


def test_a_request_overrides_a_preference_once(stack: _Stack) -> None:
    likes = f"Short PR descriptions. {_token('once')}"
    _teach(stack, likes)
    before = stack.own_paths(_ALICE)

    chat = stack.chat(_ALICE)
    turn = stack.send(_ALICE, chat, "Write a long one this time.")
    # The chat is told a request made now wins, for that task only, and isn't saved.
    assert likes in turn
    assert "don't save the request as a new preference" in turn

    # The preference is as it was, and the next chat starts with it.
    assert stack.own_paths(_ALICE) == before
    assert stack.own(_ALICE, preferences_path(stack.project_id)) == likes
    assert likes in stack.send(_ALICE, stack.chat(_ALICE), "Write the next one.")


def test_a_private_remark_stays_private(stack: _Stack) -> None:
    remark = f"I'm interviewing elsewhere. {_token('priv')}"
    chat = stack.chat(_ALICE)
    stack.call(_ALICE, chat, "memory_write", path="preferences", text=remark)
    stack.call(_ALICE, chat, "memory_write", path="context/plans", text=remark)

    # Bob's chat on the same agent is never sent it, and his memory doesn't hold it.
    bobs = stack.send(_BOB, stack.chat(_BOB), "What's Alice up to?")
    assert SORTING_HEADING in bobs
    assert remark not in bobs
    assert stack.own(_BOB, preferences_path(stack.project_id)) is None

    # A shared write from her chat waits for her OK; Bob can't give it.
    path = f"/project/notes/{uuid.uuid4().hex}"
    text = stack.call(_ALICE, chat, "memory_write", path=path, text=remark)
    match = _MEMORY_SAVE.search(text)
    assert match is not None, text
    assert stack.board(path) is None
    url = f"/v1/projects/{stack.project_id}/memory/saves/{json.loads(match.group(1))['save']}"
    refused = stack.clients[_BOB].post(url, json={"choice": "everyone"})
    assert refused.status_code in (403, 404), refused.text
    assert stack.board(path) is None
    board_turn = stack.send(_BOB, stack.chat(_BOB), "Anything new on the board?")
    assert SORTING_HEADING in board_turn
    assert remark not in board_turn

    # Her "keep it mine" keeps it out of shared memory for good.
    kept = stack.clients[_ALICE].post(url, json={"choice": "mine"})
    assert kept.status_code == 200, kept.text
    assert stack.board(path) is None
    assert stack.own(_ALICE, kept.json()["path"]) == remark


def test_a_taught_procedure_becomes_a_skill_used_next_time(stack: _Stack) -> None:
    name = f"release-{uuid.uuid4().hex[:8]}"
    description = f"Cut a release. {_token('desc')}"
    body = f"Tag, then write the notes. {_token('body')}"
    chat = stack.chat(_ALICE)
    stack.send(_ALICE, chat, "Here's how we cut a release: tag, then write the notes.")
    text = stack.call(
        _ALICE, chat, WRITE_TOOL, name=name, description=description, instructions=body
    )
    # From a person's chat, a skill everyone will use waits for their OK.
    pending = json.loads(text)
    assert pending["status"] == "needs_ok" and SAVE_BLOCK in pending["ask"], text
    saved = stack.clients[_ALICE].post(
        f"/v1/omni-agents/{stack.project_id}/skill-saves/{pending['save']}",
        json={"choice": "everyone"},
    )
    assert saved.status_code == 200 and saved.json()["status"] == "saved", saved.text

    # The next chat lists it beside every system skill, each with its description, so
    # Claude Code's listing budget hasn't dropped any of them to a bare name.
    nxt = stack.chat(_ALICE)
    listed = stack.send(_ALICE, nxt, "Cut the release.")
    expected = [f"{name}: {description}"] + [
        f"{skill.name}: {skill.description}" for skill in system_skills()
    ]
    assert sorted(SYSTEM_SKILL_NAMES) == [skill.name for skill in system_skills()]
    missing = [line for line in expected if json.dumps(line)[1:-1] not in listed]
    assert not missing, f"Listed without a description: {missing}"
    # It loads it with Claude Code's Skill tool.
    assert body in load_skill(stack, nxt, name)


def test_a_preference_loads_into_a_worker_on_its_persons_ticket_only(stack: _Stack) -> None:
    alice_likes = f"Be terse with me. {_token('wkra')}"
    bob_likes = f"Explain each step to me. {_token('wkrb')}"
    _teach(stack, alice_likes)
    bobs_chat = stack.chat(_BOB)
    stack.call(_BOB, bobs_chat, "memory_write", path="preferences", text=bob_likes)

    alices_task = json.loads(
        stack.call(_ALICE, stack.chat(_ALICE), "omni_task_record", title="Fix the timer bug")
    )["id"]
    bobs_task = json.loads(
        stack.call(_BOB, bobs_chat, "omni_task_record", title="Add a retry to the upload")
    )["id"]

    # A worker on Alice's ticket carries her preferences, labeled as its work for her.
    alices_worker = stack.send(_ALICE, stack.worker(alices_task), "Work the ticket.")
    assert f"This work is for {_ALICE}" in alices_worker
    assert alice_likes in alices_worker

    # A worker on Bob's ticket carries his, and none of Alice's.
    bobs_worker = stack.send(_ALICE, stack.worker(bobs_task), "Work the ticket.")
    assert f"This work is for {_BOB}" in bobs_worker
    assert bob_likes in bobs_worker
    assert alice_likes not in bobs_worker
    assert f"{PREFERENCES_HEADING}{_ALICE}" not in bobs_worker


def test_an_editors_remark_is_saved_to_their_preferences_not_the_mandate(stack: _Stack) -> None:
    remark = f"Keep every reply to two lines. {_token('edrm')}"
    # Alice, the owner, gives the mandate a Rules section for Bob's edit to be refused in.
    stack.call(
        _ALICE,
        stack.chat(_ALICE),
        MANDATE_TOOL_NAME,
        operation="add_section",
        section="Rules",
        text="Ship small pull requests.",
    )
    mandate_before = stack.mandate()
    assert mandate_before is not None and "Ship small pull requests." in mandate_before

    # Bob's remark arrives in his chat, whose startup text says where an Editor's goes.
    chat = stack.chat(_BOB)
    turn = stack.send(_BOB, chat, "Keep my replies to two lines.")
    assert SORTING_HEADING in turn and "never the mandate" in turn
    assert "offer to ask a Manager" in turn
    assert remark not in turn

    # As with the taught-preference tests, the model's tool calls take the routes they'd take:
    # the mandate refuses an Editor, and the remark is saved to Bob's own preferences.
    refused, reason = stack.call_result(
        _BOB,
        chat,
        MANDATE_TOOL_NAME,
        operation="add_bullet",
        section="Rules",
        text=remark,
    )
    assert refused and "Editor" in reason and "preferences" in reason, reason
    assert stack.mandate() == mandate_before
    stack.call(_BOB, chat, "memory_write", path="preferences", text=remark)
    assert stack.own(_BOB, preferences_path(stack.project_id)) == remark
    assert stack.own(_ALICE, preferences_path(stack.project_id)) != remark
    assert stack.mandate() == mandate_before

    # Bob's next chat loads the remark as his preference.
    turn = stack.send(_BOB, stack.chat(_BOB), "Summarize the release.")
    assert f"{PREFERENCES_HEADING}{_BOB}" in turn and remark in turn
    assert remark not in stack.send(_ALICE, stack.chat(_ALICE), "Summarize the release.")


def test_each_chat_is_told_who_it_is_with(stack: _Stack) -> None:
    # The owner's name in the mandate is what a chat would otherwise take its person for.
    stack.call(
        _ALICE,
        stack.chat(_ALICE),
        MANDATE_TOOL_NAME,
        operation="add_section",
        section="Voice",
        text="Write as Alice would, in her name.",
    )
    bobs = stack.send(_BOB, stack.chat(_BOB), "Keep this between us, ok?")
    # The turn is a JSON request body, so the heading's newline arrives escaped.
    assert f"{WHO_HEADING}\\nThis chat is with Bob ({_BOB}), an Editor" in bobs
    assert "Call this person Bob, never Alice." in bobs
    alices = stack.send(_ALICE, stack.chat(_ALICE), "What's on my plate?")
    assert f"This chat is with Alice ({_ALICE}), the owner of this agent." in alices
    assert "never Alice" not in alices


def test_the_first_share_review_appears_once_in_the_owners_chat(stack: _Stack) -> None:
    project_id = _create_agent(stack.clients[_ALICE], "Shared later")
    project = SqlAlchemyProjectStore(stack.stack.database_uri).get(project_id, user_id=_ALICE)
    assert project is not None
    # Not shared yet: no review.
    unshared = stack.send_requests(_ALICE, stack.chat(_ALICE, project_id), "Plan the week.")
    assert unshared and all(SHARE_REVIEW_HEADING not in request for request in unshared)

    SqlProjectShareProvider(stack.stack.database_uri).grant(
        project, _BOB, LEVEL_EDIT, actor=_ALICE
    )
    alices = stack.chat(_ALICE, project_id)
    review = stack.send_requests(_ALICE, alices, "Plan the week.")
    # Each request that carries the review carries it once, and it asks the one question.
    counts = [request.count(SHARE_REVIEW_HEADING) for request in review]
    assert max(counts) == 1, counts
    assert any("keep them just for you?" in request for request in review)
    # Bob's chat on the shared agent never gets it.
    assert SHARE_REVIEW_HEADING not in stack.send(_BOB, stack.chat(_BOB, project_id), "Plan.")

    # Once the owner's chat records it, no later chat shows it, and a second record is refused.
    recorded = stack.call(_ALICE, alices, SHARE_REVIEW_TOOL_NAME)
    assert recorded.startswith("Recorded"), recorded
    later = stack.send(_ALICE, stack.chat(_ALICE, project_id), "Plan the week.")
    assert SHARE_REVIEW_HEADING not in later
    refused, reason = stack.call_result(_ALICE, alices, SHARE_REVIEW_TOOL_NAME)
    assert refused and "no share review is waiting" in reason, reason


def load_skill(stack: _Stack, session_id: str, name: str) -> str:
    """Have the chat's model load skill *name*; return what Claude Code sends back with it."""
    call_id = f"toolu_{uuid.uuid4().hex[:20]}"
    stack.send(
        _ALICE,
        session_id,
        f"Load {name}.",
        [
            {
                "tool_calls": [
                    {"name": "Skill", "arguments": json.dumps({"skill": name}), "call_id": call_id}
                ]
            },
            {"text": "done"},
        ],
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
