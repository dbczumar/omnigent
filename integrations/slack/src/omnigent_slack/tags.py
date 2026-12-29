"""Tagging an Omni Agent: each tag files a task; its thread hears only questions and the result.

When the bot speaks for an Omni Agent (``OMNIGENT_SLACK_OMNI_AGENT_ID``), a mention
or a DM is not a chat turn. The server files it as a task from the tagger's own
thread with the agent, as the tagger, and decides whether they may give it work.
The thread gets one acknowledgement with the task's link, or the agent's refusal.
After that a follower reads each open task as its tagger and posts only a question
it needs answered, once, and its result when it's done.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from omnigent_slack.auth_manager import pack_user_key
from omnigent_slack.models import TagFollow, ThreadKey
from omnigent_slack.omnigent import (
    AuthRequiredError,
    OmnigentClientPool,
    OmnigentError,
    ServerUnreachableError,
)
from omnigent_slack.setup import SetupFlow
from omnigent_slack.store import SQLiteStore
from omnigent_slack.text import GENERIC_FAILURE_TEXT, truncate_for_slack

#: The server's longest tag; a longer one is cut to fit.
TAG_MAX_CHARS = 2400
#: The longest thread link the server keeps; a longer one is left off.
THREAD_URL_MAX_CHARS = 256
#: How often open tasks are read for a new question or their result.
FOLLOW_INTERVAL_SECONDS = 15.0
#: A task still open after this long stops being followed.
FOLLOW_MAX_AGE_SECONDS = 30 * 24 * 3600

UNREACHABLE_TEXT = ":warning: I couldn't reach Omnigent to file that. Please try again."


def _escape(text: str) -> str:
    """Escape the three characters Slack's message format treats as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def ack_text(title: str, url: str) -> str:
    """The one reply a filed tag gets right away."""
    return f"On it: {_escape(title)} → {url}"


def question_text(question: str, url: str) -> str:
    """A question the task needs answered, with where to answer it."""
    return f":question: {_escape(question)}\nAnswer it in the task: {url}"


def result_text(result: str) -> str:
    """The task's result, escaped so it can't ping the channel or anyone in it."""
    return truncate_for_slack(_escape(result))


