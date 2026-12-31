"""An agent asked to watch an outside service makes the automation itself.

Through the real server, runner and chat: the agent's ``sys_scheduled_task_create`` call
with ``trigger_template`` shows an approval card saying what it watches. Once approved,
the reply carries the automation's chip, the automation is on the Automations page, and
its edit dialog opens as that service's template form, like one made there.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.scheduled.test_agent_scheduled_task_requires_approval import (  # noqa: F401
    _APPROVAL_CARD,
    _drive_gated_turn,
    _open_task_row,
    _script_tool_call,
    _tasks_named,
    scheduling_session,
)

_REPLY = "I'll start a session for each new one."

_SOURCES = {
    "pagerduty": {
        "template": {
            "source": "pagerduty",
            "event": "triggered",
            "scope": "Omnigent",
            "scope_operator": "contains",
            "instructions": "Investigate the incident and post what you find.",
        },
        "ask": "Investigate every Omnigent PagerDuty alert.",
        "watches": 'Watches: new PagerDuty incidents on services whose name contains "Omnigent"',
        "row": "PagerDuty · Incident triggered · services containing “Omnigent”",
    },
    "jira": {
        "template": {
            "source": "jira",
            "event": "created",
            "scope": "OPS",
            "conditions": [{"field": "priority", "operator": "is", "value": "High"}],
            "instructions": "Triage the ticket and comment with a first diagnosis.",
        },
        "ask": "Triage every new high-priority OPS ticket in Jira.",
        "watches": 'Watches: new Jira tickets matching this JQL: project = "OPS" AND '
        'priority = "High"',
        "row": "Jira · Ticket created · project “OPS”",
    },
    "gmail": {
        "template": {
            "source": "gmail",
            "event": "received",
            "scope": "INBOX",
            "scope_operator": "in",
            "conditions": [{"field": "from", "operator": "contains", "value": "example.com"}],
            "instructions": "Read the email and draft a reply.",
        },
        "ask": "Watch my email for anything from example.com and draft a reply.",
        "watches": "Watches: new Gmail emails in your inbox that are from an address or name "
        'containing "example.com"',
        "row": "Gmail · Email received · labels “INBOX”",
    },
}


@pytest.mark.timeout(300)
@pytest.mark.parametrize("source", list(_SOURCES))
def test_an_agent_asked_to_watch_a_service_makes_the_automation(
    request: pytest.FixtureRequest,
    mock_llm_server_url: str,
    scheduling_session: tuple[str, str, str, str],  # noqa: F811
    source: str,
) -> None:
    base_url, session_id, model, task_name = scheduling_session
    case = _SOURCES[source]
    template = case["template"]
    assert isinstance(template, dict)
    _script_tool_call(
        mock_llm_server_url,
        model,
        "sys_scheduled_task_create",
        {"name": task_name, "permission_mode": None, "trigger_template": template},
        _REPLY,
    )
    page: Page = request.getfixturevalue("page")
    page.goto(f"{base_url}/c/{session_id}")

    def card_says_what_it_watches() -> None:
        card = page.locator(_APPROVAL_CARD).first
        expect(card).to_contain_text(f'Create automation "{task_name}"')
        expect(card).to_contain_text(str(case["watches"]))
        expect(card).to_contain_text(str(template["instructions"]))
        assert not _tasks_named(base_url, task_name), "task was created before approval"

    outcome = _drive_gated_turn(
        page, str(case["ask"]), _REPLY, card_says_what_it_watches, approve=True
    )
    assert outcome == "approval"
    chip = page.get_by_test_id("automation-chip").filter(has_text=task_name)
    expect(chip).to_contain_text("Runs when new items match")

    [task] = _tasks_named(base_url, task_name)
    assert task["prompt"].startswith("<!-- omnigent-trigger v1 "), task["prompt"][:200]
    assert (task["session_mode"], task["rrule"]) == ("continue", "FREQ=MINUTELY;INTERVAL=10")

    row = _open_task_row(page, base_url, task_name)
    # The row names what the watch reads, not just that it's a watch.
    expect(row).to_contain_text(str(case["row"]))
    row.get_by_test_id("task-row-menu").click()
    page.get_by_test_id("task-edit").click()
    page.get_by_role("button", name="Advanced settings (optional)", exact=True).click()
    # The edit dialog reads the trigger back from the prompt's header.
    expect(page.get_by_test_id("task-trigger-scope")).to_have_value(str(template["scope"]))
    expect(page.get_by_test_id("task-trigger-instructions")).to_have_value(
        str(template["instructions"])
    )
    page.get_by_role("button", name="Cancel", exact=True).click()
