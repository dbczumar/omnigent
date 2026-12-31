"""The web hides agent_run_brief from the chat by matching its fixed lines.

web/src/lib/systemMessage.ts repeats those lines; this keeps the two in step.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from omnigent.entities import ScheduledTask
from omnigent.omni_agents.automations import agent_run_brief
from tests.server.test_factory_beta import ALICE

WEB_SYSTEM_MESSAGE = Path(__file__).resolve().parents[2] / "web/src/lib/systemMessage.ts"

TRIGGER_PROMPT = (
    '<!-- omnigent-trigger v1 {"service":"pagerduty"} -->\n'
    "This automation watches PagerDuty and starts one Omnigent session per new item.\n"
    "Handle it."
)

INTRO = [
    "<omni-agent-automation>\n",
    "You are handling this automation (",
    ") as yourself, the agent. Handle what it found. Do not post into anyone's chat with you.\n",
]
GUARDS = [
    "Investigating is read-only: post to an outside service as the owner (a note, comment, "
    "reply, message, issue or pull request) only if the person asked for that post. "
    "Otherwise leave it out, and if a post would help, ask the owner one plain question in "
    "your reply.\n"
    "Beyond reading and reporting, act on an outside service (a rollback, a restart, a "
    "ticket or flag change) only where the person asked for that work or gave you a job "
    "that covers it. Otherwise ask the owner one plain question in your reply.\n",
    "Before you conclude that a service has no tools here, search for them with tool search "
    "if your harness has it. If its MCP server is still connecting, wait and check again, for "
    "up to two minutes in all; only then say the service is unreachable.\n",
    "If you couldn't do what this automation asks (something it needs is missing, "
    "unreadable or unreachable), first report the run with sys_scheduled_run_report, "
    "blocked or failed with a one-line reason, then end with an OUTCOME line saying what "
    "stopped you.\n",
]
PREVIOUS = [
    "This is this automation's first run: no earlier run of it has finished.\n",
    "This automation's earlier runs couldn't be read for this run. Say so in your "
    "reply, and don't report anything as new that an earlier run may already have "
    "reported.\n",
    "None of this automation's earlier runs finished its check, so treat everything you "
    "find as not yet reported.\n",
    "This automation's previous run started ",
    "What it reported is already reported: don't report it again as new. Report only "
    "what changed since it started, or what it couldn't check.\n",
]
PREVIOUS_HANDLED = (
    "Items its earlier runs finished, which are not new: skip them, closed or answered ones "
    "included, and don't list them again:\n"
)
PREVIOUS_UNREPORTED = (
    "It also listed these, but none of them got a task, so they aren't reported yet; "
    "list each again if it still needs your owner:\n"
)
SWEEP = (
    "This is your sweep of every source your owner connected, whatever this automation's "
    "instructions name. First call omni_sources_check, then check each source for what's new "
    "since the previous run and needs your owner: one it lists as connected through what its "
    "`via` names, any other with your own tools if they can read it. On GitHub, open pull "
    "requests waiting on their review; on a calendar, invites still waiting on their reply; in "
    "chat, messages that ask something of them; in mail, review requests from any code host and "
    "mail that asks something of them; elsewhere, work for them. Each such item is "
    "one item below: list it from what the source shows, without reading further into it, as "
    "each gets its own task and run. Name any source you couldn't read.\n"
)
TRIGGER_SCOPE = [
    "If this check finds one or more separate items, don't handle them here: "
    "list each on its own line,\n",
    "  MATCH: <the item's id or link and a short summary>\n",
    "and end there. Each item then runs on its own. Otherwise:\n",
]
MATCH_SCOPE = [
    "An earlier check of this automation found one or more items; "
    "this run handles only this one:\n  ",
    "\nDon't check for other items, and don't list items with MATCH lines.\n",
]
CLOSING = [
    "Finish your final reply with exactly one of these:\n",
    "- If it was quick and nothing needs tracking (a question answered, an alert that "
    "resolved itself, a change approved as is), one line:\n",
    "  OUTCOME: <what you did, in one short sentence>\n",
    "- If it needs follow-up work that should be tracked, a task title line, then a short "
    "description on the lines after it:\n",
    "  TASK: <short task title>\n",
    "  PRIORITY: <urgent, high, medium or low>, a line to add only when what it found makes "
    "the level obvious, such as an outage\n",
    "  <what needs doing and where it stands>\n",
    "The server files the task on your board for you; don't file it yourself.\n",
    "- If you couldn't do the check at all (its service or tools were still unreachable "
    "after the wait), one line instead, and no task:\n",
    "  NOT CHECKED: <which service, and what failed>\n",
    "In journal notes and these lines, say what you did or found, not that a session started.\n",
    "If this check went through items that can come up again (a pull request, a ticket, a "
    "message), name each one it finished on a line of its own, closed or answered ones "
    "included, with its link:\n",
    "  HANDLED: <its link>\n",
    "Later runs skip the items named this way.\n",
    "If what you handled belongs to something that can come up again (an incident, a "
    "thread, an issue or a pull request), name it on a line before the OUTCOME or TASK "
    "line:\n",
    "  THREAD: <its id or link>\n",
    "A repeat of it is then added to the open task instead of making a new one. ",
    "Without a THREAD line, a task with the same title as this automation's open one "
    "is added to that one.",
    "\n</omni-agent-automation>",
]


def _task(**overrides: Any) -> ScheduledTask:
    fields: dict[str, Any] = {
        "id": "a" * 32,
        "name": "Triage incidents",
        "prompt": "Check the queue.",
        "rrule": "FREQ=DAILY",
        "user_id": ALICE,
        "agent_id": "agent",
        "timezone": "UTC",
        "created_at": 0,
    }
    fields.update(overrides)
    return ScheduledTask(**fields)


def test_each_brief_variant_has_the_fixed_lines_the_web_matches() -> None:
    trigger = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id="s")
    schedule_brief = agent_run_brief(_task())
    trigger_brief = agent_run_brief(trigger)
    match_brief = agent_run_brief(trigger, match="INC-7 checkout is down")

    for brief in (schedule_brief, trigger_brief, match_brief):
        for line in INTRO[:1] + INTRO[2:] + GUARDS + CLOSING:
            assert line in brief, line
    assert INTRO[1] in schedule_brief and INTRO[1] in match_brief
    for line in TRIGGER_SCOPE:
        assert line in trigger_brief
        assert line not in match_brief and line not in schedule_brief
    for line in MATCH_SCOPE:
        assert line in match_brief
        assert line not in trigger_brief and line not in schedule_brief

    # The web source joins its string literals with `+`; compare against the joined text.
    web_source = re.sub(r'"\s*\+\s*"', "", WEB_SYSTEM_MESSAGE.read_text())
    for line in (
        INTRO
        # The web keeps the two posting lines as separate constants.
        + GUARDS[0].splitlines(keepends=True)
        + GUARDS[1:]
        + PREVIOUS
        + [PREVIOUS_HANDLED, PREVIOUS_UNREPORTED, SWEEP]
        + TRIGGER_SCOPE
        + MATCH_SCOPE
        + CLOSING
    ):
        assert line.replace("\n", "\\n") in web_source, line


def test_each_brief_is_exactly_the_lines_the_web_matches() -> None:
    """The web hides the brief only when it matches whole, so a new line must reach both."""
    trigger = _task(prompt=TRIGGER_PROMPT, session_mode="continue", session_id="s")
    match = "INC-7 checkout is down"

    def expected(name: str, scope: str) -> str:
        return f"{INTRO[0]}{INTRO[1]}{name!r}{INTRO[2]}{''.join(GUARDS)}{scope}{''.join(CLOSING)}"

    assert agent_run_brief(_task()) == expected("Triage incidents", "")
    assert agent_run_brief(trigger) == expected("Triage incidents", "".join(TRIGGER_SCOPE))
    assert agent_run_brief(trigger, match=match) == expected(
        "Triage incidents", MATCH_SCOPE[0] + match + MATCH_SCOPE[1]
    )
    # A run that continues a session can't report, so the web must hide it without that line.
    assert agent_run_brief(_task(), can_report=False) == expected("Triage incidents", "").replace(
        GUARDS[2], ""
    )


def test_a_fresh_sessions_note_of_its_previous_run_sits_where_the_web_matches_it() -> None:
    note = PREVIOUS[0]
    brief = agent_run_brief(_task(), previous=note)
    assert brief == agent_run_brief(_task()).replace(GUARDS[2], note + GUARDS[2])


def test_a_sweep_run_is_told_to_cover_every_source_and_list_each_item() -> None:
    """A sweep lists what it finds as items, so the web hides its brief like a check's."""
    sweep = _task(name="Find work from connected sources")
    note = PREVIOUS[0]
    guards = [*GUARDS[:2], note, SWEEP, GUARDS[2]]
    assert agent_run_brief(sweep, previous=note) == (
        f"{INTRO[0]}{INTRO[1]}{sweep.name!r}{INTRO[2]}{''.join(guards)}"
        f"{''.join(TRIGGER_SCOPE)}{''.join(CLOSING)}"
    )
    # The run for one item it found handles only that item.
    one = agent_run_brief(sweep, match="Review: Fix the retry backoff")
    assert SWEEP not in one and MATCH_SCOPE[1] in one
