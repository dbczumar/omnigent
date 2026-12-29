"""An Omni Agent's board offers its sessions the mandate edit and no mandate proposal."""

from __future__ import annotations

from typing import Any

from omnigent.factory.beta.tools import BetaToolProvider
from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY, offered_factory_tools
from omnigent.omni_agents.guidance import MANDATE_TOOL_NAME
from omnigent.omni_agents.tools import OmniTaskTools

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
