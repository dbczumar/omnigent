"""Progress cards: what a task the chat recorded has done so far, as one card in that chat.

A new task gets a card as it's recorded. Each sub-task that finishes gets its own card,
written from the board with no model and no turn, so the chat says nothing else about it.
The task's last completion gets the Done card, on its outcome line. A question the task or
one of its sub-tasks waits on the person for always gets a Waiting card, and a later item
marks that card answered, with the answer, once the question is.

The server fills each card from the board, so the counts, the sub-tasks and what's next
are never the agent's to get wrong. ``omni_task_progress`` still lets the agent add a short
take to a card, and a card the server has already written is not written again.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, Literal

from omnigent.entities.conversation import NewConversationItem, parse_item_data
from omnigent.factory.asks import Ask, needs_human
from omnigent.factory.instructions import WRAPPER_TAGS, defuse_tags
from omnigent.factory.signoffs import SIGN_OFFS
from omnigent.factory.stages import DONE, project_stages
from omnigent.factory.sub_tasks import SubTask, shown_title, task_ask, task_progress
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL
from omnigent.planes.project_records import factory_settings

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.planes.project_records import Ticket, TicketEvent
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: The ``event_type`` of a progress card's ``resource_event`` transcript item.
PROGRESS_CARD_EVENT_TYPE = "omni.task.progress_update"
#: The outcome line's ``event_type``; a Done card rides on it.
_OUTCOME_EVENT_TYPE = "omni.task.outcome_notice"

CardState = Literal["new", "progress", "done", "waiting", "answered", "retired"]
#: The cards that say how far a task got, as against a question's.
_PROGRESS_STATES = ("new", "progress", "done")
#: A question's cards: open, answered, and no longer asked with no answer given.
_ASK_STATES = ("waiting", "answered", "retired")

TAKE_MAX_CHARS = 600
#: A Done card's take: about three lines. The whole result is behind Show result.
DONE_TAKE_MAX_CHARS = 280
NEXT_MAX_CHARS = 200
#: Chat items read back to find the task's last card.
_CARD_LOOKBACK = 200
_HIDDEN_TITLE = "A sub-task on another board"
#: Events read on an asking ticket for the reply that answered it.
_ANSWER_LOOKBACK = 50
ANSWER_MAX_CHARS = 300


def recording_chat(task: Ticket) -> str | None:
    """The chat that recorded *task*, from its label."""
    return next(
        (label.get("value") for label in task.labels if label.get("key") == HAND_OFF_CHAT_LABEL),
        None,
    )


def sub_task_title(sub_task: SubTask) -> str:
    # Everyone reading the chat reads the card; another agent's ticket isn't theirs to name.
    if sub_task.ticket is None or not sub_task.named or sub_task.hidden:
        return _HIDDEN_TITLE
    return shown_title(sub_task.ticket.title)


def closed_code(text: str) -> str:
    """*text* without its last code tick's unmatched span, so a take never leaves the rest of
    the card in code."""
    if text.count("`") % 2 == 0:
        return text
    return text[: text.rfind("`")].rstrip()


def closed_link(text: str) -> str:
    """*text* without a markdown link its end cuts through, so a clipped take never shows a
    link's raw brackets or a partial path."""
    unclosed: list[int] = []
    opener: dict[int, int] = {}
    for index, char in enumerate(text):
        if char == "[":
            unclosed.append(index)
        elif char == "]" and unclosed:
            opener[index] = unclosed.pop()
    if unclosed:
        cut = unclosed[0]
    else:
        target = text.rfind("](")
        if target != -1 and ")" in text[target + 2 :]:
            target = -1
        if target == -1 and text.endswith("]"):
            # The cut may fall between a link's label and its path.
            target = len(text) - 1
        if target not in opener:
            return text
        cut = opener[target]
    # Dropping the cut link can leave another one open, such as a path holding a "[".
    return closed_link(text[:cut].rstrip())


def _clip(text: str, limit: int) -> str:
    text = defuse_tags(text, WRAPPER_TAGS).strip()
    if len(text) <= limit:
        return text
    return closed_code(closed_link(text[: limit - 1].rstrip())) + "…"


def short_take(text: str) -> str:
    """The first paragraph of *text*, clipped to about three lines."""
    first = next((part for part in text.strip().split("\n\n") if part.strip()), "")
    return _clip(first, DONE_TAKE_MAX_CHARS) if first else ""