class AgentTags:
    """Files tags of one Omni Agent as tasks and relays their questions and results."""

    def __init__(
        self,
        *,
        store: SQLiteStore,
        pool: OmnigentClientPool,
        setup: SetupFlow,
        server_url: str,
        agent_id: str,
        logger: logging.Logger | None = None,
    ) -> None:
        self._store = store
        self._pool = pool
        self._setup = setup
        self._server_url = server_url.rstrip("/")
        self._agent_id = agent_id
        self._logger = logger or logging.getLogger(__name__)

    async def handle(
        self,
        *,
        key: ThreadKey,
        event: dict[str, Any],
        text: str,
        client: Any,
        in_channel: bool,
    ) -> None:
        """File one tag and post its acknowledgement or refusal in the thread."""
        requester = str(event.get("user") or "")
        if not requester:
            self._logger.warning("Dropping tag with no user thread=%s", key.display())
            return
        if await self._store.get_user_config(key.team_id, requester) is None:
            await self._setup.prompt_unconfigured(
                client,
                requester,
                channel=key.channel_id,
                thread_ts=key.reply_ts,
                in_channel=in_channel,
            )
            return
        if not in_channel and event.get("thread_ts") not in (None, event.get("ts")):
            # In a DM every message reaches the bot, so a reply under a task's
            # question is an answer meant for the task, not a new tag.
            followed = [
                follow
                for follow in await self._store.list_tag_follows()
                if follow.key == key and follow.user_id == requester
            ]
            if followed:
                await self._post(client, key, f"Answer it in the task: {followed[-1].task_url}")
                return
        thread_url = await self._permalink(client, key, event)
        try:
            omnigent = await self._pool.get(
                self._server_url, pack_user_key(key.team_id, requester)
            )
            reply = await omnigent.tag_omni_agent(self._agent_id, text[:TAG_MAX_CHARS], thread_url)
        except AuthRequiredError:
            await self._setup.prompt_relogin(
                client,
                requester,
                channel=key.channel_id,
                thread_ts=key.reply_ts,
                in_channel=in_channel,
            )
            return
        except ServerUnreachableError:
            await self._post(client, key, UNREACHABLE_TEXT)
            return
        except OmnigentError:
            self._logger.exception("Couldn't file tag thread=%s", key.display())
            await self._post(client, key, GENERIC_FAILURE_TEXT)
            return
        if reply["status"] == "refused":
            await self._post(client, key, _escape(str(reply.get("message") or "")))
            return
        # The task is filed, so nothing from here on may fail the event: a retry
        # would file it twice. It's followed first so its question and result still
        # reach the thread if the ack can't be posted.
        task = reply["task"]
        url = self._server_url + task["path"]
        try:
            await self._store.add_tag_follow(
                TagFollow(
                    key=key,
                    ticket_id=task["id"],
                    user_id=requester,
                    agent_id=self._agent_id,
                    task_url=url,
                    question_key=None,
                    created_at=int(time.time()),
                )
            )
        except Exception:
            self._logger.exception("Couldn't follow filed task ticket=%s", task["id"])
        try:
            await self._post(client, key, ack_text(task["title"], url))
        except Exception:
            self._logger.exception("Couldn't acknowledge filed task ticket=%s", task["id"])

    async def follow_once(self, client: Any) -> None:
        """Post each open task's new question, and its result once it's done."""
        now = int(time.time())
        for follow in await self._store.list_tag_follows():
            try:
                await self._follow(client, follow, now)
            except Exception:
                self._logger.exception(
                    "Couldn't follow tagged task ticket=%s thread=%s",
                    follow.ticket_id,
                    follow.key.display(),
                )

    async def run(self, client: Any, interval: float = FOLLOW_INTERVAL_SECONDS) -> None:
        """Follow open tasks until cancelled."""
        while True:
            try:
                await self.follow_once(client)
            except Exception:
                self._logger.exception("Couldn't read the followed tasks")
            await asyncio.sleep(interval)

    async def _follow(self, client: Any, follow: TagFollow, now: int) -> None:
        team_id = follow.key.team_id
        if now - follow.created_at > FOLLOW_MAX_AGE_SECONDS:
            await self._store.delete_tag_follow(team_id, follow.ticket_id)
            return
        omnigent = await self._pool.get(self._server_url, pack_user_key(team_id, follow.user_id))
        try:
            status = await omnigent.omni_agent_task(follow.agent_id, follow.ticket_id)
        except AuthRequiredError:
            # Their login lapsed; the task is read again once they sign back in.
            return
        except ServerUnreachableError:
            self._logger.warning("Couldn't reach Omnigent to read ticket=%s", follow.ticket_id)
            return
        if status is None:
            await self._store.delete_tag_follow(team_id, follow.ticket_id)
            return
        question = status.get("question")
        if (
            isinstance(question, dict)
            and isinstance(question.get("text"), str)
            and question.get("key") != follow.question_key
        ):
            await self._post(client, follow.key, question_text(question["text"], follow.task_url))
            await self._store.set_tag_question(team_id, follow.ticket_id, str(question.get("key")))
        if status.get("done"):
            result = status.get("result")
            if isinstance(result, dict) and isinstance(result.get("text"), str):
                await self._post(client, follow.key, result_text(result["text"]))
            await self._store.delete_tag_follow(team_id, follow.ticket_id)

    async def _permalink(self, client: Any, key: ThreadKey, event: dict[str, Any]) -> str | None:
        """The tag's permalink, kept on the task; best-effort."""
        try:
            found = await client.chat_getPermalink(
                channel=key.channel_id, message_ts=str(event.get("ts") or key.thread_ts)
            )
        except Exception:
            self._logger.warning("Couldn't read the tag's permalink thread=%s", key.display())
            return None
        # The SDK returns a response object that reads like a dict.
        link = found.get("permalink") if hasattr(found, "get") else None
        if not isinstance(link, str) or len(link) > THREAD_URL_MAX_CHARS:
            return None
        return link

    async def _post(self, client: Any, key: ThreadKey, text: str) -> None:
        await client.chat_postMessage(channel=key.channel_id, thread_ts=key.reply_ts, text=text)
