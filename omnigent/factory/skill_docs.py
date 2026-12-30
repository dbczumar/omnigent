"""Beta-store names for Omni Agent skills.

Only ``omnigent.factory`` may import the beta package, and only lazily, so the
server loads it on the first skill read or write rather than at startup.
"""

from __future__ import annotations


def skill_max_bytes() -> int:
    """The most a stored skill or pending skill save may hold, in bytes."""
    from omnigent.factory.beta.kinds import AGENT_SKILL_MAX_BYTES

    return AGENT_SKILL_MAX_BYTES


def page_max() -> int:
    """The most documents the beta store returns in one listing page."""
    from omnigent.factory.beta.store import PAGE_MAX

    return PAGE_MAX


def is_store_error(error: BaseException) -> bool:
    """Whether the beta store refused the write, as opposed to an oversized value."""
    from omnigent.factory.beta.store import BetaStoreError

    return isinstance(error, BetaStoreError)


def is_revision_conflict(error: BaseException) -> bool:
    """Whether the write lost a race with another writer of the same document."""
    from omnigent.factory.beta.store import BetaRevisionConflictError

    return isinstance(error, BetaRevisionConflictError)
