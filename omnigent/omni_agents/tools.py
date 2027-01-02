# Before editing, read CLAUDE.md in this directory.
"""An Omni Agent's own tools: record a task, make another agent, edit its mandate and
manage its budget.

:class:`OmniTaskTools` is a Factory tool provider, so its tools are served next to the
board tools on the same ``omnigent_factory`` MCP service and reach native harnesses
over the same bridge. Both refuse outside an agent's project.

- ``omni_task_record``: a task is an ordinary ticket on the agent's own board, labeled
  ``omni-task``, filed through Factory's ``ticket_create`` tool, so the same authority,
  audit and requester rules apply.
- ``omni_agent_create``: a new private agent for a different kind of work. It has the
  creating agent's owner and, copied once at creation, its Managers; it nests under its
  creator, is turned on, and lets its creator's board file work on it.
- ``agent_list``: the person's other agents, each with what it takes on, its owner,
  Managers, and the person's own thread with it, made on first use, so a chat
  reaches the agent with ``sys_session_message`` under the usual thread rules. In the
  agent's role sessions it lists, without threads, the owner's agents the turn's person
  holds at Editor or above, and whether this board may file on each.
- ``omni_agent_use``: lets this board file on one of the owner's existing agents, for its
  Lead or its back office working a task.
- ``omni_share_review_done``: records that the owner's chat showed its one-time review
  of a newly shared agent (see :mod:`omnigent.omni_agents.preferences`), so it stops.
- ``omni_mandate_edit``: changes one section or bullet of the agent's mandate (see
  :mod:`omnigent.omni_agents.mandate_edits`) and saves the result through Factory's
  ``mandate_propose`` tool, called in-process because the agent's board refuses that tool
  over MCP. There it writes at once with the same access check, history and Undo as any
  other change the agent makes to its mandate.
- ``omni_agent_budget``: this month's spend, and setting or removing the monthly limit,
  for the agent's owner and Managers, the same people the Settings page lets do it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import weakref
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from omnigent.db.utils import now_epoch
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory import agent_spend
from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.priority import priority_level, priority_title
from omnigent.factory.role_guidance import HANDED_OFF_LABEL_KEY
from omnigent.factory.role_memory import copy_role_memory
from omnigent.factory.signoffs import label_values
from omnigent.factory.stall import WAIT_FOR_GO, WAITING_LABEL
from omnigent.factory.tools import FactoryTools
from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY, agent_block
from omnigent.omni_agents import board_sources as omni_board_sources
from omnigent.omni_agents import budget as omni_budget
from omnigent.omni_agents import sources as omni_sources
from omnigent.omni_agents.auditor import ensure_auditor
from omnigent.omni_agents.back_office import BACK_OFFICE_SETUP_FAILED, ensure_back_office
from omnigent.omni_agents.categories import (
    CATEGORY_CHIP_CHARS,
    CATEGORY_LABEL,
    CATEGORY_MAX_CHARS,
    RECENT_TICKETS,
    categories_in_use,
    settled_category,
)
from omnigent.omni_agents.entries import entry_details
from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AGENT_LIST_TOOL_NAME,
    AGENT_USE_TOOL_NAME,
    BUDGET_PAUSED_NOTE,
    BUDGET_TOOL_NAME,
    DESCRIBE_TOOL_NAME,
    GENERIC_AGENT_NAMES,
    HAND_OFF_LINK_TOOL_NAME,
    INTRODUCE_TOOL_NAME,
    MANDATE_TOOL_NAME,
    PROGRESS_TOOL_NAME,
    SCALE_UP_TOOL_NAME,
    SESSION_MESSAGE_TOOL_NAME,
    SOURCES_TOOL_NAME,
    TASK_TOOL_NAME,
)
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_HELD_LABEL,
    HAND_OFF_REF_LABEL,
    HAND_OFF_SENT_AT_LABEL,
    HAND_OFF_THREAD_LABEL,
    STUCK_VIA_LABEL,
    TAKEN_OVER_AT_LABEL,
    hand_off_delivered,
    hand_off_failure_reason,
    hand_off_held,
    hand_off_item_id,
    hand_off_progress,
    hand_off_stall_reason,
    hand_off_still_stalled_reason,
    held_record,
    record_hold,
    same_chat_duplicate,
)
from omnigent.omni_agents.mandate_edits import (
    MANDATE_TARGET_TOKENS,
    SKILL_IN_MANDATE_REFUSAL,
    MandateEdit,
    access_role,
    apply_mandate_edit,
    level_role,
    mandate_size,
    mentions_skills,
    names_a_skill,
    over_target_note,
    seeded_mandate,
    worker_description_refusal,
    worker_mandate_refusal,
)
from omnigent.omni_agents.memory import PREFERENCES_LEAF, SHARE_REVIEWED_FLAG
from omnigent.omni_agents.notice import (
    post_recording_notice,
    post_recording_settled,
    record_first_task_notice,
    recording_line,
)
from omnigent.omni_agents.preferences import SHARE_REVIEW_TOOL_NAME, share_review_pending
from omnigent.omni_agents.progress_cards import (
    NEXT_MAX_CHARS,
    TAKE_MAX_CHARS,
    build_card,
    card_chats,
    post_card,
    post_new_card,
    shown_done_ids,
)
from omnigent.omni_agents.scope import (
    TASK_LABEL_KEY,
    acting_for,
    agent_project_id,
    front_lead_scope,
    is_task,
    is_team_session,
    message_refusal,
    ticket_in_scope,
)
from omnigent.planes.project_records import (
    AUDITOR_IDENTITY_UUID,
    BACK_OFFICE_IDENTITY_UUID,
    LEAD_IDENTITY_UUID,
    api_identity_id,
    factory_enabled,
    factory_settings,
    identity_key,
    validate_mandate,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_OWNER, level_satisfies

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent.entities import Conversation, Project
    from omnigent.factory.access import FactoryCaller
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.omni_agents.task_source import TaskSource
    from omnigent.planes.project_records import ProjectIdentity, Ticket
    from omnigent.server.omni_agents import OmniAgent, OmniAgentService, OmniAgentThreads
    from omnigent.stores.permission_store import PermissionStore

_DESCRIPTION_MAX_CHARS = 2800

_logger = logging.getLogger(__name__)


def _receipt_id(result: dict[str, Any]) -> str | None:
    """The task id in a record call's receipt, or ``None`` when it has none."""
    output = result.get("result", {}).get("output")
    try:
        receipt = json.loads(output) if isinstance(output, str) else None
    except ValueError:
        return None
    task_id = receipt.get("id") if isinstance(receipt, dict) else None
    return task_id if isinstance(task_id, str) else None


class _RecordStages:
    """How long each step of one record call took, logged as a single line.

    The chat waits on the whole call before its reply shows, so a slow record is found by
    which step holds it up.
    """

    def __init__(self) -> None:
        self._start = time.monotonic()
        self._last = self._start
        self._stages: list[tuple[str, float]] = []

    def mark(self, stage: str) -> None:
        """End *stage*, timed from the previous mark."""
        now = time.monotonic()
        self._stages.append((stage, now - self._last))
        self._last = now

    def log(self, conversation_id: str, outcome: str) -> None:
        """Log every stage's time and the total, in milliseconds."""
        stages = " ".join(f"{name}={seconds * 1000:.0f}" for name, seconds in self._stages)
        total = (time.monotonic() - self._start) * 1000
        _logger.info(
            "Task record timing: chat=%s outcome=%s total_ms=%.0f %s",
            conversation_id,
            outcome,
            total,
            stages,
        )


#: Names the agent doing an Omni task when it isn't the agent that recorded it.
VIA_LABEL_KEY = HANDED_OFF_LABEL_KEY
#: The session of another agent that asked for a task, which hears how it goes.
ASKED_BY_LABEL_KEY = ASKED_BY_LABEL


#: Why a hand-off wasn't sent when its thread can't take more input yet.
HAND_OFF_BUSY = "its thread is busy taking other work"
#: Why one wasn't sent when this server can't start turns at the moment.
HAND_OFF_NO_DELIVERY = "this server can't start a turn in its thread"
#: Reasons a held hand-off stays held and is tried again on the next pass.
HAND_OFF_TEMPORARY_FAILURES = frozenset({HAND_OFF_BUSY, HAND_OFF_NO_DELIVERY})
#: How long recording a hand-off waits for its delivery before the reply goes out without
#: it. A delivery that answers at once still reports its failure in the reply; a slow one
#: is settled in the background, and a failure there flags the task Stuck as before.
HAND_OFF_REPLY_WAIT_S = 2.0


#: A hand-off reference: the asking chat's ticket, as ``project:ticket``.
HAND_OFF_REF_PATTERN = r"^[0-9A-Za-z_-]{1,64}:[0-9A-Za-z_-]{1,64}$"


def _thread_workspace(
    saved: object, chat_workspace: str | None, *, placed: bool, same_host: bool
) -> str | None:
    """Where a thread started from another chat runs: the agent's saved folder, else the chat's.

    An agent's own folder is home-relative, so it's used only when it can be resolved on the
    thread's host: next to the chat's folder when that's an agent folder on the same host.
    """
    from omnigent.omni_agents.folders import is_agent_folder

    if is_agent_folder(saved):
        if same_host and chat_workspace:
            parent, _, _leaf = chat_workspace.rstrip("/").rpartition("/")
            if parent.endswith("/omni-agents"):
                return f"{parent}/{str(saved).rsplit('/', 1)[-1]}"
        saved = None
    if not placed:
        return chat_workspace
    return saved if isinstance(saved, str) else None


class TaskRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        min_length=1,
        max_length=160,
        description=(
            "The task in the asker's own words, short enough for a title. An open-ended ask to "
            "find and fix things, even one that is your whole job, is titled as its first look "
            '("Initial investigation: …"), never as finding and fixing them.'
        ),
    )
    details: str = Field(
        default="",
        max_length=_DESCRIPTION_MAX_CHARS,
        description=(
            "Anything more they said: context, constraints, answers to questions, and the "
            "defaults you chose for anything they left open, each as a plain sentence the "
            'person would say, never under a label such as "Default assumed:".'
        ),
    )
    handed_to: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=(
            f"The id of the agent from {AGENT_LIST_TOOL_NAME} that does this task, when it "
            "isn't you. Left out, your own workers do it. This call sends that agent the "
            "request, so don't send it again."
        ),
    )
    asked_by_session: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{32}$",
        description=(
            "When another agent's message asked for this, the session id from that "
            "message's header, so the task names that agent and you can tell it later. "
            "Never write the id in details."
        ),
    )
    hand_off_ref: str | None = Field(
        default=None,
        pattern=HAND_OFF_REF_PATTERN,
        description=(
            "With `asked_by_session`: the hand-off reference that message gives, exactly, "
            "so the asking agent's task follows this one."
        ),
    )
    category: str | None = Field(
        default=None,
        min_length=1,
        max_length=CATEGORY_MAX_CHARS,
        description=(
            "One or two words for the kind of work this is, at most "
            f'{CATEGORY_CHIP_CHARS} characters, such as "Incidents", "Releases" or '
            '"Upgrades". Reuse one of the board\'s `categories` when it covers the work; '
            "name a new one only when none does."
        ),
    )
    why: str = Field(
        default="",
        max_length=200,
        description=(
            "In a few words, why that agent or your own workers: the person named it, its "
            "description fits, or none fits. Never shown to the person."
        ),
    )
    priority: Literal["urgent", "high", "medium", "low"] | None = Field(
        default=None,
        description=(
            "The task's priority, only when the person made it clear: urgent for "
            '"urgent", "ASAP", "right away" or an outage; low for "no rush" or '
            '"whenever". A hand-off message\'s Priority line counts too. Left out otherwise.'
        ),
    )
    take_over: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=(
            'The id of this chat\'s hand-off that a "[System: Hand-off not started …]" or '
            '"[System: Hand-off failed]" note names, to give that same task to your own '
            "workers instead. Nothing new is filed."
        ),
    )
    wait_for_go: bool = Field(
        default=False,
        description=(
            "True when the person said not to start it until they say so. Nothing starts "
            "until then. When they say go, remove its `waiting` label with "
            "`omnigent_factory__ticket_update`; that starts it."
        ),
    )
    source_url: str | None = Field(
        default=None,
        max_length=2048,
        description="When a watched item prompted this, such as a message or issue: its link.",
    )
    source_author: str | None = Field(
        default=None,
        max_length=200,
        description="That item's author or sender.",
    )
    source_quote: str | None = Field(
        default=None,
        max_length=2000,
        description="That item's opening words, as written.",
    )

    @field_validator("priority", mode="before")
    @classmethod
    def _board_spelling(cls, value: Any) -> Any:
        # The board takes any case and "none"; a model writing either still files the task.
        if isinstance(value, str):
            value = value.strip().lower()
            return None if value == "none" else value
        return value


def hand_off_request(
    chat_id: str,
    agent_name: str,
    number: int,
    title: str,
    details: str,
    priority: str | None,
    reference: str | None = None,
) -> str:
    """The message a handed-off task sends into the receiving agent's thread.

    Its Priority line is what lets the receiver file the task at the same level. Its
    *reference*, the chat's ticket as ``project:ticket``, goes on the task the receiver files,
    which is how the server links the two at once.
    """
    from omnigent.server.session_orchestration import PEER_MESSAGE_PREFIX

    details = details.strip()
    level = priority_title(priority_level(priority)) if priority else None
    return (
        f"{PEER_MESSAGE_PREFIX}{chat_id}]\n"
        f"{agent_name} recorded this as T-{number} and handed it to you.\n\n"
        f"{title}\n\n"
        + (f"{details}\n\n" if details else "")
        + (f"Priority: {level}. File it with that priority.\n\n" if level else "")
        + (
            f"Hand-off reference: {reference}. Pass it as `hand_off_ref` when you file it.\n\n"
            if reference
            else ""
        )
        + hand_off_ask(number)
    )


_SCHEMA = {
    "name": TASK_TOOL_NAME,
    "description": (
        "Record a task someone gave this Omni Agent, as one ticket on the agent's board. "
        "Returns the ticket's id, number and title, and `reply`: the one hand-off line to "
        "send back as is, adding no task number. Never say the task exists before this "
        "returns its number. The task and your reply hold only the steps the person asked "
        "for: a check or final-call step they didn't ask for (\"you'll check each grade and "
        'make the final call") is a question you may ask, never stated as the plan. '
        "An open-ended ask, to find what's wrong somewhere and fix it "
        "with no list yet, even when that is your whole job, is recorded as its first "
        'concrete look, never as the ask or your own job restated: "Initial investigation: '
        'which checkout errors fire and why", with '
        "their ask in `details`. Its result says what was found and proposes a plan; load "
        "`omni-tasks` to size the work. Pieces of work you can make or set up that the person "
        'says they need, such as "a sign-up sheet and a reminder to parents", are the ask even '
        'when the message ends "where do I start?": record them in this turn, each piece a step '
        'in `details`, never a plan ending "which should I start on?". How-to advice on a goal '
        "of their own, such as learning a language, stays an answer. When they asked for a "
        "reminder, set one for yourself in the same turn with `sys_scheduled_task_create`, "
        "once on its date (`COUNT=1`), to bring them anything to send then; if a one-time "
        "automation is refused, say so and make none that repeats. "
        "On the person's first task, if someone else manages "
        "the agent, `notice` is the privacy note the chat already shows them; don't repeat "
        "it. With "
        "`handed_to`, the task is "
        "labeled for that agent and "
        "the request is sent into the person's thread with it (`handed_to.session_id`), "
        "starting a turn there. A delivery that answers in a few seconds sets `delivered`: "
        "false, with `reply` saying why, when it couldn't be, and the task is marked Stuck. "
        "A slower one leaves `delivered` out, and a failure there marks the task Stuck later. "
        "Exception: when the person says the job itself spans weeks with several people, "
        "and you keep it (no `handed_to`), call `omni_task_scale_up` on it next with their "
        "ask as `handoff`, before replying, then send `reply`'s first sentence and the "
        "`announcement`, nothing more. Never guess that scale yourself; agents or workers "
        "never count as people, and wanting more agents or parallel work never counts. "
        "When you can't tell from the ask whether a job you keep needs a project, don't scale "
        "it up: after `reply`, ask in one line with your guess (\"I'd keep this as one task "
        'with a few sub-tasks; want a project instead?"). '
        "Only works in an Omni Agent's sessions."
    ),
    "inputSchema": TaskRecord.model_json_schema(),
}

