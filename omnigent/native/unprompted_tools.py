"""Omnigent tools that native Claude Code and Codex sessions run without a default prompt.

Unattended wakes and routine self-management call these with nobody watching, so a
default approval prompt would stall them. Each one reads, or changes only the session's
own work, the user's own listings or the user's own Inbox. Explicit ask and deny rules
for them still apply, and so do Omnigent's policies.
"""

from omnigent.mcp_selection import FACTORY_MCP_SERVICE

# The mandatory server policy owns the review for these mutations.
POLICY_REVIEWED_AUTOMATION_TOOLS = (
    "sys_scheduled_task_create",
    "sys_scheduled_task_update",
    "sys_scheduled_task_delete",
)

#: Factory-relayed Omni Agent skill tools that native sessions run without a default
#: harness prompt. ``sys_skill_list`` and ``sys_skill_read`` are read-only;
#: ``sys_skill_write`` in interactive person chats only renders a local inline review
#: card (``Save for everyone`` / ``Discard``) and performs no shared write until the
#: person clicks save, while team/task writes stay gated by ``OmniSkillTools`` access
#: checks.
FRAMEWORK_REVIEWED_OMNI_SKILL_TOOLS: tuple[str, ...] = (
    f"{FACTORY_MCP_SERVICE}__sys_skill_list",
    f"{FACTORY_MCP_SERVICE}__sys_skill_read",
    f"{FACTORY_MCP_SERVICE}__sys_skill_write",
)

#: Factory-relayed Omni Agent work tools that native sessions run without a default
#: harness prompt. Each one creates, updates or lists a reversible Goal, Task, Specialist
#: or Project that the person can edit or archive afterwards, and the server still checks
#: the session's access to the agent. Deletes are listed
#: separately below.
FRAMEWORK_REVIEWED_OMNI_WORK_TOOLS: tuple[str, ...] = (
    f"{FACTORY_MCP_SERVICE}__sys_goal_list",
    f"{FACTORY_MCP_SERVICE}__sys_goal_create",
    f"{FACTORY_MCP_SERVICE}__sys_goal_update",
    f"{FACTORY_MCP_SERVICE}__sys_task_list",
    f"{FACTORY_MCP_SERVICE}__sys_task_create",
    f"{FACTORY_MCP_SERVICE}__sys_task_update",
    f"{FACTORY_MCP_SERVICE}__sys_specialist_list",
    f"{FACTORY_MCP_SERVICE}__sys_specialist_create",
    f"{FACTORY_MCP_SERVICE}__sys_specialist_delegate",
    f"{FACTORY_MCP_SERVICE}__sys_project_create",
)

#: Factory-relayed Omni Agent deletes that delete nothing when called: each records a
#: confirmation for the person under Needs you and in the chat, and returns at once. Only
#: the person's own approval deletes, so a harness prompt would only stall the turn.
FRAMEWORK_REVIEWED_DELETE_CONFIRMATION_TOOLS: tuple[str, ...] = (
    f"{FACTORY_MCP_SERVICE}__sys_skill_delete",
    f"{FACTORY_MCP_SERVICE}__sys_goal_delete",
)

#: Names as the Omnigent MCP relay serves them; Claude Code prefixes ``mcp__omnigent__``.
UNPROMPTED_OMNIGENT_TOOLS: tuple[str, ...] = (
    # A workflow's journal, its timers and the session's reminders.
    "sys_journal_read",
    "sys_journal_write_plan",
    "sys_journal_write_status",
    "sys_journal_write_note",
    "sys_timer_set",
    "sys_timer_cancel",
    "sys_watch_cancel",
    "sys_reminder_set",
    # Saved workflows (a save never replaces one), and a workflow's questions to the user.
    "sys_workflow_list",
    "sys_workflow_load",
    "sys_workflow_save",
    "sys_workflow_request_input",
    # Reads, which the server bounds to what the session's user may see.
    "sys_read_inbox",
    "sys_session_list",
    "sys_session_get_info",
    "sys_session_get_history",
    "sys_scheduled_task_list",
    "sys_list_models",
    "sys_advise_models",
    "sys_agent_list",
    "sys_agent_get",
    "sys_policy_registry",
    "sys_terminal_list",
    "sys_terminal_read",
    "sys_files_list",
    "sys_files_download",
    "sys_user_inbox_list",
    "load_skill",
    "read_skill_file",
    "list_comments",
    "sys_space_list",
    "sys_space_get",
    "sys_space_describe",
    "sys_space_action_list",
    "sys_space_comment_list",
    "sys_space_revision_get",
    # Changes to the session's own work and the user's own listings and Inbox.
    "sys_session_rename",
    "sys_scheduled_run_report",
    "sys_session_link_pr",
    "sys_project_update",
    "sys_trigger_subscription_update",
    "sys_cancel_task",
    "sys_cancel_async",
    "sys_user_inbox_post",
    "sys_user_inbox_withdraw",
    "update_comment",
    "ui_open_file",
)
"""The Omnigent tools native sessions run without a default prompt."""

#: The session's own memory tools pre-approved without a default prompt.
#: Codex pre-approves them in its generated config; Claude Code runs them
#: through its memory hook (which checks ownership and plan mode).
#: ``memory_delete`` and ``memory_search`` stay off it.
CODEX_UNPROMPTED_MEMORY_TOOLS: tuple[str, ...] = ("memory_get", "memory_list", "memory_write")

UNPROMPTED_MEMORY_TOOLS: frozenset[str] = frozenset(CODEX_UNPROMPTED_MEMORY_TOOLS)
