"""Runner-side handlers for the ``omni_*`` proactive tools.

The runner has no proactive store, so each tool calls the server's
``/v1/omni-agents/{agent_id}/proactive`` routes. The path's id is the session's
Omni Agent ``project_id`` when the session has one, else its ``agent_id``, taken
from the runner's context. Any ``agent_id`` the model wrote is dropped, so a model
cannot act on another agent's records.

``omni_sweep_report_outcome`` posts the outcome to ``/outcomes``, which stores it and
its ``categories_discovered`` without starting any investigation. The runner then
posts each category to ``/discoveries`` in order, and returns the outcome response
with a ``discoveries`` list holding one entry per category: the server's answer, or
an ``error`` entry for a malformed signal, which is not sent. If the outcome post
fails, no category is sent and the error is returned alone.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx

from omnigent.omni_agents.proactive.tools import (
    TOOL_CATEGORY_DISCOVER,
    TOOL_CATEGORY_LIST,
    TOOL_CATEGORY_RESOLVE,
    TOOL_LIVE_WATCH_LIST,
    TOOL_LIVE_WATCH_RESOLVE,
    TOOL_LIVE_WATCH_START,
    TOOL_REPORT_OUTCOME,
)
from omnigent.tools.builtins.proactive import PROACTIVE_TOOL_NAMES

__all__ = ["PROACTIVE_TOOL_NAMES", "execute_proactive_tool"]

_AGENT_FIELD = "agent_id"
_WATCH_FIELD = "watch_id"
_DISCOVERY_FIELD = "discovery_id"
_CATEGORIES_FIELD = "categories_discovered"


def _error(message: str, **extra: Any) -> str:
    return json.dumps({"error": message, **extra})


def _detail(resp: httpx.Response) -> str:
    """The server's ``detail`` message for a failed request, or its raw body."""
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:500]
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        return json.dumps(detail)[:500]
    return resp.text[:500]


def _result(resp: httpx.Response) -> dict[str, Any]:
    """The JSON body of a successful response, or an ``error`` object for a failed one."""
    if 200 <= resp.status_code < 300:
        try:
            body = resp.json()
        except ValueError:
            return {"error": "invalid_response", "message": "server returned a non-JSON body"}
        return body if isinstance(body, dict) else {"result": body}
    return {"error": f"server returned {resp.status_code}", "message": _detail(resp)}


async def _post(client: httpx.AsyncClient, url: str, body: dict[str, Any]) -> dict[str, Any]:
    try:
        return _result(await client.post(url, json=body))
    except httpx.HTTPError as exc:
        return {"error": "server_unreachable", "message": str(exc)}


async def _get(client: httpx.AsyncClient, url: str, params: dict[str, Any]) -> dict[str, Any]:
    query = {key: value for key, value in params.items() if value is not None}
    try:
        return _result(await client.get(url, params=query))
    except httpx.HTTPError as exc:
        return {"error": "server_unreachable", "message": str(exc)}


def _category_body(signal: Any) -> dict[str, Any] | None:
    """The discover body for one category signal, or ``None`` when the signal is malformed."""
    if not isinstance(signal, dict):
        return None
    return {
        "category_name": signal.get("category_name"),
        "source": signal.get("source"),
        "evidence_refs": signal.get("evidence_refs") or [],
        "recurrence_count": signal.get("recurrence_count", 1),
    }


async def execute_proactive_tool(
    tool_name: str,
    arguments: str,
    *,
    server_client: httpx.AsyncClient | None,
    agent_id: str | None,
    project_id: str | None = None,
) -> str:
    """Run one proactive tool against the server and return its output as a JSON string.

    :param tool_name: One of :data:`PROACTIVE_TOOL_NAMES`.
    :param arguments: JSON-encoded arguments string from the model.
    :param server_client: HTTP client pointed at the Omnigent server; ``None`` returns an error.
    :param agent_id: The session's agent id, from the runner's context. Used when
        *project_id* is not set.
    :param project_id: The session's Omni Agent project id, when it has one. It names the
        Omni Agent in the route and takes precedence over *agent_id*.
    :returns: Tool output JSON string.
    """
    if server_client is None:
        return _error(f"{tool_name} requires server access")
    target_agent = project_id or agent_id
    if not target_agent:
        return _error(f"{tool_name} runs only for an agent that has an id")
    try:
        args = json.loads(arguments) if arguments.strip() else {}
    except json.JSONDecodeError:
        return _error(f"{tool_name}: malformed JSON arguments")
    if not isinstance(args, dict):
        return _error(f"{tool_name}: arguments must be an object")
    args.pop(_AGENT_FIELD, None)

    base = f"/v1/omni-agents/{quote(target_agent, safe='')}/proactive"

    if tool_name == TOOL_REPORT_OUTCOME:
        outcome = await _post(server_client, f"{base}/outcomes", args)
        if "error" in outcome:
            return json.dumps(outcome)
        discoveries: list[dict[str, Any]] = []
        for signal in args.get(_CATEGORIES_FIELD) or []:
            body = _category_body(signal)
            if body is None:
                discoveries.append({"error": "invalid_arguments", "message": "not an object"})
                continue
            discoveries.append(await _post(server_client, f"{base}/discoveries", body))
        return json.dumps({**outcome, "discoveries": discoveries})

    if tool_name == TOOL_LIVE_WATCH_START:
        return json.dumps(await _post(server_client, f"{base}/watches", args))

    if tool_name == TOOL_LIVE_WATCH_RESOLVE:
        watch_id = args.pop(_WATCH_FIELD, None)
        if not isinstance(watch_id, str) or not watch_id:
            return _error(f"{tool_name}: watch_id is required")
        url = f"{base}/watches/{quote(watch_id, safe='')}/resolve"
        return json.dumps(await _post(server_client, url, args))

    if tool_name == TOOL_LIVE_WATCH_LIST:
        return json.dumps(await _get(server_client, f"{base}/watches", args))

    if tool_name == TOOL_CATEGORY_DISCOVER:
        body = _category_body(args)
        if body is None:
            return _error(f"{tool_name}: arguments must be an object")
        return json.dumps(await _post(server_client, f"{base}/discoveries", body))

    if tool_name == TOOL_CATEGORY_RESOLVE:
        discovery_id = args.pop(_DISCOVERY_FIELD, None)
        if not isinstance(discovery_id, str) or not discovery_id:
            return _error(f"{tool_name}: discovery_id is required")
        url = f"{base}/discoveries/{quote(discovery_id, safe='')}/resolve"
        return json.dumps(await _post(server_client, url, args))

    if tool_name == TOOL_CATEGORY_LIST:
        return json.dumps(await _get(server_client, f"{base}/discoveries", args))

    return _error(f"no proactive tool named {tool_name!r}")