_MANDATE_SCHEMA = {
    "name": MANDATE_TOOL_NAME,
    "description": (
        "Change one section (by its heading), one bullet (by its text), or the unheaded "
        "paragraph it opens with, of this Omni Agent's mandate, leaving the rest as it is. "
        "When a new rule contradicts an old one, change the old one rather than adding "
        "beside it. The mandate holds standing rules "
        f"only, in about {MANDATE_TARGET_TOKENS:,} tokens. Returns its new size, and a "
        "`note` when it's over that target, and `saved`: false when it was proposed for "
        "a person to accept instead. Never rewrite the whole text. Over the target, tidy "
        "it before adding more: merge rules that overlap and move procedures, reference "
        "material and facts into memory. Managers see each change in the mandate's history "
        "and can undo it. Only a Manager can change it: in a person's chat, that person; "
        "on a task, the person it's for. Otherwise it's refused. Only works in an Omni "
        "Agent's sessions."
    ),
    "inputSchema": MandateEdit.model_json_schema(),
}


_SHARE_REVIEW_SCHEMA = {
    "name": SHARE_REVIEW_TOOL_NAME,
    "description": (
        "Record that you showed the owner the one-time review of this newly shared "
        "agent's mandate and preferences, so it isn't asked again. Only the owner's chat "
        "may call it, and only while that review is in its instructions."
    ),
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
}


