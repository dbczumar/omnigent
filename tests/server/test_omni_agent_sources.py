"""An Omni Agent checks its owner's work sources, through the real server and tool call."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import httpx

from omnigent.omni_agents import board_sources as omni_board_sources
from omnigent.omni_agents import sources as omni_sources
from omnigent.omni_agents.board_sources import BoardSourcesHook
from omnigent.omni_agents.guidance import OMNI_GUIDANCE, SOURCES_TOOL_NAME
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.omni_agents.unprompted import FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server import provider_reads
from omnigent.server.mcp_registry import McpRegistry, McpRegistryConfig, McpService
from tests._helpers.omni_guidance import assert_lives_in, flat, skill_text
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import BOB, _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register

_PULL = {
    "title": "Add retries to the exporter",
    "html_url": "https://github.com/acme/api/pull/12",
    "repository_url": "https://api.github.com/repos/acme/api",
    "user": {"login": "sam"},
    "updated_at": "2026-12-29T08:00:00Z",
}


class _GithubStore:
    """Alice's stored GitHub connection, as the server's GitHub integration keeps it."""

    def get(self, user_id: str, *, with_tokens: bool = False) -> Any:
        if user_id != ALICE:
            return None
        return SimpleNamespace(
            access_token="gho_test" if with_tokens else None,
            token_expires_at=None,
            github_user_id=42,
        )


def _registry() -> McpRegistry:
    # A Slack service needing no account, and a calendar one needing an account Alice lacks.
    return McpRegistry(
        McpRegistryConfig(
            services=[
                McpService(
                    id="slack",
                    title="Slack",
                    url="https://mcp.example/slack",
                    auth="none",
                    tools=["search"],
                ),
                McpService(
                    id="gcal",
                    title="Google Calendar",
                    url="https://mcp.example/cal",
                    auth="databricks",
                    tools=["events"],
                ),
            ]
        ),
        None,
    )


async def test_without_connections_each_source_is_named_with_how_to_connect(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards the plain "not connected": a server with no GitHub integration or MCP
    services still answers, naming every source and how to connect it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        failed, checked = await _call(client, _session(db_uri, omni_id, ALICE), SOURCES_TOOL_NAME)
        assert not failed, checked
        assert checked["summary"] == (
            "Not connected on this server: GitHub, Slack, Calendar, Gmail; "
            "read them with your own tools if they can. "
            "This server's GitHub connection reads only github.com: review requests on "
            "other code hosts arrive as mail, so look for them in Gmail."
        )
        by_id = {source["id"]: source for source in checked["sources"]}
        assert set(by_id) == {"github", "slack", "calendar", "gmail"}
        assert all(not source["connected"] for source in by_id.values())
        assert "gh auth login" in by_id["github"]["how_to_connect"]
        assert "no Slack connector" in by_id["slack"]["how_to_connect"]

        listed = await client.get(f"/v1/omni-agents/{omni_id}/sources", headers=HEADERS)
        assert listed.status_code == 200, listed.text
        assert [source["id"] for source in listed.json()["data"]] == [
            "github",
            "slack",
            "calendar",
            "gmail",
        ]
    finally:
        for undo in unregister:
            undo()


async def test_connected_sources_list_waiting_pull_requests_and_the_mcp_service_to_read(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: Any,
) -> None:
    """Guards the summary's inputs: GitHub's review requests read as the owner's own
    connection, Slack named by its MCP service, and an MCP service the owner hasn't
    connected pointed at Settings."""
    client = client_for("factory")
    app = client._transport.app
    monkeypatch.setattr(app.state, "github_store", _GithubStore(), raising=False)
    monkeypatch.setattr(app.state, "mcp_registry", _registry(), raising=False)
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"total_count": 1, "items": [_PULL, {"title": "x"}]})

    real_client = provider_reads.client
    monkeypatch.setattr(
        provider_reads,
        "client",
        lambda base, *, transport=None: real_client(base, transport=httpx.MockTransport(answer)),
    )
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        failed, checked = await _call(client, _session(db_uri, omni_id, ALICE), SOURCES_TOOL_NAME)
        assert not failed, checked
        assert checked["summary"] == (
            "Connected: GitHub, Slack. Not connected on this server: Calendar, Gmail; "
            "read them with your own tools if they can. "
            "This server's GitHub connection reads only github.com: review requests on "
            "other code hosts arrive as mail, so look for them in Gmail."
        )
        by_id = {source["id"]: source for source in checked["sources"]}
        assert by_id["github"]["items"] == [
            {
                "title": "Add retries to the exporter",
                "url": "https://github.com/acme/api/pull/12",
                "repository": "acme/api",
                "author": "sam",
                "updated_at": "2026-12-29T08:00:00Z",
            }
        ]
        assert by_id["github"]["error"] is None
        (request,) = seen
        assert request.headers["Authorization"] == "Bearer gho_test"
        assert "review-requested:@me" in request.url.params["q"]
        assert by_id["slack"]["via"] == "the Slack MCP service (slack)"
        assert by_id["calendar"]["how_to_connect"] == "Connect Google Calendar in Settings › MCP."

        # Settings reads the same sources without reading what's waiting.
        listed = await client.get(f"/v1/omni-agents/{omni_id}/sources", headers=HEADERS)
        assert listed.status_code == 200, listed.text
        assert "items" not in listed.json()["data"][0]
        assert len(seen) == 1
    finally:
        for undo in unregister:
            undo()


async def test_only_the_owner_reads_their_sources(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the owner's accounts stay theirs: a Manager's chat and route get none."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        failed, text = await _call(
            client, _session(db_uri, omni_id, BOB), SOURCES_TOOL_NAME, parse_json=False
        )
        assert failed and "Only the agent's owner" in text
        listed = await client.get(
            f"/v1/omni-agents/{omni_id}/sources", headers={"X-Forwarded-Email": BOB}
        )
        assert listed.status_code == 404, listed.text
    finally:
        for undo in unregister:
            undo()


async def test_a_github_refusal_is_reported_not_raised(monkeypatch: Any) -> None:
    """Guards the summary going on when GitHub refuses: the source says why, with no items."""

    def refuse(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Bad credentials"})

    state = SimpleNamespace(github_store=_GithubStore(), mcp_registry=None)
    sources = await omni_sources.owner_sources(
        state, ALICE, read_items=True, transport=httpx.MockTransport(refuse)
    )
    github = sources[0]
    assert github["connected"] and github["items"] == []
    assert github["error"] == "GitHub refused the read (401)"


async def test_a_broken_connection_store_leaves_the_other_sources() -> None:
    """Guards the check going on when a stored connection can't be read."""

    class _BrokenStore:
        def get(self, user_id: str, *, with_tokens: bool = False) -> Any:
            raise RuntimeError("decrypt failed")

    state = SimpleNamespace(github_store=_BrokenStore(), mcp_registry=_registry())
    github, slack, calendar, gmail = await omni_sources.owner_sources(
        state, ALICE, read_items=True
    )
    assert not github["connected"]
    assert github["error"] == "Couldn't check the GitHub connection on this server"
    assert slack["connected"] and slack["via"] == "the Slack MCP service (slack)"
    assert calendar["id"] == "calendar"
    assert gmail["id"] == "gmail"


