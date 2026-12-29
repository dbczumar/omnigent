"""Events from an agent's own Slack app: an @-mention or a DM becomes a task.

Slack posts each event to the agent's events URL, signed with that app's signing
secret, which the route checks against the credential store before reading the
body. A message is then filed the way a tag of the shared bot is (see
:mod:`omnigent.omni_agents.slack_tags`), as the person who sent it: their Slack
email names their Omnigent account, which only header-auth servers key accounts
by. The bot answers in the thread with the task's link or why it won't take it,
and later posts the task's questions and result there (see
:mod:`omnigent.omni_agents.slack_app_follows`).
"""

from __future__ import annotations

import collections
import re
from dataclasses import dataclass
from typing import Any

#: The reply when the sender's Slack account doesn't name an Omnigent account.
NO_ACCOUNT = (
    "I couldn't match your Slack account to an Omnigent account. Sign in to Omnigent "
    "with your work email first."
)
#: The reply on servers whose accounts aren't keyed by email.
NO_MATCHING = "This Omnigent server can't match Slack people to its accounts."
EMPTY = "Tell me what you need after the @-mention, and I'll take it on."
FAILED = ":warning: I couldn't file that. Please try again."
#: How many delivered event ids are remembered, so Slack's retries file once.
SEEN_EVENTS_MAX = 2048
#: Slack's recommended cap on a message's text.
SLACK_MESSAGE_MAX_CHARS = 4000
_TRUNCATED = "\n\n[truncated]"

_MENTION = re.compile(r"<@[A-Z0-9]+>")
_SPACES = re.compile(r"[ \t]{2,}")


@dataclass(frozen=True)
class AppMessage:
    """One message for the agent: who sent it, and the thread to answer in."""

    user: str
    channel: str
    ts: str
    thread_ts: str
    text: str
    in_channel: bool


def message_from(event: Any, bot_user_id: str | None) -> AppMessage | None:
    """The message an event carries for the agent, or ``None`` to ignore it.

    An ``app_mention`` in a channel and a person's own message in the app's DM
    count; edits, joins, bots (the agent's own replies included) don't.
    """
    if not isinstance(event, dict) or event.get("subtype") or event.get("bot_id"):
        return None
    kind = event.get("type")
    if kind == "app_mention":
        in_channel = True
    elif kind == "message" and event.get("channel_type") == "im":
        in_channel = False
    else:
        return None
    user, channel, ts = event.get("user"), event.get("channel"), event.get("ts")
    if not (isinstance(user, str) and isinstance(channel, str) and isinstance(ts, str)):
        return None
    if not (user and channel and ts):
        return None
    if bot_user_id and user == bot_user_id:
        return None
    thread_ts = event.get("thread_ts")
    return AppMessage(
        user=user,
        channel=channel,
        ts=ts,
        thread_ts=thread_ts if isinstance(thread_ts, str) and thread_ts else ts,
        text=_SPACES.sub(" ", _MENTION.sub(" ", str(event.get("text") or ""))).strip(),
        in_channel=in_channel,
    )


def escape(text: str) -> str:
    """Escape the three characters Slack's message format treats as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def filed_text(title: str, url: str) -> str:
    """The reply once a message is filed, as the shared bot words it."""
    return f"On it: {escape(title)} → {url}"


def question_text(question: str, url: str) -> str:
    """A question the task needs answered, with where to answer it."""
    return f":question: {escape(question)}\nAnswer it in the task: {url}"


def answer_in_task_text(url: str) -> str:
    """The reply to a DM under a followed task: answers go to the task, not the thread."""
    return f"Answer it in the task: {url}"


def result_text(result: str) -> str:
    """The task's result, escaped so it can't ping the channel or anyone in it."""
    text = escape(result)
    if len(text) <= SLACK_MESSAGE_MAX_CHARS:
        return text
    return text[: SLACK_MESSAGE_MAX_CHARS - len(_TRUNCATED)].rstrip() + _TRUNCATED


class SeenEvents:
    """The event ids already taken, oldest dropped first."""

    def __init__(self, limit: int = SEEN_EVENTS_MAX) -> None:
        self._limit = limit
        self._seen: collections.OrderedDict[str, None] = collections.OrderedDict()

    def first_time(self, key: str) -> bool:
        """Remember *key*; ``False`` when it was already seen."""
        if key in self._seen:
            self._seen.move_to_end(key)
            return False
        self._seen[key] = None
        while len(self._seen) > self._limit:
            self._seen.popitem(last=False)
        return True


__all__ = [
    "EMPTY",
    "FAILED",
    "NO_ACCOUNT",
    "NO_MATCHING",
    "SLACK_MESSAGE_MAX_CHARS",
    "AppMessage",
    "SeenEvents",
    "answer_in_task_text",
    "escape",
    "filed_text",
    "message_from",
    "question_text",
    "result_text",
]
