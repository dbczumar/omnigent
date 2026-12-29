"""The owner's work sources, carried on the first board read of each turn in their own chat.

Asked to catch up, an agent reads its board, and guidance alone didn't make it check the
owner's pull requests, chat and calendar first. So in the owner's own chat with their
agent, the first ``ticket_list`` or ``project_board_read`` of a turn also returns the
sources check, as if the agent had called ``omni_sources_check`` itself. A check that
fails or runs slow comes back marked unavailable; the board read always succeeds.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import TYPE_CHECKING, Any, Protocol

from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents.guidance import SOURCES_TOOL_NAME
from omnigent.omni_agents.scope import agent_project_id, is_team_session

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime, SessionTurnEnd

_logger = logging.getLogger(__name__)

#: The board reads a catch-up starts with.
BOARD_READ_TOOLS = frozenset({"ticket_list", "project_board_read"})
#: Where the check goes in a board read's JSON result.
SOURCES_RESULT_KEY = "owner_sources"
#: How long a board read waits for the check before marking it unavailable.
SOURCES_CHECK_TIMEOUT_SECONDS = 8.0
#: A turn whose end never arrives still gets a fresh check after this long.
CHECKED_TTL_SECONDS = 15 * 60

# conversation id -> when its sources were last checked this turn (monotonic seconds).
_checked: dict[str, float] = {}
_checked_lock = threading.Lock()


def mark_checked(conversation_id: str) -> None:
    """Record that *conversation_id* has checked its sources this turn."""
    with _checked_lock:
        _checked[conversation_id] = time.monotonic()


def _claim(conversation_id: str) -> bool:
    """Whether this is the turn's first check for *conversation_id*, recording it if so."""
    now = time.monotonic()
    with _checked_lock:
        for stale in [cid for cid, at in _checked.items() if now - at > CHECKED_TTL_SECONDS]:
            del _checked[stale]
        if conversation_id in _checked:
            return False
        _checked[conversation_id] = now
        return True


def turn_ended(event: SessionTurnEnd) -> None:
    """The next turn's first board read checks again."""
    with _checked_lock:
        _checked.pop(event.conversation.id, None)


def reset_for_tests() -> None:
    with _checked_lock:
        _checked.clear()


class OwnerSources(Protocol):
    async def sources_project(
        self, conversation: Conversation, actor: dict[str, str] | None, request: Request
    ) -> Project | str: ...

    async def read_sources(self, project: Project, request: Request) -> dict[str, Any]: ...


class BoardSourcesHook:
    """A Factory tool result hook that adds the owner's sources to a turn's first board read."""

    def __init__(
        self,
        factory: FactoryRuntime,
        sources: OwnerSources,
        *,
        timeout_s: float = SOURCES_CHECK_TIMEOUT_SECONDS,
    ) -> None:
        self._factory = factory
        self._sources = sources
        self._timeout_s = timeout_s

    async def __call__(
        self,
        conversation: Conversation,
        name: str,
        actor: dict[str, str] | None,
        request: Request | None,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        if name not in BOARD_READ_TOOLS or request is None or result.get("isError"):
            return result
        if not await to_thread_joined(self._owners_own_chat, conversation):
            return result
        try:
            # Untimed: the board read just made the same reads.
            project = await self._sources.sources_project(conversation, actor, request)
        except Exception:
            _logger.exception("Couldn't tell whether %s speaks for the owner", conversation.id)
            return result
        if isinstance(project, str):
            # Not the owner's turn (an Editor's message, say): their accounts stay theirs.
            return result
        if not _claim(conversation.id):
            return result
        try:
            receipt = await asyncio.wait_for(
                self._sources.read_sources(project, request), self._timeout_s
            )
        except TimeoutError:
            _logger.warning("Omni's sources check timed out for %s", conversation.id)
            receipt = _unavailable("The check took too long")
        except Exception:
            _logger.exception("Omni's sources check failed for %s", conversation.id)
            receipt = _unavailable("The check failed")
        return _with_sources(result, {"checked_first": True, **receipt})

    def _owners_own_chat(self, conversation: Conversation) -> bool:
        """A person's chat with an agent (not a helper or role session); fails closed."""
        try:
            if conversation.root_conversation_id not in (None, conversation.id):
                return False
            if agent_project_id(self._factory, conversation) is None:
                return False
            return not is_team_session(self._factory, conversation)
        except Exception:
            _logger.warning("Couldn't tell whose chat %s is", conversation.id, exc_info=True)
            return False


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "summary": f"{reason}; call {SOURCES_TOOL_NAME} to try again.",
        "sources": [],
    }


def _with_sources(result: dict[str, Any], receipt: dict[str, Any]) -> dict[str, Any]:
    """*result* with the check in its output, as a key of a JSON object or appended text."""
    inner = result.get("result")
    if not isinstance(inner, dict):
        return result
    output = inner.get("output")
    if not isinstance(output, str):
        return result
    try:
        parsed = json.loads(output)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        combined = json.dumps({SOURCES_RESULT_KEY: receipt, **parsed}, ensure_ascii=False)
    else:
        combined = f"{output}\n\n{SOURCES_RESULT_KEY}: {json.dumps(receipt, ensure_ascii=False)}"
    return {**result, "result": {**inner, "output": combined}}
