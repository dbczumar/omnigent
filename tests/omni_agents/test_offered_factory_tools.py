"""An Omni Agent's board offers its sessions the mandate edit and no mandate proposal."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.beta.tools import BetaToolProvider
from omnigent.omni_agents import (
    AGENT_LIST_FOR_LEAD_TOOL_NAME,
    LEAD_MESSAGE_TOOL_NAME,
    LEAD_REPORT_TOOL_NAME,
    OMNI_AGENT_CONFIG_KEY,
    offered_factory_tools,
)
from omnigent.omni_agents.guidance import MANDATE_TOOL_NAME
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.server.mcp_policy_adapter import McpPolicyAdapter

AGENT_CONFIG: dict[str, Any] = {OMNI_AGENT_CONFIG_KEY: {"v": 1, "builtin": "omni"}}


def _offered(config: dict[str, Any]) -> set[str]:
    """The Factory tool names a session on a project with *config* is offered."""
    listed = OmniTaskTools(None, board_tools=object()).tools()  # type: ignore[arg-type]
    listed += BetaToolProvider(None).tools()  # type: ignore[arg-type]
    return {tool["name"] for tool in offered_factory_tools(listed, config)}


def test_an_agent_boards_session_is_offered_the_mandate_edit_not_the_proposal() -> None:
    names = _offered(AGENT_CONFIG)
    assert MANDATE_TOOL_NAME in names
    assert "mandate_propose" not in names


def test_an_ordinary_projects_session_keeps_the_mandate_proposal() -> None:
    assert "mandate_propose" in _offered({})
    assert "mandate_propose" in _offered({"factory": {"mandate": "Ship weekly."}})


PLAIN_PROJECT_CONFIG: dict[str, Any] = {}
ORDINARY_AGENT_CONFIG: dict[str, Any] = {OMNI_AGENT_CONFIG_KEY: {"v": 1}}
PROJECT_LEAD_TOOLS = [
    {"name": AGENT_LIST_FOR_LEAD_TOOL_NAME},
    {"name": LEAD_REPORT_TOOL_NAME},
    {"name": LEAD_MESSAGE_TOOL_NAME},
]


def _offered_project_leads(config: dict[str, Any]) -> set[str]:
    """The project-lead tools a session on a project with *config* is offered."""
    return {tool["name"] for tool in offered_factory_tools(PROJECT_LEAD_TOOLS, config)}


def test_a_plain_projects_session_is_offered_only_the_agent_list() -> None:
    assert _offered_project_leads(PLAIN_PROJECT_CONFIG) == {AGENT_LIST_FOR_LEAD_TOOL_NAME}


def test_an_ordinary_agent_boards_session_is_offered_only_the_lead_report() -> None:
    assert _offered_project_leads(ORDINARY_AGENT_CONFIG) == {LEAD_REPORT_TOOL_NAME}


def test_omnis_board_is_offered_the_lead_report_and_the_lead_message() -> None:
    assert _offered_project_leads(AGENT_CONFIG) == {LEAD_REPORT_TOOL_NAME, LEAD_MESSAGE_TOOL_NAME}


@pytest.mark.asyncio
async def test_a_failed_project_lookup_lists_every_tool_not_a_plain_boards() -> None:
    """An unknown board isn't a plain one, so the agent board's own tools stay offered."""

    def lookup_fails(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("project lookup failed")

    factory = SimpleNamespace(tool_schemas=lambda: list(PROJECT_LEAD_TOOLS), project=lookup_fails)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(factory=factory)))
    context = SimpleNamespace(
        service=None, factory_project=None, conversation=SimpleNamespace(project_id="proj_1")
    )
    adapter = McpPolicyAdapter(None, None, None, None)  # type: ignore[arg-type]

    listed = await adapter.list_tools(request, context)  # type: ignore[arg-type]

    assert {tool["name"] for tool in listed} == {tool["name"] for tool in PROJECT_LEAD_TOOLS}
