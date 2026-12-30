"""Agent ids of the server's own writers that aren't a board's stall scanner.

They live here, apart from their writers, so the ticket views can tell an automatic entry
from its owner's own without importing the writer.
"""

import uuid

#: Moves a task when its sub-tasks finish or reopen, and posts its progress brief.
TASK_PROGRESS_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:task-progress").hex
#: Files and edits an agent's spend-limit notices: system items for its owner and Managers.
BUDGET_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:budget").hex
