"""Today's date in the time zone of the person an Omni Agent chat is with.

Models don't know the date, so a front lead turned "next Monday" into a day in the
wrong year. Each message in an agent's chat carries the date beside it, read in
the person's own time zone: the browser sends it when the person opens the chat,
and it's kept on their thread.
"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from omnigent.omni_agents.scope import _root, agent_project_id
from omnigent.server.proactive_agent import request_timezone

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.stores.conversation_store import ConversationStore

#: The thread label holding the person's IANA time zone, e.g. ``"America/New_York"``.
PERSON_TIMEZONE_LABEL_KEY = "omni-timezone"


def remember_timezone(store: ConversationStore, thread_id: str, header: str | None) -> None:
    """Keep the time zone a person's browser sent on their thread, when it's valid and new."""
    if not header or request_timezone(header) != header:
        return
    if (
        store.get_labels(thread_id, (PERSON_TIMEZONE_LABEL_KEY,)).get(PERSON_TIMEZONE_LABEL_KEY)
        != header
    ):
        store.set_labels(thread_id, {PERSON_TIMEZONE_LABEL_KEY: header})


def person_timezone(factory: FactoryRuntime, conversation: Conversation) -> str | None:
    """The time zone kept for the person *conversation*'s thread is with, if any."""
    root = _root(factory, conversation)
    saved = (root.labels if root is not None else {}).get(PERSON_TIMEZONE_LABEL_KEY)
    return saved if saved and request_timezone(saved) == saved else None


def agent_chat_today(factory: FactoryRuntime, conversation: Conversation) -> str | None:
    """The date line for a message in an agent's chat; ``None`` for any other session."""
    if agent_project_id(factory, conversation) is None:
        return None
    return today_notice(person_timezone(factory, conversation))


def today_notice(timezone: str | None, now: datetime.datetime | None = None) -> str:
    """One line giving the date and time in *timezone* (UTC when unknown), for relative days."""
    local = (now or datetime.datetime.now(datetime.UTC)).astimezone(ZoneInfo(timezone or "UTC"))
    where = (
        f"in {timezone}, the person's time zone"
        if timezone
        else "in UTC; the person's time zone isn't known"
    )
    return (
        f"Today is {local:%A, %B} {local.day}, {local.year}; the time is {local:%H:%M} "
        f'{where}. Resolve relative dates ("tomorrow", "next Monday") from this date.'
    )
