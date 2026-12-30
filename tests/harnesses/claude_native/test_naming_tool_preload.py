"""The claude-native bridge lists a tool's ``_meta`` flag, so Claude Code loads it up front."""

from __future__ import annotations

from omnigent.harnesses.claude_native import bridge as claude_native_bridge

_NAMING_TOOL = {
    "name": "_omnigent_factory__omni_agent_introduce",
    "description": "Name yourself",
    "parameters": {"type": "object", "properties": {}},
    "_meta": {"anthropic/alwaysLoad": True},
}
_PLAIN_TOOL = {
    "name": "_omnigent_factory__ticket_get",
    "description": "Read a ticket",
    "parameters": {"type": "object", "properties": {}},
}


def test_the_relay_keeps_the_flag_and_the_bridge_lists_it() -> None:
    normalized = claude_native_bridge._normalize_relay_tool_specs([_NAMING_TOOL, _PLAIN_TOOL])

    listed = {
        tool["name"]: tool
        for tool in (claude_native_bridge._mcp_tool_schema_from_spec(s) for s in normalized)
    }
    assert listed["_omnigent_factory__omni_agent_introduce"]["_meta"] == {
        "anthropic/alwaysLoad": True
    }
    assert "_meta" not in listed["_omnigent_factory__ticket_get"]


def test_a_tool_without_the_flag_keeps_the_same_listed_shape() -> None:
    listed = claude_native_bridge._mcp_tool_schema_from_spec(
        claude_native_bridge._normalize_relay_tool_specs([_PLAIN_TOOL])[0]
    )
    assert listed == {
        "name": "_omnigent_factory__ticket_get",
        "description": "Read a ticket",
        "inputSchema": {"type": "object", "properties": {}},
    }
