"""The hand-off turn acknowledges first, records first, and only then replies."""

from __future__ import annotations

from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY, guidance
from omnigent.omni_agents.guidance import OMNI_GUIDANCE, TASK_TOOL_NAME, preloaded_factory_tools
from tests._helpers.omni_guidance import flat, skill_text

_MODES = flat(OMNI_GUIDANCE.partition("### Pick a mode for every request")[2].partition("###")[0])
_HAND_OFF = _MODES.partition("**Hand off:**")[2].partition("- **")[0]


def test_the_guidance_records_first_before_any_skill_load_or_lookup() -> None:
    record = _HAND_OFF.index(f"`{TASK_TOOL_NAME}` as the first tool call")
    assert "before any skill load or lookup" in _HAND_OFF[record:]
    assert "load the `omni-hand-off` skill" in _HAND_OFF
    assert "one plain sentence" not in _HAND_OFF


def test_the_guidance_writes_a_line_before_the_record() -> None:
    # The reply text comes out before the first tool call, so the person sees it at once.
    line = _HAND_OFF.index("one short line on what you'll do, then")
    record = _HAND_OFF.index(f"`{TASK_TOOL_NAME}` as the first tool call")
    assert line < record


def test_the_guidance_acknowledges_in_one_line_before_the_first_tool_call() -> None:
    talk = flat(OMNI_GUIDANCE.partition("### How you talk")[2].partition("### Pick a mode")[0])
    assert (
        "Before your first tool call, say in one friendly line what you'll do, then a "
        "short line as each step starts or fails, not each retry."
    ) in talk


def test_the_old_reply_gate_is_gone_from_the_guidance_and_the_skill() -> None:
    assert "only once its number is back" not in flat(OMNI_GUIDANCE)
    assert "only once its number is back" not in skill_text("omni-hand-off")
    assert "load the `omni-hand-off` skill before you record it" not in flat(OMNI_GUIDANCE)


def test_the_skill_orders_the_reply_after_the_record_and_keeps_the_no_number_rule() -> None:
    hand_off = flat(skill_text("omni-hand-off"))
    assert "The chat guidance has the order" in hand_off
    assert "never say a task exists before its number is back" in hand_off


def test_follow_ups_acknowledge_before_a_lookup() -> None:
    follow_up = skill_text("omni-hand-off").partition("**Follow-ups:**")[2].partition("\n- ")[0]
    assert follow_up.index("Acknowledge in one sentence first") < follow_up.index("ticket_get")


def test_the_record_tool_is_always_loaded_for_an_agents_person_chat() -> None:
    tools = [
        {"name": TASK_TOOL_NAME, "description": "record"},
        {"name": "ticket_get", "description": "get"},
    ]
    config = {OMNI_AGENT_CONFIG_KEY: {"v": 1, "name_chosen": True}}
    loaded = {
        tool["name"]: tool for tool in preloaded_factory_tools(tools, config, person_chat=True)
    }
    assert loaded[TASK_TOOL_NAME]["_meta"][guidance.ALWAYS_LOAD_META_KEY] is True
    assert "_meta" not in loaded["ticket_get"]


def test_follow_ups_write_no_line_between_the_acknowledgement_and_the_result() -> None:
    # A line on the task's stage or holder between the calls showed up mid-reply as a fragment.
    follow_up = flat(
        skill_text("omni-hand-off").partition("**Follow-ups:**")[2].partition("\n- ")[0]
    )
    quiet = follow_up.index("write nothing until the change has gone where it belongs")
    assert follow_up.index("ticket_get") < quiet < follow_up.index("ticket_comment")
    assert "no line on its stage, who has it or where the change goes" in follow_up
    # A finished task's "it's done" waits for the final reply, not a line between calls.
    assert "say it's done in your final reply" in follow_up


def test_a_recorded_follow_ups_reply_says_what_was_added_without_done() -> None:
    # "Done, Corey." on a follow-up added to an open task read as finished work.
    follow_up = flat(
        skill_text("omni-hand-off").partition("**Follow-ups:**")[2].partition("\n- ")[0]
    )
    assert "When the change went on a task that's still open, say what you added" in follow_up
    assert 'don\'t open with "Done", which is only for finished work' in follow_up
    # The finished-task reply still says it's done.
    assert "say it's done in your final reply" in follow_up


def test_the_naming_tool_comes_after_the_opening_line() -> None:
    # A new agent's first tool call is its naming, so the line has to come before it.
    from omnigent.omni_agents.tools import _introduce_schema

    assert (
        "right after your first line to the person, never before it"
        in (_introduce_schema()["description"])
    )


def test_an_unnamed_agent_handing_off_names_itself_before_the_record() -> None:
    # Both the naming and the record ask to come first; the hand-off yields to the naming.
    assert f"`{TASK_TOOL_NAME}` as the first tool call after any naming" in _HAND_OFF


def test_an_automation_setup_says_what_it_will_set_up_before_its_next_call() -> None:
    automations = flat(skill_text("omni-automations")).partition("## Automations")[2]
    assert automations.lstrip().startswith(
        "If you haven't yet, say in one line what you'll set up before your next tool call."
    )


def test_a_follow_up_acknowledgement_names_the_agent_that_has_it() -> None:
    follow_up = skill_text("omni-hand-off").partition("**Follow-ups:**")[2].partition("\n- ")[0]
    first = follow_up.partition("then read it")[0]
    assert "naming the agent you handed it to" in first
    assert "without saying yet where the change goes" in first