class AgentIntroduce(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The server's name limit: a name a person chose or the first message named can be longer.
    name: str = Field(
        min_length=1,
        max_length=120,
        description=(
            "Your job in two or three words, in title case, such as Alert Triage. "
            'Never "Agent", "Assistant" or "New agent".'
        ),
    )
    icon: str = Field(description="The pixel avatar from the list that suits your job.")
    description: str = Field(
        min_length=1,
        max_length=200,
        description="One line on what you're for, in the person's terms.",
    )
    instructions: str = Field(
        default="",
        max_length=4000,
        description=(
            "Your starting standing rules, drawn only from what the person asked or clearly "
            'implied: what you do and how. A limit, such as a "never", a "without my OK" '
            "or a step where they review or make the final call, only when the person "
            "stated it, in their words: the app's own approval rules apply without being "
            "written here, and a step you'd only suggest is never saved here: you may offer it "
            "in your reply as a question, never state it as how you'll work. Write each job as "
            'one line with the limits given for that job on the same line ("- Each weekday '
            "at 9, summarize new incidents; don't page anyone after 10pm\"), not on a line "
            "of their own, so they cover only that job. A rule given for all your work gets "
            "its own line. Only on "
            "your first naming. They're saved as bullets under a heading, unless you give "
            f"headings of your own. Later changes go through {MANDATE_TOOL_NAME}."
        ),
    )


def _introduce_schema() -> dict[str, Any]:
    from omnigent.server.omni_agents import AGENT_ICONS

    schema = AgentIntroduce.model_json_schema()
    schema["properties"]["icon"]["enum"] = list(AGENT_ICONS)
    return {
        "name": INTRODUCE_TOOL_NAME,
        "description": (
            "Set your own name, icon, one-line description and starting instructions. The "
            "person's header and Agents list show the name and icon at once. Only in a "
            "person's chat with you, for its owner or a Manager. Returns your new name and "
            "icon. Call it right after your first line to the person, never before it. "
            "If your purpose is ongoing and you have no watches yet, set them up now "
            "(load the `omni-new-agent` skill). "
            "Only works in an Omni Agent's sessions."
        ),
        "inputSchema": schema,
    }


class AgentDescribe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(
        min_length=1,
        max_length=200,
        description="One line on what you're for, in the person's terms.",
    )

    @field_validator("description")
    @classmethod
    def _one_line(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("description must not be blank")
        if len(text.splitlines()) > 1:
            raise ValueError("description must be one line")
        return text


def _describe_schema() -> dict[str, Any]:
    return {
        "name": DESCRIBE_TOOL_NAME,
        "description": (
            "Set your one-line description, which the person's header and Agents list show, "
            "when they give you a standing job or say what you're for. Needs Editor access: "
            "the owner or an Editor or Manager in a person's chat, or a task whose requester "
            "is one. Only works in an Omni Agent's sessions."
        ),
        "inputSchema": AgentDescribe.model_json_schema(),
    }


#: A specialty's kind of work as a short slug, which picking and making one both return.
SPECIALTY_KIND_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
SPECIALTY_KIND_MAX_CHARS = 40


def specialty_kind(name: str) -> str:
    """The kind slug a specialist named *name* gets when none is given."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    return slug[:SPECIALTY_KIND_MAX_CHARS].strip("-") or "work"


_KIND_HELP = (
    'The kind of work it does, as a short lowercase slug such as "code-review". '
    "Defaults to one made from its name."
)


class AgentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=120,
        description='A short name for the kind of work, e.g. "Deploys".',
    )
    description: str = Field(
        default="",
        max_length=500,
        description="One line on what it's for.",
    )
    instructions: str = Field(
        default="",
        max_length=16_000,
        description=(
            "Its starting mandate: what it does and how, from what the person asked. A "
            "limit, or a step where they review or make the final call, only when the "
            "person stated it, in their words: the app's own approval rules apply without "
            "being written here, and a step you'd only suggest is never saved here: you may "
            "offer it in your reply as a question, never state it as how you'll work. "
            "Write each job as one line with the "
            'limits given for that job on the same line ("- Each weekday at 9, summarize new '
            "incidents; don't page anyone after 10pm\"), not on a line of their own, so they "
            "cover only that job. A rule given for all its work gets its own line. With "
            "from_role, leave it empty to start from the role's instructions."
        ),
    )
    kind: str | None = Field(
        default=None,
        max_length=SPECIALTY_KIND_MAX_CHARS,
        pattern=SPECIALTY_KIND_PATTERN,
        description=_KIND_HELP,
    )
    from_role: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=(
            "A role's id from identity_list, to turn that role into this agent: it starts "
            "with the role's instructions and memory. Entries citing a source everyone "
            "can see are shared; the rest go to your person's own memory. The role stays "
            "until a person retires it."
        ),
    )


_CREATE_SCHEMA = {
    "name": AGENT_CREATE_TOOL_NAME,
    "description": (
        "Make a new Omni Agent for a kind of work that needs its own process, instead of "
        "a second board. It's private: it gets this agent's owner and Managers, and nests "
        "under this agent. It's turned on and this agent's board may file tickets on it "
        "with project_ticket_file. For recurring work, aim its automation at it by passing "
        "its id as project_id to sys_scheduled_task_create. Make it right away, even while "
        "details such as which repos or sources are open: list them in `instructions` so its "
        "first run asks them once, on its board, never before it's made. Returns its id, name, "
        "`kind`, managers and `announcement`: the one line to tell the person. Only works in "
        "an Omni Agent's sessions."
    ),
    "inputSchema": AgentCreate.model_json_schema(),
}


class AgentList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "An agent from the list. Gets the person's thread with it in session_id, "
            "starting one if they have none."
        ),
    )
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description=(
            "An agent's name as the person said it or the sidebar shows it, in any case. "
            "Every match is listed with the person's thread with it in session_id, "
            "started if they have none; ask which when there are several."
        ),
    )

    @model_validator(mode="after")
    def _one_way_to_pick(self) -> AgentList:
        if self.agent_id is not None and self.name is not None:
            raise ValueError("Pass agent_id or name, not both")
        if self.name is not None and not self.name.strip():
            raise ValueError("name is blank")
        return self


def _agent_name_key(name: str) -> str:
    """A name as people say it: any case, with runs of spaces read as one."""
    return " ".join(name.split()).casefold()


_LIST_SCHEMA = {
    "name": AGENT_LIST_TOOL_NAME,
    "description": (
        "The person's other Omni Agents, and those shared with them as Editor or Manager: "
        "id, name, description, `intake` (what it takes on and how to ask), `access` "
        "(owner, editor or manager), `owner`, `managers` and `session_id`, the person's "
        "own thread with it, started on first use. "
        "Pass agent_id, or the name the person called it, to list just that agent. "
        "Reach the agent "
        "by sending its session_id a message with "
        f"{SESSION_MESSAGE_TOOL_NAME}. In this agent's own role sessions it lists the "
        "owner's agents with `can_file` instead of a thread: file work on one with "
        f"project_ticket_file, after {AGENT_USE_TOOL_NAME} when `can_file` is false."
    ),
    "inputSchema": AgentList.model_json_schema(),
}


class AgentUse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=64, description="An agent from agent_list.")
    kind: str | None = Field(
        default=None,
        max_length=SPECIALTY_KIND_MAX_CHARS,
        pattern=SPECIALTY_KIND_PATTERN,
        description=_KIND_HELP,
    )


_USE_SCHEMA = {
    "name": AGENT_USE_TOOL_NAME,
    "description": (
        "Pick one of the owner's existing Omni Agents as the specialist for a kind of "
        "work, and let this agent's board file tickets on it with project_ticket_file, "
        "as making it here would. Returns its id, name and `kind`. Needs Manager access "
        "to both agents; only for this agent's Lead, or its back office working a task."
    ),
    "inputSchema": AgentUse.model_json_schema(),
}

#: What every listed agent is sent and sends back, whatever it takes on.
AGENT_INTAKE = (
    f"Hand it work with {TASK_TOOL_NAME}'s `handed_to`, which sends it the work in the "
    "person's words, your task number, and a request for word back. It records the "
    "task on its own board, replies with its task number, and messages you again when "
    "the task finishes or is waiting on someone."
)
NOT_A_PERSONS_CHAT = f"{AGENT_LIST_TOOL_NAME} only works in a person's chat with an agent"
#: How a team session hands a listed agent work: a ticket on its board.
TEAM_AGENT_INTAKE = (
    "File work on it with project_ticket_file(project_id=<its id>), naming your task. "
    f"When `can_file` is false, call {AGENT_USE_TOOL_NAME} first."
)
#: Roles that run the board itself, which never become agents.
USE_NEEDS_LEAD_OR_BACK_OFFICE = (
    f"Only this agent's Lead, or its back office working a task, may call {AGENT_USE_TOOL_NAME}"
)
BOARD_ROLES_STAY = "That role runs this board, so it stays a role"
UNKNOWN_AGENT = "Agent not found"
#: Why picking an agent this one has no link to is refused. A copy of another agent's
#: instructions names that agent's real team, and must not file or ask on their boards.
USE_NOT_LINKED = (
    "{name} has no link to this agent: neither this agent nor the agent that made it made "
    "{name}, {name} doesn't take work from it, and no person named it for this work. Don't "
    "file or ask on its board. Ask the person in your own chat whether to use it."
)
#: The receipt's note when the back office's task now asks whether it may use the agent.
USE_ASKED = (
    "This task now asks its person whether {name} may take this agent's work. Don't file or "
    "ask on {name}'s board meanwhile. When they answer Allow, call {tool} again."
)
USE_DECLINED = (
    "A person answered Don't allow to using {name} for this agent. Don't file or ask on its "
    "board; do the work another way or ask the person in your own chat."
)


def _names_agent(text: str, agent: OmniAgent) -> bool:
    """Whether *text* names *agent* by its whole name or its id."""
    name = agent.project.name.strip()
    pattern = rf"(?<!\w){re.escape(name)}(?!\w)" if name else None
    return agent.id in text or (
        pattern is not None and re.search(pattern, text, re.IGNORECASE) is not None
    )


class BudgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["show", "set", "remove"] = Field(
        default="show",
        description="`show` this month's spend, `set` the monthly limit, or `remove` it.",
    )
    limit_usd: float | None = Field(
        default=None,
        gt=0,
        le=1_000_000,
        description="The monthly limit in dollars, for `set`.",
    )


_BUDGET_SCHEMA = {
    "name": BUDGET_TOOL_NAME,
    "description": (
        "Show this Omni Agent's spend this month, or set or remove its monthly spend "
        "limit. Spend is approximate: every session on the agent's board, at known model "
        "prices. Returns `summary`, the one line to tell the person, plus the amounts in "
        "micro-dollars. Needs Manager access; only works in an Omni Agent's sessions."
    ),
    "inputSchema": BudgetRequest.model_json_schema(),
}


_TASK_NUMBER_PATTERN = r"^[Tt]-?[1-9][0-9]{0,14}$"


class HandOffLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str = Field(
        pattern=_TASK_NUMBER_PATTERN,
        description="The handed-off task's number on this agent's board, as T-12.",
    )
    their_task: str = Field(
        pattern=_TASK_NUMBER_PATTERN,
        description="The number of the receiving agent's own task for it, as T-3.",
    )


def _task_number(reference: str) -> int:
    return int(reference.lstrip("Tt-"))


_HAND_OFF_LINK_SCHEMA = {
    "name": HAND_OFF_LINK_TOOL_NAME,
    "description": (
        "Record which of the receiving agent's tasks one of this chat's handed-off tasks is, "
        'when the person says so ("T-12 is Builder\'s T-3"). Call it in that turn, without '
        "asking; never on your own guess or on another agent's word. The task then follows "
        "that one: it shows its number, starts when it starts and closes when it finishes. "
        "Returns `summary`, the one line to tell the person. Only works in the person's own "
        "chat with an Omni Agent."
    ),
    "inputSchema": HandOffLink.model_json_schema(),
}


class TaskProgressPost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str = Field(
        pattern=_TASK_NUMBER_PATTERN,
        description="The task's number on your board, as T- and its number.",
    )
    take: str = Field(
        min_length=1,
        max_length=TAKE_MAX_CHARS,
        description=(
            "Your take in a sentence or two of markdown: what the finished part means for "
            "the person, linking any files it made."
        ),
    )
    next: str | None = Field(
        default=None,
        max_length=NEXT_MAX_CHARS,
        description="What happens next, when it isn't simply the next sub-task.",
    )


_PROGRESS_SCHEMA = {
    "name": PROGRESS_TOOL_NAME,
    "description": (
        "Post one progress card in this chat for a task it recorded, after a sub-task of it "
        "finished and that's news to the person. The server fills in the count, what "
        "finished and what's next; one card can cover several finished parts. The New and "
        "Done cards are posted for you."
    ),
    "inputSchema": TaskProgressPost.model_json_schema(),
}


class TaskScaleUp(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(
        min_length=1,
        max_length=64,
        description="The id of the task on this agent's board, as its ticket has it.",
    )
    handoff: str | None = Field(
        default=None,
        max_length=4000,
        description=(
            "For the project's lead, in plain words: what the person asked for and what "
            "they've already told you about it, such as answers to your questions."
        ),
    )


_SCALE_UP_SCHEMA = {
    "name": SCALE_UP_TOOL_NAME,
    "description": (
        "Make a task on this agent's board that has grown into a project, or one just "
        "recorded that already is that large: its own page, board and lead, owned by "
        "this agent's owner, with the task's outcome as its mandate. Only for a large "
        "effort over weeks that needs its own plan, team and page; never because the "
        "person wants more agents, speed or parallel work on it, "
        "which its workers split into sub-tasks on this board. The task links to the "
        "project, its open sub-tasks move to the project's board with their roles, and "
        "the project's lead starts with them and `handoff` and coordinates them from then "
        "on. One way only. Calling it again returns the same project and passes a "
        "new `handoff` to its lead: that's how a later ask about the task reaches the "
        "lead. Returns project_id, project_name "
        "and `announcement`: the one line to tell the person, or null when the task "
        "already was a project. Never try to undo it or remove the task's `project` "
        "label. Needs Manager access; only works in an Omni Agent's sessions."
    ),
    "inputSchema": TaskScaleUp.model_json_schema(),
}

_SOURCES_SCHEMA = {
    "name": SOURCES_TOOL_NAME,
    "description": (
        "Check the owner's work sources: open pull requests waiting on their review, "
        "chat messages and mail that ask something of them, and meetings that need prep. Returns "
        "each source with `connected`, `via` (how it's read), `how_to_connect` for one "
        "that isn't, GitHub's waiting pull requests as `items`, and `summary`, one line "
        "naming what's connected. Read chat, calendar and mail through the MCP tools `via` "
        "names. Call it first when the owner asks to be caught up or what's on their "
        "plate. A board read whose result has `owner_sources` already ran this check for "
        "the turn: use that, and call this once only when it's marked unavailable. Name "
        "each source you couldn't read with its `how_to_connect`. Only works in the "
        "owner's own chats and runs on an Omni Agent."
    ),
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
}

#: Pages of the creator's shares read when copying its Managers.
_MANAGER_PAGES = 10
_SHARE_PAGE = 100


def hand_off_ask(number: int | str) -> str:
    """What a handed-off request, the chat's task *number*, asks of the receiving agent.

    A job filed as one task never finishes and gathers every later find as a sub-task, so
    a job goes in the mandate. A reply naming only ``T-<number>`` still acknowledges the
    hand-off, so a job with no first piece is acknowledged without a task.
    """
    return (
        "File it on your board as one task and reply to this session with your task number "
        "only, not whether work has started. If it's an ongoing job rather than a piece of "
        f"work, add the job to your mandate with `{MANDATE_TOOL_NAME}` instead and file only "
        "its first concrete piece; each new item it finds then becomes its own task, which its "
        "workers do. Report-only only when the person asks. In a job, send in the person's name "
        "yourself, unless their words, preferences or your mandate limit it. Outside a job, "
        "nothing is sent as the person. "
        "Other outside writes wait for their OK unless they approved that write for the job. "
        "If it has "
        f'no concrete first piece, file nothing and reply "T-{number}: taken on as a job, '
        'no task". If you filed a task and need the person for anything, ask on it with '
        "`needs-human`, not only here, so it reaches their Tasks page. Reply again only when "
        "it's waiting on the person: the chat gets the card when it's done."
    )


def _start_stage_id(project: Project) -> str | None:
    """The board's in-progress lane, where a task that starts now is filed; ``None`` when the
    board has no such lane, so the task stays in the first stage as before."""
    from omnigent.factory.stages import project_stages

    for stage in project_stages(factory_settings(project.config)).stages:
        if not stage.is_complete and (
            stage.id == "in_progress" or stage.name.casefold() == "in progress"
        ):
            return stage.id
    return None


def hand_off_line(
    title: str,
    *,
    via: str | None = None,
    failure: str | None = None,
    paused: bool = False,
    held: bool = False,
    waits_for_go: bool = False,
) -> str:
    """The chat's whole reply once a task is recorded, in the person's terms.

    *via* names the agent doing it, when it isn't this one; *failure* is why the request
    never reached that agent. *paused* says the doing agent's spend limit holds it; the
    paused line the tool writes beside the reply names the limit and how to go on. *held*
    says this agent's own limit keeps it from being sent to *via* yet. *waits_for_go* says
    it waits for the person to say go. Board
    numbers and the routing reason are never part of it: the person sees neither anywhere
    else, and a hand-off reads the same whatever was handed.
    """
    title = title.rstrip(".")
    if via is None:
        recorded = f'I\'ve added "{title}" to your tasks.'
        if paused:
            return f"{recorded} It's paused for budget, so no work starts yet."
        if waits_for_go:
            return f"{recorded} It won't start until you say go."
        # Recorded isn't started; its cards in this chat say how it goes.
        return f"{recorded} I'll post an update here as parts of it finish."
    if failure is not None:
        return f"I couldn't hand this to {via}: {failure}. It's marked Stuck."
    if held:
        return (
            f"It's paused: I've reached my monthly spend limit, so it goes to {via} once the "
            "limit is raised or next month starts."
        )
    if paused:
        return f"Handed to {via}. It's paused for budget, so no work starts yet."
    return f"Handed to {via}. It'll report back when it's done."


def _existing_receipt(ticket: Ticket, handed: dict[str, Any] | None) -> dict[str, Any]:
    """The receipt for a task the chat already recorded, marked so the model files nothing.

    *handed* is the agent this call names, the one the task's thread label matched.
    """
    receipt: dict[str, Any] = {
        "id": ticket.id,
        "number": ticket.number,
        "title": ticket.title,
        "reference": f"T-{ticket.number}",
        "reply": hand_off_line(
            ticket.title,
            via=handed["name"] if handed else None,
            held=hand_off_held(ticket),
        ),
        "existing": True,
        "note": "This chat already recorded this task, so nothing new was filed.",
    }
    if handed is not None:
        receipt["handed_to"] = handed
        receipt["via"] = handed["name"]
    if hand_off_held(ticket):
        receipt["paused"] = BUDGET_PAUSED_NOTE
    return receipt


_MANDATE_WRITE_ATTEMPTS = 3
_STALE_BASE_MARKER = "changed since it was read"


def _is_stale_base(written: dict[str, Any]) -> bool:
    """Whether the write was refused because the mandate changed after it was read."""
    output = written.get("result", {}).get("output")
    return (
        bool(written.get("isError")) and isinstance(output, str) and _STALE_BASE_MARKER in output
    )


def _mandate_of(project: Any) -> str:
    mandate = factory_settings(project.config).get("mandate")
    return mandate if isinstance(mandate, str) else ""


def _error(text: str) -> dict[str, Any]:
    return {"result": {"output": text}, "isError": True}


def _managers(factory: FactoryRuntime, project: Project) -> list[str]:
    """Who holds Manager on *project* through its shares; its owner holds none."""
    managers: list[str] = []
    after = None
    for _ in range(_MANAGER_PAGES):
        page = factory.project_grants(project, after=after, limit=_SHARE_PAGE)
        managers.extend(g.user_id for g in page.items if g.level == LEVEL_MANAGE)
        if page.next_cursor is None or page.next_cursor == after:
            return managers
        after = page.next_cursor
    raise OmnigentError("This agent has too many Managers to copy", code=ErrorCode.INVALID_INPUT)


#: Why the agent's own coordinators and workers can't change its limit.
TEAM_CANT_CHANGE_LIMIT = (
    "Refused: only a person can change this agent's monthly limit. The agent's own "
    "coordinators and workers can't, even when they run as its owner. A Manager sets it "
    "in their chat with the agent or on its Settings page."
)


#: Why an Editor's chat can't change the agent's rules, and what the agent does instead.
MANAGERS_ONLY_MANDATE = (
    "Refused: only this agent's Managers can change its rules (its mandate), and the "
    "person in this chat is {role}. Don't change the rule or work around it. Tell them "
    "which rule stands in the way and offer to ask one of the agent's Managers. If it's "
    "how they like things done for them, save it in their preferences instead: "
    f"`memory_write` at path `{PREFERENCES_LEAF}`."
)


def _mandate_refusal(
    factory: FactoryRuntime, conversation: Conversation, project: Project
) -> str | None:
    """Why *conversation* may not edit the agent's rules, or ``None`` when it may.

    A person's chat is held to its own person; a worker on a task to the task's
    requester, so the owner's Manager rights never carry it. Other role sessions keep
    Factory's path.
    """
    from omnigent.omni_agents.automations import agent_level

    scope = front_lead_scope(factory, conversation)
    if scope is None:
        reason = worker_mandate_refusal(
            acting_for(factory, project, conversation), proposing=False
        )
        return None if reason is None else f"Refused: {reason}"
    level = agent_level(factory, project, scope.person) if scope.person else None
    if level is not None and level >= LEVEL_MANAGE:
        return None
    return MANAGERS_ONLY_MANDATE.format(role=level_role(level))


#: Why a role or helper session with no ticket can't set the description: no person's rights.
TEAM_DESCRIPTION_REFUSAL = (
    "a role or helper session can't change the agent's description, since it works for no "
    "single person. Only an Editor or a Manager, in their own chat or on a task they asked "
    "for, can."
)
#: Why a person's chat with less than Editor access can't set the description.
DESCRIPTION_NEEDS_EDITOR = (
    "Refused: only an Editor or a Manager of this agent can change its description, and the "
    "person in this chat is {role}. Don't change it or work around it. Tell them it's an "
    "Editor's change and offer to ask one of the agent's Managers."
)


#: Why the built-in Omni's description, once set, isn't changed by its chats.
OMNI_DESCRIPTION_KEPT = (
    "Refused: Omni keeps its general description. Leave it as it is; a job goes in the "
    f"mandate with `{MANDATE_TOOL_NAME}`."
)


def description_refusal(
    factory: FactoryRuntime, conversation: Conversation, project: Project
) -> str | None:
    """Why *conversation* may not set the agent's description, or ``None`` when it may.

    The same holders as the mandate's routing, but one level lower: an Editor may set the
    description, not the rules. A worker on a task acts with its requester's rights. The
    turn's own cap is checked by the tool, which resolves it.
    """
    from omnigent.omni_agents.automations import agent_level
    from omnigent.server.omni_agents import OMNI_BUILTIN

    block = agent_block(project.config) or {}
    kept = block.get("description")
    # Each job it takes on would otherwise replace what it's for with that one job.
    if block.get("builtin") == OMNI_BUILTIN and isinstance(kept, str) and kept.strip():
        return OMNI_DESCRIPTION_KEPT
    scope = front_lead_scope(factory, conversation)
    if scope is None:
        acting = acting_for(factory, project, conversation)
        # A role or helper session with no ticket works for no one, so it has no one's rights.
        if (
            acting is None
            and factory.authenticated
            and omni_budget.team_session(factory, conversation)
        ):
            return f"Refused: {TEAM_DESCRIPTION_REFUSAL}"
        reason = worker_description_refusal(acting)
        return None if reason is None else f"Refused: {reason}"
    level = agent_level(factory, project, scope.person) if scope.person else None
    if level is not None and level >= LEVEL_EDIT:
        return None
    return DESCRIPTION_NEEDS_EDITOR.format(role=access_role(level))


def _delivery_failure(delivery: asyncio.Future[str | None]) -> str | None:
    """Why a finished hand-off delivery didn't reach its agent, or ``None`` when it did."""
    if delivery.cancelled():
        _logger.warning("A hand-off delivery was cancelled")
        return HAND_OFF_NO_DELIVERY
    if (error := delivery.exception()) is not None:
        _logger.warning("A hand-off delivery raised", exc_info=error)
        return HAND_OFF_NO_DELIVERY
    return delivery.result()


async def _settled_failure(delivery: asyncio.Future[str | None]) -> str | None:
    """Wait for *delivery*, then return why it failed, or ``None`` when it didn't."""
    await asyncio.wait({delivery})
    return _delivery_failure(delivery)


class OmniTaskTools:
    """Serves an Omni Agent's own tools to Factory sessions, on agents' projects only.

    :param factory: The server's Factory runtime.
    :param board_tools: Factory's board tools, whose ``ticket_create`` files the task.
    :param agents: The agent service new agents are made with; the default uses
        *factory*'s project store.
    """

    def __init__(
        self,
        factory: FactoryRuntime,
        board_tools: FactoryTools | None = None,
        agents: OmniAgentService | None = None,
    ) -> None:
        self._factory = factory
        self._board_tools = board_tools or FactoryTools(factory)
        self._agents = agents
        self._recording_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        # Hand-off deliveries still settling after their record returned; held so they run.
        self._settling: set[asyncio.Task[None]] = set()
        # Deliveries still in flight, per chat and ticket: a repeat record during one is the
        # same task, so it isn't filed again or sent twice.
        self._in_flight: dict[str, dict[str, asyncio.Future[str | None]]] = {}

    def tools(self) -> list[dict[str, Any]]:
        return [
            _SCHEMA,
            _CREATE_SCHEMA,
            _MANDATE_SCHEMA,
            _BUDGET_SCHEMA,
            _SHARE_REVIEW_SCHEMA,
            _LIST_SCHEMA,
            _USE_SCHEMA,
            _SCALE_UP_SCHEMA,
            _SOURCES_SCHEMA,
            _HAND_OFF_LINK_SCHEMA,
            _PROGRESS_SCHEMA,
            _introduce_schema(),
            _describe_schema(),
        ]

    def _agent_service(self) -> OmniAgentService:
        if self._agents is None:
            from omnigent.server.omni_agents import OmniAgentService

            store = self._factory.project_store
            if store is None:
                raise OmnigentError(
                    "This server has no projects, so no agents", code=ErrorCode.NOT_FOUND
                )
            self._agents = OmniAgentService(store)
        return self._agents

    def _categories_in_use(self, conversation: Conversation, project_id: str) -> list[str]:
        """The categories on the tasks this chat may read; none when they can't be read.

        A person's chat sees only their own tasks' categories, as it sees only their tasks.
        Best effort: a board read that fails still lets the task be filed.
        """
        try:
            scope = front_lead_scope(self._factory, conversation)
            page = self._factory.tickets.list_tickets(project_id, limit=RECENT_TICKETS)
            return categories_in_use(
                ticket.labels
                for ticket in page.items
                if is_task(ticket)
                and (scope is None or ticket_in_scope(self._factory, scope, ticket))
            )
        except Exception as exc:  # noqa: BLE001 -- Filing the task matters more.
            _logger.warning("Couldn't read the categories in use: %s", type(exc).__name__)
            return []

    def _recording_lock(self, conversation_id: str) -> asyncio.Lock:
        """The lock one chat's task records take; it lasts while any call holds it."""
        lock = self._recording_locks.get(conversation_id)
        if lock is None:
            lock = self._recording_locks[conversation_id] = asyncio.Lock()
        return lock

    def _recorded_duplicate(
        self,
        conversation: Conversation,
        project: Project,
        title: str,
        record: TaskRecord,
        handed: dict[str, Any] | None,
    ) -> Ticket | None:
        """This chat's open task that *record* repeats, recorded moments ago, if any.

        Best effort: a board read that fails files the task as new.
        """
        try:
            twin = same_chat_duplicate(
                self._factory,
                project,
                title=title,
                chat_id=conversation.id,
                at=now_epoch(),
                labels={
                    HAND_OFF_THREAD_LABEL: handed["session_id"] if handed else None,
                    ASKED_BY_LABEL: record.asked_by_session,
                    HAND_OFF_REF_LABEL: record.hand_off_ref,
                },
                open_only=True,
            )
            # A hand-off that never reached its agent is asked again, never reported as sent;
            # one the spend limit holds is sent once the limit allows.
            if twin is not None and twin.id in self._in_flight.get(conversation.id, {}):
                return twin
            if (
                twin is not None
                and handed
                and not hand_off_held(twin)
                and not hand_off_delivered(self._factory, twin.id, handed["session_id"])
            ):
                return None
            return twin
        except Exception as exc:  # noqa: BLE001 -- Filing the task matters more.
            _logger.warning("Couldn't check for a repeated task: %s", type(exc).__name__)
            return None

    def _in_agent_run(self, conversation_id: str) -> bool:
        from omnigent.omni_agents.automations import is_agent_run_turn
        from omnigent.server.session_live_state import conversation_store

        store = conversation_store()
        return store is not None and is_agent_run_turn(store, conversation_id)

    async def call(
        self,
        conversation: Conversation,
        name: str,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        *,
        request: Request | None = None,
    ) -> dict[str, Any]:
        if name == AGENT_CREATE_TOOL_NAME:
            return await self._create_agent(conversation, arguments, actor, request)
        if name == AGENT_LIST_TOOL_NAME:
            return await self._list_agents(conversation, arguments, request, actor)
        if name == AGENT_USE_TOOL_NAME:
            return await self._use_agent(conversation, arguments, actor, request)
        if name == MANDATE_TOOL_NAME:
            return await self._edit_mandate(conversation, arguments, actor, request=request)
        if name == BUDGET_TOOL_NAME:
            return await self._budget(conversation, arguments, actor, request)
        if name == SHARE_REVIEW_TOOL_NAME:
            return await to_thread_joined(self._share_reviewed, conversation, arguments)
        if name == SCALE_UP_TOOL_NAME:
            return await self._scale_up(conversation, arguments, actor, request)
        if name == SOURCES_TOOL_NAME:
            return await self._sources(conversation, actor, request)
        if name == INTRODUCE_TOOL_NAME:
            return await self._introduce(conversation, arguments, actor, request)
        if name == DESCRIBE_TOOL_NAME:
            return await self._describe(conversation, arguments, actor, request)
        if name == HAND_OFF_LINK_TOOL_NAME:
            return await self._link_hand_off(conversation, arguments, actor)
        if name == PROGRESS_TOOL_NAME:
            return await to_thread_joined(self._post_progress, conversation, arguments)
        if name != TASK_TOOL_NAME:
            return _error(f"Unknown Omni tool {name!r}")
        stages = _RecordStages()
        try:
            record = TaskRecord.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        title = record.title.strip()
        if not title:
            return _error("title must not be blank")
        if not any(char.isalnum() for char in title):
            # A title of bare punctuation files a task nobody can recognise on the board.
            return _error(
                "Nothing was filed: title must name the result in words, not only "
                f"punctuation or symbols such as {title!r}"
            )
        project_id = conversation.project_id
        project = (
            await to_thread_joined(self._factory.project, project_id, refresh_gate=False)
            if project_id
            else None
        )
        if project is None or agent_block(project.config) is None:
            return _error(f"{TASK_TOOL_NAME} only works in an Omni Agent's sessions")
        stages.mark("project")
        # An automation run's task is filed from its reply, which labels it with the
        # automation and links it from the run; a task filed here would have neither. Handing
        # work to another agent has no reply form, so it still goes through here.
        if record.take_over is not None:
            if record.handed_to or record.asked_by_session or record.wait_for_go:
                return _error(
                    "Nothing changed: take_over goes without handed_to, asked_by_session and "
                    "wait_for_go"
                )
            async with self._recording_lock(conversation.id):
                return await self._take_over(
                    conversation, project, record.take_over, actor, request
                )
        in_run = await to_thread_joined(self._in_agent_run, conversation.id)
        stages.mark("run_check")
        if record.handed_to is None and in_run:
            return _error(
                "Nothing was filed: this is an automation run, and the server files its task "
                "from your final reply. End it as the automation's instructions say: a line "
                "'TASK: <short task title>' with a short description after it, and a "
                "'THREAD: <id or link>' line before it if this belongs to an incident, thread, "
                "issue or pull request."
            )
        labels = [{"key": TASK_LABEL_KEY, "value": ""}]
        details = record.details.strip()
        asker: str | None = None
        if record.asked_by_session is not None:
            asker = await to_thread_joined(
                self._asking_agent, record.asked_by_session, project.user_id
            )
            if asker is None:
                return _error("asked_by_session isn't another agent's session")
            labels.append({"key": ASKED_BY_LABEL_KEY, "value": record.asked_by_session})
            if record.hand_off_ref is not None:
                # Checked against the server's delivery record before anything is linked.
                labels.append({"key": HAND_OFF_REF_LABEL, "value": record.hand_off_ref})
            # The person reads the description; the session id stays in the label.
            details = f"Asked by {asker}.\n\n{details}" if details else f"Asked by {asker}."
            stages.mark("asker")
        elif record.hand_off_ref is not None:
            return _error("hand_off_ref needs asked_by_session")
        if record.wait_for_go:
            if record.handed_to is not None:
                return _error(
                    "Nothing was filed: wait_for_go is for your own workers' tasks. Record it "
                    "with handed_to once the person says go."
                )
            labels.append({"key": WAITING_LABEL, "value": WAIT_FOR_GO})
        handed: dict[str, Any] | None = None
        if record.handed_to is not None:
            # Resolved before filing, so a task is never labeled for an agent it can't reach.
            listing = await self._list_agents(
                conversation, {"agent_id": record.handed_to}, request
            )
            if listing.get("isError"):
                return listing
            row = json.loads(listing["result"]["output"])["data"][0]
            if row["session_id"] is None:
                return _error(f"This chat can't reach {row['name']}'s thread")
            handed = {"id": row["id"], "name": row["name"], "session_id": row["session_id"]}
            labels.append({"key": VIA_LABEL_KEY, "value": row["name"]})
            # The wait, with the coordinator's guidance for omni-via tickets, keeps this agent's
            # own roles off it, so the work isn't done twice.
            labels.append({"key": WAITING_LABEL, "value": f"on {row['name']}, which does it"})
            # What the Tasks list and the failure watch read to tell whether it has started.
            labels.append({"key": HAND_OFF_THREAD_LABEL, "value": row["session_id"]})
            labels.append({"key": HAND_OFF_CHAT_LABEL, "value": conversation.id})
            stages.mark("hand_off_target")
        # Said before the slow part, since the agent's own reply waits for the whole call.
        store = self._factory.conversation_store
        recording_id = (
            await to_thread_joined(
                post_recording_notice,
                store,
                conversation.id,
                recording_line(title, handed["name"] if handed else None),
            )
            if store is not None
            else None
        )
        stages.mark("acknowledged")
        outcome = "error"
        filed_id: str | None = None
        # Everything after the line is inside, so whatever ends the call settles it.
        try:
            source = await to_thread_joined(self._task_source, conversation, record, asker, in_run)
            from omnigent.omni_agents.task_source import source_labels

            labels.extend(source_labels(source))
            stages.mark("source")
            # One chat's records are checked and filed one at a time, so two calls at once
            # can't both file a task, and a repeat sees how the first one's hand-off went.
            async with self._recording_lock(conversation.id):
                stages.mark("lock_wait")
                result = await self._file_task(
                    conversation,
                    project,
                    record,
                    title,
                    details,
                    labels,
                    handed,
                    actor,
                    request,
                    stages=stages,
                )
            outcome = "failed" if result.get("isError") else "filed"
            if outcome == "filed":
                filed_id = _receipt_id(result)
            return result
        finally:
            stages.log(conversation.id, outcome)
            if store is not None and recording_id is not None:
                await to_thread_joined(
                    post_recording_settled, store, conversation.id, recording_id, filed_id
                )

    async def _take_over(
        self,
        conversation: Conversation,
        project: Project,
        ticket_id: str,
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        """Give this chat's stalled hand-off to the agent's own workers, as the same task.

        Its hand-off labels go, so a late reply in the other agent's thread can't count as a
        start nor its ticket sync onto this one, and it's assigned like a task the chat kept
        for its own workers. Written under the ticket's lock only while still unstarted.
        """
        del actor, request
        from omnigent.factory.stages import project_stages
        from omnigent.factory.sub_tasks import STUCK_LABEL
        from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL, link_of
        from omnigent.planes.project_records import EventActor, TicketChange

        refused = _error(
            "Nothing changed: take_over is only for this chat's open hand-off that a "
            '"[System: Hand-off not started …]" or "[System: Hand-off failed]" note names'
        )
        stages = project_stages(factory_settings(project.config))
        closed = {stage.id for stage in stages.stages if stage.is_complete}

        def stalled_kind(ticket: Ticket | None) -> tuple[str, str, str] | None:
            """(agent, thread, kind) while *ticket* is still this chat's unstarted hand-off."""
            if ticket is None or not is_task(ticket) or ticket.stage_id in closed:
                return None
            values = label_values(ticket.labels)
            agent, thread = values.get(VIA_LABEL_KEY), values.get(HAND_OFF_THREAD_LABEL)
            stuck = values.get(STUCK_LABEL) or ""
            if not agent or not thread or values.get(HAND_OFF_CHAT_LABEL) != conversation.id:
                return None
            if link_of(ticket) is not None:
                # Linked to the agent's own ticket, so it has started since the flag.
                return None
            if stuck.startswith(hand_off_failure_reason(agent, "").rsplit(":", 1)[0]):
                return agent, thread, "failed"
            for reason in (hand_off_stall_reason, hand_off_still_stalled_reason):
                if stuck.startswith(reason(agent, 0).rsplit(" after ", 1)[0]):
                    return agent, thread, "stalled"
            return None

        ticket = await to_thread_joined(self._factory.tickets.get_ticket, project.id, ticket_id)
        found = stalled_kind(ticket)
        store = self._factory.conversation_store
        if ticket is None or found is None or store is None:
            return refused
        started, _ = await to_thread_joined(hand_off_progress, store, ticket)
        if started is not False:
            return _error(
                f"Nothing changed: {found[0]} has started it, or its thread can't be read"
            )
        await to_thread_joined(ensure_auditor, self._factory, project)
        if not await to_thread_joined(ensure_back_office, self._factory, project):
            return _error("Nothing changed: this agent's own workers can't be set up right now")
        start_stage = await to_thread_joined(_start_stage_id, project)
        dropped = {
            VIA_LABEL_KEY,
            HAND_OFF_THREAD_LABEL,
            HAND_OFF_SENT_AT_LABEL,
            HAND_OFF_HELD_LABEL,
            HAND_OFF_TASK_LABEL,
            HAND_OFF_REF_LABEL,
            STUCK_VIA_LABEL,
            WAITING_LABEL,
            STUCK_LABEL,
            ASSIGNEE_LABEL,
        }
        at = now_epoch()

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Re-checked under the lock: a start or flag change since the read wins.
            stuck = label_values(locked.labels).get(STUCK_LABEL)
            if stalled_kind(locked) != found or stuck != label_values(ticket.labels)[STUCK_LABEL]:
                return TicketChange()
            kept = [label for label in locked.labels if label.get("key") not in dropped]
            return TicketChange(
                labels=[
                    *kept,
                    {"key": ASSIGNEE_LABEL, "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)},
                    {"key": TAKEN_OVER_AT_LABEL, "value": str(at)},
                ],
                stage_id=(
                    start_stage
                    if start_stage is not None and locked.stage_id == stages.initial.id
                    else None
                ),
                payload={
                    "text": f"Taken over from {found[0]}: this agent's own workers do it now."
                },
            )

        written = await to_thread_joined(
            self._factory.tickets.edit_ticket,
            project.id,
            ticket.id,
            actor=EventActor(
                user_id=ticket.requested_by or project.user_id, session_id=conversation.id
            ),
            edit=edit,
            lock_project=True,
        )
        if written is None or not written[1]:
            return _error(
                f"Nothing changed: {found[0]}'s hand-off changed meanwhile; read it again"
            )
        self._factory.ticket_events_written(written[0], written[1])
        verb = "couldn't start" if found[2] == "failed" else "didn't start"
        receipt = {
            "id": ticket.id,
            "number": ticket.number,
            "title": ticket.title,
            "reference": f"T-{ticket.number}",
            "taken_over_from": found[0],
            # Its own workers choose who does it, so the reply names no doer.
            "reply": (
                f"{found[0]} {verb} it, so I've taken it back and will tell you who's on it."
            ),
        }
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    async def _file_task(
        self,
        conversation: Conversation,
        project: Project,
        record: TaskRecord,
        title: str,
        details: str,
        labels: list[dict[str, str]],
        handed: dict[str, Any] | None,
        actor: dict[str, str] | None,
        request: Request | None,
        *,
        stages: _RecordStages | None = None,
    ) -> dict[str, Any]:
        """File *record* as checked by :meth:`call`, or return the task it repeats."""
        stages = stages or _RecordStages()
        # A model sometimes records the same request twice; the second call gets the
        # first task back rather than a copy for workers to do again.
        existing = await to_thread_joined(
            self._recorded_duplicate, conversation, project, title, record, handed
        )
        stages.mark("duplicate_check")
        if existing is not None:
            receipt = _existing_receipt(existing, handed)
            return {"result": {"output": json.dumps(receipt)}, "isError": False}
        # The back office decides who does the task, unless the chat already handed it off;
        # without one it waits for the coordinator.
        back_office = handed is None and await to_thread_joined(
            ensure_back_office, self._factory, project
        )
        if handed is None:
            await to_thread_joined(ensure_auditor, self._factory, project)
        stages.mark("back_office")
        if back_office:
            labels.append(
                {"key": ASSIGNEE_LABEL, "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID)}
            )
            # The chat hears from the failure watch if no worker starts on it.
            labels.append({"key": HAND_OFF_CHAT_LABEL, "value": conversation.id})
        # Another agent's work would spend past this agent's limit, so it isn't sent yet. A
        # caller who may not hand work on is refused as when under the limit, not held.
        held = (
            handed is not None
            and await self._hand_off_refusal(conversation, actor) is None
            and await self._at_limit(project)
        )
        stages.mark("limit_check")
        if held:
            labels.append({"key": HAND_OFF_HELD_LABEL, "value": omni_budget.PAUSED_BUDGET})
        in_use = await to_thread_joined(self._categories_in_use, conversation, project.id)
        category = settled_category(record.category, in_use) if record.category else None
        if category is not None:
            labels.append({"key": CATEGORY_LABEL, "value": category})
        # A task to start now goes straight to the in-progress lane, so it spins for its
        # worker at once instead of sitting in To do until the worker's first move. Work held
        # for the person's go stays where it's filed.
        start_stage = (
            await to_thread_joined(_start_stage_id, project)
            if back_office and not record.wait_for_go
            else None
        )
        stages.mark("category_and_stage")
        created = await self._board_tools.call(
            conversation,
            "ticket_create",
            {
                "title": title,
                "description": details,
                "labels": labels,
                **({"priority": priority_level(record.priority)} if record.priority else {}),
                **({"stage_id": start_stage} if start_stage is not None else {}),
            },
            actor,
            request=request,
        )
        stages.mark("create")
        if created.get("isError"):
            return created
        output = created.get("result", {}).get("output")
        try:
            ticket = json.loads(output) if isinstance(output, str) else None
        except ValueError:
            ticket = None
        if not isinstance(ticket, dict) or "number" not in ticket:
            return created
        if record.hand_off_ref is not None and isinstance(ticket.get("id"), str):
            await to_thread_joined(self._link_filed_by_reference, project.id, ticket["id"])
        if handed is None and not back_office and isinstance(ticket.get("id"), str):
            await self._board_tools.call(
                conversation,
                "ticket_comment",
                {"ticket_id": ticket["id"], "text": BACK_OFFICE_SETUP_FAILED},
                actor,
                request=request,
            )
        stages.mark("after_create")
        reference = f"T-{ticket['number']}"
        recorded_title = ticket.get("title", title)
        receipt: dict[str, Any] = {
            "id": ticket.get("id"),
            "number": ticket["number"],
            "title": recorded_title,
            "reference": reference,
            "reply": hand_off_line(
                recorded_title,
                via=handed["name"] if handed else None,
                waits_for_go=record.wait_for_go,
            ),
        }
        # The set the next task picks from, so the agent reuses a name before adding one.
        categories = sorted({*in_use, *([category] if category else [])}, key=str.casefold)
        if categories:
            receipt["categories"] = categories
        if handed is not None:
            receipt["handed_to"] = handed
        if handed is not None and held:
            await self._record_hold(conversation, project, ticket, record, handed, actor)
        if handed is not None and not held:
            delivery = asyncio.ensure_future(
                self._deliver_hand_off(
                    conversation,
                    project,
                    {**ticket, "title": recorded_title},
                    record.details,
                    record.priority,
                    handed,
                    actor,
                    request,
                )
            )
            self._track_delivery(conversation.id, ticket["id"], delivery)
            try:
                done, _ = await asyncio.wait({delivery}, timeout=HAND_OFF_REPLY_WAIT_S)
            except asyncio.CancelledError:
                # The record was cancelled, but the hand-off still goes out and must settle.
                self._settle_in_background(
                    delivery, project, conversation, ticket["id"], handed, actor, request
                )
                raise
            if delivery in done:
                failure = _delivery_failure(delivery)
                receipt["delivered"] = failure is None
                if failure is not None:
                    receipt["reply"] = hand_off_line(
                        recorded_title, via=handed["name"], failure=failure
                    )
                    await self._flag_hand_off_stuck(
                        conversation, ticket["id"], handed, failure, actor, request
                    )
            else:
                # Not yet delivered: the reply says it's handed on, and a failure later
                # flags the task Stuck just as it would have here.
                self._settle_in_background(
                    delivery, project, conversation, ticket["id"], handed, actor, request
                )
        if handed is not None:
            stages.mark("hand_off")
        if receipt.get("delivered", True) and isinstance(receipt["id"], str):
            # Said at once, rather than "started" until the failure watch notices the limit.
            doer = project if handed is None or held else handed["id"]
            # A held hand-off isn't sent until the limit allows, whatever this read says.
            if await self._paused_at_kickoff(project, receipt["id"], doer) or held:
                receipt["reply"] = hand_off_line(
                    recorded_title,
                    via=handed["name"] if handed else None,
                    paused=True,
                    held=held,
                )
                receipt["paused"] = BUDGET_PAUSED_NOTE
            stages.mark("kickoff_pause_check")
        # A person's first task tells them who else manages the agent and so sees it.
        notice = await to_thread_joined(
            record_first_task_notice, self._factory, conversation, receipt["id"]
        )
        stages.mark("first_task_notice")
        if notice is not None:
            receipt["notice"] = notice
        if handed is None and back_office and isinstance(receipt["id"], str):
            # Every new task of its own gets its card at once, which the chat shows as the
            # task's link.
            card = await to_thread_joined(
                post_new_card, self._factory, project, conversation.id, receipt["id"]
            )
            receipt["card_posted"] = card is not None
            stages.mark("card")
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    def _track_delivery(
        self, conversation_id: str, ticket_id: str, delivery: asyncio.Future[str | None]
    ) -> None:
        """Remember *delivery* until it finishes; called under the chat's recording lock."""
        pending = self._in_flight.setdefault(conversation_id, {})
        pending[ticket_id] = delivery

        def forget(_: object) -> None:
            pending.pop(ticket_id, None)
            if not pending and self._in_flight.get(conversation_id) is pending:
                del self._in_flight[conversation_id]

        delivery.add_done_callback(forget)

    def _settle_in_background(
        self,
        delivery: asyncio.Future[str | None],
        project: Project,
        conversation: Conversation,
        ticket_id: str,
        handed: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> None:
        """Hold a delivery still running after its record returned, so it settles and flags."""
        settling = asyncio.ensure_future(
            self._settle_hand_off(
                delivery, project, conversation, ticket_id, handed, actor, request
            )
        )
        self._settling.add(settling)
        settling.add_done_callback(self._settling.discard)

    async def _settle_hand_off(
        self,
        delivery: asyncio.Future[str | None],
        project: Project,
        conversation: Conversation,
        ticket_id: str,
        handed: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> None:
        """Flag a hand-off Stuck once its late delivery fails; a delivered one needs nothing.

        The failure watch flags it when there is one, as it does a held hand-off it can't send.
        """
        failure = await _settled_failure(delivery)
        if failure is None:
            return
        app = getattr(request, "app", None)
        watch = getattr(getattr(app, "state", None), "failure_watch", None)
        if watch is not None:
            await watch.flag_hand_off_failed(project, ticket_id, handed["name"], failure)
            return
        try:
            await self._flag_hand_off_stuck(
                conversation, ticket_id, handed, failure, actor, request
            )
        except Exception:
            # Nothing awaits this background task, so an unlogged error would vanish.
            _logger.warning("Couldn't flag late hand-off %s Stuck", ticket_id, exc_info=True)

    async def _flag_hand_off_stuck(
        self,
        conversation: Conversation,
        ticket_id: str,
        handed: dict[str, Any],
        failure: str,
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> None:
        """Mark a task whose hand-off didn't reach its agent Stuck, saying why."""
        from omnigent.factory.sub_tasks import STUCK_LABEL

        flagged = await self._board_tools.call(
            conversation,
            "ticket_update",
            {
                "ticket_id": ticket_id,
                "add_labels": [{"key": STUCK_LABEL, "value": failure[:200]}],
                "comment": f"Flagged Stuck: {handed['name']} didn't get it: {failure}.",
            },
            actor,
            request=request,
        )
        if flagged.get("isError"):
            _logger.warning("Couldn't flag hand-off ticket %s Stuck", ticket_id)

    async def _at_limit(self, project: Project) -> bool:
        """Whether *project*'s monthly spend limit holds its new work now."""
        try:
            budget = await to_thread_joined(
                omni_budget.read_budget, self._factory, project, fresh=True
            )
        except Exception:
            _logger.warning("Couldn't check an agent against its limit", exc_info=True)
            return False
        return budget is not None and budget.at_limit

    async def _paused_at_kickoff(
        self, project: Project, ticket_id: str, doer: Project | str
    ) -> bool:
        """Whether *doer*'s spend limit already holds the task just recorded on *project*.

        When it does, the chat that recorded it gets the paused line now. The failure watch
        writes that same line under the same id later, so the chat sees it once.
        """
        from omnigent.omni_agents.task_outcomes import post_paused

        try:
            agent = (
                doer
                if not isinstance(doer, str)
                else await to_thread_joined(self._factory.project, doer, refresh_gate=False)
            )
            if agent is None:
                return False
            budget = await to_thread_joined(
                omni_budget.read_budget, self._factory, agent, fresh=True
            )
            if budget is None or not budget.at_limit:
                return False
        except Exception:
            _logger.warning("Couldn't check a new task's agent against its limit", exc_info=True)
            return False
        # The limit holds it whether or not the line is written, so the reply says so.
        try:
            stored = await to_thread_joined(
                self._factory.tickets.get_ticket, project.id, ticket_id
            )
            if stored is not None:
                await to_thread_joined(
                    post_paused, self._factory, project, stored, agent=agent, budget=budget
                )
        except Exception:
            _logger.warning("Couldn't tell a chat its new task is paused", exc_info=True)
        return True

    def _link_filed_by_reference(self, project_id: str, ticket_id: str) -> None:
        """Link the asking chat's ticket to the one just filed for its request.

        Best effort: the failure watch's pass links it from the same reference.
        """
        from omnigent.omni_agents.hand_off_link import link_by_reference

        try:
            filed = self._factory.tickets.get_ticket(project_id, ticket_id)
            if filed is not None:
                link_by_reference(self._factory, filed)
        except Exception:
            _logger.warning("Couldn't link a hand-off to the task filed for it", exc_info=True)

    def _task_source(
        self, conversation: Conversation, record: TaskRecord, asker: str | None, in_run: bool
    ) -> TaskSource | None:
        """Where the task *record* files came from: the automation whose run this turn
        answers, the agent that asked for it, the timer or wake that started the turn, or
        the person chatting; the item it names fills in more. A person's own turn in an
        automation's session is a chat like any other. A turn a watched event started
        gets none: no person asked, and its source isn't known.
        """
        from omnigent.omni_agents.inline_jobs import latest_turn_start
        from omnigent.omni_agents.task_source import (
            SCHEDULE_KIND,
            TaskSource,
            agent_source,
            automation_source,
            chat_source,
            kind_name,
        )
        from omnigent.stores.conversation_store import SCHEDULED_TASK_ORIGIN_LABEL_KEY

        now = now_epoch()
        source: TaskSource | None = None
        store = self._factory.conversation_store
        tasks = self._factory.scheduled_task_store
        try:
            task_id = (
                store.get_labels(conversation.id, (SCHEDULED_TASK_ORIGIN_LABEL_KEY,)).get(
                    SCHEDULED_TASK_ORIGIN_LABEL_KEY
                )
                if in_run and store is not None
                else None
            )
            task = tasks.get(task_id) if task_id and tasks is not None else None
            if task is not None:
                source = automation_source(task, when=now)
        except Exception:
            _logger.warning("Couldn't read the automation a task came from", exc_info=True)
        if source is None and record.asked_by_session is not None:
            source = agent_source(asker, when=now)
        start = None
        if source is None and store is not None:
            try:
                start = latest_turn_start(store, conversation.id)
            except Exception:
                _logger.warning("Couldn't read what started a task's turn", exc_info=True)
        if source is None and start is not None and start[0] == "schedule":
            timer = None
            timer_id = start[1]
            try:
                timer = tasks.get(timer_id) if timer_id and tasks is not None else None
                # Only this chat's own timer names it; an id in a message can't name another's.
                if timer is not None and timer.session_id == conversation.id:
                    source = automation_source(timer, when=now)
            except Exception:
                _logger.warning("Couldn't read the timer a task came from", exc_info=True)
            if source is None:
                source = TaskSource(kind=SCHEDULE_KIND, name=kind_name(SCHEDULE_KIND), when=now)
        if source is None and start is not None and start[0] == "watch":
            # A watched event names no one who asked; only the item it found is a source.
            if not (record.source_url or record.source_author or record.source_quote):
                return None
            source = chat_source(None, when=now, quote=None)
        if source is None:
            try:
                person = self._person(conversation)
            except OmnigentError:
                person = None
            said = start if start is not None and start[0] == "person" else None
            source = chat_source(
                person,
                when=int(said[2]) if said is not None else now,
                quote=said[1] if said is not None else None,
            )
        return source.with_item(
            url=record.source_url, who=record.source_author, quote=record.source_quote
        )

    def _asking_agent(self, session_id: str, owner: str) -> str | None:
        """The name of *owner*'s agent whose session *session_id* is, else ``None``.

        Another person's agent is never named, so an id can't be used to read its name.
        """
        try:
            session = self._factory.session_conversation(session_id)
        except OmnigentError:
            return None
        if session is None or not session.project_id:
            return None
        project = self._factory.project(session.project_id, refresh_gate=False)
        if project is None or project.user_id != owner or agent_block(project.config) is None:
            return None
        return " ".join(project.name.split())[:80] or None

    async def _record_hold(
        self,
        conversation: Conversation,
        project: Project,
        ticket: dict[str, Any],
        record: TaskRecord,
        handed: dict[str, Any],
        actor: dict[str, str] | None,
    ) -> None:
        """Record what the held hand-off *ticket* sends once the limit allows, and where."""
        store = self._factory.conversation_store
        if store is None or not isinstance(ticket.get("id"), str):
            return
        held = {
            "project_id": project.id,
            "ticket_id": ticket["id"],
            "agent_id": handed["id"],
            "via": handed["name"],
            "thread_id": handed["session_id"],
            "details": record.details,
            "priority": record.priority,
            "author": (actor or {}).get("run_as") or None,
        }
        try:
            await to_thread_joined(record_hold, store, conversation.id, held)
        except Exception:
            # Without the record the hold is dropped rather than sent; the person is told.
            _logger.warning("Couldn't record held hand-off %s", ticket["id"], exc_info=True)

    async def release_held_hand_off(self, app: Any, project: Project, ticket_id: str) -> bool:
        """Send a hand-off held by *project*'s spend limit, once the limit allows it.

        Called when budget frees up and by the failure watch's passes, so a missed resume
        still sends it. Labels are board data, so where it goes comes from the record the
        server wrote in the chat when it held it, and the receiving agent is checked again
        as the chat's person would reach it now. A hold that fails those checks is dropped
        unsent. A thread that can't take it yet keeps it held for the next pass; one that
        can't take it at all flags the task Stuck as the failure watch's own.

        :returns: Whether the request went to the receiving agent's thread.
        """
        from omnigent.factory.stages import project_stages
        from omnigent.factory.ticket_workers import _background_request
        from omnigent.planes.project_records import factory_settings

        factory = self._factory
        ticket = await to_thread_joined(factory.tickets.get_ticket, project.id, ticket_id)
        if ticket is None or not hand_off_held(ticket) or await self._at_limit(project):
            return False
        labels = {label["key"]: label.get("value") for label in ticket.labels}
        chat_id = labels.get(HAND_OFF_CHAT_LABEL)
        if not chat_id:
            return False
        stages = project_stages(factory_settings(project.config)).stages
        open_stages = {stage.id for stage in stages if not stage.is_complete}
        request = _background_request(app)
        async with self._recording_lock(chat_id):
            ticket = await to_thread_joined(factory.tickets.get_ticket, project.id, ticket_id)
            if ticket is None or not hand_off_held(ticket) or ticket.stage_id not in open_stages:
                return False
            labels = {label["key"]: label.get("value") for label in ticket.labels}
            target, refused = await self._held_target(project, ticket, labels, chat_id, request)
            if refused is not None or target is None:
                _logger.warning("Dropped held hand-off %s unsent: %s", ticket.id, refused)
                await self._end_hold(project, ticket, labels.get(VIA_LABEL_KEY), refused)
                return False
            chat, held, handed = target
            author = held.get("author")
            failure = await self._deliver_hand_off(
                chat,
                project,
                {"id": ticket.id, "number": ticket.number, "title": ticket.title},
                str(held.get("details") or ""),
                held.get("priority"),
                handed,
                {"run_as": author} if isinstance(author, str) and author else None,
                request,
            )
            if failure in HAND_OFF_TEMPORARY_FAILURES:
                _logger.info("Held hand-off %s stays held: %s", ticket.id, failure)
                return False
            await self._end_hold(project, ticket, handed["name"], None, failed=failure)
        if failure is not None:
            watch = getattr(app.state, "failure_watch", None)
            if watch is not None:
                await watch.flag_hand_off_failed(project, ticket.id, handed["name"], failure)
        return failure is None

    async def _held_target(
        self,
        project: Project,
        ticket: Ticket,
        labels: dict[str, Any],
        chat_id: str,
        request: Any,
    ) -> tuple[tuple[Conversation, dict[str, Any], dict[str, Any]] | None, str | None]:
        """Where held *ticket* goes now, else why it must not be sent.

        :returns: ``(chat, hold record, receiving agent)``, or ``None`` with the reason.
        """
        factory = self._factory
        store = factory.conversation_store
        held = (
            await to_thread_joined(held_record, store, chat_id, ticket.id)
            if store is not None
            else None
        )
        if held is None or held.get("project_id") != project.id:
            return None, "the server has no record of holding it"
        via = held.get("via")
        thread_id = held.get("thread_id")
        agent_id = held.get("agent_id")
        if (
            labels.get(VIA_LABEL_KEY) != via
            or labels.get(HAND_OFF_THREAD_LABEL) != thread_id
            or not isinstance(agent_id, str)
        ):
            return None, "its labels don't match what was held"
        chat = await to_thread_joined(factory.session_conversation, chat_id)
        if chat is None or chat.project_id != project.id:
            return None, "the chat that recorded it is gone"
        thread = await to_thread_joined(factory.session_conversation, thread_id)
        if thread is None or thread.project_id != agent_id:
            return None, "its thread is gone"
        board = await to_thread_joined(factory.project, agent_id, refresh_gate=False)
        if board is None or agent_block(board.config) is None:
            return None, "the agent it was for is gone"
        # The person must still reach that agent, by the name the task was handed to.
        listing = await self._list_agents(chat, {"agent_id": agent_id}, request)
        if listing.get("isError"):
            return None, f"{via} can't be reached from that chat now"
        row = json.loads(listing["result"]["output"])["data"][0]
        if row.get("id") != agent_id or row.get("name") != via:
            return None, f"no agent named {via} can be reached from that chat now"
        return (chat, held, {"id": agent_id, "name": via, "session_id": thread_id}), None

    async def _end_hold(
        self,
        project: Project,
        ticket: Ticket,
        via: str | None,
        dropped: str | None,
        *,
        failed: str | None = None,
    ) -> None:
        """Take *ticket*'s hold off: sent, sent and *failed*, or *dropped* unsent and why."""
        from omnigent.omni_agents.failure_watch import (
            FAILURE_WATCH_AGENT_ID,
            MARKER_KEY,
            SYSTEM_ACTOR_NAME,
        )
        from omnigent.planes.project_records import EventActor, TicketChange

        factory = self._factory
        agent = via or "the agent"
        sent_at = str(now_epoch())
        if dropped is not None:
            text, kind = f"Not sent to {agent}: {dropped}.", "hand_off_hold_dropped"
        elif failed is not None:
            text, kind = f"Couldn't send it to {agent}: {failed}.", "hand_off_release_failed"
        else:
            text, kind = (
                f"Sent to {agent} now that the spend limit allows it.",
                "hand_off_released",
            )

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            if not hand_off_held(locked):
                return TicketChange()
            kept = [
                label
                for label in locked.labels
                if label.get("key") not in (HAND_OFF_HELD_LABEL, HAND_OFF_SENT_AT_LABEL)
            ]
            return TicketChange(
                labels=[*kept, {"key": HAND_OFF_SENT_AT_LABEL, "value": sent_at}],
                payload={
                    "text": text,
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {"kind": kind},
                },
            )

        written = await to_thread_joined(
            factory.tickets.edit_ticket,
            project.id,
            ticket.id,
            actor=EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID),
            edit=edit,
        )
        if written is not None and written[1]:
            factory.ticket_events_written(written[0], written[1])

    async def _deliver_hand_off(
        self,
        conversation: Conversation,
        project: Project,
        ticket: dict[str, Any],
        details: str,
        priority: str | None,
        handed: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> str | None:
        """Send a handed-off task into the receiving agent's thread; why not, if it wasn't.

        Where the request ended up is said on the task, so a hand-off that doesn't start can
        be explained from the task alone, and the failure watch looks again within seconds.
        """
        failed = await self._send_hand_off(
            conversation, project, ticket, details, priority, handed, actor, request
        )
        if failed is not None:
            # The caller flags the task Stuck with this reason.
            return failed
        try:
            watch = getattr(request.app.state, "failure_watch", None) if request else None
            if watch is not None:
                from omnigent.db.db_models import current_workspace_id

                watch.note_hand_off(current_workspace_id(), project.id)
            thread = await to_thread_joined(
                self._factory.session_conversation, handed["session_id"]
            )
            conversations = self._factory.conversation_store
            if thread is None or conversations is None:
                return None
            from omnigent.omni_agents.failure_watch import (
                FAILURE_WATCH_AGENT_ID,
                MARKER_KEY,
                SYSTEM_ACTOR_NAME,
            )
            from omnigent.omni_agents.hand_off_delivery import delivery_state, note_delivery

            state = await to_thread_joined(
                delivery_state, conversations, str(ticket["id"]), thread.id
            )
            agent = handed.get("name") or "the agent"
            await to_thread_joined(
                note_delivery,
                self._factory,
                project,
                str(ticket["id"]),
                f"Sent to {agent}'s thread: {state}.",
                actor_name=SYSTEM_ACTOR_NAME,
                marker_key=MARKER_KEY,
                agent_id=FAILURE_WATCH_AGENT_ID,
            )
        except Exception:
            _logger.warning(
                "Couldn't note hand-off %s's delivery", ticket.get("id"), exc_info=True
            )
        return None

    async def _hand_off_refusal(
        self, conversation: Conversation, actor: dict[str, str] | None
    ) -> str | None:
        """Why *actor* may not hand work on from *conversation*, or ``None`` when it may.

        Checked when a hand-off is recorded, held or not, so one held for the spend limit
        is never sent for a caller who couldn't have sent it then.
        """
        from omnigent.server.factory_turn_cap import effective_level_cap

        # A delivered turn runs at the person's level, so a capped chat can't hand work on.
        try:
            capped = effective_level_cap(conversation.labels, forwarded=True, actor=actor)
        except OmnigentError:
            return "this chat's turn limit couldn't be read"
        if capped is not None:
            return "this chat's turn is limited, so it can't start one there"
        try:
            person = await to_thread_joined(self._person, conversation)
        except OmnigentError as exc:
            return exc.message
        # The turn is the person's own, so only they may start it from their chat.
        author = (actor or {}).get("run_as") or None
        if author is not None and person is not None and author != person:
            return "only the chat's owner can hand work on from it"
        return None

    async def _send_hand_off(
        self,
        conversation: Conversation,
        project: Project,
        ticket: dict[str, Any],
        details: str,
        priority: str | None,
        handed: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> str | None:
        """Send a handed-off task into the receiving agent's thread as its next turn.

        Left to the chat, the request could go unsent and the agent never hear of it.
        Returns why it wasn't delivered, or ``None`` once that thread has it.
        """
        from omnigent.db.db_models import current_workspace_id
        from omnigent.planes.api import TurnDeliveryRequest
        from omnigent.server.feature_flags import Feature
        from omnigent.server.sharing_settings import peer_session_messaging_enabled
        from omnigent.stores.factory_delivery import FactoryDeliveryDeferred

        state = request.app.state if request is not None else None
        delivery = getattr(state, "turn_delivery", None)
        if state is None or delivery is None:
            return HAND_OFF_NO_DELIVERY
        # The same switches that govern one session messaging another.
        flags = state.feature_flags
        if not flags.enabled(Feature.SESSION_ORCHESTRATION) or not (
            peer_session_messaging_enabled(flags)
        ):
            return "messaging other sessions is turned off on this server"
        refused = await self._hand_off_refusal(conversation, actor)
        if refused is not None:
            return refused
        thread = await to_thread_joined(self._factory.session_conversation, handed["session_id"])
        if thread is None or not thread.project_id:
            return "its thread is gone"
        try:
            person = await to_thread_joined(self._person, conversation)
        except OmnigentError as exc:
            return exc.message
        text = hand_off_request(
            conversation.id,
            project.name,
            ticket["number"],
            ticket["title"],
            details,
            priority,
            reference=f"{project.id}:{ticket.get('id')}",
        )
        stable_id = hand_off_item_id(str(ticket.get("id")), thread.id)
        try:
            delivered = await delivery.deliver(
                thread.id,
                TurnDeliveryRequest(
                    workspace_id=current_workspace_id(),
                    project_id=thread.project_id,
                    stable_id=stable_id,
                    text=text,
                    user_id=person,
                    automatic=None,
                ),
            )
        except FactoryDeliveryDeferred:
            return HAND_OFF_BUSY
        except OmnigentError as exc:
            return exc.message
        except Exception:
            _logger.exception("Couldn't deliver a hand-off to session %s", thread.id)
            return "its thread couldn't take the message"
        if delivered is True:
            return None
        conversations = self._factory.conversation_store
        # Saved for a host that's away or a runner that exited: send it on now if the host is
        # here, starting the runner; else the failure watch tries again within a minute or two.
        if (
            delivered is None
            and conversations is not None
            and await to_thread_joined(conversations.get_item, thread.id, stable_id) is not None
        ):
            inputs = getattr(state, "session_inputs", None)
            if inputs is not None and request is not None:
                try:
                    await inputs.deliver_pending(request.app, thread.id)
                except Exception:
                    _logger.warning("Couldn't resume hand-off thread %s", thread.id, exc_info=True)
            return None
        if thread.host_id is None:
            return "its thread has no machine to run on"
        return "its thread couldn't take the message"

    async def _create_agent(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        try:
            spec = AgentCreate.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
        except OmnigentError as exc:
            return _error(exc.message)
        creator = caller.project
        if agent_block(creator.config) is None:
            return _error(f"{AGENT_CREATE_TOOL_NAME} only works in an Omni Agent's sessions")
        # The new agent runs as the owner with a mandate the caller writes, which
        # is Manager-level on any agent; a capped turn's lowered level counts.
        if caller.level < LEVEL_MANAGE:
            return _error("Making an agent needs Manager access to this agent")
        try:
            receipt = await to_thread_joined(
                self._create_blocking, creator, spec, caller.principal_id
            )
        except OmnigentError as exc:
            return _error(exc.message)
        from omnigent.server.routes.sessions import announce_projects_changed

        announce_projects_changed(creator.user_id)
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    async def _scale_up(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        from omnigent.omni_agents.task_projects import (
            brief_project_lead,
            scale_up,
            scale_up_view,
        )

        try:
            spec = TaskScaleUp.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
            if agent_block(caller.project.config) is None:
                return _error(f"{SCALE_UP_TOOL_NAME} only works in an Omni Agent's sessions")
            project, made = await to_thread_joined(scale_up, self._factory, caller, spec.task_id)
        except OmnigentError as exc:
            return _error(exc.message)
        if made:
            from omnigent.server.routes.sessions import announce_projects_changed

            announce_projects_changed(project.user_id)
        view = scale_up_view(project, made)
        if request is not None:
            try:
                view["lead_briefed"] = await brief_project_lead(
                    request.app, self._factory, project, handoff=spec.handoff, made=made
                )
            except Exception:
                # The project stands; the next call with an ask briefs its lead in full.
                _logger.warning("Couldn't brief the lead of %s", project.id, exc_info=True)
                view["lead_briefed"] = False
        return {"result": {"output": json.dumps(view)}, "isError": False}

    async def _link_hand_off(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
    ) -> dict[str, Any]:
        try:
            spec = HandOffLink.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        try:
            summary = await to_thread_joined(
                self._link_hand_off_blocking, conversation, spec, actor
            )
        except OmnigentError as exc:
            return _error(exc.message)
        return {"result": {"output": json.dumps({"summary": summary})}, "isError": False}

    def _post_progress(
        self, conversation: Conversation, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Post a progress card for one of this chat's tasks, filled in from its board."""
        try:
            spec = TaskProgressPost.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        factory = self._factory
        project = (
            factory.project(conversation.project_id, refresh_gate=False)
            if conversation.project_id
            else None
        )
        store = factory.conversation_store
        if project is None or agent_block(project.config) is None or store is None:
            return _error(f"{PROGRESS_TOOL_NAME} only works in an Omni Agent's sessions")
        ticket = factory.tickets.get_ticket_by_number(project.id, _task_number(spec.task))
        from omnigent.factory.stages import project_stages

        chat = next(
            (
                label.get("value")
                for label in (ticket.labels if ticket is not None else [])
                if label.get("key") == HAND_OFF_CHAT_LABEL
            ),
            None,
        )
        # The recording chat, or the person's own chat about the task once they've opened one.
        chats = card_chats(factory, project, ticket.id, chat) if ticket and chat else []
        if ticket is None or conversation.id not in chats:
            return _error(f"{spec.task} isn't a task this chat recorded")
        stages = project_stages(factory_settings(project.config))
        stage = stages.get(ticket.stage_id)
        if stage is not None and stage.is_complete:
            return _error(f"{spec.task} is finished; its Done card is posted for it")
        shown = shown_done_ids(store, chats, ticket.id)
        card = build_card(
            factory,
            project,
            ticket,
            "progress",
            take=spec.take,
            next_step=spec.next,
            shown_done=shown,
        )
        # Only a completion is news: between them, a card would say nothing new.
        if not card["finished"]:
            return _error(f"Nothing of {spec.task} finished since its last card; post nothing")
        if not post_card(factory, project, chats[0], card):
            return _error(f"{spec.task}'s card for these parts is already posted")
        summary = {key: card[key] for key in ("done", "total", "finished", "next")}
        return {"result": {"output": json.dumps({"posted": True, **summary})}, "isError": False}

    def _chat_person(self, conversation: Conversation) -> str | None:
        try:
            return self._person(conversation)
        except OmnigentError:
            return None

    def _link_hand_off_blocking(
        self, conversation: Conversation, spec: HandOffLink, actor: dict[str, str] | None
    ) -> str:
        """Link a handed-off task to the receiving agent's task the person named for it.

        The person's word is the proof, so it's taken only in their own turn in their own
        chat, for a task handed off from one of their chats with this agent, and only for a
        task on the receiving agent's board filed after the hand-off.
        """
        from omnigent.omni_agents.hand_off_link import link_as_named, named_receiver
        from omnigent.omni_agents.hand_offs import sent_hand_offs

        def refuse(text: str) -> OmnigentError:
            return OmnigentError(text, code=ErrorCode.INVALID_INPUT)

        factory = self._factory
        store = factory.conversation_store
        person = self._chat_person(conversation)
        author = (actor or {}).get("run_as") or None
        if (
            person is None
            or (author is not None and author != person)
            or omni_budget.team_session(factory, conversation)
        ):
            raise refuse(
                f"{HAND_OFF_LINK_TOOL_NAME} only records what the person says in their own chat"
            )
        project = (
            factory.project(conversation.project_id, refresh_gate=False)
            if conversation.project_id
            else None
        )
        if project is None or agent_block(project.config) is None or store is None:
            raise refuse(f"{HAND_OFF_LINK_TOOL_NAME} only works in an Omni Agent's sessions")
        sender = factory.tickets.get_ticket_by_number(project.id, _task_number(spec.task))
        labels = {label["key"]: label.get("value") for label in sender.labels} if sender else {}
        chat_id = labels.get(HAND_OFF_CHAT_LABEL)
        thread_id = labels.get(HAND_OFF_THREAD_LABEL)
        if sender is None or chat_id is None or thread_id is None:
            raise refuse(f"{spec.task} isn't a task this agent handed to another agent")
        chat = store.get_conversation(chat_id)
        if chat is None or chat.project_id != project.id or self._chat_person(chat) != person:
            raise refuse(f"{spec.task} was handed off from someone else's chat")
        thread = store.get_conversation(thread_id)
        board = (
            factory.project(thread.project_id, refresh_gate=False)
            if thread is not None and thread.project_id
            else None
        )
        if board is None or agent_block(board.config) is None:
            raise refuse(f"The agent {spec.task} was handed to is gone")
        receiver = factory.tickets.get_ticket_by_number(board.id, _task_number(spec.their_task))
        theirs = f"{board.name}'s T-{_task_number(spec.their_task)}"
        if receiver is None:
            raise refuse(f"{board.name} has no T-{_task_number(spec.their_task)}")
        if receiver.created_at < sender.created_at:
            raise refuse(f"{theirs} was filed before {spec.task}, so it isn't the one handed off")
        for other in sent_hand_offs(factory, chat, board.id):
            named = named_receiver(factory, other) if other.id != sender.id else None
            if named is not None and named.id == receiver.id:
                raise refuse(f"{theirs} is already T-{other.number}'s")
        link_as_named(factory, project, sender, receiver, person)
        return f"T-{sender.number} is {theirs}."

    async def _budget(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        try:
            spec = BudgetRequest.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        if spec.action == "set" and spec.limit_usd is None:
            return _error("limit_usd is required to set the limit")
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
        except OmnigentError as exc:
            return _error(exc.message)
        project = caller.project
        if agent_block(project.config) is None:
            return _error(f"{BUDGET_TOOL_NAME} only works in an Omni Agent's sessions")
        # Spend and the limit are for the agent's owner and Managers, as on its Settings page.
        if caller.level < LEVEL_MANAGE:
            return _error("The agent's budget needs Manager access to this agent")
        # The team's sessions run as the owner, so they'd pass the Manager check; only a
        # person, through their chat with the agent, changes the limit.
        if spec.action != "show" and await to_thread_joined(
            omni_budget.team_session, self._factory, conversation
        ):
            return _error(TEAM_CANT_CHANGE_LIMIT)
        try:
            receipt, previous = await to_thread_joined(self._budget_blocking, project, spec)
        except OmnigentError as exc:
            return _error(exc.message)
        watch = omni_budget.current()
        if spec.action != "show" and watch is not None:
            updated = await to_thread_joined(self._factory.project, project.id, refresh_gate=False)
            if updated is not None:
                watch.schedule_limit_changed(updated, previous)
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    async def _introduce(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        from omnigent.factory.mandate_write import replace_mandate
        from omnigent.omni_agents.automations import agent_level
        from omnigent.server.routes.sessions import announce_projects_changed

        try:
            spec = AgentIntroduce.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
        except OmnigentError as exc:
            return _error(exc.message)
        project = caller.project
        block = agent_block(project.config)
        if block is None:
            return _error(f"{INTRODUCE_TOOL_NAME} only works in an Omni Agent's sessions")
        # Its name and look are its Managers' to set, as on its Settings page; the team's
        # sessions run as the owner, so only a person's chat with it renames it.
        if caller.level < LEVEL_MANAGE or await to_thread_joined(
            omni_budget.team_session, self._factory, conversation
        ):
            return _error("Only the owner's or a Manager's chat with this agent renames it")
        service = self._agent_service()
        agent = await to_thread_joined(service.get, project.user_id, project.id)
        if agent is None:
            return _error("This agent wasn't found")
        if agent.builtin is not None:
            return _error("Omni keeps its own name")
        from omnigent.server.omni_agents import NAME_CHOSEN_KEY

        # A name the first message gave, or the person chose, stays: the name passed here
        # is ignored, so only a name this call sets must name the job.
        keeps_name = agent.named_at_send or (agent.unnamed and block.get(NAME_CHOSEN_KEY) is True)
        if not keeps_name and spec.name.strip().lower() in GENERIC_AGENT_NAMES:
            return _error('name must name the job, not "Agent", "Assistant" or "New Agent"')
        instructions = seeded_mandate(spec.instructions)
        if instructions and not agent.awaiting_introduction:
            return _error(f"Your instructions are set; change them with {MANDATE_TOOL_NAME}")
        try:
            # Seeded before the naming ends the placeholder, so a failed write can be retried.
            if instructions:
                validate_mandate(instructions)
                if factory_enabled(agent.project.config) and request is not None:
                    level = await to_thread_joined(
                        agent_level, self._factory, agent.project, caller.user_id
                    )
                    await replace_mandate(
                        request.app,
                        self._factory,
                        agent.id,
                        user_id=caller.user_id,
                        level=level,
                        mandate=instructions,
                    )
                else:
                    await to_thread_joined(
                        lambda: service.update(
                            project.user_id, project.id, instructions=instructions
                        )
                    )
            agent = await to_thread_joined(
                lambda: service.introduce(
                    project.user_id,
                    project.id,
                    name=spec.name,
                    icon=spec.icon,
                    description=spec.description,
                )
            )
        except OmnigentError as exc:
            return _error(exc.message)
        if agent is None:
            return _error("This agent wasn't found")
        # A Manager's chat renames it too, and their header and nav show it.
        for user_id in {project.user_id, caller.user_id}:
            announce_projects_changed(user_id)
        receipt = {"name": agent.name, "icon": agent.icon, "description": agent.description}
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    async def _describe(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        from omnigent.server.routes.sessions import announce_projects_changed

        try:
            spec = AgentDescribe.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            # Resolves the turn's cap too, so a forwarded or read-only turn is held to it.
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
        except OmnigentError as exc:
            return _error(exc.message)
        project = caller.project
        if agent_block(project.config) is None:
            return _error(f"{DESCRIBE_TOOL_NAME} only works in an Omni Agent's sessions")
        if caller.level < LEVEL_EDIT:
            return _error(DESCRIPTION_NEEDS_EDITOR.format(role=access_role(caller.level)))
        refusal = await to_thread_joined(description_refusal, self._factory, conversation, project)
        if refusal is not None:
            return _error(refusal)
        service = self._agent_service()
        try:
            agent = await to_thread_joined(
                lambda: service.update(project.user_id, project.id, description=spec.description)
            )
        except OmnigentError as exc:
            return _error(exc.message)
        if agent is None:
            return _error("This agent wasn't found")
        scope = await to_thread_joined(front_lead_scope, self._factory, conversation)
        # The header and Agents list reread the agent for its owner and the person in the chat.
        for user_id in {project.user_id, scope.person if scope else None} - {None}:
            announce_projects_changed(user_id)
        receipt = {"description": agent.description}
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    async def _sources(
        self,
        conversation: Conversation,
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        if request is None:
            return _error(f"{SOURCES_TOOL_NAME} needs the server's connections")
        omni_board_sources.mark_checked(conversation.id)
        receipt = await self.sources_receipt(conversation, actor, request)
        if isinstance(receipt, str):
            return _error(receipt)
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    async def sources_receipt(
        self, conversation: Conversation, actor: dict[str, str] | None, request: Request
    ) -> dict[str, Any] | str:
        """The owner's sources check, or why this session can't run it."""
        project = await self.sources_project(conversation, actor, request)
        if isinstance(project, str):
            return project
        return await self.read_sources(project, request)

    async def read_sources(self, project: Project, request: Request) -> dict[str, Any]:
        """What the owner of *project* has connected and waiting, as the tool returns it."""
        sources = await omni_sources.owner_sources(
            request.app.state, project.user_id, read_items=True
        )
        return {"summary": omni_sources.sources_summary(sources), "sources": sources}

    async def sources_project(
        self, conversation: Conversation, actor: dict[str, str] | None, request: Request
    ) -> Project | str:
        """The agent whose owner this turn speaks for, or why it can't check sources."""
        owner = getattr(request.state, "factory_credential_owner", None)
        try:
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
        except OmnigentError as exc:
            return exc.message
        project = caller.project
        if agent_block(project.config) is None:
            return f"{SOURCES_TOOL_NAME} only works in an Omni Agent's sessions"
        # The sources read as the owner's own accounts, so only the owner's chats and runs
        # see them.
        if not caller.is_owner:
            return "Only the agent's owner can check their sources"
        return project

    def _budget_blocking(
        self, project: Project, spec: BudgetRequest
    ) -> tuple[dict[str, Any], int | None]:
        service = self._agent_service()
        agent = service.get(project.user_id, project.id)
        if agent is None:
            raise OmnigentError("This agent wasn't found", code=ErrorCode.NOT_FOUND)
        previous = agent.monthly_limit_micros
        if spec.action != "show":
            limit = (
                None if spec.action == "remove" else round((spec.limit_usd or 0) * 100) * 10_000
            )
            updated = service.set_monthly_limit(project.user_id, project.id, limit)
            if updated is None:
                raise OmnigentError("This agent wasn't found", code=ErrorCode.NOT_FOUND)
            agent = updated
        view = agent_spend.agent_spend(self._factory, agent)
        return {
            "summary": agent_spend.spend_summary(view),
            "month": view["month"],
            "spent_micros": view["spent_micros"],
            "limit_micros": view["limit_micros"],
            "remaining_micros": view["remaining_micros"],
            "over_limit": view["over_limit"],
        }, previous

    def _create_blocking(
        self, creator: Project, spec: AgentCreate, person: str | None = None
    ) -> dict[str, Any]:
        """Make the agent as the creator's owner, copy its Managers and turn it on."""
        from omnigent.omni_agents.activation import ensure_agent_active
        from omnigent.server.omni_agents import creation_announcement

        factory = self._factory
        owner = creator.user_id
        service = self._agent_service()
        creating = service.get(owner, creator.id)
        if creating is None:
            raise OmnigentError("This agent wasn't found", code=ErrorCode.NOT_FOUND)
        managers = _managers(factory, creator)
        instructions = spec.instructions
        role = self._convertible_role(creator, spec.from_role) if spec.from_role else None
        if role is not None and not instructions.strip():
            instructions = role.instructions
        if instructions.strip():
            validate_mandate(instructions.strip())
        agent = service.create(
            owner,
            name=spec.name,
            description=spec.description,
            instructions=instructions,
            created_by=creator.id,
        )
        project = agent.project
        copied = (0, 0)
        try:
            for manager in managers:
                factory.grant_project(project, manager, LEVEL_MANAGE, actor=owner or "")
            active = ensure_agent_active(factory, project.id, owner)
            # Its creator hands it work by filing on its board, which needs this link.
            factory.settings.update(
                active.id,
                actor_user_id=owner,
                changes={"board_readers": [creator.id]},
            )
            if role is not None:
                copied = copy_role_memory(factory, creator.id, role, project.id, person)
        except Exception:
            # A half-made agent would be unreachable by its creator, and a retry
            # would make a second one.
            try:
                if (store := factory.project_store) is not None:
                    store.delete(project.id, user_id=owner)
            except Exception:
                _logger.exception("Couldn't remove half-made agent %s", project.id)
            raise
        receipt: dict[str, Any] = {
            "id": agent.id,
            "name": project.name,
            "kind": spec.kind or specialty_kind(project.name),
            "owner": owner,
            "managers": managers,
            "parent_id": agent.parent_id,
            "announcement": creation_announcement(agent, creating),
        }
        if role is not None:
            receipt["from_role"] = {
                "id": api_identity_id(role.id),
                "name": role.name,
                "memory_shared": copied[0],
                "memory_kept_personal": copied[1],
            }
        return receipt

    def _convertible_role(self, creator: Project, role_id: str) -> ProjectIdentity:
        """The role *role_id* on *creator*'s board that may become an agent."""
        key = identity_key(role_id)
        if key in (LEAD_IDENTITY_UUID, BACK_OFFICE_IDENTITY_UUID, AUDITOR_IDENTITY_UUID):
            raise OmnigentError(BOARD_ROLES_STAY, code=ErrorCode.INVALID_INPUT)
        role = self._factory.identities.get_identity(creator.id, key) if key else None
        if role is None:
            raise OmnigentError(
                "No role with that id on this board; see identity_list",
                code=ErrorCode.NOT_FOUND,
            )
        return role

    async def _use_agent(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        try:
            spec = AgentUse.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
            if agent_block(caller.project.config) is None:
                return _error(f"{AGENT_USE_TOOL_NAME} only works in an Omni Agent's sessions")
            if not self._picks_specialists(conversation, caller.project):
                return _error(USE_NEEDS_LEAD_OR_BACK_OFFICE)
            if caller.level < LEVEL_MANAGE:
                return _error("Picking a specialist needs Manager access to this agent")
            receipt = await to_thread_joined(self._use_blocking, caller, spec, conversation)
        except OmnigentError as exc:
            return _error(exc.message)
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    def _picks_specialists(self, conversation: Conversation, board: Project) -> bool:
        """Whether *conversation* is this board's live Lead or its back office on a task."""
        from omnigent.factory.board_reads import back_office_task

        factory = self._factory
        if factory.session_identity(conversation.id, board.id, conversation=conversation) == (
            LEAD_IDENTITY_UUID
        ):
            return True
        return back_office_task(factory, board, conversation) is not None

    def _use_blocking(
        self, caller: FactoryCaller, spec: AgentUse, conversation: Conversation | None = None
    ) -> dict[str, Any]:
        """Let the caller's board file on the owner's agent *spec.agent_id*, as creation does.

        Only an agent linked to the caller qualifies (see :meth:`_linked`), so an agent made
        from another's instructions can't reach the team those instructions name.
        """
        from omnigent.omni_agents.activation import ensure_agent_active

        factory = self._factory
        creator = caller.project
        owner = creator.user_id
        agent = self._agent_service().get(owner, spec.agent_id)
        if agent is None or agent.id == creator.id or agent.project.user_id != owner:
            raise OmnigentError(UNKNOWN_AGENT, code=ErrorCode.NOT_FOUND)
        # The person behind the turn picks only an agent they manage too; a capped turn's
        # lower level counts, as it does on this agent.
        level = factory.project_level(agent.project, caller.principal_id) or 0
        if caller.level_cap is not None:
            level = min(level, caller.level_cap)
        if level < LEVEL_MANAGE:
            raise OmnigentError(
                f"Picking {agent.project.name} needs Manager access to it",
                code=ErrorCode.FORBIDDEN,
            )
        if not self._linked(creator, agent, conversation):
            asked = self._ask_to_use(caller, agent, conversation)
            if asked is not None:
                return asked
        active = ensure_agent_active(factory, agent.id, owner)
        readers = list(factory_settings(active.config).get("board_readers") or [])
        if creator.id not in readers:
            factory.settings.update(
                active.id,
                actor_user_id=owner,
                changes={"board_readers": [*readers, creator.id]},
            )
        return {
            "id": agent.id,
            "name": active.name,
            "kind": spec.kind or specialty_kind(active.name),
            "can_file": True,
        }

    def _linked(
        self, creator: Project, agent: OmniAgent, conversation: Conversation | None
    ) -> bool:
        """Whether *creator* may pick *agent*: it or its own maker made *agent*, *agent*
        already takes its work, or a person named *agent* in the message that started
        this turn."""
        from omnigent.factory.board_team import team_entries
        from omnigent.server.omni_agents import OmniAgent as _Agent

        made_by = agent.created_by
        if made_by == creator.id:
            return True
        own = _Agent.from_project(creator)
        if made_by is not None and own is not None and own.created_by == made_by:
            return True
        settings = factory_settings(agent.project.config)
        if creator.id in (settings.get("board_readers") or []):
            return True
        if any(entry.get("agent_id") == creator.id for entry in team_entries(settings)):
            return True
        said = self._person_words(conversation) if conversation is not None else None
        return said is not None and _names_agent(said, agent)

    def _ask_to_use(
        self, caller: FactoryCaller, agent: OmniAgent, conversation: Conversation | None
    ) -> dict[str, Any] | None:
        """Ask on the back office's task whether the caller may use *agent*; ``None`` once
        a person allowed it, so the link is recorded. Refused outside a task, with no task
        to ask on, and after a person said no."""
        from omnigent.factory.board_reads import back_office_task
        from omnigent.omni_agents import agent_use_asks

        factory = self._factory
        board = caller.project
        name = agent.project.name
        ticket_id = (
            back_office_task(factory, board, conversation) if conversation is not None else None
        )
        if conversation is None or ticket_id is None:
            raise OmnigentError(USE_NOT_LINKED.format(name=name), code=ErrorCode.FORBIDDEN)
        said = agent_use_asks.answer(factory, board, ticket_id, agent.project)
        if said is not None:
            agent_use_asks.clear_ask(factory, board, ticket_id, agent.project, conversation.id)
            if said == "deny":
                raise OmnigentError(USE_DECLINED.format(name=name), code=ErrorCode.FORBIDDEN)
            return None
        # Only someone who manages both agents can answer it.
        deciders = [
            person
            for person in dict.fromkeys([board.user_id, *_managers(factory, board)])
            if person and (factory.project_level(agent.project, person) or 0) >= LEVEL_MANAGE
        ]
        if not deciders or not agent_use_asks.raise_ask(
            factory,
            board,
            ticket_id,
            agent.project,
            session_id=conversation.id,
            responders=deciders,
        ):
            raise OmnigentError(USE_NOT_LINKED.format(name=name), code=ErrorCode.FORBIDDEN)
        return {
            "id": agent.id,
            "name": name,
            "can_file": False,
            "asked": True,
            "note": USE_ASKED.format(name=name, tool=AGENT_USE_TOOL_NAME),
        }

    def _person_words(self, conversation: Conversation) -> str | None:
        """The message a person typed to start *conversation*'s live turn, if one did.

        A task's recorded quote doesn't count: the agent may set that itself.
        """
        from omnigent.omni_agents.inline_jobs import _latest_person_message
        from omnigent.turn_source import TURN_PERSON_STARTED_LABEL_KEY, person_started

        store = self._factory.conversation_store
        if store is None:
            return None
        try:
            mark = store.get_labels(conversation.id, (TURN_PERSON_STARTED_LABEL_KEY,)).get(
                TURN_PERSON_STARTED_LABEL_KEY
            )
            said = _latest_person_message(store, conversation.id) if person_started(mark) else None
        except Exception:
            _logger.warning("Couldn't read the person's message for this turn", exc_info=True)
            return None
        return said[0] if said is not None else None

    async def _list_agents(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        request: Request | None,
        actor: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            spec = AgentList.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        state = request.app.state if request is not None else None
        permissions = getattr(state, "permission_store", None)
        hosts = getattr(state, "host_store", None)
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            listing = await to_thread_joined(
                self._list_blocking,
                conversation,
                spec.agent_id,
                permissions,
                hosts,
                name=spec.name,
                actor=actor,
                credential_owner=owner,
            )
        except OmnigentError as exc:
            return _error(exc.message)
        return {"result": {"output": json.dumps(listing)}, "isError": False}

    def _person(self, conversation: Conversation) -> str | None:
        """Whom *conversation* chats for; it lists that person's agents, at their access."""
        factory = self._factory
        own = agent_project_id(factory, conversation)
        if own is None or is_team_session(factory, conversation):
            raise OmnigentError(NOT_A_PERSONS_CHAT, code=ErrorCode.FORBIDDEN)
        scope = front_lead_scope(factory, conversation)
        if scope is not None:
            if scope.person is None:
                raise OmnigentError(NOT_A_PERSONS_CHAT, code=ErrorCode.FORBIDDEN)
            return scope.person
        # Without permissions one person uses the server, and owns every agent.
        project = factory.project(own, refresh_gate=False)
        assert project is not None
        return project.user_id

    def _list_blocking(
        self,
        conversation: Conversation,
        agent_id: str | None,
        permissions: PermissionStore | None,
        hosts: Any,
        *,
        name: str | None = None,
        actor: dict[str, str] | None = None,
        credential_owner: Any = None,
    ) -> dict[str, Any]:
        from omnigent.server.omni_agents import (
            OmniAgentThreads,
            ensure_thread_presentation,
            shared_agent,
            shared_agent_projects,
        )

        factory = self._factory
        own = agent_project_id(factory, conversation)
        if own is not None and is_team_session(factory, conversation):
            caller = self._board_tools._caller(conversation, actor, credential_owner)
            return self._team_listing(caller, agent_id, name)
        person = self._person(conversation)
        conversations = factory.conversation_store
        if conversations is None:
            raise OmnigentError(
                "Session storage is unavailable", code=ErrorCode.RUNNER_UNAVAILABLE
            )
        threads = OmniAgentThreads(conversations, permissions if factory.authenticated else None)
        agents = [
            agent
            for agent in self._agent_service().list(person)
            if agent.id != conversation.project_id
        ]
        # Shared agents the person may give work to: an Editor or Manager has a thread to
        # ask in, a Viewer only reads.
        mine = {agent.id for agent in agents} | {conversation.project_id}
        agents.extend(
            agent
            for project, level in shared_agent_projects(factory, person)
            if level_satisfies(level, LEVEL_EDIT)
            and (agent := shared_agent(project, level)) is not None
            and agent.id not in mine
        )
        agents, agent_id = _pick_agents(agents, agent_id, name)
        details = entry_details(factory, agents)
        rows = []
        for agent in agents:
            thread = threads.current(person, agent)
            if thread is None:
                try:
                    thread = self._start_thread(
                        conversation, agent, person, threads, permissions, hosts
                    )
                except Exception:
                    # One agent that can't start a thread shouldn't hide the rest; asked
                    # for by itself, its reason is the answer.
                    if agent_id is not None:
                        raise
                    _logger.warning(
                        "agent_list couldn't start a thread with agent %s",
                        agent.id,
                        exc_info=True,
                    )
            if thread is not None and factory.conversation_store is not None:
                ensure_thread_presentation(factory.conversation_store, thread, factory.agent_store)
            rows.append(
                {
                    "id": agent.id,
                    "name": agent.project.name,
                    "description": agent.description,
                    "intake": _intake(agent),
                    "access": agent.access,
                    "owner": agent.project.user_id,
                    **details[agent.id],
                    "session_id": self._reachable(conversation, thread),
                }
            )
        return {"object": "list", "data": rows}

    def _team_listing(
        self, caller: FactoryCaller, agent_id: str | None, name: str | None
    ) -> dict[str, Any]:
        """The owner's other agents the caller may give work to, for this agent's role sessions.

        A role session has no person's thread to reach, so each row says whether this
        board may file on the agent instead. Like a person's chat, it lists only agents
        the turn's person holds at Editor or above. It reads without the writes the
        person's listing makes.
        """
        factory = self._factory
        own = caller.project
        principal = caller.principal_id

        def held(agent: OmniAgent) -> bool:
            level = factory.project_level(agent.project, principal) or 0
            if caller.level_cap is not None:
                level = min(level, caller.level_cap)
            return level_satisfies(level, LEVEL_EDIT)

        agents = [
            agent
            for agent in self._agent_service().active(own.user_id)
            if agent.id != own.id and held(agent)
        ]
        agents, _ = _pick_agents(agents, agent_id, name, list_known=False)
        rows = [
            {
                "id": agent.id,
                "name": agent.project.name,
                "description": agent.description,
                "intake": _intake(agent, TEAM_AGENT_INTAKE),
                "access": agent.access,
                "can_file": own.id
                in (factory_settings(agent.project.config).get("board_readers") or []),
                "session_id": None,
            }
            for agent in agents
        ]
        return {"object": "list", "data": rows}

    def _reachable(self, conversation: Conversation, thread: str | None) -> str | None:
        """*thread*, when the agents' thread rules let *conversation* message it."""
        if thread is None:
            return None
        target = self._factory.session_conversation(thread)
        if target is None or message_refusal(self._factory, conversation, target) is not None:
            return None
        return thread

    def _start_thread(
        self,
        conversation: Conversation,
        agent: OmniAgent,
        person: str | None,
        threads: OmniAgentThreads,
        permissions: PermissionStore | None,
        hosts: Any,
    ) -> str:
        """Start *person*'s thread with *agent*, placed like the agent's or this chat.

        The person's own agent has its board turned on first, as opening it from the Agents
        list does. An existing thread that wins the claim is kept.
        """
        from omnigent.native.permission_modes import automatic_review_launch_args
        from omnigent.omni_agents.activation import ensure_agent_active
        from omnigent.planes.session_harness import resolve_session_harness
        from omnigent.server.project_session_cleanup import project_fence_options

        factory = self._factory
        conversations = factory.conversation_store
        assert conversations is not None
        if agent.project.user_id == person:
            project = ensure_agent_active(factory, agent.id, person, host_store=hosts)
            config = project.config or {}
        else:
            # A shared agent's board is already on, and the owner's saved launch defaults
            # name their own hosts and folders, so the person's thread takes this chat's.
            project = agent.project
            config = {}
        saved_host = config.get("host_id")
        placed = isinstance(saved_host, str) and bool(saved_host)
        saved_agent = config.get("agent_id")
        agent_id = (
            saved_agent if isinstance(saved_agent, str) and saved_agent else conversation.agent_id
        )
        harness_override = None if placed else conversation.harness_override
        # Like a thread started from the app, it starts in the harness's automatic reviewer.
        harness = resolve_session_harness(
            replace(
                conversation,
                agent_id=agent_id,
                harness_override=harness_override,
                sub_agent_name=None,
            ),
            agent_store=factory.agent_store,
        )
        created = conversations.create_conversation(
            title=project.name,
            agent_id=agent_id,
            host_id=saved_host if placed else conversation.host_id,
            workspace=_thread_workspace(
                config.get("workspace"),
                conversation.workspace,
                placed=placed,
                same_host=not placed or saved_host == conversation.host_id,
            ),
            harness_override=harness_override,
            project_id=project.id,
            terminal_launch_args=automatic_review_launch_args(harness),
            **project_fence_options(factory, person),
        )
        # Owned before it's labeled, as the web flow does, so a racing claim sees it.
        try:
            if permissions is not None and person is not None:
                permissions.ensure_user(person)
                permissions.grant(person, created.id, LEVEL_OWNER)
            thread, _ = threads.claim(person, agent, created.id)
        except Exception:
            conversations.archive_conversation_if_project(
                created.id, expected_project_id=project.id
            )
            raise
        if thread != created.id:
            conversations.archive_conversation_if_project(
                created.id, expected_project_id=project.id
            )
        return thread

    async def _edit_mandate(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        *,
        request: Request | None,
    ) -> dict[str, Any]:
        try:
            edit = MandateEdit.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        project_id = conversation.project_id
        if not project_id:
            return _error(f"{MANDATE_TOOL_NAME} only works in an Omni Agent's sessions")
        project = await to_thread_joined(self._factory.project, project_id, refresh_gate=False)
        if project is None or agent_block(project.config) is None:
            return _error(f"{MANDATE_TOOL_NAME} only works in an Omni Agent's sessions")
        # The agent's rules change only for a Manager: in a person's chat, or on a task
        # for its requester. Factory's own check reads the session owner's level, which
        # would let the agent's rights through, so it's not the gate here.
        refusal = await to_thread_joined(_mandate_refusal, self._factory, conversation, project)
        if refusal is not None:
            return _error(refusal)
        # Only what the edit writes: a new heading, or new text. Removals stay allowed.
        heading = edit.section if edit.operation == "add_section" else None
        written_text = "\n".join(part for part in (heading, edit.text) if part)
        if mentions_skills(written_text):
            from omnigent.omni_agents.skills import skill_names

            def _names_a_skill() -> bool:
                return names_a_skill(written_text, skill_names(self._factory, project_id))

            if await to_thread_joined(_names_a_skill):
                return _error(SKILL_IN_MANDATE_REFUSAL)
        for _attempt in range(_MANDATE_WRITE_ATTEMPTS):
            current = _mandate_of(project)
            try:
                updated = apply_mandate_edit(current, edit)
            except OmnigentError as exc:
                return _error(f"Refused: {exc.message}")
            if not updated.strip():
                return _error(
                    "Refused: that edit would leave the mandate empty; a person clears it"
                )
            # Served by Factory's beta tools: the agent's own write, kept in the history.
            # The base text keeps it from reverting a person's edit or Undo since the read.
            written = await self._factory.call_tool(
                conversation,
                "mandate_propose",
                {"text": updated, "expected_mandate": current},
                actor,
                request=request,
            )
            if not _is_stale_base(written):
                break
            project = await to_thread_joined(self._factory.project, project_id, refresh_gate=False)
            if project is None:
                return _error(f"{MANDATE_TOOL_NAME} only works in an Omni Agent's sessions")
        if written.get("isError"):
            return written
        # Below Manager level, or for forwarded input, the write is a proposal a person
        # accepts, so whether it saved is read back rather than assumed.
        after = await to_thread_joined(self._factory.project, project_id, refresh_gate=False)
        size = mandate_size(updated)
        receipt: dict[str, Any] = {
            "result": written.get("result", {}).get("output"),
            "saved": after is not None and _mandate_of(after) == updated,
            "mandate_bytes": size.bytes,
            "estimated_tokens": size.estimated_tokens,
            "target_tokens": MANDATE_TARGET_TOKENS,
            "over_target": size.over_target,
        }
        if note := over_target_note(updated):
            receipt["note"] = note
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    def _share_reviewed(
        self, conversation: Conversation, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if arguments:
            return _error(f"{SHARE_REVIEW_TOOL_NAME} takes no arguments")
        project_id = conversation.project_id
        project = self._factory.project(project_id, refresh_gate=False) if project_id else None
        if project is None or agent_block(project.config) is None:
            return _error(f"{SHARE_REVIEW_TOOL_NAME} only works in an Omni Agent's sessions")
        scope = front_lead_scope(self._factory, conversation)
        if scope is None or scope.person is None or scope.person != project.user_id:
            return _error("Refused: only the owner's chat records the share review")
        if not share_review_pending(self._factory, project):
            return _error("Refused: no share review is waiting")
        store = self._factory.project_store
        if store is None:
            return _error("This server has no projects, so no agents")
        # Reread after the share scan, so a config edit made meanwhile isn't undone.
        current = store.get(project.id, user_id=project.user_id)
        if current is None or agent_block(current.config) is None:
            return _error("Refused: the agent couldn't be updated")
        block = {**(agent_block(current.config) or {}), SHARE_REVIEWED_FLAG: True}
        updated = store.update(
            project.id,
            user_id=project.user_id,
            config={**current.config, OMNI_AGENT_CONFIG_KEY: block},
        )
        if updated is None:
            return _error("Refused: the agent couldn't be updated")
        return {
            "result": {"output": "Recorded. The share review won't be asked again."},
            "isError": False,
        }


def _intake(agent: OmniAgent, how: str = AGENT_INTAKE) -> str:
    """What *agent* takes on, then how to ask it."""
    takes_on = agent.description.strip() or f"Work for {agent.project.name}."
    return f"{takes_on.rstrip('.')}. {how}"


def _pick_agents(
    agents: list[OmniAgent], agent_id: str | None, name: str | None, *, list_known: bool = True
) -> tuple[list[OmniAgent], str | None]:
    """*agents* narrowed to *agent_id* or *name*, and the one agent's id when there is one.

    With *list_known*, a name that matches none lists the names that do.
    """
    if agent_id is not None:
        agents = [agent for agent in agents if agent.id == agent_id]
        if not agents:
            raise OmnigentError(UNKNOWN_AGENT, code=ErrorCode.NOT_FOUND)
    if name is not None:
        wanted = _agent_name_key(name)
        named = [agent for agent in agents if _agent_name_key(agent.project.name) == wanted]
        if not named:
            if not list_known:
                raise OmnigentError(
                    f"No agent you can give work to is named {name.strip()!r}; "
                    "list them without a name",
                    code=ErrorCode.NOT_FOUND,
                )
            known = ", ".join(sorted(agent.project.name for agent in agents)) or "none"
            raise OmnigentError(
                f"No agent is named {name.strip()!r}. Their agents: {known}",
                code=ErrorCode.NOT_FOUND,
            )
        agents = named
        if len(named) == 1:
            agent_id = named[0].id
    return agents, agent_id
