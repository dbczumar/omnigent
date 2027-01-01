"""Tests for the ``omni_*`` proactive tools: registration and runner dispatch."""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnigent.omni_agents.proactive.tools import PROACTIVE_TOOL_SCHEMAS
from omnigent.runner.tool_dispatch import (
    _ALL_LOCAL_TOOLS,
    _NATIVE_RELAY_BUILTIN_TOOLS,
    execute_tool,
)
from omnigent.spec.parser import parse_tool_groups
from omnigent.spec.types import AgentSpec, ToolGroupsConfig
from omnigent.tools.builtins.proactive import PROACTIVE_TOOL_NAMES
from omnigent.tools.manager import ToolManager

AGENT = "agent-owned-1"
BASE = f"/v1/omni-agents/{AGENT}/proactive"


class _Resp:
    def __init__(self, body: object, status_code: int = 200) -> None:
        self.status_code = status_code
        self._body = body

    @property
    def text(self) -> str:
        return json.dumps(self._body)

    def json(self) -> object:
        return self._body


class _NonJsonResp(_Resp):
    """A 2xx response whose body is not JSON, e.g. a proxy's HTML error page."""

    def __init__(self, status_code: int = 200) -> None:
        super().__init__(body=None, status_code=status_code)

    def json(self) -> object:
        raise json.JSONDecodeError("Expecting value", "<html>", 0)


class _RecordingClient:
    def __init__(self, *responses: _Resp) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)

    async def post(self, url: str, **kwargs: Any) -> _Resp:
        self.calls.append({"verb": "POST", "url": url, **kwargs})
        return self._responses.pop(0)

    async def get(self, url: str, **kwargs: Any) -> _Resp:
        self.calls.append({"verb": "GET", "url": url, **kwargs})
        return self._responses.pop(0)


# The spec of an agent that opted into the proactive tool group.
OPTED_IN = AgentSpec(spec_version=1, tool_groups=ToolGroupsConfig(proactive=True))


async def _run(
    tool_name: str,
    args: object,
    client: Any,
    agent_id: str | None = AGENT,
    *,
    agent_spec: AgentSpec | None = OPTED_IN,
    project_id: str | None = None,
) -> str:
    return await execute_tool(
        tool_name=tool_name,
        arguments=args if isinstance(args, str) else json.dumps(args),
        server_client=client,
        conversation_id="conv_source",
        agent_id=agent_id,
        agent_spec=agent_spec,
        project_id=project_id,
    )


def _names(spec: AgentSpec) -> set[str]:
    return {schema["function"]["name"] for schema in ToolManager(spec).get_tool_schemas()}


def test_tools_register_unless_the_spec_opts_out() -> None:
    opted_in = AgentSpec(spec_version=1, tool_groups=ToolGroupsConfig(proactive=True))
    assert _names(opted_in) >= PROACTIVE_TOOL_NAMES
    assert not PROACTIVE_TOOL_NAMES & _names(AgentSpec(spec_version=1))
    assert parse_tool_groups({"proactive": True}, spawn=False).proactive is True
    assert parse_tool_groups(None, spawn=False).proactive is False


def test_tool_names_and_schemas_agree_with_the_server_validation() -> None:
    schema_names = {schema["function"]["name"] for schema in PROACTIVE_TOOL_SCHEMAS}
    assert schema_names == PROACTIVE_TOOL_NAMES
    assert len(PROACTIVE_TOOL_NAMES) == 7
    assert PROACTIVE_TOOL_NAMES <= _ALL_LOCAL_TOOLS
    assert PROACTIVE_TOOL_NAMES <= _NATIVE_RELAY_BUILTIN_TOOLS


@pytest.mark.asyncio
async def test_report_outcome_posts_the_outcome_then_each_discovered_category() -> None:
    outcome = {
        "run_id": "run-1",
        "scheduled_task_id": "task-1",
        "items_found": 2,
        "sources_read": ["jira"],
        "categories_discovered": [
            {"category_name": "Payment retries", "source": "jira", "evidence_refs": ["T-1"]}
        ],
    }
    client = _RecordingClient(
        _Resp({"outcome": {"id": "o1"}, "notice_emitted": False}, 201),
        _Resp({"is_new": True, "investigation_started": True}, 200),
    )

    out = json.loads(await _run("omni_sweep_report_outcome", outcome, client))

    assert out["outcome"] == {"id": "o1"}
    assert out["discoveries"] == [{"is_new": True, "investigation_started": True}]
    outcome_call, discover_call = client.calls
    assert (outcome_call["verb"], outcome_call["url"]) == ("POST", f"{BASE}/outcomes")
    assert outcome_call["json"] == outcome
    assert (discover_call["verb"], discover_call["url"]) == ("POST", f"{BASE}/discoveries")
    assert discover_call["json"] == {
        "category_name": "Payment retries",
        "source": "jira",
        "evidence_refs": ["T-1"],
        "recurrence_count": 1,
    }


@pytest.mark.asyncio
async def test_a_model_supplied_agent_id_never_changes_the_caller() -> None:
    client = _RecordingClient(_Resp({"watch": {"id": "w1"}}, 201))

    await _run(
        "omni_live_watch_start",
        {
            "agent_id": "someone-else",
            "kind": "incident",
            "target_ref": "inc-1",
            "source": "pagerduty",
            "title": "Checkout",
        },
        client,
    )

    (call,) = client.calls
    assert call["url"] == f"{BASE}/watches"
    assert "agent_id" not in call["json"]


