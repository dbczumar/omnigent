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
        "linkBack": False,
        "linkBackTouched": True,
        "worker": {"placement": "same_host", "agentId": None, "model": "", "effort": ""},
    }
    assert "Investigate the incident and post what you find." in body
    # No link_back named, so no session link is posted on the incident.
    assert "/c/CONVERSATION_ID" not in body


async def test_a_gmail_trigger_template_watches_the_inbox_without_reading_bodies(
    auth_client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    _make_user(db_uri)
    template = {
        "source": "gmail",
        "event": "received",
        "scope": "INBOX",
        "scope_operator": "in",
        "conditions": [{"field": "from", "operator": "contains", "value": "billing@example.com"}],
        "instructions": "Check the invoice and draft a reply.",
    }
    resp = await auth_client.post(
        "/v1/scheduled-tasks",
        json=_trigger_body(template, name="Billing email"),
        headers=_headers(),
    )
    assert resp.status_code == 200, resp.text
    config, body = _saved_config(resp.json()["prompt"])
    # Link-back would draft a reply in the owner's mailbox, so it starts off.
    assert (config["source"], config["event"], config["linkBack"]) == ("gmail", "received", False)
    assert body.startswith("This automation watches Gmail and starts one Omnigent session")
    assert 'q set to "in:inbox after:<that time in Unix seconds>"' in body
    assert "never its body" in body
    assert 'title "Gmail <message ID>"' in body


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
        ({**_PAGERDUTY, "source": "trello"}, {}, 422, "pagerduty"),
        (
            {
                "source": "jira",
                "event": "assigned",
                "scope": "OPS",
                "conditions": [{"field": "assignee", "operator": "is", "value": "bob"}],
                "instructions": "Triage it.",
            },
            {},
            400,
            "doesn't filter on assignee",
        ),
        ({**_PAGERDUTY, "scope": "all", "scope_operator": "is"}, {}, 400, "isn't a service name"),
        ({**_PAGERDUTY, "scope": "Checkout, *", "scope_operator": "in"}, {}, 400, "'*'"),
    ],
    ids=[
        "unknown-event",
        "bad-operator",
        "empty-scope",
        "with-prompt",
        "with-session",
        "other-source",
        "hidden-field",
        "all-services",
        "wildcard-service",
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


_SLACK_POLICY = "omnigent.policies.builtins.slack.slack_policy"


def _policies_by_name(task: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {policy["name"]: policy for policy in task["policies"]}


@pytest.mark.parametrize("auth_app", ["policies"], indirect=True)
async def test_a_trigger_template_starts_with_the_forms_default_policies(
    auth_client: httpx.AsyncClient,  # noqa: F811
) -> None:
    resp = await auth_client.post(
        "/v1/scheduled-tasks", json=_trigger_body(_PAGERDUTY), headers=_headers()
    )
    assert resp.status_code == 200, resp.text
    policies = _policies_by_name(resp.json())
    assert {"session_containment", "slack_watched_channels"} <= set(policies)
    # The allowlist lists no PagerDuty tools, so it would deny every check.
    assert "allowed_tools" not in policies
    assert policies["slack_watched_channels"]["factory_params"] == {"read_channels": []}


@pytest.mark.parametrize("auth_app", ["policies"], indirect=True)
@pytest.mark.parametrize(
    ("template", "read_channels"),
    [
        ({"source": "slack", "event": "posted", "scope": "#eng, C0123ABCD"}, ["eng", "C0123ABCD"]),
        ({"source": "slack", "event": "dm", "scope": "@alice"}, None),
    ],
    ids=["channels", "direct-messages"],
)
async def test_a_slack_trigger_template_reads_only_the_channels_it_watches(
    auth_client: httpx.AsyncClient,  # noqa: F811
    template: dict[str, Any],
    read_channels: list[str] | None,
) -> None:
    body = _trigger_body({**template, "instructions": "Answer the question."})
    resp = await auth_client.post("/v1/scheduled-tasks", json=body, headers=_headers())
    assert resp.status_code == 200, resp.text
    policies = resp.json()["policies"]
    assert "allowed_tools" in {p["name"] for p in policies}
    slack = [p for p in policies if p["handler"] == _SLACK_POLICY]
    if read_channels is None:
        assert slack == []
    else:
        assert [p["factory_params"]["read_channels"] for p in slack] == [read_channels]


@pytest.mark.parametrize("auth_app", ["policies"], indirect=True)
async def test_a_trigger_template_cannot_replace_a_default_policy(
    auth_client: httpx.AsyncClient,  # noqa: F811
) -> None:
    body = _trigger_body(
        {"source": "slack", "event": "posted", "scope": "#eng", "instructions": "Answer it."}
    )
    body["policies"] = [
        {
            "name": "allowed_tools",
            "handler": "omnigent.policies.builtins.tool_allowlist.allow_only_tools",
            "factory_params": {"tools": ["*"]},
        }
    ]
    resp = await auth_client.post("/v1/scheduled-tasks", json=body, headers=_headers())
    assert resp.status_code == 400, resp.text
    assert "allowed_tools" in resp.text
