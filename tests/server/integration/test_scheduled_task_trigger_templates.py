"""``POST /v1/scheduled-tasks`` with ``trigger_template``: an agent watches an outside service.

The server writes the prompt and polling schedule the service's template form writes, so
the automation opens in that form for editing like one made there.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from omnigent.server.scheduled.trigger_templates import trigger_fingerprint
from tests.server.integration.test_scheduled_tasks_routes import (  # noqa: F401
    _create_body,
    _headers,
    _make_user,
    _stub_host_workspace_validation,
    auth_app,
    auth_client,
)

_HEADER_PREFIX = "<!-- omnigent-trigger v1 "

_PAGERDUTY = {
    "source": "pagerduty",
    "event": "triggered",
    "scope": "Omnigent",
    "scope_operator": "contains",
    "conditions": [{"field": "urgency", "operator": "is", "value": "high"}],
    "instructions": "Investigate the incident and post what you find.",
}


def _trigger_body(template: dict[str, Any], **overrides: object) -> dict[str, object]:
    body = _create_body(**{"name": "Omnigent incidents", "permission_mode": None, **overrides})
    body.pop("prompt")
    body.pop("rrule")
    body["trigger_template"] = template
    return body


def _saved_config(prompt: str) -> tuple[dict[str, Any], str]:
    """The header's config, checked against its fingerprint as the form checks it."""
    assert prompt.startswith(_HEADER_PREFIX), prompt[:200]
    header, body = prompt[len(_HEADER_PREFIX) :].split(" -->\n", 1)
    config = json.loads(header)
    fingerprint = config.pop("fingerprint")
    assert fingerprint == trigger_fingerprint(config, body)
    return config, body


async def test_a_trigger_template_saves_what_its_form_would(
    auth_client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    _make_user(db_uri)
    resp = await auth_client.post(
        "/v1/scheduled-tasks", json=_trigger_body(_PAGERDUTY), headers=_headers()
    )
    assert resp.status_code == 200, resp.text
    task = resp.json()
    assert (task["rrule"], task["session_mode"], task["max_retries"]) == (
        "FREQ=MINUTELY;INTERVAL=10",
        "continue",
        0,
    )
    config, body = _saved_config(task["prompt"])
    assert config == {
        "source": "pagerduty",
        "event": "triggered",
        "scope": "Omnigent",
        "scopeOperator": "contains",
        "conditions": [{"field": "urgency", "operator": "is", "value": "high"}],
        "instructions": "Investigate the incident and post what you find.",
        "linkBack": True,
        "worker": {"placement": "same_host", "agentId": None, "model": "", "effort": ""},
    }
    assert "Investigate the incident and post what you find." in body
    assert "/c/CONVERSATION_ID" in body


async def test_a_trigger_template_keeps_a_chosen_link_back_and_worker_settings(
    auth_client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    _make_user(db_uri)
    resp = await auth_client.post(
        "/v1/scheduled-tasks",
        json=_trigger_body({**_PAGERDUTY, "link_back": False}, permission_mode="acceptEdits"),
        headers=_headers(),
    )
    assert resp.status_code == 200, resp.text
    config, _ = _saved_config(resp.json()["prompt"])
    assert (config["linkBack"], config["linkBackTouched"]) == (False, True)
    assert config["worker"]["permissionMode"] == "acceptEdits"


@pytest.mark.parametrize(
    ("template", "extra", "status", "reason"),
    [
        ({**_PAGERDUTY, "event": "incident"}, {}, 400, "triggered"),
        (
            {**_PAGERDUTY, "conditions": [{"field": "urgency", "operator": "about"}]},
            {},
            400,
            "urgency",
        ),
        ({**_PAGERDUTY, "scope": " "}, {}, 400, "scope"),
        (_PAGERDUTY, {"prompt": "Check PagerDuty."}, 422, "trigger_template takes no prompt"),
        (_PAGERDUTY, {"session_id": "conv_1"}, 422, "leave out session_id"),
        ({**_PAGERDUTY, "source": "jira"}, {}, 422, "pagerduty"),
    ],
    ids=[
        "unknown-event",
        "bad-operator",
        "empty-scope",
        "with-prompt",
        "with-session",
        "other-source",
    ],
)
async def test_a_trigger_template_the_form_would_refuse_is_refused(
    auth_client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
    template: dict[str, Any],
    extra: dict[str, object],
    status: int,
    reason: str,
) -> None:
    _make_user(db_uri)
    body = {**_trigger_body(template), **extra}
    if "session_id" in extra:
        body["session_mode"] = "continue"
    resp = await auth_client.post("/v1/scheduled-tasks", json=body, headers=_headers())
    assert resp.status_code == status, resp.text
    assert reason in resp.text
    listed = await auth_client.get("/v1/scheduled-tasks", headers=_headers())
    assert listed.json()["scheduled_tasks"] == []
