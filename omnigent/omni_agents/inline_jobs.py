"""A person's chat hands a long job off instead of holding the chat.

A turn the person started is a quick change while it's short. One still writing files
:data:`INLINE_JOB_WRITE_LIMIT_S` in is a job: its next write is refused, with a reason
telling the agent to record the rest as a task, with what's already done, so a worker
carries on and the chat is free again. Reads and searches stay allowed, so the agent
can write a good record. A person who asked for the work to be done in the chat keeps it
there.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnigent.turn_source import TURN_PERSON_STARTED_LABEL_KEY, marked_at, person_started

if TYPE_CHECKING:
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: How long a person's turn may keep writing files before its next write is refused.
INLINE_JOB_WRITE_LIMIT_S = 180.0

#: What a refused write says, as the agent reads it.
INLINE_JOB_MESSAGE = (
    "Not run: this has grown past a quick change, so it becomes a task and the chat "
    "stays free. Record the rest with omni_task_record, and put in it what's already "
    "done: the branch and the files you changed, so its worker carries on from there "
    "rather than starting over. Then reply with the line it returns. Don't ask the person "
    "how to run the rest: handing it off is your call."
)

#: What a question to the person says once this turn's write was refused, as the agent reads it.
INLINE_JOB_ASK_MESSAGE = (
    "Not asked: the rest of this job goes to a task without asking the person. Record it "
    "with omni_task_record, with what's already done, and reply with the line it returns."
)

#: The tool a native agent asks the person with.
_ASK_TOOL = "AskUserQuestion"

#: Measure outcomes: a write refused, or allowed because the person asked for the chat.
REFUSED = "refused"
OVERRIDDEN = "overridden"

#: The guard's own record on a session: its outcomes counted once per person's turn.
INLINE_JOB_GUARD_LABEL_KEY = "omnigent.inline_job_guard"
_OUTCOME_CODES = {REFUSED: "r", OVERRIDDEN: "o"}
#: Label values are capped at 256 characters; older turns drop off, the totals stay.
_GUARD_VALUE_MAX = 256
_GUARD_WRITE_TRIES = 3

_FILE_WRITE_TOOLS = frozenset({"Edit", "MultiEdit", "Write", "NotebookEdit", "apply_patch"})
_SHELL_TOOLS = frozenset({"Bash", "shell", "exec_command"})
_SHELL_WRITE = re.compile(
    r"\bgit\b(?:\s+-[Cc]\s+\S+)*\s+(?:"
    r"(?:commit|push|merge|rebase|cherry-pick|am|apply|restore|rm|mv)(?![\w-])"
    r"|reset\s+--hard|checkout\s+(?:-[bB]\b|--\s)|switch\s+-[cC]\b"
    r"|stash(?!\s+(?:list|show)\b))"
    r"|(?:^|[;&|(]\s*|\s)(?:cp|mv|rm|mkdir|touch|ln|truncate)\s"
    r"|\bsed\s+(?:-\w+\s+)*-i"
    r"|\btee\b"
    r"|(?<![\d&>=-])&?>>?\s*(?!&|/dev/null)[\w./~\"'-]",
    re.MULTILINE,
)
#: A person asking for the work in the chat: "just do it here", "do it in this chat".
_HERE = re.compile(
    r"\b(?:do|keep|run|handle|make|finish|fix)\s+(?:it|this|that|them|all of it|everything)"
    r"(?:\s+(?:right|yourself|now))?\s+(?:here|in (?:this|the) chat)\b"
    r"|\b(?:don'?t|do not|no need to) (?:make|create|record|file|open) (?:a |it as a )?task\b",
    re.IGNORECASE,
)
#: Messages read back for the person's latest one.
_MESSAGES_READ = 100


def writes_files(name: str, arguments: object) -> bool:
    """Whether a tool call named *name* with *arguments* changes files or a repo."""
    if name in _FILE_WRITE_TOOLS:
        return True
    if name not in _SHELL_TOOLS or not isinstance(arguments, Mapping):
        return False
    command = arguments.get("command") or arguments.get("cmd")
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    return isinstance(command, str) and _SHELL_WRITE.search(command) is not None


def asks_for_the_chat(text: str) -> bool:
    """Whether the person's message asks for the work to be done in the chat."""
    return _HERE.search(text) is not None


def _latest_person_message(
    store: ConversationStore, conversation_id: str
) -> tuple[str, float] | None:
    """The text and time of the latest message a person typed in the chat, if one is read."""
    from omnigent.entities.conversation import MessageData
    from omnigent.server.routes._sessions.helpers import _message_text

    page = store.list_items(conversation_id, limit=_MESSAGES_READ, order="desc", type="message")
    for item in page.data:
        data = item.data
        if (
            isinstance(data, MessageData)
            and data.role == "user"
            and (data.user_authored or data.sent_by_person)
            and data.origin is None
            and not data.is_meta
        ):
            return _message_text(data.content) or "", float(item.created_at)
    return None


