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
    CODEX_UNPROMPTED_MEMORY_TOOLS,
    FRAMEWORK_REVIEWED_DELETE_CONFIRMATION_TOOLS,
    FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS,
    FRAMEWORK_REVIEWED_OMNI_WORK_TOOLS,
    POLICY_REVIEWED_AUTOMATION_TOOLS,
    UNPROMPTED_MEMORY_TOOLS,
    UNPROMPTED_OMNIGENT_TOOLS,
)
from omnigent.omni_agents.skill_tools import DELETE_TOOL, LIST_TOOL, READ_TOOL, WRITE_TOOL
from omnigent.omni_agents.work_tools import (
    GOAL_TOOL_NAMES,
    PROJECT_TOOL_NAMES,
    SPECIALIST_TOOL_NAMES,
    TASK_TOOL_NAMES,
)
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


def test_omni_agent_tools_allowlist_covers_reads_proposals_and_confirmation_deletes() -> None:
    """Skill reads, proposal-only cards and deletes that only ask the person run unprompted."""
    expected = (
        f"{FACTORY_MCP_SERVICE}__{LIST_TOOL}",
        f"{FACTORY_MCP_SERVICE}__{READ_TOOL}",
        f"{FACTORY_MCP_SERVICE}__{WRITE_TOOL}",
    )
    assert expected == FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS
    assert (
        f"{FACTORY_MCP_SERVICE}__{DELETE_TOOL}",
        f"{FACTORY_MCP_SERVICE}__sys_goal_delete",
    ) == FRAMEWORK_REVIEWED_DELETE_CONFIRMATION_TOOLS
    assert not set(FRAMEWORK_REVIEWED_DELETE_CONFIRMATION_TOOLS) & set(UNPROMPTED_OMNIGENT_TOOLS)
    assert not set(FRAMEWORK_REVIEWED_DELETE_CONFIRMATION_TOOLS) & set(
        FRAMEWORK_REVIEWED_OMNI_WORK_TOOLS
    )


def test_claude_and_codex_settings_preapprove_omni_skill_proposal_tools(tmp_path: Path) -> None:
    """Both native Claude Code and Codex pre-approve Omni skill reads and proposal writes."""
    settings = build_hook_settings(tmp_path)
    permissions = settings.get("permissions")
    assert isinstance(permissions, dict)
    allow_rules = permissions.get("allow")
    assert isinstance(allow_rules, list)

    for tool in (
        *FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS,
        *FRAMEWORK_REVIEWED_DELETE_CONFIRMATION_TOOLS,
    ):
        assert f"mcp__omnigent__{tool}" in allow_rules

    approved = framework_approved_tools(routed_spawns=False)
    for tool in (
        *FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS,
        *FRAMEWORK_REVIEWED_DELETE_CONFIRMATION_TOOLS,
    ):
        assert tool in approved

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


# Deleting memory happens at once, so it keeps the harness prompt. The goal and skill
# deletes only record a confirmation for the person, so they are pre-approved above.
_DESTRUCTIVE_TOOLS = ("memory_delete",)


def test_omni_work_tools_cover_every_reversible_goal_task_specialist_project_tool() -> None:
    """A new reversible work tool must be added here or deliberately excluded."""
    served = GOAL_TOOL_NAMES | TASK_TOOL_NAMES | SPECIALIST_TOOL_NAMES | PROJECT_TOOL_NAMES
    reversible = {f"{FACTORY_MCP_SERVICE}__{name}" for name in served - {"sys_goal_delete"}}
    assert set(FRAMEWORK_REVIEWED_OMNI_WORK_TOOLS) == reversible
    assert len(FRAMEWORK_REVIEWED_OMNI_WORK_TOOLS) == len(set(FRAMEWORK_REVIEWED_OMNI_WORK_TOOLS))


def test_destructive_tools_stay_off_every_native_allowlist(tmp_path: Path) -> None:
    """Immediate deletes keep the harness prompt in both Claude Code and Codex."""
    permissions = build_hook_settings(tmp_path)["permissions"]
    assert isinstance(permissions, dict)
    allow_rules = permissions["allow"]
    approved = framework_approved_tools(routed_spawns=True)
    for tool in _DESTRUCTIVE_TOOLS:
        assert f"mcp__omnigent__{tool}" not in allow_rules
        assert tool not in approved
        assert tool not in UNPROMPTED_OMNIGENT_TOOLS
        assert tool not in UNPROMPTED_MEMORY_TOOLS
        assert tool not in CODEX_UNPROMPTED_MEMORY_TOOLS
    assert "memory_search" not in CODEX_UNPROMPTED_MEMORY_TOOLS


def test_claude_and_codex_preapprove_work_and_memory_tools(tmp_path: Path) -> None:
    """Reversible work tools and the session's memory tools raise no blocking card."""
    permissions = build_hook_settings(tmp_path)["permissions"]
    assert isinstance(permissions, dict)
    allow_rules = permissions["allow"]
    for tool in FRAMEWORK_REVIEWED_OMNI_WORK_TOOLS:
        assert f"mcp__omnigent__{tool}" in allow_rules

    # Claude Code runs the memory tools through its hook rather than a static rule.
    assert set(CODEX_UNPROMPTED_MEMORY_TOOLS) == set(UNPROMPTED_MEMORY_TOOLS)

    section = _codex_mcp_server_config_section(tmp_path)
    for plain_approved in (*FRAMEWORK_REVIEWED_OMNI_WORK_TOOLS, *CODEX_UNPROMPTED_MEMORY_TOOLS):
        assert plain_approved in framework_approved_tools(routed_spawns=False)
        assert (
            f'[mcp_servers.omnigent.tools.{plain_approved}]\napproval_mode = "approve"' in section
        )
    for tool in _DESTRUCTIVE_TOOLS:
        assert f"[mcp_servers.omnigent.tools.{tool}]" not in section


def test_codex_user_prompt_override_still_wins_for_work_and_memory_tools() -> None:
    """A user's explicit ``prompt`` setting is kept for the newly approved tools."""
    write = f"{FACTORY_MCP_SERVICE}__sys_goal_create"
    tools = {write: {"approval_mode": "prompt"}, "memory_write": {"approval_mode": "prompt"}}
    assert _user_prompted_tools({"omnigent": {"tools": tools}}) == {write, "memory_write"}
    assert codex_mcp_tool_approval_overrides(
        ["-c", 'mcp_servers.omnigent.tools.memory_write.approval_mode="prompt"']
    ) == ['mcp_servers.omnigent.tools.memory_write.approval_mode="prompt"']
