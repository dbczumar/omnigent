"""Each tool's own description carries how to call it, so Omni's guidance needn't.

Every line below is a per-call rule Omni's always-loaded guidance also states. With it in
the tool's description, the guidance can keep only when to use the tool.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnigent.factory.beta.tools import TOOLS as BOARD_TOOLS
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.tools.builtins.scheduled_tasks import SysScheduledTaskCreateTool
from omnigent.tools.builtins.session_message import SysSessionMessageTool


def _omni_tool(name: str) -> str:
    # The schemas are fixed; serving them reads no Factory state.
    tools = OmniTaskTools(None, board_tools=object())  # type: ignore[arg-type]
    [schema] = [schema for schema in tools.tools() if schema["name"] == name]
    return json.dumps(schema, ensure_ascii=False)


def _described(tool: str) -> str:
    if tool == "sys_scheduled_task_create":
        return json.dumps(SysScheduledTaskCreateTool().get_schema(), ensure_ascii=False)
    if tool == "sys_session_message":
        return SysSessionMessageTool.description()
    if tool == "memory_write":
        return BOARD_TOOLS["memory_write"].description
    return _omni_tool(tool)


MECHANICS: list[tuple[str, str]] = [
    ("omni_task_record", "send back as is, adding no task number"),
    ("omni_task_record", "Never say the task exists before this returns its number"),
    ("omni_task_record", "chat already shows them; don't repeat it"),
    ("omni_task_record", 'never under a label such as \\"Default assumed:\\"'),
    ("omni_task_record", "This call sends that agent the request, so don't send it again"),
    ("omni_task_record", "Never write the id in details"),
    ("omni_task_record", "only when the person made it clear"),
    ("omni_mandate_edit", "Never rewrite the whole text"),
    ("omni_mandate_edit", "merge rules that overlap"),
    ("omni_task_scale_up", "Never try to undo it or remove the task's `project` label"),
    ("omni_sources_check", "already ran this check for the turn"),
    ("omni_sources_check", "with its `how_to_connect`"),
    ("omni_agent_budget", "`summary`, the one line to tell the person"),
    ("omni_agent_create", "`announcement`: the one line to tell the person"),
    ("agent_list", "in any case"),
    ("sys_session_message", "check once with sys_session_get_history"),
    ("sys_scheduled_task_create", "a connector missing from your own tools doesn't block it"),
    ("sys_scheduled_task_create", "aims every run at that agent"),
    ("memory_write", "a path outside /project/ saves to that person's own memory"),
    ("memory_write", "end your reply with the block the result returns"),
]


@pytest.mark.parametrize(("tool", "mechanic"), MECHANICS)
def test_the_tool_description_carries_the_mechanic(tool: str, mechanic: str) -> None:
    described: Any = _described(tool)
    assert mechanic in described, f"{tool}'s description lacks: {mechanic}"
