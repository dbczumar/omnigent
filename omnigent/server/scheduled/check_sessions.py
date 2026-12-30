"""The continued sessions a watched source's automation checks in, and whose they are.

A turn in one of these sessions is the automation's check, so its start and end change the
automation's ``checking`` state and push to the owner. Process-local: a replica knows the
sessions it has dispatched a check into, and other replicas converge on the client's fallback
poll. Kept in memory so each session status edge costs a dict lookup, not a store read.
"""

from __future__ import annotations

from cachetools import FIFOCache

from omnigent.db.workspace_cache import WorkspaceScopedCache

# Bounded so a long-lived server with many automations cannot grow this without limit; the
# oldest entries go first, and a session dropped here only loses its push, not its state.
_MAX_TRACKED_SESSIONS = 10_000
# Scoped by workspace, since a session id can repeat across workspaces.
_owners: WorkspaceScopedCache[str, str | None] = WorkspaceScopedCache(
    lambda: FIFOCache(maxsize=_MAX_TRACKED_SESSIONS)
)


def note_check_session(session_id: str, owner: str | None) -> None:
    """Remember that *session_id* is a watched source's check, owned by *owner*."""
    # Re-noting moves the session to the newest end, so it is evicted last.
    _owners.pop(session_id, None)
    _owners[session_id] = owner


def is_check_session(session_id: str) -> bool:
    """Whether *session_id* is a watched source's check session on this replica."""
    return session_id in _owners


def check_session_owner(session_id: str) -> str | None:
    """The owner of a check session, or ``None`` for an ownerless or unknown one."""
    return _owners.get(session_id)
