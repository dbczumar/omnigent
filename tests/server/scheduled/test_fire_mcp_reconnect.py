"""A run sent into a session whose harness is up first reconnects the MCP servers it lost."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx

from omnigent.entities import ScheduledTask
from omnigent.server.scheduled.fire import _reconnect_failed_mcp_servers

WATCH_PROMPT = (
    '<!-- omnigent-trigger v1 {"service":"pagerduty"} -->\n'
    "This automation watches PagerDuty and starts one Omnigent session per new item.\n"
    "Handle it."
)


def _task(prompt: str = WATCH_PROMPT) -> ScheduledTask:
    return ScheduledTask(
        id="a" * 32,
        name="Incident watch",
        prompt=prompt,
        rrule="FREQ=DAILY",
        user_id="alice",
        agent_id="agent",
        timezone="UTC",
        created_at=0,
    )


class _Router:
    """The session's runner, faked at its HTTP edge: no real harness runs in a unit test."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    def client_for_existing_conversation(self, conversation_id: str, **_: Any) -> Any:
        return SimpleNamespace(client=self.client)


async def _reconnected(status: dict[str, Any], task: ScheduledTask | None = None) -> list[str]:
    """The server names the fire path asked the runner to reconnect."""
    asked: list[str] = []

    def runner(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reconnect"):
            asked.append(json.loads(request.read())["name"])
            return httpx.Response(200, json={"running": True, "servers": []})
        return httpx.Response(200, json=status)

    async with httpx.AsyncClient(
        base_url="http://runner.test", transport=httpx.MockTransport(runner)
    ) as client:
        deps: Any = SimpleNamespace(runner_router=_Router(client))
        conv: Any = SimpleNamespace(id="session-1")
        await _reconnect_failed_mcp_servers(deps, conv, task or _task())
    return asked


async def test_a_failed_server_is_reconnected_before_the_run() -> None:
    status = {
        "running": True,
        "servers": [
            {"name": "docs", "status": "failed"},
            {"name": "pagerduty", "status": "connected"},
        ],
    }
    assert await _reconnected(status) == ["docs"]


async def test_a_watchs_service_with_no_known_state_is_reconnected() -> None:
    # A busy host's harness may list nothing; the watch still needs its own service.
    assert await _reconnected({"running": True, "partial": True, "servers": []}) == ["pagerduty"]
    listed = {"running": True, "servers": [{"name": "pagerduty-mcp", "status": "enabled"}]}
    assert await _reconnected(listed) == ["pagerduty-mcp"]


async def test_a_service_turned_off_or_awaiting_sign_in_is_left_alone() -> None:
    for state in ("disabled", "needs-auth", "connected"):
        status = {"running": True, "servers": [{"name": "pagerduty", "status": state}]}
        assert await _reconnected(status) == [], state


async def test_a_plain_schedule_reconnects_only_failed_servers() -> None:
    plain = _task(prompt="Check the queue.")
    assert await _reconnected({"running": True, "partial": True, "servers": []}, plain) == []


async def test_a_harness_not_running_yet_is_left_to_start() -> None:
    assert await _reconnected({"running": False}) == []


async def test_a_runner_that_cant_answer_never_fails_the_run() -> None:
    def runner(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    async with httpx.AsyncClient(
        base_url="http://runner.test", transport=httpx.MockTransport(runner)
    ) as client:
        deps: Any = SimpleNamespace(runner_router=_Router(client))
        await _reconnect_failed_mcp_servers(deps, SimpleNamespace(id="s"), _task())


async def test_the_watchs_service_comes_before_other_failed_servers() -> None:
    status = {
        "running": True,
        "servers": [
            {"name": "docs", "status": "failed"},
            {"name": "jira", "status": "failed"},
            {"name": "linear", "status": "failed"},
            {"name": "pagerduty-mcp", "status": "enabled"},
        ],
    }
    assert await _reconnected(status) == ["pagerduty-mcp", "docs", "jira"]


async def test_a_two_word_service_matches_its_hyphenated_server() -> None:
    calendar = _task(
        prompt="This automation watches Google Calendar and starts one Omnigent session per new"
        " item.\nHandle it."
    )
    for state, expected in (("connected", []), ("failed", ["google-calendar"])):
        status = {"running": True, "servers": [{"name": "google-calendar", "status": state}]}
        assert await _reconnected(status, calendar) == expected, state


async def test_a_service_still_connecting_is_left_to_finish() -> None:
    status = {"running": True, "servers": [{"name": "pagerduty", "status": "pending"}]}
    assert await _reconnected(status) == []


async def test_a_slow_runner_costs_the_run_a_bounded_wait(monkeypatch: Any) -> None:
    import asyncio

    from omnigent.server.scheduled import fire

    monkeypatch.setattr(fire, "_MCP_RECONNECT_STAGE_TIMEOUT_S", 0.05)

    async def runner(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, json={"running": True, "servers": []})

    async with httpx.AsyncClient(
        base_url="http://runner.test", transport=httpx.MockTransport(runner)
    ) as client:
        deps: Any = SimpleNamespace(runner_router=_Router(client))
        async with asyncio.timeout(2):
            await _reconnect_failed_mcp_servers(deps, SimpleNamespace(id="s"), _task())
