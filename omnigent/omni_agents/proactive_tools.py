"""MCP tool provider exposing Pillar 1 ``sys_*`` proactive tools to Omni Agent sessions.

Adapts :class:`~omnigent.omni_agents.proactive.tools.ProactiveToolDispatcher` to
:class:`~omnigent.factory.runtime.FactoryToolProvider` so live Omni Agent chats and
scheduled sweeps automatically receive the 7 proactive tools without requiring per-spec
``tool_groups.proactive`` opt-in.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from omnigent.entities import Conversation
from omnigent.errors import OmnigentError
from omnigent.factory.notifications import tool_turn
from omnigent.omni_agents.proactive.category_discovery import CategoryDiscoveryEngine
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager
from omnigent.omni_agents.proactive.notices import SystemNoticeSink
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.omni_agents.proactive.tools import (
    PROACTIVE_TOOL_SCHEMAS,
    TOOL_CATEGORY_DISCOVER,
    TOOL_CATEGORY_LIST,
    TOOL_CATEGORY_RESOLVE,
    TOOL_LIVE_WATCH_LIST,
    TOOL_LIVE_WATCH_RESOLVE,
    TOOL_LIVE_WATCH_START,
    TOOL_REPORT_OUTCOME,
    ProactiveToolDispatcher,
)
from omnigent.server.auth import LEVEL_EDIT

__all__ = [
    "PROACTIVE_READ_TOOL_NAMES",
    "PROACTIVE_WRITE_TOOL_NAMES",
    "OmniProactiveTools",
]

PROACTIVE_READ_TOOL_NAMES: frozenset[str] = frozenset({TOOL_LIVE_WATCH_LIST, TOOL_CATEGORY_LIST})
PROACTIVE_WRITE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        TOOL_REPORT_OUTCOME,
        TOOL_LIVE_WATCH_START,
        TOOL_LIVE_WATCH_RESOLVE,
        TOOL_CATEGORY_DISCOVER,
        TOOL_CATEGORY_RESOLVE,
    }
)

_NO_AGENT = "This session does not belong to an Omni Agent."


class ProactiveSessionContexts(Protocol):
    """Minimal session-context interface shared with :class:`_FactoryAgentSessions`."""

    def agent(self, conversation: Conversation) -> tuple[str, bool, str | None] | None: ...


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {"result": {"output": json.dumps(payload, default=str)}, "isError": False}


def _err(message: str) -> dict[str, Any]:
    return {"result": {"output": message}, "isError": True}


class OmniProactiveTools:
    """``FactoryToolProvider`` exposing the 7 Pillar 1 ``sys_*`` proactive tools."""

    def __init__(
        self,
        *,
        store: ProactiveStore,
        discovery_engine: CategoryDiscoveryEngine,
        notice_sink: SystemNoticeSink,
        watch_manager: LiveWatchManager,
        active_goal_titles: Callable[[str], Sequence[str]] | None = None,
        session_owner: Callable[[Conversation], str | None] | None = None,
        sessions: ProactiveSessionContexts | None = None,
    ) -> None:
        self._store = store
        self._discovery = discovery_engine
        self._sink = notice_sink
        self._watches = watch_manager
        self._active_goal_titles = active_goal_titles
        self._session_owner = session_owner
        self._sessions = sessions
        self._schemas = [
            {
                "name": schema["function"]["name"],
                "description": schema["function"]["description"],
                "inputSchema": schema["function"]["parameters"],
            }
            for schema in PROACTIVE_TOOL_SCHEMAS
        ]
        self._names = frozenset(tool["name"] for tool in self._schemas)

    def applies(self, conversation: Conversation) -> bool:
        """Advertise proactive tools only in sessions belonging to an active Omni Agent."""
        if self._sessions is not None:
            return self._sessions.agent(conversation) is not None
        return bool(conversation.project_id)

    def tools(self) -> list[dict[str, Any]]:
        """Return MCP ``tools/list`` schemas for the 7 ``sys_*`` proactive tools."""
        return list(self._schemas)

    async def call(
        self,
        conversation: Conversation,
        name: str,
        arguments: dict[str, Any],
        actor: dict[str, str] | None = None,
        *,
        request: Any = None,
    ) -> dict[str, Any]:
        """Dispatch a ``sys_*`` proactive tool call scoped to *conversation*'s Omni Agent."""
        del request
        if name not in self._names:
            return _err(f"Unknown Omni proactive tool {name!r}")
        if not conversation.project_id:
            return _err(_NO_AGENT)
        try:
            agent_id, caller_user_id = await asyncio.to_thread(
                self._resolve_context, conversation, name, actor
            )
            dispatcher = ProactiveToolDispatcher(
                store=self._store,
                discovery_engine=self._discovery,
                notice_sink=self._sink,
                watch_manager=self._watches,
                owner_user_id=caller_user_id,
                active_goal_titles=self._active_goal_titles,
            )
            result = await dispatcher.dispatch_async(
                name, arguments or {}, caller_agent_id=agent_id
            )
            if "error" in result:
                return {"result": {"output": json.dumps(result, default=str)}, "isError": True}
            return _ok(result)
        except (OmnigentError, ValueError) as exc:
            return _err(str(exc))

    def _resolve_context(
        self,
        conversation: Conversation,
        name: str,
        actor: dict[str, str] | None,
    ) -> tuple[str, str | None]:
        agent_id: str | None = None
        is_role_side_chat = False
        if self._sessions is not None:
            resolved = self._sessions.agent(conversation)
            if resolved is None:
                raise ValueError(_NO_AGENT)
            agent_id, is_role_side_chat, _ = resolved
        else:
            agent_id = conversation.project_id
        if not agent_id:
            raise ValueError(_NO_AGENT)

        caller_user_id: str | None = None
        if self._session_owner is not None:
            caller_user_id = self._session_owner(conversation)
        if caller_user_id is None and actor is not None:
            caller_user_id = actor.get("user_id")

        if name in PROACTIVE_WRITE_TOOL_NAMES:
            if is_role_side_chat:
                raise ValueError("A role's side chat cannot mutate proactive watches or outcomes.")
            turn = tool_turn(caller_user_id, actor)
            if turn.level_cap is not None and turn.level_cap < LEVEL_EDIT:
                raise ValueError(
                    "This session's authority cap does not allow mutating proactive state."
                )
        return agent_id, caller_user_id