@pytest.mark.asyncio
async def test_watch_resolve_takes_the_watch_id_into_the_path() -> None:
    client = _RecordingClient(_Resp({"resolved": True, "watch": {"id": "w/1"}}, 200))

    await _run(
        "omni_live_watch_resolve",
        {"watch_id": "w/1", "state": "resolved", "resolution_summary": "done"},
        client,
    )

    (call,) = client.calls
    assert (call["verb"], call["url"]) == ("POST", f"{BASE}/watches/w%2F1/resolve")
    assert call["json"] == {"state": "resolved", "resolution_summary": "done"}


@pytest.mark.asyncio
async def test_list_tools_send_only_the_filters_that_are_set() -> None:
    client = _RecordingClient(_Resp({"watches": [], "count": 0}), _Resp({"count": 0}))

    await _run("omni_live_watch_list", {"goal_id": None, "state": None, "limit": 5}, client)
    await _run("omni_category_list", {"state": None}, client)

    watches_call, discoveries_call = client.calls
    assert (watches_call["verb"], watches_call["url"]) == ("GET", f"{BASE}/watches")
    assert watches_call["params"] == {"limit": 5}
    assert discoveries_call["url"] == f"{BASE}/discoveries"
    assert discoveries_call["params"] == {}


@pytest.mark.asyncio
async def test_category_resolve_takes_the_discovery_id_into_the_path() -> None:
    client = _RecordingClient(_Resp({"discovery": {"state": "declined"}}, 200))

    await _run(
        "omni_category_resolve",
        {"discovery_id": "d1", "decision": "decline"},
        client,
    )

    (call,) = client.calls
    assert (call["verb"], call["url"]) == ("POST", f"{BASE}/discoveries/d1/resolve")
    assert call["json"] == {"decision": "decline"}


@pytest.mark.asyncio
async def test_a_server_refusal_comes_back_as_an_error_with_its_message() -> None:
    client = _RecordingClient(
        _Resp({"detail": "no read-only investigation launcher is configured"}, 503)
    )

    out = json.loads(
        await _run("omni_category_discover", {"category_name": "x", "source": "s"}, client)
    )

    assert out["error"] == "server returned 503"
    assert out["message"] == "no read-only investigation launcher is configured"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "args", "agent_id", "expected"),
    [
        ("omni_category_discover", {"category_name": "x", "source": "s"}, None, "runs only"),
        ("omni_live_watch_list", "{not json", AGENT, "malformed JSON"),
        ("omni_live_watch_list", "[1, 2]", AGENT, "must be a JSON object"),
        ("omni_live_watch_resolve", {"state": "resolved"}, AGENT, "watch_id is required"),
        ("omni_category_resolve", {"decision": "dismiss"}, AGENT, "discovery_id is required"),
    ],
)
async def test_invalid_calls_fail_before_any_request(
    tool_name: str, args: object, agent_id: str | None, expected: str
) -> None:
    client = _RecordingClient()

    out = json.loads(await _run(tool_name, args, client, agent_id=agent_id))

    assert expected in out["error"]
    assert client.calls == []


@pytest.mark.asyncio
async def test_no_server_client_is_an_error_not_a_crash() -> None:
    out = json.loads(
        await execute_tool(
            tool_name="omni_live_watch_list",
            arguments="{}",
            server_client=None,
            conversation_id="conv_source",
            agent_id=AGENT,
            agent_spec=OPTED_IN,
        )
    )

    assert "requires server access" in out["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "agent_spec",
    [None, AgentSpec(spec_version=1)],
    ids=["spec-less", "spec-without-proactive"],
)
async def test_a_call_without_the_proactive_group_is_refused_before_any_request(
    agent_spec: AgentSpec | None,
) -> None:
    client = _RecordingClient()

    out = json.loads(
        await _run("omni_live_watch_start", _watch_args(), client, agent_spec=agent_spec)
    )

    assert "not enabled" in out["error"]
    assert client.calls == []


def _watch_args() -> dict[str, str]:
    return {
        "kind": "incident",
        "target_ref": "inc-1",
        "source": "pagerduty",
        "title": "Checkout",
    }


@pytest.mark.asyncio
async def test_the_session_project_id_names_the_omni_agent_over_the_agent_id() -> None:
    client = _RecordingClient(_Resp({"watch": {"id": "w1"}}, 201))

    await _run("omni_live_watch_start", _watch_args(), client, project_id="proj-42")

    (call,) = client.calls
    assert call["url"] == "/v1/omni-agents/proj-42/proactive/watches"


@pytest.mark.asyncio
async def test_the_agent_id_names_the_omni_agent_when_the_session_has_no_project() -> None:
    client = _RecordingClient(_Resp({"watch": {"id": "w1"}}, 201))

    await _run("omni_live_watch_start", _watch_args(), client, project_id=None)

    (call,) = client.calls
    assert call["url"] == f"{BASE}/watches"


@pytest.mark.asyncio
async def test_a_non_json_success_body_comes_back_as_an_error_not_an_exception() -> None:
    client = _RecordingClient(_NonJsonResp())

    out = json.loads(await _run("omni_live_watch_list", {}, client))

    assert out["error"] == "invalid_response"


@pytest.mark.asyncio
async def test_a_non_json_outcome_body_sends_no_categories() -> None:
    outcome = {
        "run_id": "run-2",
        "scheduled_task_id": "task-2",
        "categories_discovered": [{"category_name": "Refunds", "source": "jira"}],
    }
    client = _RecordingClient(_NonJsonResp(status_code=201))

    out = json.loads(await _run("omni_sweep_report_outcome", outcome, client))

    assert out["error"] == "invalid_response"
    assert [call["url"] for call in client.calls] == [f"{BASE}/outcomes"]
