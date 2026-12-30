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
from collections.abc import Callable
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

#: What the agent does with the check, carried on the receipt itself: a session launched
#: before its guidance changed still has its old instructions, but reads every result.
CATCH_UP_STEPS = (
    "Before you answer a catch-up: for each connected source, read what's waiting on your "
    "owner (pull requests to review, messages asking something of them, meetings to prep). "
    "Name each source that isn't connected in one plain line, with its how_to_connect. "
    "Never close or cancel anything on a catch-up: offer each tidy-up in one line (a task "
    'that repeats another, one whose "Outcome confirmed" sub-task is done, sub-tasks still '
    'open under a closed task) and ask "Close them?". Close them only after a yes.'
)

# conversation id -> (the turn that checked, when; monotonic seconds).
_checked: dict[str, tuple[str | None, float]] = {}
_checked_lock = threading.Lock()


def _no_turn(_conversation_id: str) -> str | None:
    return None


# The server's id for a conversation's turn in progress, or None when it doesn't know it.
_current_turn: Callable[[str], str | None] = _no_turn


def set_turn_lookup(lookup: Callable[[str], str | None]) -> None:
    """Use *lookup* for a conversation's turn in progress, so a lost turn end can't
    leave a later turn without its check."""
    global _current_turn
    _current_turn = lookup


def _turn_of(conversation_id: str) -> str | None:
    try:
        return _current_turn(conversation_id)
    except Exception:
        _logger.warning("Couldn't read the turn of %s", conversation_id, exc_info=True)
        return None


def mark_checked(conversation_id: str) -> None:
    """Record that *conversation_id* has checked its sources this turn."""
    turn = _turn_of(conversation_id)
    with _checked_lock:
        _checked[conversation_id] = (turn, time.monotonic())


def _claim(conversation_id: str) -> bool:
    """Whether this is the turn's first check for *conversation_id*, recording it if so.

    A check recorded for a known turn counts only while that turn is current, so a turn
    end that never arrived doesn't cost the next turn its check. The server learns a
    native turn's id late, so a check recorded without one counts until the turn ends.
    """
    turn = _turn_of(conversation_id)
    now = time.monotonic()
    with _checked_lock:
        for stale in [cid for cid, (_, at) in _checked.items() if now - at > CHECKED_TTL_SECONDS]:
            del _checked[stale]
        recorded = _checked.get(conversation_id)
        if recorded is not None and recorded[0] in (None, turn):
            return False
        _checked[conversation_id] = (turn, now)
        return True


def turn_ended(event: SessionTurnEnd) -> None:
    """The next turn's first board read checks again."""
    with _checked_lock:
        _checked.pop(event.conversation.id, None)


def reset_for_tests() -> None:
    with _checked_lock:
        _checked.clear()
    set_turn_lookup(_no_turn)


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
        return _with_sources(result, {"checked_first": True, **receipt, "next": CATCH_UP_STEPS})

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
