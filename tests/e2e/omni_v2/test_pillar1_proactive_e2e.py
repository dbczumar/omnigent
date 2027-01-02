"""Pillar 1 proactive E2E on a real ``omnigent server``, a real database, and real Chromium.

Scenario 1A walks an operational specialist through domain scope, a typed sweep
outcome, a grouped connector notice, and a live watch, then opens the running
server at desktop and phone size. Scenario 1B checks the discovery surface. The
live test sends an operational triage prompt through a real harness and browser.
"""

from __future__ import annotations

import secrets
from pathlib import Path

import pytest
from playwright.sync_api import ConsoleMessage, Page, expect

from tests.e2e.omni_v2._browser import DESKTOP_VIEWPORT, PHONE_VIEWPORT
from tests.e2e.omni_v2._stack import HARNESS_AGENT_NAMES, OmniV2Stack

PHONE_TAP_TARGET_SELECTOR = "button, [role='button']"
ASSISTANT_MESSAGE_SELECTOR = '[data-role="assistant"]'
LIVE_REPLY_TIMEOUT_MS = 300_000
# A well-formed id that no record carries, for the not-found paths.
UNKNOWN_ID = "0" * 32


def _proactive_base(agent_id: str) -> str:
    return f"/v1/omni-agents/{agent_id}/proactive"


def _record_console_errors(page: Page) -> list[tuple[str, str]]:
    """Collect ``(text, url)`` for each console error, so a failure can be traced to its URL."""
    recorded: list[tuple[str, str]] = []

    def _on_console(message: ConsoleMessage) -> None:
        if message.type == "error":
            recorded.append((message.text, message.location.get("url", "")))

    page.on("console", _on_console)
    return recorded


def test_pillar1_scenario_1a_operational_agent_proactive_lifecycle(
    omni_v2_stack: OmniV2Stack,
) -> None:
    stack = omni_v2_stack
    agent_id = stack.create_omni_agent(
        "operational-specialist", description="Operational specialist for Pillar 1 E2E."
    )
    base = _proactive_base(agent_id)

    with stack.http() as client:
        scope = client.put(
            f"{base}/domain-scope",
            json={
                "shape": "operational_specialist",
                "allowed_sources": ["pagerduty", "metrics"],
                "explicit_personal_sources": [],
            },
        )
        assert scope.status_code == 200, scope.text
        assert scope.json()["shape"] == "operational_specialist"
        assert scope.json()["allowed_sources"] == ["pagerduty", "metrics"]

        # The privacy boundary holds over HTTP: a personal source is refused in either list.
        personal_in_allowed = client.put(
            f"{base}/domain-scope",
            json={
                "shape": "operational_specialist",
                "allowed_sources": ["pagerduty", "gmail"],
                "explicit_personal_sources": [],
            },
        )
        assert personal_in_allowed.status_code == 422, personal_in_allowed.text
        personal_explicit = client.put(
            f"{base}/domain-scope",
            json={
                "shape": "operational_specialist",
                "allowed_sources": ["pagerduty"],
                "explicit_personal_sources": ["gmail"],
            },
        )
        assert personal_explicit.status_code == 422, personal_explicit.text
        stored_scope = client.get(f"{base}/domain-scope")
        assert stored_scope.status_code == 200
        assert stored_scope.json()["allowed_sources"] == ["pagerduty", "metrics"]

        # One sweep with two auth failures must surface as one grouped notice.
        run_id = f"run-{secrets.token_hex(4)}"
        outcome = client.post(
            f"{base}/outcomes",
            json={
                "run_id": run_id,
                "scheduled_task_id": f"{stack.prefix}-sweep",
                "items_found": 4,
                "tasks_filed": ["task-triage-1"],
                "sources_read": ["metrics"],
                "sources_failed": [
                    {
                        "source": "pagerduty",
                        "error_code": "auth_required",
                        "detail": "sign-in needed",
                    },
                    {
                        "source": "ticket-tracker",
                        "error_code": "auth_required",
                        "detail": "sign-in needed",
                    },
                ],
                "summary": "Two sources need sign-in.",
            },
        )
        assert outcome.status_code == 201, outcome.text
        assert outcome.json()["notice_emitted"] is True

        outcomes = client.get(f"{base}/outcomes").json()["outcomes"]
        assert [o["run_id"] for o in outcomes] == [run_id]
        recorded = outcomes[0]
        assert recorded["items_found"] == 4
        assert recorded["tasks_filed"] == ["task-triage-1"]
        assert recorded["sources_read"] == ["metrics"]
        assert len(recorded["sources_failed"]) == 2

        notices = client.get(f"{base}/notices").json()["notices"]
        assert len(notices) == 1, notices
        assert notices[0]["kind"] == "connector_auth"
        assert notices[0]["details"]["sources"] == ["pagerduty", "ticket-tracker"]
        resolved_notice = client.post(f"{base}/notices/{notices[0]['id']}/resolve")
        assert resolved_notice.status_code == 200, resolved_notice.text
        assert client.get(f"{base}/notices").json()["notices"] == []

        started = client.post(
            f"{base}/watches",
            json={
                "kind": "incident",
                "target_ref": f"incident:{stack.prefix}",
                "source": "pagerduty",
                "title": "Checkout incident watch",
            },
        )
        assert started.status_code == 201, started.text
        watch_id = started.json()["watch"]["id"]
        active = client.get(f"{base}/watches", params={"state": "active"}).json()["watches"]
        assert [w["id"] for w in active] == [watch_id]
        assert active[0]["state"] == "active"

        settled = client.post(
            f"{base}/watches/{watch_id}/resolve",
            json={"state": "resolved", "resolution_summary": "Incident closed."},
        )
        assert settled.status_code == 200, settled.text
        resolved = client.get(f"{base}/watches", params={"state": "resolved"}).json()["watches"]
        assert [w["id"] for w in resolved] == [watch_id]
        assert resolved[0]["state"] == "resolved"

    for viewport, size in (("desktop", DESKTOP_VIEWPORT), ("phone", PHONE_VIEWPORT)):
        with stack.open_browser(viewport=viewport) as browser:  # type: ignore[arg-type]
            errors_by_url = _record_console_errors(browser.page)
            response = browser.page.goto("/")
            assert response is not None and response.status == 200
            browser.page.wait_for_load_state("load")
            assert browser.page.evaluate("window.innerWidth") == size["width"]
            browser.screenshot("scenario-1a")
            # The API-only landing page answers the browser's own favicon request with a 404.
            # That is the one console error allowed; any other URL fails the test.
            unexpected = [e for e in errors_by_url if not e[1].endswith("/favicon.ico")]
            assert unexpected == [], unexpected
            assert browser.page_errors == [], browser.page_errors
            if viewport == "phone" and browser.page.locator(PHONE_TAP_TARGET_SELECTOR).count():
                # The API-only landing page has no controls, so this runs when the web UI is built.
                browser.assert_min_tap_targets(PHONE_TAP_TARGET_SELECTOR)


