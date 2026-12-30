"""An instructions edit too long for Claude's hook relaunches the session on the new text."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.harnesses.claude_native import bridge
from omnigent.runner import create_runner_app
from omnigent.runner import session_instructions as instructions
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runner.session_instructions_refresh import refresh_only
from omnigent.runtime.project_instructions_notice import (
    HOOK_CONTEXT_CAP_CHARS,
    HOOK_CONTEXT_CHUNKS,
    INSTRUCTIONS_RELAUNCH_FAILED_CODE,
    compose_project_instructions_parts,
    update_fits_inline,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_OWNER
from omnigent.server.routes.sessions import routes_harness_switch
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.conversation_store import FORK_CARRY_HISTORY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.terminals import TerminalRegistry
from tests._helpers.native_bridge import isolate_native_bridge_roots
from tests.runner.conftest import _FakeProcessManager, _ScriptedHarnessClient, _sse
from tests.runner.helpers import make_test_terminal_instance

_SECTION_CHARS = 4_000
_OLD_RULE = "Sign replies as Ada."
_NEW_RULE = "Sign replies as Grace."
# Past what the hook pieces carry, so the edit cannot be delivered to a running Claude.
_OVERSIZED_CHARS = HOOK_CONTEXT_CAP_CHARS * HOOK_CONTEXT_CHUNKS * 2
_PREVIEW_MARKER = "If this is a saved-output preview"


def _guidance(rule: str, *, board_chars: int = _SECTION_CHARS) -> str:
    """Omni guidance over the hook cap: one "##" section of "###" subsections.

    *board_chars* sizes the last subsection, so a larger value makes an update too long to
    write inline without changing the rest of the guidance.
    """
    sizes = (("How you talk", _SECTION_CHARS), ("Budget", _SECTION_CHARS))
    subsections = [
        f"### {heading}\n" + "Be brief. " * (chars // len("Be brief. "))
        for heading, chars in (*sizes, ("Working from the board", board_chars))
    ]
    return "\n\n".join(
        [
            "## Omni Agent\nYou are Omni.",
            *subsections,
            f"## This agent's rules (mandate, set by its Managers)\n"
            f"<project_mandate>\n{rule}\n</project_mandate>",
        ]
    )


def _fits_chunked(board_chars: int) -> bool:
    """Whether the edit with a board of *board_chars* reaches Claude whole, in hook pieces."""
    binding, rest = compose_project_instructions_parts(
        _guidance(_NEW_RULE, board_chars=board_chars), earlier=(_guidance(_OLD_RULE),)
    )
    return update_fits_inline(binding, rest)


def _largest_chunked_board() -> int:
    """The largest board size whose edit fits the chunked delivery; one more does not."""
    fits, over = 0, _OVERSIZED_CHARS
    assert _fits_chunked(fits) and not _fits_chunked(over)
    while over - fits > 1:
        middle = (fits + over) // 2
        if _fits_chunked(middle):
            fits = middle
        else:
            over = middle
    return fits


async def _harness_session(
    db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[SqlAlchemyConversationStore, str]:
    isolate_native_bridge_roots(tmp_path / "bridges", monkeypatch)
    monkeypatch.setattr("omnigent.harnesses.devin_native.bridge._BRIDGE_ROOT", tmp_path / "devin")
    for state in ("_latest", "_given", "_pending", "_launched"):
        monkeypatch.setattr(instructions, state, {})
    store = SqlAlchemyConversationStore(db_uri)
    agent = SqlAlchemyAgentStore(db_uri).create(
        agent_id=uuid.uuid4().hex,
        name="claude-native-ui",
        bundle_location="claude-native-ui/builtin",
    )
    session_id = store.create_conversation(agent_id=agent.id).id
    store.set_external_session_id(session_id, "old-claude-session")
    bridge.prepare_bridge_dir(session_id, workspace=Path(tmp_path))
    return store, session_id


async def _send_turns(
    app: Any,
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    launch: Any,
    turns: int,
    busy_turns: tuple[int, ...] = (),
    board_chars: int = _OVERSIZED_CHARS,
) -> tuple[SqlAlchemyConversationStore, str, list[_ScriptedHarnessClient], list[Any]]:
    """Run *turns* messages through the real runner after an oversized edit of the guidance.

    *launch* is the fake Claude launcher; it registers a live terminal when it succeeds.
    The guidance changes from the old text to one whose board subsection is too long to inline.
    A turn whose index is in *busy_turns* starts while an earlier reply is still being written.
    The board subsection is *board_chars* long, so the edit is as large as that makes it.

    :returns: The store, the session id, the client each turn was sent on, and the clients the
        fake manager handed out, in order.
    """
    store, session_id = await _harness_session(db_uri, tmp_path, monkeypatch)
    first_client = _ScriptedHarnessClient([])
    registry = SessionResourceRegistry(terminal_registry=TerminalRegistry())
    reply_running = {"now": False}
    registry.session_turn_is_active = lambda sid: reply_running["now"]

    async def auto_create_claude_terminal(session_id: str, *args: Any, **kwargs: Any) -> None:
        # Stands in for the tmux launch, which a unit test cannot run.
        launch(session_id, registry, tmp_path)

    monkeypatch.setattr(
        "omnigent.runner.native.orchestration._auto_create_claude_terminal",
        auto_create_claude_terminal,
    )
    # Claude is already running when the guidance changes, so the first turn finds its pane.
    registry.terminal_registry._by_conversation[session_id] = {
        ("claude", "main"): make_test_terminal_instance("claude", "main", tmp_path)
    }
    process_manager = _FakeProcessManager(first_client, close_on_release=True)
    sent_on: list[_ScriptedHarnessClient] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://server.example.com"
    ) as server:
        runner = create_runner_app(
            process_manager=process_manager,
            server_client=server,
            resource_registry=registry,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=refresh_only(runner)),
            base_url="http://runner.example.com",
        ) as client:
            instructions.remember_session_instructions(session_id, _guidance(_OLD_RULE))
            instructions.remember_given_instructions(session_id, _guidance(_OLD_RULE), launch=True)
            response = await client.post(
                f"/v1/sessions/{session_id}/instructions",
                json={"session_instructions": _guidance(_NEW_RULE, board_chars=board_chars)},
            )
            assert response.status_code == 200
            for turn in range(turns):
                reply_running["now"] = turn in busy_turns
                current = process_manager.current_client
                current._sse_frames = [
                    _sse({"type": "response.created", "response": {"id": "response"}}),
                    _sse(
                        {
                            "type": "response.completed",
                            "response": {"id": "response", "status": "completed"},
                        }
                    ),
                ]
                result = await client.post(
                    f"/v1/sessions/{session_id}/events?stream=true",
                    json={
                        "type": "message",
                        "role": "user",
                        "harness": "claude-native",
                        "harness_override": "claude-native",
                        "content": [{"type": "input_text", "text": "Continue."}],
                    },
                )
                assert result.status_code == 200 and "response.completed" in result.text
                # A relaunch in the turn swaps the client, so the turn's client is read after it.
                sent_on.append(process_manager.current_client)
            # The failure card runs in the background; let it land before the store is read.
            for task in list(asyncio.all_tasks()):
                if task.get_name().startswith("instructions-relaunch-failed-notice:"):
                    await task
    return store, session_id, sent_on, [first_client, process_manager.current_client]


def _notices(store: SqlAlchemyConversationStore, session_id: str) -> list[dict[str, Any]]:
    return [
        item
        for item in store.list_items(session_id, limit=500).data
        if INSTRUCTIONS_RELAUNCH_FAILED_CODE in json.dumps(item.model_dump(mode="json"))
    ]


def _launching(launches: list[str]) -> Any:
    def launch(session_id: str, registry: SessionResourceRegistry, tmp: Path) -> None:
        # The relaunched Claude is live in the registry, as a real launch leaves it.
        launches.append(session_id)
        registry.terminal_registry._by_conversation[session_id] = {
            ("claude", "main"): make_test_terminal_instance("claude", "main", tmp)
        }

    return launch


async def test_an_oversized_edit_relaunches_claude_before_the_asking_turn_is_sent(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launches: list[str] = []
    store, session_id, sent_on, clients = await _send_turns(
        app, db_uri, tmp_path, monkeypatch, launch=_launching(launches), turns=1
    )

    # The one relaunch forgot the old Claude session, and the turn went to the new Claude,
    # not to the client the relaunch tore down.
    assert launches == [session_id]
    conv = store.get_conversation(session_id)
    assert conv is not None
    assert conv.external_session_id is None
    assert conv.labels.get(FORK_CARRY_HISTORY_LABEL_KEY) == "1"
    assert clients[0].posted_bodies == []
    assert sent_on[0] is clients[1]
    assert all(_PREVIEW_MARKER not in snapshot for snapshot in sent_on[0].posted_snapshots)
    # A relaunch that worked posts no card.
    assert _notices(store, session_id) == []


async def test_one_relaunch_per_instructions_text_even_when_the_launch_does_not_read_back_the_text(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launches: list[str] = []
    launch_one = _launching(launches)

    def launch_with_other_text(
        session_id: str, registry: SessionResourceRegistry, tmp: Path
    ) -> None:
        # A launch whose text differs from the update, as one built per turn would, so the
        # next turn sees the update again.
        instructions.remember_given_instructions(
            session_id,
            _guidance(_NEW_RULE, board_chars=_OVERSIZED_CHARS) + "\nToday.",
            launch=True,
        )
        launch_one(session_id, registry, tmp)

    store, session_id, _, _ = await _send_turns(
        app, db_uri, tmp_path, monkeypatch, launch=launch_with_other_text, turns=3
    )

    # The repeat guard holds the relaunch to one attempt, and a launch that took the text
    # posts no card even though it doesn't read back the same text.
    assert launches == [session_id]
    assert _notices(store, session_id) == []


async def test_a_relaunch_that_fails_posts_one_plain_line_not_a_card(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def launch(session_id: str, registry: SessionResourceRegistry, tmp: Path) -> None:
        # The launch leaves no terminal behind, so the relaunch cannot take.
        return None

    store, session_id, _, _ = await _send_turns(
        app, db_uri, tmp_path, monkeypatch, launch=launch, turns=2
    )

    notices = _notices(store, session_id)
    assert len(notices) == 1
    item = notices[0].model_dump(mode="json")
    assert "still on its old instructions" in json.dumps(item)
    assert "may not see" not in json.dumps(item)


async def test_an_update_during_a_running_reply_is_held_and_the_next_turn_relaunches(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launches: list[str] = []
    store, session_id, sent_on, clients = await _send_turns(
        app,
        db_uri,
        tmp_path,
        monkeypatch,
        launch=_launching(launches),
        turns=2,
        busy_turns=(0,),
    )

    # While the reply runs, the oversized update is neither previewed to the running turn nor
    # relaunched under it, so the first turn stays on the old Claude.
    assert sent_on[0] is clients[0]
    assert all(_PREVIEW_MARKER not in snapshot for snapshot in clients[0].posted_snapshots)
    # The next turn finds no reply running, and relaunches on the new text.
    assert launches == [session_id]
    assert sent_on[1] is clients[1]
    conv = store.get_conversation(session_id)
    assert conv is not None and conv.external_session_id is None
    assert _notices(store, session_id) == []


async def test_a_relaunch_that_raises_unexpectedly_posts_the_notice_and_the_turn_goes_on(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def launch(session_id: str, registry: SessionResourceRegistry, tmp: Path) -> None:
        raise ValueError("launch broke after teardown")

    store, session_id, sent_on, _ = await _send_turns(
        app, db_uri, tmp_path, monkeypatch, launch=launch, turns=1
    )

    assert len(_notices(store, session_id)) == 1
    assert sent_on, "the turn still ran after the failed relaunch"


async def test_the_relaunch_route_admits_the_bound_runner_and_the_owner_only(
    db_uri: str,
) -> None:
    """The runner serving a chat may relaunch it, whoever owns it; nobody else may."""

    class _UserByHeader:
        def get_user_id(self, request: httpx.Request) -> str | None:
            return request.headers.get("X-Test-User")

    runner_token = "binding-token-of-the-test-runner"
    permissions = SqlAlchemyPermissionStore(db_uri)
    store = SqlAlchemyConversationStore(db_uri)
    agent = SqlAlchemyAgentStore(db_uri).create(
        agent_id=uuid.uuid4().hex,
        name="claude-native-ui",
        bundle_location="claude-native-ui/builtin",
    )
    # A chat its owner shares with an Editor on the shared agent, bound to the runner.
    session_id = store.create_conversation(agent_id=agent.id).id
    assert store.set_runner_id(session_id, token_bound_runner_id(runner_token))
    for user in ("owner", "editor", "stranger"):
        permissions.ensure_user(user)
    permissions.grant("owner", session_id, LEVEL_OWNER)
    permissions.grant("editor", session_id, LEVEL_EDIT)

    router = APIRouter()
    routes_harness_switch.register_harness_switch_routes(
        router,
        conversation_store=store,
        agent_store=SqlAlchemyAgentStore(db_uri),
        auth_provider=_UserByHeader(),
        permission_store=permissions,
    )
    api = FastAPI()
    api.include_router(router, prefix="/v1")

    @api.exception_handler(OmnigentError)
    async def _as_status(request: Any, exc: OmnigentError) -> JSONResponse:
        status = {ErrorCode.FORBIDDEN: 403, ErrorCode.NOT_FOUND: 404}.get(exc.code, 400)
        return JSONResponse(status_code=status, content={"error": str(exc)})

    path = f"/v1/sessions/{session_id}/relaunch-harness"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://server.example.com"
    ) as client:
        runner = await client.post(path, headers={RUNNER_TUNNEL_TOKEN_HEADER: runner_token})
        owner = await client.post(path, headers={"X-Test-User": "owner"})
        editor = await client.post(path, headers={"X-Test-User": "editor"})
        stranger = await client.post(path, headers={"X-Test-User": "stranger"})
        wrong_runner = await client.post(
            path, headers={RUNNER_TUNNEL_TOKEN_HEADER: "some-other-runners-token"}
        )

    assert runner.status_code == 200, runner.text
    assert owner.status_code == 200, owner.text
    assert editor.status_code == 403, editor.text
    assert stranger.status_code >= 400, stranger.text
    assert wrong_runner.status_code >= 400, wrong_runner.text


async def test_an_update_just_over_the_chunked_limit_relaunches_exactly_once(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    over = _largest_chunked_board() + 1
    assert not _fits_chunked(over)
    launches: list[str] = []
    store, session_id, sent_on, clients = await _send_turns(
        app,
        db_uri,
        tmp_path,
        monkeypatch,
        launch=_launching(launches),
        turns=2,
        board_chars=over,
    )

    # One relaunch for the update, and the second turn finds the new Claude already on it.
    assert launches == [session_id]
    assert sent_on[0] is clients[1] and sent_on[1] is clients[1]
    assert _notices(store, session_id) == []


async def test_an_update_just_under_the_chunked_limit_is_delivered_inline(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    under = _largest_chunked_board()
    assert _fits_chunked(under)
    launches: list[str] = []
    store, session_id, sent_on, clients = await _send_turns(
        app,
        db_uri,
        tmp_path,
        monkeypatch,
        launch=_launching(launches),
        turns=1,
        board_chars=under,
    )

    # No relaunch and no card: the turn stays on the same Claude, and the edit goes to its hooks.
    assert launches == []
    assert sent_on[0] is clients[0]
    assert all(_PREVIEW_MARKER not in snapshot for snapshot in clients[0].posted_snapshots)
    assert _notices(store, session_id) == []
    update = bridge.bridge_dir_for_bridge_id(session_id) / bridge.CLAUDE_INSTRUCTIONS_UPDATE_FILE
    assert _NEW_RULE in update.read_text("utf-8")
