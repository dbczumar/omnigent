"""One-shot verdicts for a tool call whose approval prompt was answered while its runner was gone.

Answering a held prompt records the verdict for that exact call: the session, the tool name
and identical arguments. The resumed worker asks for the same call again, and the permission
hook consumes the verdict instead of showing a second prompt. A different call never matches.

Kept in server memory. The resume runs in the same server process, so the verdict survives the
gap between the answer and the relaunch. A server restart drops it, and the call then prompts
again, which fails safe.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import cachetools

from omnigent.db.workspace_cache import WorkspaceScopedCache

HELD_APPROVAL_TTL_S = 3600.0
_MAX_HELD_APPROVALS = 4096
#: Denial reason the resumed worker reads for a refused call.
HELD_APPROVAL_DENIAL_MESSAGE = "The person declined this tool call."

#: The clock grants expire on. Tests replace it to exercise expiry.
held_approval_clock: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class HeldVerdict:
    """A recorded answer for one call.

    :param behavior: ``"allow"`` runs the call, ``"deny"`` refuses it.
    :param message: Reason the worker reads for a refusal, or ``None`` for the default.
    """

    behavior: Literal["allow", "deny"]
    message: str | None = None
    expires_at: float = 0.0


_held_approvals: WorkspaceScopedCache[tuple[str, str, str], HeldVerdict] = WorkspaceScopedCache(
    lambda: cachetools.LRUCache(maxsize=_MAX_HELD_APPROVALS)
)


def _call_key(session_id: str, tool_name: str, tool_input: Any) -> tuple[str, str, str]:
    """Identify one call by session, tool and its canonical JSON arguments.

    :param session_id: Session the call belongs to, e.g. ``"conv_abc123"``.
    :param tool_name: Gated tool, e.g. ``"Bash"``.
    :param tool_input: The call's arguments, e.g. ``{"command": "touch a"}``. Anything that
        is not an object counts as no arguments.
    """
    arguments = tool_input if isinstance(tool_input, dict) else {}
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return (session_id, tool_name, canonical)


def record_held_approval(
    session_id: str,
    tool_name: str,
    tool_input: Any,
    behavior: Literal["allow", "deny"],
    *,
    message: str | None = None,
) -> None:
    """Remember the verdict for the next identical call in *session_id*, for one hour.

    :param session_id: Session whose held prompt was answered, e.g. ``"conv_abc123"``.
    :param tool_name: Tool of the answered prompt, e.g. ``"Bash"``.
    :param tool_input: Arguments of the answered prompt.
    :param behavior: ``"allow"`` for an approval, ``"deny"`` for a refusal.
    :param message: Reason the person gave for a refusal, if any.
    """
    _held_approvals[_call_key(session_id, tool_name, tool_input)] = HeldVerdict(
        behavior=behavior,
        message=message,
        expires_at=held_approval_clock() + HELD_APPROVAL_TTL_S,
    )


def consume_held_approval(session_id: str, tool_name: str, tool_input: Any) -> HeldVerdict | None:
    """Take the verdict recorded for this exact call, if it is still live.

    Single use: a match is removed, so a repeat of the call prompts again.

    :returns: The live verdict, or ``None`` when none matches.
    """
    key = _call_key(session_id, tool_name, tool_input)
    held = _held_approvals.pop(key, None)
    if held is None or held.expires_at <= held_approval_clock():
        return None
    return held


def discard_held_approval(session_id: str, tool_name: str, tool_input: Any) -> None:
    """Drop the verdict for this call without using it, e.g. when its resume never happened."""
    _held_approvals.pop(_call_key(session_id, tool_name, tool_input), None)


def reset_held_approvals_for_tests() -> None:
    """Drop every recorded verdict. For test isolation only."""
    _held_approvals.clear()


__all__ = [
    "HELD_APPROVAL_DENIAL_MESSAGE",
    "HELD_APPROVAL_TTL_S",
    "HeldVerdict",
    "consume_held_approval",
    "discard_held_approval",
    "held_approval_clock",
    "record_held_approval",
    "reset_held_approvals_for_tests",
]
