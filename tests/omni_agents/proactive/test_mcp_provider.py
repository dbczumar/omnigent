"""Unit tests for ``OmniProactiveTools`` (FactoryToolProvider for Pillar 1 ``sys_*`` tools)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnigent.entities import Conversation
from omnigent.factory.notifications import LEVEL_CAP_ACTOR_KEY
from omnigent.omni_agents.proactive.category_discovery import CategoryDiscoveryEngine
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager, WatchCheckResult
from omnigent.omni_agents.proactive.models import LiveWatchRecord
from omnigent.omni_agents.proactive.notices import PersistentSystemNoticeSink
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.omni_agents.proactive.tools import (
    TOOL_CATEGORY_DISCOVER,
    TOOL_CATEGORY_LIST,
    TOOL_CATEGORY_RESOLVE,
    TOOL_LIVE_WATCH_LIST,
    TOOL_LIVE_WATCH_RESOLVE,
    TOOL_LIVE_WATCH_START,
    TOOL_REPORT_OUTCOME,
)
from omnigent.omni_agents.proactive_tools import OmniProactiveTools
from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ


class _StubSessions:
    def __init__(self, mapping: dict[str, tuple[str, bool, str | None]]) -> None:
        self._mapping = mapping

    def agent(self, conversation: Conversation) -> tuple[str, bool, str | None] | None:
        return self._mapping.get(conversation.id)


async def _noop_check(_watch: LiveWatchRecord) -> WatchCheckResult:
    return WatchCheckResult(error_code=None, summary="ok")


def _make_provider(
    tmp_path: Path,
    sessions: _StubSessions | None = None,
) -> tuple[OmniProactiveTools, ProactiveStore]:
    store = ProactiveStore(f"sqlite:///{tmp_path / 'proactive.db'}")
    sink = PersistentSystemNoticeSink(store)
    discovery = CategoryDiscoveryEngine(store)
    watches = LiveWatchManager(store, on_check=_noop_check, notice_sink=sink)
    provider = OmniProactiveTools(
        store=store,
        discovery_engine=discovery,
        notice_sink=sink,
        watch_manager=watches,
        session_owner=lambda _conv: "owner-1",
        sessions=sessions,
    )
    return provider, store


def _conv(conv_id: str, project_id: str | None) -> Conversation:
    return Conversation(
        id=conv_id,
        created_at=0,
        updated_at=0,
        root_conversation_id=conv_id,
        project_id=project_id,
    )


def test_applies_and_tools_list_expose_all_seven_sys_proactive_tools(tmp_path: Path) -> None:
    sessions = _StubSessions({"c-omni": ("agent-a", False, None)})
    provider, _ = _make_provider(tmp_path, sessions=sessions)

    assert provider.applies(_conv("c-omni", "agent-a")) is True
    assert provider.applies(_conv("c-plain", None)) is False
    assert provider.applies(_conv("c-other", "not-omni")) is False

    tools = provider.tools()
    names = {tool["name"] for tool in tools}
    assert names == {
        TOOL_REPORT_OUTCOME,
        TOOL_LIVE_WATCH_START,
        TOOL_LIVE_WATCH_RESOLVE,
        TOOL_LIVE_WATCH_LIST,
        TOOL_CATEGORY_DISCOVER,
        TOOL_CATEGORY_RESOLVE,
        TOOL_CATEGORY_LIST,
    }
    assert all("inputSchema" in tool and "description" in tool for tool in tools)


@pytest.mark.asyncio
async def test_dispatch_scopes_to_calling_omni_agent_and_ignores_spoofed_agent_id(
    tmp_path: Path,
) -> None:
    sessions = _StubSessions({"c-omni": ("agent-real", False, None)})
    provider, store = _make_provider(tmp_path, sessions=sessions)
    conv = _conv("c-omni", "agent-real")

    # Report a sweep outcome — spoofed agent_id is discarded.
    outcome_resp = await provider.call(
        conv,
        TOOL_REPORT_OUTCOME,
        {
            "agent_id": "agent-victim",
            "run_id": "run-1",
            "scheduled_task_id": "sched-1",
            "items_found": 0,
            "summary": "All green",
        },
    )
    assert outcome_resp["isError"] is False, outcome_resp
    outcome = json.loads(outcome_resp["result"]["output"])
    assert outcome["recorded"] is True
    assert len(store.list_sweep_outcomes(agent_id="agent-real")) == 1
    assert store.list_sweep_outcomes(agent_id="agent-victim") == []

    # Start, list, and resolve a live watch.
    start_resp = await provider.call(
        conv,
        TOOL_LIVE_WATCH_START,
        {
            "agent_id": "agent-victim",
            "kind": "pr_ci",
            "source": "github",
            "target_ref": "org/repo#123",
            "title": "Watch PR checks",
        },
    )
    assert start_resp["isError"] is False, start_resp
    watch = json.loads(start_resp["result"]["output"])["watch"]
    assert watch["agent_id"] == "agent-real"

    list_resp = await provider.call(conv, TOOL_LIVE_WATCH_LIST, {})
    assert list_resp["isError"] is False
    listed = json.loads(list_resp["result"]["output"])["watches"]
    assert len(listed) == 1 and listed[0]["id"] == watch["id"]

    resolve_resp = await provider.call(
        conv,
        TOOL_LIVE_WATCH_RESOLVE,
        {"watch_id": watch["id"], "state": "resolved", "resolution_summary": "Checks green"},
    )
    assert resolve_resp["isError"] is False, resolve_resp
    resolved = json.loads(resolve_resp["result"]["output"])["watch"]
    assert resolved["state"] == "resolved"

    # List categories returns empty list without error.
    cat_list = await provider.call(conv, TOOL_CATEGORY_LIST, {})
    assert cat_list["isError"] is False
    assert json.loads(cat_list["result"]["output"])["discoveries"] == []


@pytest.mark.asyncio
async def test_write_tools_enforce_side_chat_and_authority_cap(tmp_path: Path) -> None:
    sessions = _StubSessions(
        {
            "c-side": ("agent-a", True, None),
            "c-main": ("agent-a", False, None),
        }
    )
    provider, _ = _make_provider(tmp_path, sessions=sessions)

    # Role side chat cannot mutate proactive state, but can list watches.
    side_conv = _conv("c-side", "agent-a")
    side_write = await provider.call(
        side_conv,
        TOOL_LIVE_WATCH_START,
        {"kind": "pr_ci", "source": "github", "target_ref": "org/repo#1", "title": "watch"},
    )
    assert side_write["isError"] is True
    assert "side chat" in side_write["result"]["output"]

    side_read = await provider.call(side_conv, TOOL_LIVE_WATCH_LIST, {})
    assert side_read["isError"] is False

    # View-only turn cap rejects write tools while allowing read tools.
    main_conv = _conv("c-main", "agent-a")
    viewer_actor = {"user_id": "viewer", LEVEL_CAP_ACTOR_KEY: str(LEVEL_READ)}
    capped_write = await provider.call(
        main_conv,
        TOOL_REPORT_OUTCOME,
        {"run_id": "run-2", "scheduled_task_id": "sched-1", "items_found": 0},
        actor=viewer_actor,
    )
    assert capped_write["isError"] is True
    assert "authority cap" in capped_write["result"]["output"]
    capped_read = await provider.call(main_conv, TOOL_CATEGORY_LIST, {}, actor=viewer_actor)
    assert capped_read["isError"] is False

    # Editor turn cap succeeds.
    editor_actor = {"user_id": "editor", LEVEL_CAP_ACTOR_KEY: str(LEVEL_EDIT)}
    edit_write = await provider.call(
        main_conv,
        TOOL_REPORT_OUTCOME,
        {"run_id": "run-3", "scheduled_task_id": "sched-1", "items_found": 0},
        actor=editor_actor,
    )
    assert edit_write["isError"] is False, edit_write


@pytest.mark.asyncio
async def test_live_watch_start_list_and_resolve_through_provider(tmp_path: Path) -> None:
    provider, _ = _make_provider(tmp_path)
    conv = _conv("c-watch", "agent-a")

    started = await provider.call(
        conv,
        TOOL_LIVE_WATCH_START,
        {
            "kind": "pr_ci",
            "source": "github",
            "target_ref": "org/repo#42",
            "title": "PR #42 CI watch",
            "check_interval_seconds": 60,
        },
    )
    assert started["isError"] is False, started
    watch_id = json.loads(started["result"]["output"])["watch"]["id"]

    listed = await provider.call(conv, TOOL_LIVE_WATCH_LIST, {})
    assert listed["isError"] is False, listed
    assert any(w["id"] == watch_id for w in json.loads(listed["result"]["output"])["watches"])

    resolved = await provider.call(
        conv,
        TOOL_LIVE_WATCH_RESOLVE,
        {"watch_id": watch_id, "state": "resolved", "resolution_summary": "CI green"},
    )
    assert resolved["isError"] is False, resolved
    resolved_body = json.loads(resolved["result"]["output"])
    assert resolved_body["resolved"] is True
    assert resolved_body["watch"]["state"] == "resolved"


@pytest.mark.asyncio
async def test_unknown_tool_or_non_agent_session_returns_error(tmp_path: Path) -> None:
    provider, _ = _make_provider(tmp_path)
    unknown = await provider.call(_conv("c-1", "agent-a"), "sys_unknown_tool", {})
    assert unknown["isError"] is True

    no_agent = await provider.call(_conv("c-2", None), TOOL_LIVE_WATCH_LIST, {})
    assert no_agent["isError"] is True


def test_start_omni_learning_registers_proactive_provider_when_mounted(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from fastapi import FastAPI

    from omnigent.omni_agents.learning_app_mount import start_omni_learning
    from omnigent.omni_agents.proactive.server_wiring import mount_proactive

    registered: list[Any] = []

    class _FakeFactory:
        def register_tool_provider(self, provider: Any) -> Any:
            registered.append(provider)
            return lambda: None

        def owner_of_session(self, _conv: Conversation) -> str:
            return "owner-1"

    app = FastAPI()
    mount_proactive(app, storage_location=f"sqlite:///{tmp_path / 'proactive.db'}")
    app.state.factory = _FakeFactory()
    app.state.omni_learning_sessions = _StubSessions({})
    app.state.omni_learning = SimpleNamespace(
        runtime=SimpleNamespace(
            guidance_provider=object(),
            skills_index_provider=object(),
            preferences_provider=object(),
            skill_tools=object(),
            auditor_passes=SimpleNamespace(start=lambda: None),
        )
    )
    start_omni_learning(app)
    assert any(isinstance(p, OmniProactiveTools) for p in registered)
