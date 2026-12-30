"""An agent with an ongoing purpose watches its own area from its first turn, unasked.

The watches are automations, not session watches, and the skills and the tool description
are what the model reads to make them. The flow that follows from those words is in
``tests/server/test_omni_agent_watch_own_area.py``.
"""

from __future__ import annotations

from omnigent.omni_agents.guidance import INTRODUCE_TOOL_NAME, OMNI_GUIDANCE
from tests._helpers.omni_guidance import assert_lives_in, flat, tool_description


def test_a_new_agent_with_an_ongoing_purpose_sets_up_its_watches_in_the_same_turn() -> None:
    assert_lives_in(
        "skill:omni-new-agent",
        "An agent with an ongoing purpose",
        "Set this up in the same turn it's made",
        "Event automations** on each source where its work shows up",
        "with `trigger_template` and `project_id` set to the agent's id",
        "Find work from connected sources",
        "`FREQ=MINUTELY;INTERVAL=15`",
        "Reply in one line naming them",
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
        "skill:omni-new-agent", "`sys_scheduled_task_list`", "make only the missing ones"
    )


def test_a_live_incident_gets_its_own_watch_that_ends_with_the_situation() -> None:
    assert_lives_in(
        "skill:omni-automations",
        "An incident, rollout or ramp the agent is working on gets its own watch while it lasts",
        "`project_id` set to the agent's id",
        "each finding becomes a task on the agent's board with `omni_task_record`",
        "watching and investigating need no approval",
        "anything beyond them waits on the agent's mandate",
        "delete its watch with `sys_scheduled_task_delete` in that same turn",
        "say so on the task in one line",
    )


def test_the_always_loaded_automation_mode_names_the_live_watch() -> None:
    modes = flat(OMNI_GUIDANCE.partition("### Pick a mode for every request")[2])
    assert "a watch on a service or live incident" in modes