def test_pillar1_scenario_1b_category_discovery_surfaces(omni_v2_stack: OmniV2Stack) -> None:
    stack = omni_v2_stack
    agent_id = stack.create_omni_agent("category-discovery")
    base = _proactive_base(agent_id)

    with stack.http() as client:
        listing = client.get(f"{base}/discoveries")
        assert listing.status_code == 200, listing.text
        assert listing.json() == {"discoveries": [], "count": 0}

        missing = client.post(
            f"{base}/discoveries/{UNKNOWN_ID}/resolve", json={"decision": "adopt"}
        )
        assert missing.status_code == 404, missing.text

        invalid = client.post(
            f"{base}/discoveries/{UNKNOWN_ID}/resolve", json={"decision": "maybe"}
        )
        assert invalid.status_code == 422, invalid.text


def test_pillar1_teardown_purges_the_omni_agent(tmp_path: Path) -> None:
    """Teardown must purge the Omni Agent the run created.

    The ``omni_v2_stack`` fixture cleans up after the test body, where the report is not
    visible yet. Entering the stack here exposes the report once the stack has exited.
    """
    with OmniV2Stack(tmp_path / "stack") as stack:
        agent_id = stack.create_omni_agent("teardown-proof")
    report = stack.last_cleanup_report
    assert report is not None
    assert report.ok, report.failed
    assert f"omni_agents:{agent_id}" in report.deleted


@pytest.mark.live
def test_pillar1_live_harness_operational_triage(
    omni_v2_live_stack: OmniV2Stack, tmp_path: Path
) -> None:
    stack = omni_v2_live_stack
    assert stack.gateway is not None
    agent_id = stack.create_omni_agent("live-triage")
    with stack.http() as client:
        scope = client.put(
            f"{_proactive_base(agent_id)}/domain-scope",
            json={
                "shape": "operational_specialist",
                "allowed_sources": ["pagerduty", "metrics"],
                "explicit_personal_sources": [],
            },
        )
        assert scope.status_code == 200, scope.text

    session_id = stack.create_session(
        HARNESS_AGENT_NAMES[stack.gateway.harness], title_suffix="pillar1-live"
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    stack.attach_runner(session_id, workspace)
    done = f"omni-v2-{secrets.token_hex(4)}-done"
    with stack.open_browser(viewport="desktop") as browser:
        browser.page.goto(f"/sessions/{session_id}")
        composer = browser.page.get_by_role("textbox").last
        composer.fill(
            "Triage this operational alert in one sentence: checkout error rate is up. "
            f"Then reply with exactly this token and nothing else: {done}"
        )
        composer.press("Enter")
        reply = browser.page.locator(ASSISTANT_MESSAGE_SELECTOR).filter(has_text=done)
        expect(reply.first).to_contain_text(done, timeout=LIVE_REPLY_TIMEOUT_MS)
        assert browser.page_errors == [], browser.page_errors
        browser.screenshot("live-triage")
    assert stack.relay is not None
    assert stack.relay.forwarded_requests >= 1, "no model call went through the key relay"
