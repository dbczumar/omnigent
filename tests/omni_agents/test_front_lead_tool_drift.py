"""Every Factory-served call the front lead's guidance names runs without a prompt.

A tool the guidance tells the front lead to use, but that is missing from its allow-list,
is refused in the chat with the hand-off line, so the guidance and the list must agree.
"""

from __future__ import annotations

import re

from omnigent.factory.tools import TOOLS
from omnigent.omni_agents import guidance
from omnigent.omni_agents.project_leads import LEAD_MESSAGE_TOOL_NAME
from omnigent.omni_agents.skill_tools import DELETE_TOOL, LIST_TOOL, READ_TOOL, WRITE_TOOL
from omnigent.omni_agents.unprompted import FRONT_LEAD_FACTORY_TOOLS, READ_ONLY_FACTORY_TOOLS

# Omni's own tools are served by Factory tool providers, alongside the Factory's built-ins.
FACTORY_SERVED_TOOLS = (
    {tool.name for tool in TOOLS}
    | {
        value
        for name, value in vars(guidance).items()
        if name.endswith("_TOOL_NAME") and isinstance(value, str) and not value.startswith("sys_")
    }
    | {LEAD_MESSAGE_TOOL_NAME, LIST_TOOL, READ_TOOL, WRITE_TOOL, DELETE_TOOL}
)


def test_every_factory_tool_the_front_lead_guidance_names_is_allowed() -> None:
    named = set(re.findall(r"`([a-z][a-z0-9_]*)`", guidance.OMNI_GUIDANCE))
    factory_named = named & FACTORY_SERVED_TOOLS
    assert factory_named, "the guidance names no Factory tools; the scan is broken"
    assert factory_named - FRONT_LEAD_FACTORY_TOOLS - READ_ONLY_FACTORY_TOOLS == set()
