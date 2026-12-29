"""Where an Omni Agent keeps what each person tells it.

Each person's facts and preferences for an agent live in that person's own long-term
memory under ``/agents/<agent>/``, which other people's sessions never load. The
rules that route every write are in :mod:`omnigent.factory.beta.agent_memory`.
"""

from __future__ import annotations

#: Where an agent's per-person memory lives in each person's long-term memory.
PERSONAL_ROOT = "/agents"
#: The fixed entry for how a person likes the agent to work with them.
PREFERENCES_LEAF = "preferences"
#: The fenced block that shows a pending save's two choices in the chat.
MEMORY_SAVE_FENCE = "omni-memory-save"


def personal_root(agent_id: str) -> str:
    return f"{PERSONAL_ROOT}/{agent_id}"


def preferences_path(agent_id: str) -> str:
    """The one entry a person's preferences for *agent_id* live in."""
    return f"{personal_root(agent_id)}/{PREFERENCES_LEAF}"


#: About how long a person's preferences for one agent should stay. The agent keeps
#: them tidy against it, as it does the mandate; a longer entry still saves.
PREFERENCES_TARGET_TOKENS = 500
#: The agent setting that records the owner reviewed the mandate once it was shared.
SHARE_REVIEWED_FLAG = "share_reviewed"
