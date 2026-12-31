"""The launch's server-level alwaysLoad loads only the tools the relay marks.

Claude Code reads the flag once, at launch, and then loads every tool of the server up
front unless the server lists that tool with its own alwaysLoad set to false. These
tests compute the set it loads from the final launch entry and the listed tools.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from omnigent.harnesses.claude_native import bridge as claude_native_bridge
from omnigent.omni_agents.guidance import (
    ALWAYS_LOAD_META_KEY,
    INTRODUCE_TOOL_NAME,
    preloaded_factory_tools,
)

_INTRODUCE = "_omnigent_factory__omni_agent_introduce"
_TICKET = "_omnigent_factory__ticket_get"
_BUILTIN = "sys_session_list"
_UNNAMED = {"omni_agent": {"unnamed": True}}
_NAMED = {"omni_agent": {"unnamed": False}}


def _always_loaded(mcp_entry: dict[str, Any], listed: list[dict[str, Any]]) -> set[str]:
    """The tools Claude Code loads up front for one MCP server.

    Server-level true loads all of its tools except those listed with their own false.
    Without server-level true, nothing loads up front, whatever a tool says about itself.
    """
    if mcp_entry.get("alwaysLoad") is not True:
        return set()
    return {
        tool["name"]
        for tool in listed
        if (tool.get("_meta") or {}).get(ALWAYS_LOAD_META_KEY) is not False
    }


def _relay_with(bridge_dir: Path, tools: list[dict[str, Any]]) -> None:
    """Write the relay advertisement the way the runner's relay does, normalized."""
    specs = claude_native_bridge._normalize_relay_tool_specs(tools)
    (bridge_dir / claude_native_bridge._TOOL_RELAY_FILE).write_text(json.dumps({"tools": specs}))


def _launch_entry(bridge_dir: Path, *, always_load: bool) -> dict[str, Any]:
    config = claude_native_bridge.build_mcp_config(
        bridge_dir, python_executable="python3", always_load=always_load
    )
    return config["mcpServers"][claude_native_bridge._MCP_SERVER_NAME]


def _tool(name: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    tool: dict[str, Any] = {"name": name, "description": name, "parameters": {}}
    if meta is not None:
        tool["_meta"] = meta
    return tool


def test_unnamed_launch_loads_exactly_the_naming_tool(tmp_path: Path) -> None:
    _relay_with(
        tmp_path,
        [
            _tool(_INTRODUCE, {ALWAYS_LOAD_META_KEY: True}),
            _tool(_TICKET),
            _tool(_BUILTIN),
        ],
    )
    entry = _launch_entry(tmp_path, always_load=True)
    listed = claude_native_bridge._relay_mcp_tool_schemas(tmp_path, always_load=True)

    assert "--always-load" in entry["args"]
    assert entry["alwaysLoad"] is True
    assert _always_loaded(entry, listed) == {_INTRODUCE}


def test_every_other_tool_is_listed_with_an_explicit_false(tmp_path: Path) -> None:
    _relay_with(tmp_path, [_tool(_INTRODUCE, {ALWAYS_LOAD_META_KEY: True}), _tool(_TICKET)])
    listed = {
        t["name"]: t
        for t in claude_native_bridge._relay_mcp_tool_schemas(tmp_path, always_load=True)
    }

    assert listed[_INTRODUCE]["_meta"] == {ALWAYS_LOAD_META_KEY: True}
    assert listed[_TICKET]["_meta"] == {ALWAYS_LOAD_META_KEY: False}


def test_named_launch_loads_nothing_and_lists_the_plain_shape(tmp_path: Path) -> None:
    _relay_with(tmp_path, [_tool(_TICKET), _tool(_BUILTIN)])
    entry = _launch_entry(tmp_path, always_load=False)
    listed = claude_native_bridge._relay_mcp_tool_schemas(tmp_path)

    assert "alwaysLoad" not in entry
    assert "--always-load" not in entry["args"]
    assert _always_loaded(entry, listed) == set()
    assert all("_meta" not in tool for tool in listed)


def test_agent_named_mid_session_loads_nothing_new(tmp_path: Path) -> None:
    # Launched unnamed, so server-level true is set. Once named, the relay stops
    # marking the naming tool; every tool must then be false, so nothing loads.
    _relay_with(tmp_path, [_tool(_INTRODUCE), _tool(_TICKET), _tool(_BUILTIN)])
    entry = _launch_entry(tmp_path, always_load=True)
    listed = claude_native_bridge._relay_mcp_tool_schemas(tmp_path, always_load=True)

    assert _always_loaded(entry, listed) == set()


def test_a_tool_flag_without_server_level_loads_nothing(tmp_path: Path) -> None:
    # The shape PR #535 shipped: the per-tool true with no server-level flag.
    _relay_with(tmp_path, [_tool(_INTRODUCE, {ALWAYS_LOAD_META_KEY: True}), _tool(_TICKET)])
    entry = _launch_entry(tmp_path, always_load=False)
    listed = claude_native_bridge._relay_mcp_tool_schemas(tmp_path)

    assert _always_loaded(entry, listed) == set()


def test_unnamed_agent_preload_reaches_the_launch_as_exactly_the_naming_tool(
    tmp_path: Path,
) -> None:
    tools = [
        {"name": INTRODUCE_TOOL_NAME, "description": "", "parameters": {}},
        {"name": "ticket_get", "description": "", "parameters": {}},
    ]
    preloaded = preloaded_factory_tools(tools, _UNNAMED)
    _relay_with(tmp_path, preloaded)
    entry = _launch_entry(tmp_path, always_load=True)
    listed = claude_native_bridge._relay_mcp_tool_schemas(tmp_path, always_load=True)

    assert _always_loaded(entry, listed) == {INTRODUCE_TOOL_NAME}


def test_named_agent_preload_loads_nothing_even_if_launched_with_the_flag(
    tmp_path: Path,
) -> None:
    tools = [
        {"name": INTRODUCE_TOOL_NAME, "description": "", "parameters": {}},
        {"name": "ticket_get", "description": "", "parameters": {}},
    ]
    preloaded = preloaded_factory_tools(tools, _NAMED)
    _relay_with(tmp_path, preloaded)
    entry = _launch_entry(tmp_path, always_load=True)
    listed = claude_native_bridge._relay_mcp_tool_schemas(tmp_path, always_load=True)

    assert _always_loaded(entry, listed) == set()


def test_serve_mcp_parses_the_always_load_flag() -> None:
    base = ["serve-mcp", "--bridge-dir", "/tmp/x"]

    assert claude_native_bridge._parse_args(base).always_load is False
    assert claude_native_bridge._parse_args([*base, "--always-load"]).always_load is True


def test_bridge_and_guidance_name_the_same_meta_key() -> None:
    assert claude_native_bridge.ALWAYS_LOAD_META_KEY == ALWAYS_LOAD_META_KEY


def test_the_session_message_tool_loads_up_front_without_a_mark(tmp_path: Path) -> None:
    # A hand-off's acknowledgement is often a turn's first call: no search may come first.
    _relay_with(tmp_path, [_tool("sys_session_message"), _tool(_TICKET), _tool(_BUILTIN)])
    entry = _launch_entry(tmp_path, always_load=True)
    listed = claude_native_bridge._relay_mcp_tool_schemas(tmp_path, always_load=True)

    assert _always_loaded(entry, listed) == {"sys_session_message"}