async def test_a_connected_mail_service_is_the_gmail_source_for_other_code_hosts() -> None:
    """Guards review requests on code hosts the GitHub connection can't read: the owner's
    connected mail service is a source the sweep reads them from, and the summary says so."""
    registry = McpRegistry(
        McpRegistryConfig(
            services=[
                McpService(
                    id="google-mail",
                    title="Gmail",
                    url="https://mcp.example/mail",
                    auth="none",
                    tools=["search"],
                ),
            ]
        ),
        None,
    )
    state = SimpleNamespace(github_store=None, mcp_registry=registry)
    sources = await omni_sources.owner_sources(state, ALICE)
    (gmail,) = [source for source in sources if source["id"] == "gmail"]
    assert gmail["connected"] and gmail["via"] == "the Gmail MCP service (google-mail)"
    assert gmail["looks_for"] == (
        "review requests from any code host and mail that asks something of you"
    )
    assert omni_sources.sources_summary(sources) == (
        "Connected: Gmail. Not connected on this server: GitHub, Slack, Calendar; "
        "read them with your own tools if they can. "
        "This server's GitHub connection reads only github.com: review requests on "
        "other code hosts arrive as mail, so look for them in Gmail."
    )

    # A mail service may be named for Google Mail rather than Gmail.
    google_mail = McpService(
        id="mail-1", title="Google Mail", url="https://mcp.example/gm", auth="none", tools=["x"]
    )
    state.mcp_registry = McpRegistry(McpRegistryConfig(services=[google_mail]), None)
    (gmail,) = [s for s in await omni_sources.owner_sources(state, ALICE) if s["id"] == "gmail"]
    assert gmail["connected"] and gmail["via"] == "the Google Mail MCP service (mail-1)"


