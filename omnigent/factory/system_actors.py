"""Agent ids of the server's own writers that aren't a board's stall scanner.

They live here, apart from their writers, so the ticket views can tell an automatic entry
from its owner's own without importing the writer.
"""

import uuid

#: Moves a task when its sub-tasks finish or reopen, and posts its progress brief.
TASK_PROGRESS_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:task-progress").hex
#: Files and edits an agent's spend-limit notices: system items for its owner and Managers.
BUDGET_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:budget").hex
#: Ends a ticket's wait once what it waited on happened, such as a deploy going live.
WAIT_ACTOR_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:factory-waits").hex
#: Restarts a board's roles and workers that stopped, and flags the ones it can't.
FAILURE_WATCH_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:failure-watch").hex
#: Asks on a task which repo its new worker should work in, and notes a stale clone.
WORKER_REPO_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:worker-repo").hex
#: Moves a standing job's task out of its first stage as the server starts its worker.
TASK_START_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:task-start").hex
#: Files, flags and closes the failure watch's tasks about an agent's own chat or standing job.
WATCH_FLAG_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:watch-flag").hex
#: Every writer above. Their entries carry the owner's user id, so views mark them as
#: automatic instead of crediting the owner.
SYSTEM_WRITER_AGENT_IDS = frozenset(
    {
        TASK_PROGRESS_AGENT_ID,
        BUDGET_AGENT_ID,
        WAIT_ACTOR_ID,
        FAILURE_WATCH_AGENT_ID,
        WORKER_REPO_AGENT_ID,
        TASK_START_AGENT_ID,
        WATCH_FLAG_AGENT_ID,
    }
)