def creating_thread(factory: FactoryRuntime, project: Project, task: Ticket) -> str | None:
    """The person's chat that filed *task* itself, outside its task tool, if one did."""
    first = factory.tickets.list_events(project.id, task.id, limit=1).items
    created = first[0] if first and first[0].kind == "created" else None
    session_id = created.actor.session_id if created is not None else None
    chat = factory.session_conversation(session_id) if session_id else None
    return chat.id if chat is not None and persons_chat(factory, project, chat) else None


def persons_chat(factory: FactoryRuntime, project: Project, chat: Any) -> bool:
    """Whether *chat* is a person's own chat on *project*.

    Not a role, its helpers, a worker, or a chat's sub-agent.
    """
    from omnigent.omni_agents.scope import is_task_worker, is_team_session

    return not (
        chat.project_id != project.id
        or (chat.root_conversation_id or chat.id) != chat.id
        or is_team_session(factory, chat)
        or is_task_worker(factory, project.id, chat)
    )


#: Tasks whose filing chat is remembered; past it the oldest entry goes.
_FILED_CHATS_MAX = 2000


class FiledChats:
    """The chat that filed each task itself, by ticket id, for the life of its syncing object.

    A ticket's creator never changes, so an entry needs no expiry: a miss, or a task with no
    such chat, is remembered as ``None`` too.
    """

    def __init__(self, limit: int = _FILED_CHATS_MAX) -> None:
        self._limit = limit
        self._chats: dict[str, str | None] = {}
        self._lock = threading.Lock()

    def chat(self, factory: FactoryRuntime, project: Project, task: Ticket) -> str | None:
        with self._lock:
            if task.id in self._chats:
                return self._chats[task.id]
        found = creating_thread(factory, project, task)
        with self._lock:
            self._chats[task.id] = found
            while len(self._chats) > self._limit:
                del self._chats[next(iter(self._chats))]
        return found


def shown_done_ids(store: ConversationStore, chats: list[str], ticket_id: str) -> list[str] | None:
    """The sub-tasks the task's last progress card in each of *chats* showed as done, or
    ``None`` when none of them has one."""
    cards = [_last_progress_card(store, chat, ticket_id) for chat in chats]
    found = [card for card in cards if card is not None]
    if not found:
        return None
    return sorted({str(value) for card in found for value in card["done_ids"]})


def _listed_ids(store: ConversationStore, chats: list[str], ticket_id: str) -> set[str]:
    """The sub-tasks a task's last progress card in each of *chats* listed as finished."""
    listed: set[str] = set()
    for chat in chats:
        card = _last_progress_card(store, chat, ticket_id)
        if card is not None:
            listed.update(str(value) for value in card.get("finished_ids") or ())
    return listed


def shows_done_card(store: ConversationStore, chat_id: str, ticket_id: str) -> bool:
    """Whether the chat's last card for the task is its Done card from the task's own close.

    A Done card naming the agent that did the task is the chat's copy of that agent's finish;
    a finish after a reopen is news beside it, so it doesn't count.
    """
    card = _last_progress_card(store, chat_id, ticket_id)
    return card is not None and card.get("state") == "done" and "doer" not in card


def _last_progress_card(
    store: ConversationStore, chat_id: str, ticket_id: str
) -> dict[str, Any] | None:
    page = store.list_items(chat_id, limit=_CARD_LOOKBACK, order="desc", type="resource_event")
    for item in page.data:
        data = item.data
        if getattr(data, "resource_id", None) != ticket_id or getattr(
            data, "event_type", None
        ) not in (PROGRESS_CARD_EVENT_TYPE, _OUTCOME_EVENT_TYPE):
            continue
        resource = getattr(data, "resource", None)
        card = resource.get("card") if isinstance(resource, dict) else None
        if (
            isinstance(card, dict)
            and card.get("state") in _PROGRESS_STATES
            and isinstance(card.get("done_ids"), list)
        ):
            return card
    return None


#: What a person reads on a New or progress card; one that repeats all of it isn't posted.
_SHOWN_FIELDS = (
    "title",
    "state",
    "task_state",
    "done",
    "total",
    "finished",
    "planned",
    "take",
    "next",
    "change",
    "questions",
)


