"""The Omnigent tools native sessions run without a default prompt."""

from __future__ import annotations

from pathlib import Path

from omnigent.harnesses.claude_native.bridge import build_hook_settings
from omnigent.harnesses.codex_native.app_server import (
    _codex_mcp_server_config_section,
    _user_prompted_tools,
    codex_mcp_tool_approval_overrides,
    framework_approved_tools,
)
from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.native.unprompted_tools import (
    FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS,
    POLICY_REVIEWED_AUTOMATION_TOOLS,
    UNPROMPTED_MEMORY_TOOLS,
    UNPROMPTED_OMNIGENT_TOOLS,
)
from omnigent.omni_agents.skill_tools import DELETE_TOOL, LIST_TOOL, READ_TOOL, WRITE_TOOL
from omnigent.policies.builtins.safety import SCHEDULED_TASK_APPROVAL_TOOLS
from omnigent.spec.types import AgentSpec, ToolGroupsConfig
from omnigent.tools.builtins.advise_models import SysAdviseModelsTool
from omnigent.tools.builtins.journal import JOURNAL_TOOLS
from omnigent.tools.builtins.sys_terminal import SysTerminalListTool, SysTerminalReadTool
from omnigent.tools.manager import ToolManager


def test_every_registered_journal_timer_and_reminder_tool_runs_unprompted() -> None:
    """A new tool in these families is covered, since unattended wakes call them."""
    registered = ToolManager(AgentSpec(spec_version=1)).get_tool_names()
    families = ("sys_journal_", "sys_timer_", "sys_reminder_")
    family = {name for name in registered if name.startswith(families)}
    assert family | {tool.name() for tool in JOURNAL_TOOLS} <= set(UNPROMPTED_OMNIGENT_TOOLS)


def test_each_unprompted_tool_is_a_registered_omnigent_tool_named_once() -> None:
    """A renamed or removed tool can't leave a stale approval behind."""
    spec = AgentSpec(spec_version=1, spawn=True, tool_groups=ToolGroupsConfig(files=True))
    # Registered only when the server can route, and with the session's terminals.
    conditional = (SysAdviseModelsTool, SysTerminalListTool, SysTerminalReadTool)
    registered = set(ToolManager(spec).get_tool_names()) | {tool.name() for tool in conditional}
    assert set(UNPROMPTED_OMNIGENT_TOOLS) <= registered
    assert registered >= UNPROMPTED_MEMORY_TOOLS
    assert len(UNPROMPTED_OMNIGENT_TOOLS) == len(set(UNPROMPTED_OMNIGENT_TOOLS))


def test_reviewed_and_memory_tools_stay_off_the_exact_name_list() -> None:
    """Reviewed changes keep Omnigent's review; memory tools go through Claude's hook."""
    unprompted = set(UNPROMPTED_OMNIGENT_TOOLS)
    assert set(POLICY_REVIEWED_AUTOMATION_TOOLS) <= SCHEDULED_TASK_APPROVAL_TOOLS
    # A reminder only continues its own session; creates and updates keep the review.
    assert not (SCHEDULED_TASK_APPROVAL_TOOLS - {"sys_reminder_set"}) & unprompted
    # Delete keeps the harness prompt; no unconditional allow rule.
    assert not {"sys_scheduled_task_delete", "sys_session_update"} & unprompted
    # The memory hook checks the name is the session's own memory tool.
    assert not UNPROMPTED_MEMORY_TOOLS & unprompted


def test_omni_skill_tools_allowlist_covers_read_and_proposal_write_only() -> None:
    """Skill reads and proposal-only cards run unprompted; delete still prompts."""
    expected = (
        f"{FACTORY_MCP_SERVICE}__{LIST_TOOL}",
        f"{FACTORY_MCP_SERVICE}__{READ_TOOL}",
        f"{FACTORY_MCP_SERVICE}__{WRITE_TOOL}",
    )
    assert expected == FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS
    assert f"{FACTORY_MCP_SERVICE}__{DELETE_TOOL}" not in FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS
    assert not set(FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS) & set(UNPROMPTED_OMNIGENT_TOOLS)


def test_claude_and_codex_settings_preapprove_omni_skill_proposal_tools(tmp_path: Path) -> None:
    """Both native Claude Code and Codex pre-approve Omni skill reads and proposal writes."""
    settings = build_hook_settings(tmp_path)
    permissions = settings.get("permissions")
    assert isinstance(permissions, dict)
    allow_rules = permissions.get("allow")
    assert isinstance(allow_rules, list)

    for tool in FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS:
        assert f"mcp__omnigent__{tool}" in allow_rules
    assert f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{DELETE_TOOL}" not in allow_rules

    approved = framework_approved_tools(routed_spawns=False)
    for tool in FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS:
        assert tool in approved
    assert f"{FACTORY_MCP_SERVICE}__{DELETE_TOOL}" not in approved

    write_tool = f"{FACTORY_MCP_SERVICE}__{WRITE_TOOL}"
    # An explicit user prompt override in Codex config still wins.
    prompted = _user_prompted_tools(
        {"omnigent": {"tools": {write_tool: {"approval_mode": "prompt"}}}}
    )
    assert write_tool in prompted
    section = _codex_mcp_server_config_section(tmp_path, prompted=prompted)
    assert f'[mcp_servers.omnigent.tools.{write_tool}]\napproval_mode = "prompt"' in section
    default_section = _codex_mcp_server_config_section(tmp_path)
    assert (
        f'[mcp_servers.omnigent.tools.{write_tool}]\napproval_mode = "approve"' in default_section
    )
    overrides = codex_mcp_tool_approval_overrides(
        ["-c", f'mcp_servers.omnigent.tools.{write_tool}.approval_mode="prompt"']
    )
    assert overrides == [f'mcp_servers.omnigent.tools.{write_tool}.approval_mode="prompt"']
