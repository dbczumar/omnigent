"""Built-in tools an automation run uses to report sweeps, watch live targets, and adopt
categories.

Opt-in: registered only when the agent spec sets ``tool_groups.proactive: true``, which
defaults to ``false``. The runner
forwards each call to the server's ``/v1/omni-agents/{agent_id}/proactive`` routes,
with the calling agent's id taken from the runner's own context, never from the
arguments the model wrote. The names, descriptions, and input schemas come from
the proactive package, so what the model sees and what the server validates match.
"""

from __future__ import annotations

from typing import Any, ClassVar

from omnigent.omni_agents.proactive.tools import (
    PROACTIVE_TOOL_SCHEMAS,
    TOOL_CATEGORY_DISCOVER,
    TOOL_CATEGORY_LIST,
    TOOL_CATEGORY_RESOLVE,
    TOOL_LIVE_WATCH_LIST,
    TOOL_LIVE_WATCH_RESOLVE,
    TOOL_LIVE_WATCH_START,
    TOOL_REPORT_OUTCOME,
)
from omnigent.tools.base import Tool

_SCHEMA_BY_NAME: dict[str, dict[str, Any]] = {
    schema["function"]["name"]: schema for schema in PROACTIVE_TOOL_SCHEMAS
}


class _ProactiveTool(Tool):
    """One proactive tool. Subclasses set ``_tool_name``; the schema is shared with the server."""

    _tool_name: ClassVar[str]

    @classmethod
    def name(cls) -> str:
        """:returns: The tool's name, e.g. ``"omni_sweep_report_outcome"``."""
        return cls._tool_name

    @classmethod
    def description(cls) -> str:
        """:returns: What the tool does, as the model reads it."""
        return str(_SCHEMA_BY_NAME[cls._tool_name]["function"]["description"])

    def get_schema(self) -> dict[str, Any]:
        """:returns: The OpenAI-format tool schema."""
        return _SCHEMA_BY_NAME[self._tool_name]


class OmniSweepReportOutcomeTool(_ProactiveTool):
    """Report the typed result of one scheduled sweep run."""

    _tool_name = TOOL_REPORT_OUTCOME


class OmniLiveWatchStartTool(_ProactiveTool):
    """Start re-checking an active incident, rollout, or ramp."""

    _tool_name = TOOL_LIVE_WATCH_START


class OmniLiveWatchResolveTool(_ProactiveTool):
    """Resolve or cancel a live watch once its target has settled."""

    _tool_name = TOOL_LIVE_WATCH_RESOLVE


class OmniLiveWatchListTool(_ProactiveTool):
    """List the agent's live watches."""

    _tool_name = TOOL_LIVE_WATCH_LIST


class OmniCategoryDiscoverTool(_ProactiveTool):
    """Record a newly noticed recurring category and start its read-only look."""

    _tool_name = TOOL_CATEGORY_DISCOVER


class OmniCategoryResolveTool(_ProactiveTool):
    """Record the user's answer to a category ask."""

    _tool_name = TOOL_CATEGORY_RESOLVE


class OmniCategoryListTool(_ProactiveTool):
    """List the agent's noticed categories."""

    _tool_name = TOOL_CATEGORY_LIST


PROACTIVE_TOOLS: tuple[type[_ProactiveTool], ...] = (
    OmniSweepReportOutcomeTool,
    OmniLiveWatchStartTool,
    OmniLiveWatchResolveTool,
    OmniLiveWatchListTool,
    OmniCategoryDiscoverTool,
    OmniCategoryResolveTool,
    OmniCategoryListTool,
)

PROACTIVE_TOOL_NAMES: frozenset[str] = frozenset(tool.name() for tool in PROACTIVE_TOOLS)

__all__ = ["PROACTIVE_TOOLS", "PROACTIVE_TOOL_NAMES"]
