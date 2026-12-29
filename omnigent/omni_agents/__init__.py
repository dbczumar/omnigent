"""What makes a session an Omni Agent's: its guidance, its board and its task tool.

An Omni Agent is backed by a hidden Factory project whose ``config`` carries an
``omni_agent`` block. A session filed into that project is one of the agent's
sessions: it runs whatever native harness the project launches (Claude Code by
default), and the agent shows up only in what the session is launched with:

- :mod:`.guidance` adds the agent's fixed front-desk guidance ahead of Factory's
  notice and mandate, for sessions that aren't a Factory role;
- :mod:`.tools` adds ``omni_task_record``, which records a task on the agent's
  board in one call, next to Factory's own board tools;
- :mod:`.activation` turns Factory on for the agent's project, so the two above,
  the mandate and the board tools reach its sessions.
"""

from __future__ import annotations

from typing import Any

#: The project ``config`` key that marks a project as an Omni Agent's.
OMNI_AGENT_CONFIG_KEY = "omni_agent"


def agent_block(config: Any) -> dict[str, Any] | None:
    """The project config's ``omni_agent`` block, or ``None`` for an ordinary project."""
    if not isinstance(config, dict):
        return None
    block = config.get(OMNI_AGENT_CONFIG_KEY)
    return block if isinstance(block, dict) else None