async def test_a_connected_github_mcp_service_is_named_so_runs_can_read_it() -> None:
    """Guards the sweep's runs reading GitHub: a scheduled run reads a catalog service only
    when its automation lists the id, so a connected GitHub service is named in `via`, with
    or without the server's own GitHub connection."""
    github_service = McpService(
        id="github", title="GitHub", url="https://mcp.example/gh", auth="none", tools=["search"]
    )
    registry = McpRegistry(McpRegistryConfig(services=[github_service]), None)
    state = SimpleNamespace(github_store=None, mcp_registry=registry)
    github = (await omni_sources.owner_sources(state, ALICE))[0]
    assert github["connected"] and github["via"] == "the GitHub MCP service (github)"
    assert github["how_to_connect"] is None

    state.github_store = _GithubStore()
    github = (await omni_sources.owner_sources(state, ALICE))[0]
    assert github["connected"]
    assert github["via"] == "your GitHub connection and the GitHub MCP service (github)"

    # A broken GitHub connection still leaves the service to read through.
    class _BrokenStore:
        def get(self, user_id: str, *, with_tokens: bool = False) -> Any:
            raise RuntimeError("decrypt failed")

    state.github_store = _BrokenStore()
    github = (await omni_sources.owner_sources(state, ALICE))[0]
    assert github["connected"] and github["via"] == "the GitHub MCP service (github)"

    # The service named `github` wins over one that only has the word in its id.
    actions = McpService(
        id="github-actions", title="Actions", url="https://mcp.example/a", auth="none", tools=["x"]
    )
    state.github_store = None
    state.mcp_registry = McpRegistry(McpRegistryConfig(services=[actions, github_service]), None)
    github = (await omni_sources.owner_sources(state, ALICE))[0]
    assert github["via"] == "the GitHub MCP service (github)"


def test_the_chat_checks_sources_without_a_prompt_and_is_told_to() -> None:
    """Guards "anything on my plate?" reaching the sources and never stopping on a prompt."""
    tool = f"mcp__omnigent___omnigent_factory__{SOURCES_TOOL_NAME}"
    assert tool in FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS
    assert_lives_in("skill:omni-board", f"`{SOURCES_TOOL_NAME}`")
    # What it then sends as the person stays inside their job.
    assert "Send as the person only in their job." in flat(OMNI_GUIDANCE)


def test_a_catch_up_starts_with_the_sources_and_only_offers_tidy_ups() -> None:
    """Guards "Catch me up" reading the owner's sources first, not just the board and inbox."""
    assert_lives_in(
        "skill:omni-board",
        f"`{SOURCES_TOOL_NAME}`, before any board or inbox read",
        "your own tools on this host",
        "signed in as your owner and run without a permission prompt",
        "A catch-up never closes or cancels anything",
        "Close them only after a yes",
    )
    # The catch-up is the board's first bullet, so the sources are read before anything else.
    board = skill_text("omni-board").split("Working from the board", 1)[1]
    assert board.lstrip().startswith("- Catching your owner up")


def _register_board_sources(client: Any, *, timeout_s: float = 8.0) -> list[Any]:
    """Register the providers and the board-read hook as server startup does."""
    factory = client._transport.app.state.factory
    omni_board_sources.reset_for_tests()
    return [
        *_register(client),
        factory.register_tool_result_hook(
            BoardSourcesHook(factory, OmniTaskTools(factory), timeout_s=timeout_s)
        ),
        omni_board_sources.reset_for_tests,
    ]


def _turn_ends(headers: dict[str, str]) -> None:
    conversation = SimpleNamespace(id=headers[ORCHESTRATION_SOURCE_HEADER])
    omni_board_sources.turn_ended(SimpleNamespace(conversation=conversation))


