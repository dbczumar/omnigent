"""Relay a Slack-filed task's questions and result back to its thread.

When an agent's own Slack app files a message as a task (see
:mod:`omnigent.omni_agents.slack_app_events`), the thread is followed. Every
pass reads each followed task the way the shared bot does, as the person who
asked, and posts with the agent's bot token: each new question once, then the
result, after which the thread is no longer followed. A task its asker can no
longer read, an agent whose app was removed and a follow older than
:data:`FOLLOW_MAX_AGE_SECONDS` are dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.background import OwnedProjects, background_scope
from omnigent.omni_agents import slack_tags
from omnigent.omni_agents.slack_app import SlackApiError, SlackApps
from omnigent.omni_agents.slack_app_events import question_text, result_text

if TYPE_CHECKING:
    from fastapi import FastAPI

    from omnigent.server.omni_agents import OmniAgentService

_logger = logging.getLogger(__name__)

#: How often followed tasks are read, as the shared bot does.
FOLLOW_INTERVAL_SECONDS = 15.0
#: How long a thread waits on its task before it's no longer followed.
FOLLOW_MAX_AGE_SECONDS = 30 * 24 * 3600
#: Slack's answers to a post that won't change on a retry: the thread or the bot is gone.
GONE_ERRORS = frozenset(
    {
        "account_inactive",
        "channel_not_found",
        "invalid_auth",
        "is_archived",
        "not_in_channel",
        "thread_not_found",
        "token_revoked",
    }
)


def new_follow(
    ticket_id: str, user_id: str, channel: str, thread_ts: str, task_url: str
) -> dict[str, Any]:
    """The record :meth:`SlackApps.add_follow` keeps for a task filed from a thread."""
    return {
        "ticket_id": ticket_id,
        "user_id": user_id,
        "channel": channel,
        "thread_ts": thread_ts,
        "task_url": task_url,
        "question_key": None,
        "created_at": int(time.time()),
    }


def _cancel_on_its_loop(task: asyncio.Task[None]) -> None:
    """Cancel *task* from any loop; a closed loop's task can't run again anyway."""
    loop = task.get_loop()
    if task.done() or loop.is_closed():
        return
    if loop is asyncio.get_running_loop():
        task.cancel()
    else:
        # The owning loop may close between the check above and this call.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(task.cancel)


class AppThreadFollower:
    """Posts followed tasks' questions and results in their threads, as each agent's app."""

    def __init__(
        self,
        app: FastAPI,
        slack_apps: SlackApps,
        service: OmniAgentService,
        *,
        interval: float = FOLLOW_INTERVAL_SECONDS,
    ) -> None:
        self._app = app
        self._slack_apps = slack_apps
        self._service = service
        self._interval = interval
        self._task: asyncio.Task[None] | None = None
        self._owned_projects: OwnedProjects | None = None
        # One pass at a time, so a question can't be posted twice.
        self._pass = asyncio.Lock()

    def start(self, *, owned_projects: OwnedProjects | None = None) -> None:
        """Follow in the background; with *owned_projects*, only this replica's agents."""
        self._owned_projects = owned_projects
        task = self._task
        # One follower outlives a server's event loop (an app served again, as tests
        # do), so a task left on an earlier loop is dropped rather than kept.
        if task is not None and (task.done() or task.get_loop() is not asyncio.get_running_loop()):
            _cancel_on_its_loop(task)
            task = None
        if task is None:
            # An asyncio lock binds to the first loop that waits on it.
            self._pass = asyncio.Lock()
            self._task = asyncio.create_task(self._run(), name="omni-agent-slack-follows")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        if task.get_loop() is not asyncio.get_running_loop():
            # Awaiting another loop's task raises; cancel it on the loop that owns it.
            _cancel_on_its_loop(task)
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            try:
                await self.follow_once()
            except Exception:
                _logger.exception("Couldn't follow agents' Slack-filed tasks")

    async def follow_once(self, *, now: float | None = None) -> None:
        """Read every followed task once and post what's new in its thread."""
        factory = getattr(self._app.state, "factory", None)
        if factory is None or not factory.background_enabled():
            return
        at = time.time() if now is None else now
        async with self._pass:
            for workspace in await asyncio.to_thread(self._slack_apps.follow_workspaces):
                with background_scope(workspace):
                    agent_ids = await asyncio.to_thread(self._slack_apps.followed_agents)
                    for agent_id in agent_ids:
                        try:
                            await self._follow_agent(factory, agent_id, at)
                        except Exception:
                            _logger.exception("Couldn't follow agent %s's Slack tasks", agent_id)

    async def _owned(self, project_id: str) -> bool:
        """Whether this replica follows the agent; one replica does, so each post is made once."""
        if self._owned_projects is None:
            return True
        return project_id in await self._owned_projects([project_id])

    async def _follow_agent(self, factory: Any, agent_id: str, now: float) -> None:
        apps = self._slack_apps
        agent = await asyncio.to_thread(self._service.find, agent_id)
        if agent is not None and not await self._owned(agent.project.id):
            return
        creds = await asyncio.to_thread(apps.credentials, agent_id)
        installed = agent is not None and (agent.slack_app or {}).get("state") == "installed"
        if creds is None or not creds.bot_token or not installed:
            await asyncio.to_thread(apps.drop_follows, agent_id)
            return
        for follow in await asyncio.to_thread(apps.follows, agent_id):
            ticket_id = follow.get("ticket_id")
            if not isinstance(ticket_id, str):
                continue
            try:
                done = await self._follow(factory, agent_id, creds.bot_token, follow, now)
            except SlackApiError as exc:
                # Slack's error codes name no secret.
                _logger.warning(
                    "Couldn't post agent %s's task %s in Slack: %s",
                    agent_id,
                    ticket_id,
                    exc.slack_error or "unreachable",
                )
                done = exc.slack_error in GONE_ERRORS
            except Exception:
                # One task that can't be read mustn't hold up the others.
                _logger.exception("Couldn't follow agent %s's task %s", agent_id, ticket_id)
                continue
            # Dropped at once, so a later failure can't post the same result again.
            if done:
                await asyncio.to_thread(apps.drop_follows, agent_id, {ticket_id})

    async def _follow(
        self, factory: Any, agent_id: str, token: str, follow: dict[str, Any], now: float
    ) -> bool:
        """Post what's new for one follow; ``True`` once it's no longer followed."""
        created = follow.get("created_at")
        if not isinstance(created, int) or now - created > FOLLOW_MAX_AGE_SECONDS:
            return True
        user_id, ticket_id = follow.get("user_id"), follow["ticket_id"]
        if not isinstance(user_id, str):
            return True
        status = await asyncio.to_thread(self._status, factory, agent_id, user_id, ticket_id)
        if status is None:
            return True
        channel, thread_ts = str(follow.get("channel")), str(follow.get("thread_ts"))
        url = str(follow.get("task_url") or "")
        question = status.get("question")
        if (
            isinstance(question, dict)
            and isinstance(question.get("text"), str)
            and question.get("key") != follow.get("question_key")
        ):
            # Marked before posting: a failed post loses one question, never repeats it.
            await asyncio.to_thread(
                self._slack_apps.update_follow,
                agent_id,
                ticket_id,
                question_key=str(question.get("key")),
            )
            await self._slack_apps.reply(
                token, channel, thread_ts, question_text(question["text"], url)
            )
        if not status.get("done"):
            return False
        result = status.get("result")
        if isinstance(result, dict) and isinstance(result.get("text"), str):
            await self._slack_apps.reply(token, channel, thread_ts, result_text(result["text"]))
        return True

    def _status(
        self, factory: Any, agent_id: str, user_id: str, ticket_id: str
    ) -> dict[str, Any] | None:
        """What the asker may hear of the task, or ``None`` once they can't read it."""
        allowed = slack_tags.tag_access(factory, self._service, user_id, agent_id, lambda u: u)
        if isinstance(allowed, str):
            return None
        try:
            return slack_tags.tag_status(factory, allowed, user_id, ticket_id)
        except OmnigentError as exc:
            if exc.code == ErrorCode.NOT_FOUND:
                return None
            raise


__all__ = [
    "FOLLOW_INTERVAL_SECONDS",
    "FOLLOW_MAX_AGE_SECONDS",
    "GONE_ERRORS",
    "AppThreadFollower",
    "new_follow",
]
