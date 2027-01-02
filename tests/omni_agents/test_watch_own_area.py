"""An agent with an ongoing purpose watches its own area from its first turn, unasked.

The watches are automations, not session watches, and the skills and the tool description
are what the model reads to make them. The flow that follows from those words is in
``tests/server/test_omni_agent_watch_own_area.py``.
"""

from __future__ import annotations

from omnigent.omni_agents.guidance import INTRODUCE_TOOL_NAME
from tests._helpers.omni_guidance import assert_lives_in, flat, home_text, tool_description


def test_a_new_agent_with_an_ongoing_purpose_sets_up_its_watches_in_the_same_turn() -> None:
    assert_lives_in(
        "skill:omni-new-agent",
        "An agent with an ongoing purpose",
        "Set this up in the same turn it's made",
        "Event automations** on each source where its work shows up",
        "with `trigger_template`",
        "Find work from connected sources",
        "`FREQ=MINUTELY;INTERVAL=15`",
        "Reply in one line naming the watches",
        "The chat shows each automation as a chip",
    )


def test_a_watch_is_an_automation_never_a_session_watch() -> None:
    assert_lives_in("skill:omni-new-agent", "never `sys_watch_set`")
    assert_lives_in("skill:omni-automations", "Never use `sys_watch_set`")


def test_the_naming_tool_tells_an_ongoing_agent_to_set_up_its_watches() -> None:
    description = flat(tool_description(INTRODUCE_TOOL_NAME))
    assert "ongoing" in description and "no watches yet" in description
    assert "load the `omni-new-agent` skill" in description


def test_a_new_agent_does_not_duplicate_watches_it_already_has() -> None:
    assert_lives_in(
        "skill:omni-new-agent",
        "`sys_scheduled_task_list`",
        "whose `omni_agent_id` is the agent's",
        "make only the sources and sweep that are missing",
    )


def test_an_agent_aims_its_watches_from_its_own_chat_without_naming_itself() -> None:
    assert_lives_in(
        "skill:omni-new-agent",
        "In the agent's own chat, leave `project_id` out",
        "runs on the chat's host",
    )


def test_the_sweep_lets_the_server_file_its_tasks() -> None:
    assert_lives_in(
        "skill:omni-new-agent",
        "check the agent's sources that have no event automation",
        "end with a `TASK:` line for each new item",
    )


def test_a_request_with_its_own_schedule_gets_only_that_automation() -> None:
    assert_lives_in("skill:omni-new-agent", "make only that automation and none of these")


def test_a_live_incident_gets_its_own_watch_that_ends_with_the_situation() -> None:
    assert_lives_in(
        "skill:omni-automations",
        "An incident, rollout or ramp the agent is working on gets its own watch while it lasts",
        "In the agent's own chat leave `project_id` out",
        "a `TASK:` line and a `THREAD:` line naming the situation",
        "the run deletes this automation with `sys_scheduled_task_delete`",
        "an `UNTIL` 7 days out, not `trigger_template`, so every run can read",
        "delete its watch with `sys_scheduled_task_delete` in that same turn",
    )
    assert "omni_task_record" not in home_text("skill:omni-automations")


def test_watch_runs_get_a_default_cost_cap_the_person_can_raise() -> None:
    assert_lives_in(
        "skill:omni-new-agent",
        "pass `max_cost_usd` 1 on each watch and 2 on the sweep",
        "count toward the agent's monthly budget",
        "A sweep run that finds nothing ends in one short turn",
    )
    assert_lives_in("skill:omni-automations", "Pass `max_cost_usd` 1, the default per run")
    assert_lives_in(
        "skill:omni-standing-jobs",
        "and `max_cost_usd` 2, its default per run as it reads every source",
    )


def test_a_one_off_review_given_to_a_specialist_sets_up_no_automation() -> None:
    # A reusable specialist's purpose is the work it does when asked, not an area to watch.
    assert_lives_in(
        "skill:omni-new-agent",
        "when the person stated that purpose for it",
        "A specialist that does one piece of work when asked, such as a review or a deploy, is "
        "reusable but has no ongoing purpose: it sets up none of these, even when it was made "
        "for a request like that.",
    )
    assert_lives_in(
        "skill:omni-automations",
        "when the person asked for that watch",
        "A task you're handed to do once (one review, one lookup) is not that ask: do it, and "
        "set up no automation, watch, sweep or schedule for it.",
    )
    assert_lives_in(
        "tool:sys_scheduled_task_create",
        "Create one only when a person, or your requester, asked for a schedule, a watch or a "
        "reminder: a one-off task is not that ask.",
    )


def test_an_automation_run_now_goes_through_the_run_tool_not_the_chat() -> None:
    assert_lives_in(
        "skill:omni-automations",
        "When the person asks to run an existing automation now",
        "Find its `scheduled_task_id` with `sys_scheduled_task_list`",
        "call `sys_scheduled_task_run` with that id",
        "don't do its work inline in the chat",
    )
