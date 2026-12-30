"""An instructions edit too long for Claude's hook relaunches the session on the new text."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.harnesses.claude_native import bridge
from omnigent.runner import create_runner_app
from omnigent.runner import session_instructions as instructions
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runner.session_instructions_refresh import refresh_only
from omnigent.runtime.project_instructions_notice import INSTRUCTIONS_RELAUNCH_FAILED_CODE
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.conversation_store import FORK_CARRY_HISTORY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.terminals import TerminalRegistry
from tests._helpers.native_bridge import isolate_native_bridge_roots
from tests.runner.conftest import _FakeProcessManager, _ScriptedHarnessClient, _sse
from tests.runner.helpers import make_test_terminal_instance

_SECTION_CHARS = 4_000
_OLD_RULE = "Sign replies as Ada."
_NEW_RULE = "Sign replies as Grace."
# Past the inline budget on its own, so the edit cannot be written into a running Claude.
_OVERSIZED_CHARS = 12_000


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


async def _harness_session(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    capsys: Any,
    *,
    launch: Any,
    turns: int,
) -> tuple[SqlAlchemyConversationStore, str, list[dict[str, Any]]]:
    """Run *turns* messages through the real runner after an oversized edit of the guidance.

    *launch* is the fake Claude launcher; it registers a live terminal when it succeeds.
    The guidance changes from the old text to one whose board subsection is too long to inline.
    """
    store, session_id = await _harness_session(app, db_uri, tmp_path, monkeypatch)
    terminal = _ScriptedHarnessClient([])
    registry = SessionResourceRegistry(terminal_registry=TerminalRegistry())

    async def auto_create_claude_terminal(session_id: str, *args: Any, **kwargs: Any) -> None:
        # Stands in for the tmux launch, which a unit test cannot run.
        launch(session_id, registry, tmp_path)

    monkeypatch.setattr(
        "omnigent.runner.native.orchestration._auto_create_claude_terminal",
        auto_create_claude_terminal,
    )
    replies: list[dict[str, Any]] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://server.example.com"
    ) as server:
        runner = create_runner_app(
            process_manager=_FakeProcessManager(terminal),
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
                json={"session_instructions": _guidance(_NEW_RULE, board_chars=_OVERSIZED_CHARS)},
            )
            assert response.status_code == 200
            for _ in range(turns):
                terminal._sse_frames = [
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
                replies.append(terminal.posted_bodies[-1])
            # The failure card is posted in the background; let it land before the store is read.
            for task in list(asyncio.all_tasks()):
                if task.get_name().startswith("instructions-relaunch-failed-notice:"):
                    await task
    return store, session_id, replies


def _notices(store: SqlAlchemyConversationStore, session_id: str) -> list[dict[str, Any]]:
    return [
        item
        for item in store.list_items(session_id, limit=500).data
        if INSTRUCTIONS_RELAUNCH_FAILED_CODE in json.dumps(item.model_dump(mode="json"))
    ]


async def test_an_oversized_edit_relaunches_claude_on_the_new_text_without_a_card(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    launches: list[str] = []

    def launch(session_id: str, registry: SessionResourceRegistry, tmp: Path) -> None:
        # The relaunched Claude is live in the registry, as a real launch leaves it.
        launches.append(session_id)
        registry.terminal_registry._by_conversation[session_id] = {
            ("claude", "main"): make_test_terminal_instance("claude", "main", tmp)
        }

    store, session_id, _ = await _send_turns(
        app, db_uri, tmp_path, monkeypatch, capsys, launch=launch, turns=1
    )

    # The relaunch happened once, before the turn was sent, and forgot the old Claude session.
    assert launches == [session_id]
    conv = store.get_conversation(session_id)
    assert conv is not None
    assert conv.external_session_id is None
    assert conv.labels.get(FORK_CARRY_HISTORY_LABEL_KEY) == "1"
    # A relaunch that worked posts no card.
    assert _notices(store, session_id) == []


async def test_a_relaunch_that_fails_posts_one_plain_line_not_a_card(
    app: Any, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def launch(session_id: str, registry: SessionResourceRegistry, tmp: Path) -> None:
        # The launch leaves no terminal behind, so the relaunch cannot take.
        return None

    store, session_id, _ = await _send_turns(
        app, db_uri, tmp_path, monkeypatch, capsys, launch=launch, turns=2
    )

    notices = _notices(store, session_id)
    assert len(notices) == 1
    item = notices[0].model_dump(mode="json")
    assert "still on its old instructions" in json.dumps(item)
    assert "may not see" not in json.dumps(item)
