"""The hand-off turn acknowledges first, records first, and only then replies."""

from __future__ import annotations

from omnigent.omni_agents import guidance
from omnigent.omni_agents.guidance import OMNI_GUIDANCE, TASK_TOOL_NAME, preloaded_factory_tools
from tests._helpers.omni_guidance import flat, skill_text

_MODES = flat(OMNI_GUIDANCE.partition("### Pick a mode for every request")[2].partition("###")[0])
_HAND_OFF = _MODES.partition("**Hand off:**")[2].partition("- **")[0]


def test_the_guidance_orders_acknowledge_then_record_as_the_first_call() -> None:
    ack = _HAND_OFF.index("one plain sentence naming the outcome and that you're taking it on")
    record = _HAND_OFF.index(f"`{TASK_TOOL_NAME}` as the first tool call")
    assert ack < record
    assert "before any skill load or lookup" in _HAND_OFF
    assert "load the `omni-hand-off` skill" in _HAND_OFF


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


def test_the_record_tool_is_always_loaded_for_a_chat() -> None:
    tools = [
        {"name": TASK_TOOL_NAME, "description": "record"},
        {"name": "ticket_get", "description": "get"},
    ]
    loaded = {tool["name"]: tool for tool in preloaded_factory_tools(tools, None)}
    assert loaded[TASK_TOOL_NAME]["_meta"][guidance.ALWAYS_LOAD_META_KEY] is True
    assert "_meta" not in loaded["ticket_get"]
