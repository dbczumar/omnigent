"""What an agent's entry shows beyond its name: its Managers and its recent activity.

The Agents list, the agent pickers and ``agent_list`` all show these, for agents the
caller already may see; nothing here widens who sees an agent.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from omnigent.factory.agent_activity import agent_activity
from omnigent.server.auth import LEVEL_MANAGE

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.server.omni_agents import OmniAgent

_logger = logging.getLogger(__name__)

#: Most Managers an entry names; past it the entry says there are more.
ENTRY_MANAGERS_MAX = 20
_GRANTS_PAGE = 100
_GRANT_PAGES_MAX = 5


def entry_managers(factory: FactoryRuntime | None, agent: OmniAgent) -> list[str]:
    """Who holds Manager on *agent* through its shares, first granted first, capped."""
    if factory is None or agent.builtin is not None:
        return []
    managers: list[str] = []
    after = None
    try:
        for _ in range(_GRANT_PAGES_MAX):
            page = factory.project_grants(agent.project, after=after, limit=_GRANTS_PAGE)
            managers.extend(grant.user_id for grant in page.items if grant.level == LEVEL_MANAGE)
            if len(managers) >= ENTRY_MANAGERS_MAX or page.next_cursor in (None, after):
                break
            after = page.next_cursor
    except Exception:
        # An entry's detail never hides the agent itself.
        _logger.warning("Couldn't read the Managers of %s", agent.id, exc_info=True)
    return managers[:ENTRY_MANAGERS_MAX]


def entry_details(
    factory: FactoryRuntime | None, agents: Iterable[OmniAgent], *, now: float | None = None
) -> dict[str, dict[str, Any]]:
    """Each agent's ``managers`` and ``activity`` (see :func:`agent_activity`), by id."""
    return {
        agent.id: {
            "managers": entry_managers(factory, agent),
            "activity": agent_activity(factory, agent.project, now=now),
        }
        for agent in agents
    }
