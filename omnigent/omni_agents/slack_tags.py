"""Tasks people give an Omni Agent by tagging it in Slack.

The Slack bot calls these as the tagger, signed in as their own Omnigent user, so the
server decides on every request whether that person may give the agent work: an
Editor of a shared agent, or the owner; the built-in Omni answers its owner only. A
tag is recorded the way the person's own chat with the agent records a task, so the
same workers, failure watch and Tasks views pick it up. Afterwards the bot reads only
the task's open question and its final result, never its board or other tasks.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from omnigent.entities import Conversation
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory import global_tasks, tickets
from omnigent.factory.access import project_access
from omnigent.factory.runtime import FactoryRuntime
from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents.guidance import TASK_TOOL_NAME
from omnigent.server.auth import LEVEL_EDIT
from omnigent.server.omni_agents import (
    OMNI_BUILTIN,
    OmniAgent,
    OmniAgentService,
    OmniAgentThreads,
    agent_block,
    shared_agent,
    shared_agent_projects,
)

_logger = logging.getLogger(__name__)

#: The Slack thread a task came from, as its permalink.
SLACK_THREAD_LABEL = "omni-slack-thread"
#: Marks a task as requested through Slack, so the Tasks views can say so.
VIA_SLACK_LABEL = "omni-via-slack"

NOT_SHARED = "I'm not shared with you. Ask a Manager for access."
NO_THREAD = (
    "I can't take tasks from you in Slack until you've opened your chat with me in the app."
)
#: The longest title taken from a tag; the rest goes in the details.
TITLE_MAX_CHARS = 120
#: The longest tag taken, so its text and thread link fit in a task's details.
TAG_MAX_CHARS = 2400
#: The longest thread permalink kept, the longest a label value holds.
THREAD_URL_MAX_CHARS = 256


def chief_of_staff(owner: str) -> str:
    """The reply to anyone but its owner who tags someone's built-in Omni."""
    return f"This is {owner}'s chief of staff."


