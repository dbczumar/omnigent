"""An unnamed agent's naming tool is loaded up front; a named agent's tools stay deferred."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY, offered_factory_tools
from omnigent.omni_agents.guidance import (
    ALWAYS_LOAD_META_KEY,
    INTRODUCE_TOOL_NAME,
    TASK_TOOL_NAME,
    preloaded_factory_tools,
)
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.server.mcp_policy_adapter import McpPolicyAdapter
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

UNNAMED_CONFIG: dict[str, Any] = {OMNI_AGENT_CONFIG_KEY: {"v": 1, "unnamed": True}}
NAMED_CONFIG: dict[str, Any] = {OMNI_AGENT_CONFIG_KEY: {"v": 1, "name_chosen": True}}


def _offered(config: dict[str, Any], *, person_chat: bool = False) -> list[dict[str, Any]]:
    listed = OmniTaskTools(None, board_tools=object()).tools()  # type: ignore[arg-type]
    return preloaded_factory_tools(
        offered_factory_tools(listed, config), config, person_chat=person_chat
    )


def _meta_of(tools: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    return next(tool for tool in tools if tool["name"] == name).get("_meta")


def test_an_unnamed_agent_loads_its_naming_tool_up_front() -> None:
    tools = _offered(UNNAMED_CONFIG)
    assert _meta_of(tools, INTRODUCE_TOOL_NAME) == {ALWAYS_LOAD_META_KEY: True}


def test_an_unnamed_agent_defers_every_other_tool() -> None:
    tools = _offered(UNNAMED_CONFIG, person_chat=True)
    assert {tool["name"] for tool in tools if tool.get("_meta")} == {
        INTRODUCE_TOOL_NAME,
        TASK_TOOL_NAME,
    }


def test_the_task_record_is_loaded_up_front_for_an_agents_person_chat() -> None:
    # The first call of a hand-off is the record, so no search may come before it.
    assert _meta_of(_offered(NAMED_CONFIG, person_chat=True), TASK_TOOL_NAME) == {
        ALWAYS_LOAD_META_KEY: True
    }


def test_the_task_record_is_not_loaded_up_front_on_a_plain_board() -> None:
    assert _meta_of(_offered({}), TASK_TOOL_NAME) is None
    assert _meta_of(_offered({}, person_chat=True), TASK_TOOL_NAME) is None


def test_the_task_record_is_not_loaded_up_front_in_a_worker_session() -> None:
    assert _meta_of(_offered(NAMED_CONFIG, person_chat=False), TASK_TOOL_NAME) is None


def test_a_named_agent_keeps_the_naming_tool_deferred() -> None:
    tools = _offered(NAMED_CONFIG)
    assert INTRODUCE_TOOL_NAME in {tool["name"] for tool in tools}
    assert all("_meta" not in tool for tool in tools if tool["name"] != TASK_TOOL_NAME)


def test_an_ordinary_project_gets_no_preloaded_naming_tool() -> None:
    assert all("_meta" not in tool for tool in _offered({}) if tool["name"] != TASK_TOOL_NAME)


def test_the_input_tool_dicts_are_not_mutated() -> None:
    listed = OmniTaskTools(None, board_tools=object()).tools()  # type: ignore[arg-type]
    preloaded_factory_tools(listed, UNNAMED_CONFIG)
    assert all("_meta" not in tool for tool in listed)


class _Factory:
    def __init__(self, tools: list[dict[str, Any]]) -> None:
        self._tools = tools

    def tool_schemas(self) -> list[dict[str, Any]]:
        return self._tools


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("config", "expect_preloaded"),
    [(UNNAMED_CONFIG, True), (NAMED_CONFIG, False)],
    ids=["unnamed", "named"],
)
async def test_the_factory_tool_listing_marks_the_naming_tool_only_while_unnamed(
    config: dict[str, Any], expect_preloaded: bool
) -> None:
    """The listing the harness's relay reads is per session, so the flag follows the agent."""
    factory = _Factory(OmniTaskTools(None, board_tools=object()).tools())  # type: ignore[arg-type]
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(factory=factory)))
    context = SimpleNamespace(
        service=None,
        factory_project=SimpleNamespace(config=config),
        conversation=SimpleNamespace(
            id="chat_1", project_id="proj_1", root_conversation_id=None, labels={}
        ),
    )
    adapter = McpPolicyAdapter(None, None, None, None)  # type: ignore[arg-type]

    listed = await adapter.list_tools(request, context)  # type: ignore[arg-type]

    introduce = next(tool for tool in listed if tool["name"] == INTRODUCE_TOOL_NAME)
    if expect_preloaded:
        assert introduce["_meta"] == {ALWAYS_LOAD_META_KEY: True}
    else:
        assert "_meta" not in introduce


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("labels", "expect_record_preloaded"),
    [({}, True), ({PROJECT_IDENTITY_LABEL_KEY: "worker-role"}, False)],
    ids=["person_chat", "worker_session"],
)
async def test_the_factory_tool_listing_loads_the_record_only_for_a_person_chat(
    labels: dict[str, str], expect_record_preloaded: bool
) -> None:
    factory = _Factory(OmniTaskTools(None, board_tools=object()).tools())  # type: ignore[arg-type]
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(factory=factory)))
    context = SimpleNamespace(
        service=None,
        factory_project=SimpleNamespace(config=NAMED_CONFIG),
        conversation=SimpleNamespace(
            id="chat_1", project_id="proj_1", root_conversation_id=None, labels=labels
        ),
    )
    adapter = McpPolicyAdapter(None, None, None, None)  # type: ignore[arg-type]

    listed = await adapter.list_tools(request, context)  # type: ignore[arg-type]

    record = next(tool for tool in listed if tool["name"] == TASK_TOOL_NAME)
    assert ("_meta" in record) is expect_record_preloaded
