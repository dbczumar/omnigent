"""A person's chat closes only the tickets the person asked about.

A status question gets a status answer: tidy-ups the chat notices are offered in one
line, and a close or cancel goes through only once the person has named the ticket,
by its number or its title, or answered the chat's question that named it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.factory.ticket_store import Ticket

_logger = logging.getLogger(__name__)

#: What a refused close says, as the agent reads it.
UNASKED_CLOSE_MESSAGE = (
    "Not closed: the person didn't ask about this ticket. Ask in one line first, for example "
    '"T-12 looks finished. Close it?", and close it only after they say yes.'
)

#: Messages read back for the person's latest message and the reply it answers.
_MESSAGES_READ = 20

#: Words that name no ticket: a request to close says them whichever ticket it means.
_COMMON_WORDS = frozenset(
    """a am an and are as at be by can do for from go has have if in into is it its me my no
    not of on one or our so that the their them then these this those to too up us was we
    what when with
    you your all any close closed cancel cancelled canceled done drop finish finished stop
    task tasks ticket tickets sub please now just also it's that's""".split()  # noqa: SIM905
)


def _words(text: str) -> set[str]:
    """The distinct words of *text* that can name a ticket, singular and lower case."""
    found = set()
    for word in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.casefold().replace("’", "'")):
        if word in _COMMON_WORDS or len(word) < 2:
            continue
        found.add(word[:-1] if len(word) > 2 and word.endswith("s") else word)
    return found


def names_ticket(text: str, ticket: Ticket) -> bool:
    """Whether *text* names *ticket*: its number, or at least two of its title's words
    (all of them, for a title with fewer)."""
    if ticket.number is not None and re.search(
        rf"(?<![\w-])(?:T-?|#|(?:ticket|task|number)\s+#?){ticket.number}(?!\d)",
        text,
        re.IGNORECASE,
    ):
        return True
    title = _words(ticket.title)
    if not title:
        return False
    return len(title & _words(text)) >= min(2, len(title))


#: A question that offers a close, for the sentence after one that names the ticket.
_OFFERS_CLOSE = re.compile(r"\b(?:close|cancel|archive|drop|tidy|remove|mark|finish)", re.I)


def asked_about(reply: str, ticket: Ticket) -> bool:
    """Whether *reply* asked about closing *ticket*: a question that names it, or a
    sentence naming it followed by a question offering to close it."""
    sentences = [part for part in re.split(r"(?<=[.?!])\s+|\n+", reply) if part.strip()]
    for index, sentence in enumerate(sentences):
        if not names_ticket(sentence, ticket):
            continue
        if "?" in sentence:
            return True
        after = sentences[index + 1] if index + 1 < len(sentences) else ""
        if "?" in after and _OFFERS_CLOSE.search(after):
            return True
    return False


def _recent_texts(factory: FactoryRuntime, conversation_id: str) -> tuple[str, str] | None:
    """The person's latest message, and the chat's reply just before it, or ``None``.

    ``None`` too when the latest message is an automation's brief: its run acts on the
    owner's standing instructions, not on a reply in the chat.
    """
    from omnigent.entities.conversation import MessageData
    from omnigent.omni_agents.automations import AGENT_RUN_BRIEF_MARKER
    from omnigent.server.routes._sessions.helpers import _message_text

    store = factory.conversation_store
    if store is None:
        return None
    page = store.list_items(conversation_id, limit=_MESSAGES_READ, order="desc", type="message")
    person: str | None = None
    replies: list[str] = []
    for item in page.data:
        data = item.data
        if not isinstance(data, MessageData) or data.is_meta:
            continue
        text = _message_text(data.content) or ""
        if data.role == "user":
            if person is not None:
                break
            if AGENT_RUN_BRIEF_MARKER in text:
                return None
            person = text
        elif person is not None:
            replies.append(text)
    return None if person is None else (person, "\n".join(replies))


def unasked_close_refusal(
    factory: FactoryRuntime,
    conversation: Conversation,
    project_id: str | None,
    arguments: Mapping[str, Any],
) -> str | None:
    """Why a person's chat can't close the ticket this ``ticket_update`` closes, or ``None``.

    Only a move from an open stage into an end stage counts. It goes through when the
    person's latest message names the ticket, or answers a question of the chat's
    that named it. Fails open: a session or ticket that can't be read leaves the call
    to the board's own checks.
    """
    stage_id = arguments.get("stage_id")
    ticket_id = arguments.get("ticket_id")
    if not isinstance(stage_id, str) or not isinstance(ticket_id, str) or project_id is None:
        return None
    try:
        project = factory.project(project_id, refresh_gate=False)
        ticket = factory.tickets.get_ticket(project_id, ticket_id)
        if project is None or ticket is None:
            return None
        ends = {stage.id for stage in project_stages(factory_settings(project.config)).end_stages}
        if stage_id not in ends or ticket.stage_id in ends:
            return None
        texts = _recent_texts(factory, conversation.root_conversation_id or conversation.id)
    except Exception:
        _logger.warning("Couldn't check a close from %s", conversation.id, exc_info=True)
        return None
    if texts is None:
        return None
    person, reply = texts
    if names_ticket(person, ticket) or asked_about(reply, ticket):
        return None
    _logger.info("Refused an unasked close of %s from chat %s", ticket_id, conversation.id)
    return UNASKED_CLOSE_MESSAGE