def tag_title(text: str) -> str:
    """The task's title: the tag's first line, cut at a word near :data:`TITLE_MAX_CHARS`."""
    first = " ".join(text.strip().splitlines()[0].split()) if text.strip() else ""
    if len(first) <= TITLE_MAX_CHARS:
        return first
    cut = first[: TITLE_MAX_CHARS - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > TITLE_MAX_CHARS // 2 else cut).rstrip(" ,.;:") + "…"


def tag_access(
    factory: FactoryRuntime,
    service: OmniAgentService,
    user_id: str | None,
    agent_id: str,
    owner_name: Any,
) -> OmniAgent | str:
    """The agent *user_id* may give work to through Slack, or the line refusing them.

    :param owner_name: Called with an owner's user id for the name a refusal shows.
    """
    own = service.get(user_id, agent_id) if user_id else None
    if own is not None:
        return own
    project = factory.project(agent_id)
    block = agent_block(project) if project is not None else None
    if project is not None and block is not None and block.get("builtin") == OMNI_BUILTIN:
        return chief_of_staff(owner_name(project.user_id))
    if user_id:
        for shared, level in shared_agent_projects(factory, user_id, [agent_id]):
            if level >= LEVEL_EDIT and (agent := shared_agent(shared, level)) is not None:
                if agent.builtin == OMNI_BUILTIN:
                    return chief_of_staff(owner_name(shared.user_id))
                return agent
    return NOT_SHARED


async def record_tag(
    factory: FactoryRuntime,
    threads: OmniAgentThreads,
    agent: OmniAgent,
    user_id: str,
    text: str,
    thread_url: str | None,
    request: Any,
) -> dict[str, Any]:
    """Record the tag as a task from *user_id*'s own chat with *agent*.

    :returns: ``{"status": "filed", "task": {...}}``, or ``{"status": "refused",
        "message": ...}`` when the person has no chat to record it from.
    """
    from omnigent.omni_agents.tools import OmniTaskTools

    thread_id = await to_thread_joined(threads.current, user_id, agent)
    chat: Conversation | None = (
        await to_thread_joined(factory.session_conversation, thread_id) if thread_id else None
    )
    if chat is None:
        return {"status": "refused", "message": NO_THREAD}
    title = tag_title(text)
    details = text.strip()
    if thread_url:
        details += f"\n\nRequested in Slack: {thread_url}"
    tools = OmniTaskTools(factory)
    recorded = await tools.call(
        chat,
        TASK_TOOL_NAME,
        {"title": title, "details": details},
        {"run_as": user_id},
        request=request,
    )
    output = recorded.get("result", {}).get("output")
    receipt: Any = None
    if not recorded.get("isError") and isinstance(output, str):
        try:
            receipt = json.loads(output)
        except ValueError:
            receipt = None
    if not isinstance(receipt, dict) or not isinstance(receipt.get("id"), str):
        message = output if isinstance(output, str) else "the task couldn't be recorded"
        raise OmnigentError(f"Couldn't record the task: {message}", code=ErrorCode.INVALID_INPUT)
    labels = [{"key": VIA_SLACK_LABEL, "value": "slack"}]
    if thread_url:
        labels.append({"key": SLACK_THREAD_LABEL, "value": thread_url})
    labeled = await tools._board_tools.call(
        chat,
        "ticket_update",
        {"ticket_id": receipt["id"], "add_labels": labels},
        {"run_as": user_id},
        request=request,
    )
    if labeled.get("isError"):
        _logger.warning("Couldn't mark task %s as from Slack", receipt["id"])
    return {
        "status": "filed",
        "task": {
            "id": receipt["id"],
            "number": receipt["number"],
            "reference": receipt["reference"],
            "title": receipt["title"],
            "path": f"/projects/{agent.id}/{receipt['reference']}",
        },
    }


def tag_status(factory: FactoryRuntime, agent: OmniAgent, user_id: str, ticket_id: str) -> dict:
    """What the Slack thread may hear about *user_id*'s task: its open question and result.

    The question is the task's own ask or a sub-task's that waits on them, keyed so
    the bot posts each one once. Nothing else about the board is read out. A task
    the Tasks list no longer carries, such as one long finished, is read directly,
    for its result only.
    """
    rows = global_tasks.list_tasks(factory, user_id, project_id=agent.id, agent_filter="mine")
    row = next(
        (
            task
            for task in rows.get("data", [])
            if task.get("id") == ticket_id and task.get("project_id") == agent.id
        ),
        None,
    )
    question = None
    if row is not None:
        done = row.get("state") == "done"
        ask = row.get("ask")
        waiting = row.get("waiting_on")
        if isinstance(ask, dict) and ask.get("question"):
            question = {"key": f"{ticket_id}:{ask.get('position')}", "text": ask["question"]}
        elif isinstance(waiting, dict) and isinstance(waiting.get("ask"), dict):
            inner = waiting["ask"]
            if inner.get("question"):
                key = f"{waiting.get('ticket_id')}:{inner.get('position')}"
                question = {"key": key, "text": inner["question"]}
    else:
        ticket = factory.tickets.get_ticket(agent.id, ticket_id)
        if ticket is None or user_id not in (ticket.requested_by, ticket.owner_id):
            raise OmnigentError("This task wasn't found", code=ErrorCode.NOT_FOUND)
        done = None
    caller = project_access(factory, agent.id, user_id, min_level=LEVEL_EDIT)
    result = None
    if done is not False:
        final = tickets.final_result(factory, caller, ticket_id)
        if final.get("state") == "present" and isinstance(final.get("result"), dict):
            result = {"key": final["result"]["event_id"], "text": final["result"]["text"]}
        done = final.get("state") != "not_completed"
    return {
        "object": "omni_agent.slack_task",
        "id": ticket_id,
        "done": done,
        "question": None if done else question,
        "result": result,
    }