#: A saved timer's hidden wake, which names the timer.
_TIMER_WAKE = re.compile(r"^\[System: timer (?P<id>[^\s\]]+) fired\]")
#: Wakes that start a turn on a schedule, and on a watched event.
_SCHEDULED_WAKES = ("[System: scheduled prompt fired]",)
_WATCH_WAKE_PREFIX = "[System: watch "


def latest_turn_start(
    store: ConversationStore, conversation_id: str
) -> tuple[str, str, float] | tuple[str, str | None] | None:
    """What started the chat's latest turn: the person's message or a wake.

    ``("person", text, sent_at)`` for the person's message, ``("schedule", timer_id)``
    for a timer, loop, automation run or scheduled wake (``timer_id`` names a saved
    timer, else ``None``), ``("watch", None)`` for a watched event, ``None`` when
    neither is read. Other agents' messages and server notes don't start a person's
    turn, so they are passed over.
    """
    from omnigent.entities.conversation import MessageData
    from omnigent.omni_agents.automations import AGENT_RUN_BRIEF_MARKER
    from omnigent.server.routes._sessions.helpers import _message_text

    page = store.list_items(conversation_id, limit=_MESSAGES_READ, order="desc", type="message")
    for item in page.data:
        data = item.data
        if not isinstance(data, MessageData) or data.role != "user":
            continue
        text = (_message_text(data.content) or "").strip()
        person = data.user_authored or data.sent_by_person
        if person and data.origin is None and not data.is_meta:
            return "person", text, float(item.created_at)
        if person:
            continue
        timer = _TIMER_WAKE.match(text)
        if timer is not None:
            return "schedule", timer["id"]
        if data.origin == "loop" or text in _SCHEDULED_WAKES or AGENT_RUN_BRIEF_MARKER in text:
            return "schedule", None
        if text.startswith(_WATCH_WAKE_PREFIX):
            return "watch", None
    return None


def allow_window(
    store: ConversationStore, conversation_id: str, seconds: float, *, now: float | None = None
) -> float:
    """*seconds* of reused "allow" answers, cut to end when a person's turn reaches the limit.

    A native hook that reuses an answer doesn't ask again, so a window running past the
    limit would let the turn's later writes through unchecked.
    """
    try:
        mark = store.get_labels(conversation_id, (TURN_PERSON_STARTED_LABEL_KEY,)).get(
            TURN_PERSON_STARTED_LABEL_KEY
        )
    except Exception:
        _logger.warning("Couldn't read the turn mark of %s", conversation_id, exc_info=True)
        return 0.0
    if mark is None:
        return seconds
    # A chat with an agent: a window opened before a person's turn must still end
    # by the time that turn could reach the limit.
    started = marked_at(mark)
    if not person_started(mark) or started is None:
        return min(seconds, INLINE_JOB_WRITE_LIMIT_S)
    left = started + INLINE_JOB_WRITE_LIMIT_S - (time.time() if now is None else now)
    return max(0.0, min(seconds, left))


def inline_job_verdict(
    store: ConversationStore,
    conversation_id: str,
    name: object,
    arguments: object,
    *,
    now: float | None = None,
) -> str | None:
    """:data:`REFUSED` or :data:`OVERRIDDEN` for a write late in a person's turn, else ``None``."""
    return inline_job_check(store, conversation_id, name, arguments, now=now)[0]


def inline_job_check(
    store: ConversationStore,
    conversation_id: str,
    name: object,
    arguments: object,
    *,
    now: float | None = None,
) -> tuple[str | None, float | None]:
    """The verdict on a write, and when the turn it timed started.

    The verdict is :data:`REFUSED` or :data:`OVERRIDDEN` for a write late in a person's turn,
    else ``None``.

    Only a turn a person's own message started in their chat with an agent is marked,
    so other sessions, and turns an automation or another agent started, pass. The clock
    runs from the person's latest message when that is newer than the mark, which a
    stopped turn can leave behind. Fails open: a label or message that can't be read
    leaves the call alone.
    """
    if not isinstance(name, str) or not writes_files(name, arguments):
        return None, None
    try:
        mark = store.get_labels(conversation_id, (TURN_PERSON_STARTED_LABEL_KEY,)).get(
            TURN_PERSON_STARTED_LABEL_KEY
        )
        started = marked_at(mark)
        if not person_started(mark) or started is None:
            return None, None
        now = time.time() if now is None else now
        if now - started < INLINE_JOB_WRITE_LIMIT_S:
            return None, None
        latest = _latest_person_message(store, conversation_id)
    except Exception:
        _logger.warning("Couldn't check a long chat turn in %s", conversation_id, exc_info=True)
        return None, None
    if latest is not None:
        text, sent_at = latest
        # A mark a stopped turn left behind doesn't time the person's next request.
        started = max(started, sent_at)
        if now - started < INLINE_JOB_WRITE_LIMIT_S:
            return None, None
        if asks_for_the_chat(text):
            return OVERRIDDEN, started
    _logger.info("Refused a late write in the person's turn in %s", conversation_id)
    return REFUSED, started


