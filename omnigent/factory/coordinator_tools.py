"""An Omni Agent board's coordinator calls only coordination tools.

The coordinator is the router role's one long-lived session (see
:func:`omnigent.factory.instructions` ``coordinator``). Assigning a ticket starts a
worker for it, so the coordinator files, assigns and follows up on tickets and
messages sessions, and never edits files, runs a shell or browses itself. Its
guidance says so; this session policy makes it hold on every harness with a
policy hook. A ticket's worker, even one started from the router role, is a
separate session and keeps its tools.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.exc import IntegrityError

_logger = logging.getLogger(__name__)

COORDINATOR_TOOLS_POLICY_NAME = "coordinator_tools"
COORDINATOR_TOOLS_HANDLER = "omnigent.policies.builtins.tool_allowlist.allow_only_tools"
COORDINATOR_TOOLS_PARAMS: dict[str, Any] = {
    "groups": ["agent", "sessions", "workflow"],
    "tools": [
        # The board: tickets, roles, the project's files and memory. Matched with
        # and without a harness's MCP prefix.
        "*omnigent_factory__*",
        "memory_*",
        "sys_session_*",
        "sys_read_inbox",
        "sys_user_inbox_*",
        "sys_reminder_set",
        "sys_timer_*",
        "sys_watch_*",
        "sys_list_models",
        "sys_advise_models",
        # Its guidance has it attach what it makes for someone to the task.
        "sys_files_upload",
    ],
    "deny_reason": (
        "This agent's coordinator assigns work and doesn't do it: file or assign a "
        "ticket, and its worker does the work."
    ),
}


def coordinator_tools_policy_id(session_id: str) -> str:
    """The policy's id in *session_id*, so each start finds the one it made."""
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"omnigent:{COORDINATOR_TOOLS_POLICY_NAME}:{session_id}"
    ).hex


def ensure_coordinator_tools(policy_store: Any, session_id: str) -> bool:
    """Give the coordinator session *session_id* its tool allowlist, once.

    :returns: Whether the policy is in place.
    """
    from omnigent.runtime.policies.builder import invalidate_session_policy_specs_cache

    if policy_store is None:
        return False
    policy_id = coordinator_tools_policy_id(session_id)
    existing = policy_store.get(policy_id, session_id)
    if existing is not None:
        if existing.enabled:
            return True
        # Turned off by hand: leave it, as for any other session policy.
        return False
    try:
        policy_store.create(
            policy_id=policy_id,
            session_id=session_id,
            name=COORDINATOR_TOOLS_POLICY_NAME,
            type="python",
            handler=COORDINATOR_TOOLS_HANDLER,
            factory_params=COORDINATOR_TOOLS_PARAMS,
            enabled=True,
        )
    except IntegrityError:
        # Another start made it first, or the name holds a policy someone else set.
        return policy_store.get(policy_id, session_id) is not None
    invalidate_session_policy_specs_cache(session_id)
    return True


def release_coordinator_tools(policy_store: Any, session_id: str) -> None:
    """Take the allowlist off *session_id*, which no longer coordinates its board."""
    from omnigent.runtime.policies.builder import invalidate_session_policy_specs_cache

    if policy_store is None:
        return
    if policy_store.delete(coordinator_tools_policy_id(session_id), session_id):
        invalidate_session_policy_specs_cache(session_id)