def _says_the_same(last: dict[str, Any] | None, card: dict[str, Any]) -> bool:
    return last is not None and all(last.get(key) == card.get(key) for key in _SHOWN_FIELDS)


def _heads_the_task(store: ConversationStore, chat_id: str, ticket_id: str) -> bool:
    """Whether *chat_id* is the task's own chat, which opens on the task's live card."""
    from omnigent.server.omni_agents import TASK_CHAT_LABEL_KEY

    labels = store.get_labels(chat_id, (TASK_CHAT_LABEL_KEY,))
    return labels.get(TASK_CHAT_LABEL_KEY) == ticket_id


def build_card(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    state: CardState,
    *,
    take: str = "",
    next_step: str | None = None,
    shown_done: list[str] | None = None,
    ask: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The card for *ticket* now, read from the board.

    :param shown_done: The sub-tasks done at the last card, so this one lists only those
        finished since.
    :param ask: For a Waiting card, the question it shows, from :func:`open_asks`.
    """
    derived, sub_tasks = task_progress(factory, project, ticket)
    counted = [sub_task for sub_task in sub_tasks if sub_task.counted]
    done = [sub_task for sub_task in counted if sub_task.status == "done"]
    seen = set(shown_done or ())
    listed = (
        []
        if state in ("new", "waiting")
        else [sub_task for sub_task in done if sub_task.ref.ticket_id not in seen]
    )
    open_ones = [sub_task for sub_task in counted if sub_task.status != "done"]
    questions = sum(sub_task.status == "waiting" for sub_task in counted)
    if task_ask(factory, project, ticket) is not None:
        questions += 1
    started = next((sub_task for sub_task in counted if sub_task.status == "in_progress"), None)
    if state in ("done", "waiting"):
        upcoming = None
    elif next_step and next_step.strip():
        upcoming = _clip(next_step, NEXT_MAX_CHARS)
    elif derived is not None and derived.next_up is not None:
        upcoming = sub_task_title(derived.next_up)
    else:
        # Nothing planned yet: the task itself is what starts first.
        upcoming = ticket.title if state == "new" else None
    return {
        "ticket_id": ticket.id,
        "number": ticket.number,
        "title": ticket.title,
        "state": state,
        "done": len(done),
        "total": len(counted),
        "finished": [sub_task_title(sub_task) for sub_task in listed],
        "finished_ids": sorted(sub_task.ref.ticket_id for sub_task in listed),
        "planned": [sub_task_title(sub_task) for sub_task in open_ones] if state == "new" else [],
        "take": (short_take(take) if state == "done" else _clip(take, TAKE_MAX_CHARS))
        if take
        else "",
        "next": upcoming,
        "questions": questions,
        "change": card_change(state, len(counted), len(listed), started),
        # What the task itself is, which the card's status shows in place of its kind.
        "task_state": "done" if state == "done" else derived.state if derived else None,
        "done_ids": sorted(sub_task.ref.ticket_id for sub_task in done),
        **(
            {"plan_ids": sorted(sub_task.ref.ticket_id for sub_task in counted)}
            if state == "new"
            else {}
        ),
        **({"ask": ask} if ask is not None else {}),
    }


def _steps(count: int) -> str:
    return "1 step" if count == 1 else f"{count} steps"


def card_change(state: CardState, total: int, finished: int, started: SubTask | None) -> str:
    """The card's first line: what happened since the chat's last card for the task.

    A question's card leads with its question instead, so it has none.
    """
    if state == "done":
        return "Finished the task"
    if state == "progress" and finished:
        return f"Finished {_steps(finished)}"
    if state == "new":
        if started is not None:
            return f"Started: {sub_task_title(started)}"
        if total:
            return f"Planned {_steps(total)}"
    return ""


def card_line(card: dict[str, Any]) -> str:
    """The card as one line, for anything that reads the item's text."""
    subject = f"T-{card['number']}" if card.get("number") is not None else card["title"]
    count = f"{card['done']} of {card['total']} done" if card["total"] else ""
    if card["state"] == "done":
        return f"{subject} is done."
    if card["state"] in _ASK_STATES:
        ask = card.get("ask") or {}
        head = {"waiting": "Waiting on you", "answered": "Answered"}.get(
            card["state"], "No longer needed"
        )
        line = f"{subject}: {head}. {ask.get('title', '')}: {ask.get('question') or ''}".strip()
        # An answered question says what the person chose, so no reader takes it as open.
        if card["state"] == "answered" and ask.get("answer"):
            line += f" Answer: {ask['answer']}"
        return line
    # The task's own state, once the card says it, is never "new".
    head = "New" if card["state"] == "new" and not card.get("task_state") else ""
    parts = [part for part in (head, count) if part]
    line = f"{subject}: {', '.join(parts)}." if parts else f"{subject}."
    if card.get("change"):
        line += f" {card['change']}."
    if card.get("next"):
        line += f" Next: {card['next']}."
    return line


def card_chat(factory: FactoryRuntime, project: Project, ticket_id: str, recorded: str) -> str:
    """The chat a task's cards go to: the person's own chat about it once they've opened one,
    else the chat that recorded it. Its Done line goes to the same place."""
    from omnigent.omni_agents.task_outcomes import task_chat_or

    return task_chat_or(factory, project, ticket_id, recorded)


def card_chats(
    factory: FactoryRuntime, project: Project, ticket_id: str, recorded: str
) -> list[str]:
    """The chats that may hold a task's cards, the one they go to first: the person's own chat
    once they've opened one, then the chat that recorded the task, which keeps the cards it
    got before they opened it."""
    chat = card_chat(factory, project, ticket_id, recorded)
    return [chat] if chat == recorded else [chat, recorded]


def post_card(
    factory: FactoryRuntime,
    project: Project,
    chat_id: str,
    card: dict[str, Any],
    *,
    follows: str = "",
) -> bool:
    """Write *card* into *chat_id* once; returns whether it was written now.

    Its id comes from the task and what the card says, so a repeat finds it there.

    :param follows: For a New card that updates the plan, or a Waiting card that a question
        put in its place updates, the chat item it follows, so a repeat finds it there.
    """
    return _write_card(factory, project, chat_id, card, follows=follows) == "written"


_CardWrite = Literal["written", "duplicate", "refused", "failed"]


def _write_card(
    factory: FactoryRuntime,
    project: Project,
    chat_id: str,
    card: dict[str, Any],
    *,
    follows: str = "",
) -> _CardWrite:
    """Write *card* into *chat_id* once: ``refused`` when the chat can never take it, and
    ``failed`` when it could later."""
    from omnigent.runtime import session_stream

    store = factory.conversation_store
    if store is None:
        return "failed"
    chat = store.get_conversation(chat_id)
    # The label is writable from the board, so only a chat in this project takes a card.
    if chat is None or chat.project_id != project.id:
        return "refused"
    if card["state"] in ("new", "progress") and _says_the_same(
        _last_progress_card(store, chat_id, card["ticket_id"]), card
    ):
        # Between the ids, the board can move without anything the person reads changing.
        return "duplicate"
    if card["state"] == "waiting" and follows:
        # A question put in the card's place: it follows the item it updates, so a repeat
        # finds it there.
        seed = f"{card['ticket_id']}:waiting:{follows}:{card['ask']['key']}"
    elif card["state"] in _ASK_STATES:
        # One card per question and state, however the task's count moves between reads.
        seed = f"{card['ticket_id']}:{card['state']}:{card['ask']['key']}"
    elif card["state"] == "new":
        # The New card follows the plan until the first part finishes.
        seed = f"{card['ticket_id']}:new:{follows}:{','.join(card.get('plan_ids', []))}"
    elif card["state"] == "progress":
        # What it lists too: a part whose result lands after another's card still gets one.
        listed = ",".join(card.get("finished_ids", []))
        seed = f"{card['ticket_id']}:progress:{','.join(card['done_ids'])}:{listed}"
    else:
        seed = f"{card['ticket_id']}:{card['state']}:{','.join(card['done_ids'])}"
    stable_id = hashlib.sha256(f"progress:{seed}".encode()).hexdigest()[:32]
    # The time its header shows; an answered card shows where its question's was posted.
    card = {**card, "posted_at": int(time.time())}
    item_data: dict[str, Any] = {
        "event_type": PROGRESS_CARD_EVENT_TYPE,
        "resource_id": card["ticket_id"],
        "resource_type": "ticket",
        "resource": {"text": card_line(card), "card": card},
    }
    persisted = store.append(
        chat_id,
        [
            NewConversationItem(
                type="resource_event",
                response_id=f"task_progress_{stable_id}",
                data=parse_item_data("resource_event", item_data),
                stable_id=stable_id,
            )
        ],
    )
    if not persisted:
        return "failed"
    if persisted[0].deduplicated:
        return "duplicate"
    session_stream.publish(
        chat_id,
        {
            "type": "response.output_item.done",
            "item": {
                "id": persisted[0].id,
                "type": "resource_event",
                "response_id": persisted[0].response_id,
                "created_at": persisted[0].created_at,
                **item_data,
            },
        },
    )
    return "written"


def post_new_card(
    factory: FactoryRuntime, project: Project, chat_id: str, ticket_id: str
) -> dict[str, Any] | None:
    """Post a just-recorded task's New card into *chat_id*; best effort, off the loop."""
    try:
        ticket = factory.tickets.get_ticket(project.id, ticket_id)
        if ticket is None:
            return None
        card = build_card(factory, project, ticket, "new")
        # Posted once, with its plan and before any part finishes: the same rule as the sync.
        if not (card["total"] > 0 and card["done"] == 0):
            return None
        return card if post_card(factory, project, chat_id, card) else None
    except Exception:
        _logger.warning("Couldn't post a new task's card", exc_info=True)
        return None


def done_card(
    factory: FactoryRuntime,
    project: Project,
    chat_ids: Collection[str],
    ticket: Ticket,
    take: str,
    *,
    doer: str | None = None,
) -> dict[str, Any] | None:
    """The Done card for a task, the chats the caller resolved it for, or ``None`` when it
    can't be read.

    :param doer: The agent that did a handed-off task, named on its card.
    """
    try:
        store = factory.conversation_store
        recorded = recording_chat(ticket)
        # The chat it was recorded in can hold the cards posted before the person opened theirs.
        chats = list(dict.fromkeys([*chat_ids, *([recorded] if recorded else [])]))
        shown = shown_done_ids(store, chats, ticket.id) if store is not None else None
        card = build_card(factory, project, ticket, "done", take=take, shown_done=shown)
        return {**card, "doer": doer} if doer else card
    except Exception:
        _logger.warning("Couldn't read a done task's card", exc_info=True)
        return None


def post_completion_card(
    factory: FactoryRuntime, project: Project, task: Ticket, parts: Collection[str]
) -> bool:
    """Post the progress card for *parts*, done sub-tasks of *task* the chat hasn't been
    told of, in the chat that recorded it, from the board alone.

    No model writes it and no turn starts, so the chat says nothing else about the parts.
    Returns whether the chat is done with them: the card is there now, or never can be.
    """
    recorded = recording_chat(task)
    if not recorded:
        return True
    store = factory.conversation_store
    if store is None:
        return False
    chats = card_chats(factory, project, task.id, recorded)
    # Ones a card already listed, in either chat, say from the agent's own progress call.
    listing = set(parts) - _listed_ids(store, chats, task.id)
    if not listing:
        return True
    from omnigent.omni_agents.task_briefs import results

    _derived, sub_tasks = task_progress(factory, project, task)
    done = {
        sub_task.ref.ticket_id
        for sub_task in sub_tasks
        if sub_task.counted and sub_task.status == "done"
    }
    # What the listed parts delivered, each from its own final update.
    listed = [
        sub_task
        for sub_task in sub_tasks
        if sub_task.counted and sub_task.ref.ticket_id in listing and sub_task.status == "done"
    ]
    take, _said = results(factory, project, listed, keep_code=True)
    card = build_card(
        factory, project, task, "progress", take=take, shown_done=sorted(done - listing)
    )
    if not card["finished"]:
        return True
    return _write_card(factory, project, chats[0], card) != "failed"


def _ask_view(project: Project, ticket: Ticket, ask: Ask, title: str) -> dict[str, Any]:
    # Keyed by where the ask was raised, so a later question on the same ticket is new.
    at = ask.position if ask.position is not None else ask.raised_at
    return {
        "key": f"{ticket.id}:{at}",
        "ticket_id": ticket.id,
        "project_id": project.id,
        "number": ticket.number,
        "title": title,
        "reason": ask.reason,
        "question": ask.question,
        "options": list(ask.options),
        "needs_human": needs_human(ticket.labels),
        "position": ask.position,
    }


def open_asks(factory: FactoryRuntime, project: Project, task: Ticket) -> list[dict[str, Any]]:
    """The questions *task* and its readable sub-tasks wait on the person for, now."""
    asks: list[dict[str, Any]] = []
    stage = project_stages(factory_settings(project.config)).get(task.stage_id)
    # A finished task's leftover label asks nothing anymore.
    own = None if stage is not None and stage.is_complete else task_ask(factory, project, task)
    if own is not None:
        asks.append(_ask_view(project, task, own, task.title))
    _derived, sub_tasks = task_progress(factory, project, task)
    for sub_task in sub_tasks:
        # One on a board the chat's readers can't see stays in its Tasks row only.
        if (
            sub_task.status == "waiting"
            and sub_task.ask is not None
            and sub_task.ticket is not None
            and sub_task.editable
            and not sub_task.hidden
        ):
            asks.append(
                _ask_view(
                    sub_task.project or project,
                    sub_task.ticket,
                    sub_task.ask,
                    shown_title(sub_task.ticket.title),
                )
            )
    return asks


def _task_cards(
    store: ConversationStore, chat_id: str, ticket_id: str
) -> tuple[list[tuple[str, dict[str, Any]]], set[str], tuple[str, dict[str, Any]] | None, bool]:
    """The chat's cards for the task: its Waiting cards with their item ids, newest first; the
    questions settled; the newest New card with its item id; and whether any other progress
    card followed it."""
    page = store.list_items(chat_id, limit=_CARD_LOOKBACK, order="desc", type="resource_event")
    waiting: list[tuple[str, dict[str, Any]]] = []
    settled: set[str] = set()
    newest: tuple[str, dict[str, Any]] | None = None
    progressed = False
    for item in page.data:
        data = item.data
        if getattr(data, "resource_id", None) != ticket_id or getattr(
            data, "event_type", None
        ) not in (PROGRESS_CARD_EVENT_TYPE, _OUTCOME_EVENT_TYPE):
            continue
        resource = getattr(data, "resource", None)
        card = resource.get("card") if isinstance(resource, dict) else None
        if not isinstance(card, dict):
            continue
        state = card.get("state")
        if state in ("progress", "done") and newest is None:
            progressed = True
        if state == "new" and newest is None:
            newest = (item.id, card)
        ask = card.get("ask")
        if not isinstance(ask, dict) or not isinstance(ask.get("key"), str):
            continue
        if state in ("answered", "retired"):
            settled.add(ask["key"])
        elif state == "waiting":
            waiting.append((item.id, card))
    return waiting, settled, newest, progressed


#: Closing events this process already tried to post a Done line for, oldest first.
_OUTCOMES_TRIED: dict[str, None] = {}
_OUTCOMES_TRIED_MAX = 4096


def done_event(factory: FactoryRuntime, project: Project, task: Ticket) -> TicketEvent | None:
    """The event that moved *task* into its done stage, when the task is done now."""
    stage = project_stages(factory_settings(project.config)).get(task.stage_id)
    if stage is None or not stage.is_complete or stage.outcome != DONE:
        return None
    events = factory.tickets.list_events(project.id, task.id, newest_first=True, limit=50).items
    for event in events:
        changes = event.payload.get("changes")
        if event.kind == "updated" and isinstance(changes, dict) and "stage_id" in changes:
            return event if changes["stage_id"] == task.stage_id else None
    return None


#: Pages of an asking ticket's activity read for what settled its question.
_ANSWER_PAGES = 5


#: How a person's answer clears an ask: their reply, a sign-off, or the merge they approved.
_ANSWERED_BY = frozenset({"comment", "merge", *SIGN_OFFS})


def _same_question(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """Whether two asks on a ticket ask the same words, ignoring case and spacing, so a
    re-raise of the question doesn't rewrite its card."""
    words = _question_key(first.get("question"))
    return words is not None and words == _question_key(second.get("question"))


def _question_key(question: str | None) -> str | None:
    text = " ".join((question or "").split()).casefold()
    return text or None


def _settled_by(
    factory: FactoryRuntime, ask: dict[str, Any], *, before: int | None = None
) -> tuple[bool, str | None, str | None]:
    """Whether someone answered *ask* after it was raised, with the reply and the person
    who wrote it when a reply did; only activity before position *before* counts.

    A question that only went away wasn't answered: its label edited off or closed with its
    task, or its task dropped, moved on or unlinked.
    """
    position = ask.get("position")
    if not isinstance(position, int):
        return False, None, None
    cursor: str | None = None
    for _ in range(_ANSWER_PAGES):
        page = factory.tickets.list_events(
            ask["project_id"],
            ask["ticket_id"],
            after=cursor,
            since_position=position,
            limit=_ANSWER_LOOKBACK,
        )
        event: TicketEvent
        for event in page.items:
            payload = event.payload if isinstance(event.payload, dict) else {}
            if event.position <= position:
                continue
            if before is not None and event.position >= before:
                return False, None, None
            if event.kind == "comment" and payload.get("cleared_needs_human"):
                text = payload.get("text")
                reply = _clip(text, ANSWER_MAX_CHARS) if isinstance(text, str) else None
                author = event.actor.user_id if event.actor.agent_id is None else None
                return True, reply, author
            cleared_by = payload.get("cleared_by")
            if cleared_by == "comment":
                # The reply that cleared it is its own event, beside this one.
                continue
            if cleared_by in _ANSWERED_BY:
                return True, None, None
            changes = payload.get("changes")
            labels = changes.get("labels") if isinstance(changes, dict) else None
            if isinstance(labels, list) and needs_human(labels) is None:
                return False, None, None
        cursor = page.next_cursor
        if cursor is None:
            break
    return False, None, None


def _chat_person(factory: FactoryRuntime, chat_id: str) -> str | None:
    """The person whose chat *chat_id* is."""
    session = factory.session_conversation(chat_id)
    return factory.owner_of_session(session) if session is not None else None


def wake_saved(factory: FactoryRuntime, chat_id: str, stable_id: str) -> bool:
    """Whether the chat holds the wake turn *stable_id* for its host to run."""
    store = factory.conversation_store
    return store is not None and store.get_item(chat_id, stable_id) is not None


def _settle_card(
    factory: FactoryRuntime,
    project: Project,
    chat_id: str,
    live: tuple[str, str, dict[str, Any]],
    answered: bool,
    answer: str | None,
    author: str | None,
) -> bool:
    """Post the answered or no-longer-needed card for the Waiting card *live*, in the chat
    that holds it; returns whether it was written now."""
    holding, _item_id, card = live
    state = "answered" if answered else "retired"
    ask = dict(card["ask"])
    if answered:
        by_you = author is not None and author == _chat_person(factory, chat_id)
        ask.update(answer=answer, answered_by_you=by_you)
    return post_card(factory, project, holding, {**card, "state": state, "ask": ask})


def sync_task_cards(
    factory: FactoryRuntime,
    project: Project,
    task: Ticket,
    filed: FiledChats | None = None,
) -> int:
    """Bring the task's cards in the chats that hold them in line with the board; returns
    how many items it wrote.

    - The New card is posted once its plan lands, and follows the plan until a part
      finishes. A task worked with no plan has its question and Done cards.
    - Each new question gets a Waiting card, and each one asked no more is marked answered,
      or no longer needed when nothing answered it. A task has one open question at a time:
      a question put in the open one's place updates its card where it is, and the same
      words raised again are that card. A task the agent's chat filed itself
      gets the same cards in that chat as a recorded one.
    - Once the person opens their own chat about the task, its new cards go there, but the
      cards already in the recording chat count: nothing is posted twice, and a settled
      question is marked in the chat that holds its Waiting card.

    Ids come from the task and what each item says, so a repeat finds its item already there.

    :param filed: The filing chats the caller keeps across passes; a fresh one when omitted.
    """
    recorded = recording_chat(task) or (filed or FiledChats()).chat(factory, project, task)
    store = factory.conversation_store
    if not recorded or store is None:
        return 0
    chats = card_chats(factory, project, task.id, recorded)
    chat_id = chats[0]
    waiting: list[tuple[str, str, dict[str, Any]]] = []
    settled: set[str] = set()
    newest: tuple[str, str, dict[str, Any]] | None = None
    progressed = False
    for chat in chats:
        chat_waiting, chat_settled, chat_newest, chat_progressed = _task_cards(
            store, chat, task.id
        )
        waiting.extend((chat, item_id, card) for item_id, card in chat_waiting)
        settled |= chat_settled
        if newest is None and chat_newest is not None:
            newest = (chat, *chat_newest)
        progressed = progressed or chat_progressed
    written = 0
    # A question already carded is the task's first card; a New one after it would be late.
    if newest is None and not progressed and not waiting and not settled:
        card = build_card(factory, project, task, "new")
        stage = project_stages(factory_settings(project.config)).get(task.stage_id)
        if (
            card["total"] > 0
            and card["done"] == 0
            and (stage is None or not stage.is_complete)
            and not _heads_the_task(store, chat_id, task.id)
        ):
            written += post_card(factory, project, chat_id, card)
    elif newest is not None and not progressed:
        # The plan updates the New card where it is, not a second one in the other chat,
        # as does a question it counted being answered or withdrawn. One asked later has
        # its own Waiting card, so the count only comes down.
        new_chat, follows, shown = newest
        card = build_card(factory, project, task, "new")
        if (
            card["done"] == 0
            and (
                card.get("plan_ids") != shown.get("plan_ids", [])
                or card["questions"] < shown.get("questions", 0)
            )
            and not _heads_the_task(store, new_chat, task.id)
        ):
            written += post_card(factory, project, new_chat, card, follows=follows)
    asks = open_asks(factory, project, task)
    # A ticket has one open question, so its newest Waiting card is the one that shows it.
    current: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for chat, item_id, card in waiting:
        current.setdefault(card["ask"]["ticket_id"], (chat, item_id, card))
    for ask in asks:
        if ask["key"] in settled:
            continue
        live = current.get(ask["ticket_id"])
        if live is not None and live[2]["ask"]["key"] in settled:
            live = None
        if live is not None and live[2]["ask"]["key"] != ask["key"]:
            # A reply that came before this question settles the live card as answered,
            # even when no sync ran in between.
            answered, answer, author = _settled_by(factory, live[2]["ask"], before=ask["position"])
            if answered:
                written += _settle_card(factory, project, chat_id, live, answered, answer, author)
                live = None
        if live is None:
            card = build_card(factory, project, task, "waiting", ask=ask)
            written += post_card(factory, project, chat_id, card)
            continue
        holding, item_id, held = live
        if held["ask"]["key"] == ask["key"] or _same_question(held["ask"], ask):
            # The same question raised again is still the card that shows it.
            continue
        # A question put in the open one's place updates its card where it is.
        card = build_card(factory, project, task, "waiting", ask=ask)
        written += post_card(factory, project, holding, card, follows=item_id)
    # A ticket that stopped asking settles every Waiting card it has. The cards its newer
    # questions replaced are retired; the live one comes last, with the verdict, so the
    # card the person sees ends on it.
    asking = {ask["ticket_id"] for ask in asks}
    for ticket_id, live in current.items():
        if ticket_id in asking or live[2]["ask"]["key"] in settled:
            continue
        answered, answer, author = _settled_by(factory, live[2]["ask"])
        for chat, item_id, card in reversed(waiting):
            if (
                card["ask"]["ticket_id"] == ticket_id
                and item_id != live[1]
                and card["ask"]["key"] not in settled
            ):
                written += _settle_card(
                    factory, project, chat_id, (chat, item_id, card), False, None, None
                )
        written += _settle_card(factory, project, chat_id, live, answered, answer, author)
    closing = done_event(factory, project, task)
    if closing is not None and closing.id not in _OUTCOMES_TRIED:
        # The notifier writes this line too, under the same id, so whichever pass runs first
        # writes it and the other finds it there. Without this, a task closed while the
        # notifier skipped its event never gets a Done card.
        from omnigent.omni_agents.task_outcomes import outcome_item_id, post_outcome

        item_id = outcome_item_id(task.id, closing.id)
        if any(store.get_item(chat, item_id) is None for chat in chats):
            post_outcome(factory, project, closing)
        # Some closings never get a line here (another chat, a sync close); try each once.
        _OUTCOMES_TRIED[closing.id] = None
        while len(_OUTCOMES_TRIED) > _OUTCOMES_TRIED_MAX:
            _OUTCOMES_TRIED.pop(next(iter(_OUTCOMES_TRIED)))
    return written