def asks_after_refusal(store: ConversationStore, conversation_id: str, name: object) -> bool:
    """Whether *name* asks the person a question in a turn whose write the guard refused.

    The refusal already decided the rest becomes a task, so asking how to run it only holds
    the person up. Fails open: a label that can't be read leaves the call alone.
    """
    if name != _ASK_TOOL:
        return False
    try:
        labels = store.get_labels(
            conversation_id, (TURN_PERSON_STARTED_LABEL_KEY, INLINE_JOB_GUARD_LABEL_KEY)
        )
        mark = labels.get(TURN_PERSON_STARTED_LABEL_KEY)
        started = marked_at(mark)
        if not person_started(mark) or started is None:
            return False
        _, turns = guard_record(labels.get(INLINE_JOB_GUARD_LABEL_KEY))
        if not turns or _OUTCOME_CODES[REFUSED] not in turns[-1][1]:
            return False
        latest = _latest_person_message(store, conversation_id)
    except Exception:
        _logger.warning("Couldn't check a question in %s", conversation_id, exc_info=True)
        return False
    if latest is not None:
        started = max(started, latest[1])
    # The guard counts a turn under the start it timed, so a refusal from an earlier turn
    # has an older start than this one.
    return turns[-1][0] >= int(started)


def guard_record(value: str | None) -> tuple[dict[str, int], list[tuple[int, str]]]:
    """Totals and recent turns from a session's guard label; empty for a missing or bad one.

    Each recent turn is its start time and the outcome codes it saw (``r`` refused,
    ``o`` overridden), oldest first.
    """
    totals = {REFUSED: 0, OVERRIDDEN: 0}
    turns: list[tuple[int, str]] = []
    if not value:
        return totals, turns
    try:
        parsed = json.loads(value)
        refused, overridden = parsed["n"]
        totals = {REFUSED: int(refused), OVERRIDDEN: int(overridden)}
        turns = [(int(turn), str(codes)) for turn, codes in parsed["t"]]
    except (ValueError, TypeError, KeyError):
        return {REFUSED: 0, OVERRIDDEN: 0}, []
    return totals, turns


def _guard_value(totals: Mapping[str, int], turns: list[tuple[int, str]]) -> str:
    while True:
        value = json.dumps(
            {"n": [totals[REFUSED], totals[OVERRIDDEN]], "t": [list(turn) for turn in turns]},
            separators=(",", ":"),
        )
        if len(value) <= _GUARD_VALUE_MAX or not turns:
            return value
        turns = turns[1:]


def record_inline_job_verdict(
    store: ConversationStore, conversation_id: str, verdict: str, turn_started: float
) -> None:
    """Count *verdict* on the session once per person's turn, so the scorecard can read it.

    *turn_started* is when the turn the guard timed began, as :func:`inline_job_check` gives
    it. A refused turn usually retries its write several times; it's one trigger. Never
    raises: losing a count must not change what the guard decided.
    """
    code = _OUTCOME_CODES.get(verdict)
    if code is None:
        return
    turn = int(turn_started)
    try:
        for _ in range(_GUARD_WRITE_TRIES):
            old = store.get_labels(conversation_id, (INLINE_JOB_GUARD_LABEL_KEY,)).get(
                INLINE_JOB_GUARD_LABEL_KEY
            )
            totals, turns = guard_record(old)
            if turns and turns[-1][0] == turn:
                if code in turns[-1][1]:
                    return
                turns[-1] = (turn, turns[-1][1] + code)
            else:
                turns.append((turn, code))
            totals[verdict] += 1
            if store.set_labels_if_match(
                conversation_id,
                {INLINE_JOB_GUARD_LABEL_KEY: old},
                {INLINE_JOB_GUARD_LABEL_KEY: _guard_value(totals, turns)},
            ):
                return
        _logger.warning(
            "Couldn't count the long-turn guard in %s: it kept changing", conversation_id
        )
    except Exception:
        _logger.warning("Couldn't count the long-turn guard in %s", conversation_id, exc_info=True)