async def test_the_first_board_read_of_a_turn_carries_the_owners_sources(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a catch-up sees the sources even when the agent reads only its board:
    once per turn, in the owner's own chat."""
    client = client_for("factory")
    unregister = _register_board_sources(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        owner = _session(db_uri, omni_id, ALICE)
        failed, board = await _call(client, owner, "ticket_list")
        assert not failed, board
        sources = board.pop(omni_board_sources.SOURCES_RESULT_KEY)
        assert sources["checked_first"] is True
        assert sources["summary"] == (
            "Not connected on this server: GitHub, Slack, Calendar, Gmail; "
            "read them with your own tools if they can. "
            "This server's GitHub connection reads only github.com: review requests on "
            "other code hosts arrive as mail, so look for them in Gmail."
        )
        assert {source["id"] for source in sources["sources"]} == {
            "github",
            "slack",
            "calendar",
            "gmail",
        }
        assert board, "the board read keeps its own result"

        failed, again = await _call(client, owner, "ticket_list")
        assert not failed and omni_board_sources.SOURCES_RESULT_KEY not in again

        _turn_ends(owner)
        failed, next_turn = await _call(client, owner, "ticket_list")
        assert not failed and omni_board_sources.SOURCES_RESULT_KEY in next_turn

        # A turn that checked its sources itself doesn't get them twice.
        _turn_ends(owner)
        failed, _ = await _call(client, owner, SOURCES_TOOL_NAME)
        assert not failed
        failed, after_check = await _call(client, owner, "ticket_list")
        assert not failed and omni_board_sources.SOURCES_RESULT_KEY not in after_check
    finally:
        for undo in unregister:
            undo()


async def test_a_turn_whose_end_was_lost_doesnt_cost_the_next_turn_its_sources(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a missed turn end (a host that reconnected mid-turn, say) can't leave the
    next catch-up without the sources: the check is per turn the server knows, and the
    receipt says what to do with it."""
    client = client_for("factory")
    unregister = _register_board_sources(client)
    turns: dict[str, str | None] = {"now": "resp-1"}
    omni_board_sources.set_turn_lookup(lambda _conversation_id: turns["now"])  # type: ignore[attr-defined]
    try:
        omni_id = await _omni_with_team(client, db_uri)
        owner = _session(db_uri, omni_id, ALICE)
        failed, board = await _call(client, owner, "ticket_list")
        assert not failed
        sources = board[omni_board_sources.SOURCES_RESULT_KEY]
        assert "Never close or cancel anything on a catch-up" in sources.get("next", ""), sources

        failed, again = await _call(client, owner, "ticket_list")
        assert not failed and omni_board_sources.SOURCES_RESULT_KEY not in again

        turns["now"] = "resp-2"  # no turn end arrived for resp-1
        failed, next_turn = await _call(client, owner, "ticket_list")
        assert not failed and omni_board_sources.SOURCES_RESULT_KEY in next_turn

        # A turn the server hasn't named yet, as a native turn starts, is a new turn too.
        turns["now"] = None
        failed, unnamed_turn = await _call(client, owner, "ticket_list")
        assert not failed and omni_board_sources.SOURCES_RESULT_KEY in unnamed_turn
        failed, again = await _call(client, owner, "ticket_list")
        assert not failed and omni_board_sources.SOURCES_RESULT_KEY not in again

        # A check the agent ran itself counts for its own turn only.
        turns["now"] = "resp-3"
        failed, _ = await _call(client, owner, SOURCES_TOOL_NAME)
        assert not failed
        failed, after_check = await _call(client, owner, "ticket_list")
        assert not failed and omni_board_sources.SOURCES_RESULT_KEY not in after_check
    finally:
        for undo in unregister:
            undo()


async def test_other_chats_on_the_agent_get_the_board_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the owner's accounts stay theirs and team sessions stay quiet: a
    Manager's chat, a helper and a role session read the board without the sources."""
    client = client_for("factory")
    unregister = _register_board_sources(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        owner = _session(db_uri, omni_id, ALICE)
        others = [
            _session(db_uri, omni_id, BOB),
            _session(db_uri, omni_id, ALICE, parent=owner[ORCHESTRATION_SOURCE_HEADER]),
            _session(db_uri, omni_id, ALICE, role=True),
        ]
        for headers in others:
            failed, board = await _call(client, headers, "ticket_list")
            assert not failed, board
            assert omni_board_sources.SOURCES_RESULT_KEY not in board
    finally:
        for undo in unregister:
            undo()


async def test_a_slow_or_failing_check_never_holds_up_the_board(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: Any,
) -> None:
    """Guards the board read itself: a check that hangs or raises comes back marked
    unavailable, and the board's own result is there either way."""
    client = client_for("factory")
    unregister = _register_board_sources(client, timeout_s=0.2)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        owner = _session(db_uri, omni_id, ALICE)

        async def hang(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
            await asyncio.sleep(30)
            return []

        monkeypatch.setattr(omni_sources, "owner_sources", hang)
        started = time.monotonic()
        failed, board = await _call(client, owner, "ticket_list")
        assert time.monotonic() - started < 10
        assert not failed, board
        sources = board.pop(omni_board_sources.SOURCES_RESULT_KEY)
        assert sources["status"] == "unavailable"
        assert SOURCES_TOOL_NAME in sources["summary"]
        assert board

        async def broken(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
            raise RuntimeError("connection store down")

        monkeypatch.setattr(omni_sources, "owner_sources", broken)
        _turn_ends(owner)
        failed, board = await _call(client, owner, "ticket_list")
        assert not failed, board
        assert board.pop(omni_board_sources.SOURCES_RESULT_KEY)["status"] == "unavailable"
        assert board
    finally:
        for undo in unregister:
            undo()


async def test_a_failing_result_hook_leaves_the_tool_result(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards every Factory tool call against an addition that breaks."""
    client = client_for("factory")
    unregister = _register(client)

    async def broken(*_args: Any) -> dict[str, Any]:
        raise RuntimeError("hook bug")

    unregister.append(client._transport.app.state.factory.register_tool_result_hook(broken))
    try:
        omni_id = await _omni_with_team(client, db_uri)
        failed, board = await _call(client, _session(db_uri, omni_id, ALICE), "ticket_list")
        assert not failed, board
    finally:
        for undo in unregister:
            undo()
