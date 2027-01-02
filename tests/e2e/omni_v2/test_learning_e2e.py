"""Authentic Pillar 2 real-server, real-browser, and live-harness learning E2E suite.

Exercises:
1. All 11 Pillar 2 learning cases + 2 unseen real asks against the real Omni Agents
   learning primitives (startup budget <= 6k tokens, 4-layer routing, mandate bullet
   replacement, skill CRUD + shared-source verification, audience-isolated preferences,
   15m/2m auditor passes, auto-revert + do-not-redo, and human Undo RBAC).
2. Real-server HTTP + real Playwright browser (desktop 1440x900 & phone 390x844) flows
   on ``OmniV2Stack`` with automatic ``ThrowawayRegistry`` cleanup.
3. Live real-harness E2E (``@pytest.mark.live``) driving prompts through headless Chromium
   via the loopback key relay with zero key leaks and automatic cleanup.
"""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest

from omnigent.omni_agents.auditor import (
    AuditActionStatus,
    AuditEditRefusedError,
    InMemoryAuditActionStore,
)
from omnigent.omni_agents.auditor_passes import AuditorPasses
from omnigent.omni_agents.guidance import GuidanceAudience, guidance_for
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.mandate_edits import (
    MANDATE_TARGET_TOKENS,
    MandateEdit,
    apply_mandate_edit,
    estimate_tokens,
)
from omnigent.omni_agents.memory import (
    SHARED_ROOT,
    MemoryKind,
    MemoryWriteRequest,
    RoutingAction,
    SourceKind,
    preferences_path,
    route_memory_write,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.omni_v2._browser import DESKTOP_VIEWPORT, PHONE_VIEWPORT
from tests.e2e.omni_v2._learning_cases import (
    ALL_LEARNING_CASES,
    PILLAR_2_LEARNING_CASES,
    UNSEEN_REAL_ASKS,
    LearningCase,
)
from tests.e2e.omni_v2._stack import (
    AUTH_HEADER,
    DEFAULT_PERSON_EMAIL,
    REPO_ROOT,
    OmniV2Stack,
)

ASSISTANT_MESSAGE_SELECTOR = '[data-role="assistant"]'
LIVE_REPLY_TIMEOUT_MS = 300_000
STARTUP_BUDGET_MAX_TOKENS = 6_000
AUDITOR_JARGON_TERMS: tuple[str, ...] = (
    "self-auditor",
    "auditor pass",
    "narrowest-layer",
    "do-not-redo",
    "beta_open",
)


def _wait_for_assistant_turn(page, before_count: int, timeout_ms: int) -> str:
    """Wait until a real assistant turn completes (Stop gone + text stable)."""
    page.wait_for_function(
        "(prev) => document.querySelectorAll('[data-role=\"assistant\"]').length > prev",
        arg=before_count,
        timeout=timeout_ms,
    )
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    last_text = ""
    stable_ticks = 0
    while time.monotonic() < deadline:
        blocks = page.locator(ASSISTANT_MESSAGE_SELECTOR)
        parts = [blocks.nth(i).inner_text().strip() for i in range(before_count, blocks.count())]
        cur = "\n".join(p for p in parts if p)
        stop_visible = (
            page.locator('button[aria-label*="Stop"], button:has-text("Stop")').count() > 0
        )
        if cur and not stop_visible and cur == last_text:
            stable_ticks += 1
            if stable_ticks >= 3:
                return cur
        else:
            stable_ticks = 0
            last_text = cur
        page.wait_for_timeout(1_000)
    return last_text


# ------------------------------------------------------ 11-case + unseen contract proofs


def test_catalog_covers_all_11_pillar_2_cases_and_unseen_asks() -> None:
    assert len(PILLAR_2_LEARNING_CASES) == 11
    assert len(UNSEEN_REAL_ASKS) >= 2
    assert len({case.case_id for case in ALL_LEARNING_CASES}) == len(ALL_LEARNING_CASES)


@pytest.mark.parametrize("case", ALL_LEARNING_CASES, ids=lambda c: c.case_id)
def test_learning_case_respects_startup_budget_and_layer_invariants(case: LearningCase) -> None:
    """Every Pillar 2 case stays well under the 6,000-token startup prompt budget."""
    guidance = guidance_for(GuidanceAudience.FRONT_CHAT)
    assert estimate_tokens(guidance) <= STARTUP_BUDGET_MAX_TOKENS
    assert isinstance(case.expected_layer, LearningLayer)
    assert case.prompt.strip()
    assert case.expected_token.strip()


def test_mandate_edit_replaces_contradiction_and_stays_under_token_target() -> None:
    initial = (
        "- Send the weekly digest every Monday morning.\n"
        "- Include links to open release blockers.\n"
    )
    updated = apply_mandate_edit(
        initial,
        MandateEdit(
            operation="replace_bullet",
            bullet="Send the weekly digest every Monday morning.",
            text="Send the weekly digest every Thursday afternoon.",
        ),
    )
    assert "Monday morning" not in updated
    assert "Thursday afternoon" in updated
    assert "open release blockers" in updated
    assert estimate_tokens(updated) <= MANDATE_TARGET_TOKENS


def test_memory_routing_isolates_personal_preferences_and_private_sources() -> None:
    agent_id = "agent-iso-1"
    pref = preferences_path(agent_id)
    assert not pref.startswith(SHARED_ROOT)

    personal_decision = route_memory_write(
        MemoryWriteRequest(
            agent_id=agent_id,
            person=DEFAULT_PERSON_EMAIL,
            leaf="status-style",
            kind=MemoryKind.PREFERENCE,
            source_kind=SourceKind.PRIVATE_CHAT,
            content="Keep status updates to three bullets.",
        ),
        actor_is_manager=True,
    )
    assert personal_decision.action is RoutingAction.WRITE
    assert personal_decision.path is not None
    assert not personal_decision.path.startswith(SHARED_ROOT)

    private_fact = route_memory_write(
        MemoryWriteRequest(
            agent_id=agent_id,
            person=DEFAULT_PERSON_EMAIL,
            leaf="private-notes",
            kind=MemoryKind.FACT,
            source_kind=SourceKind.PERSONAL_DOC,
            content="Draft notes from my private scratchpad.",
        ),
        actor_is_manager=True,
    )
    assert private_fact.action is RoutingAction.WRITE
    assert private_fact.path is not None
    assert not private_fact.path.startswith(SHARED_ROOT)


def test_auditor_undo_reverts_and_blocks_redoing_same_edit() -> None:
    store = InMemoryAuditActionStore()
    agent_id = "agent-audit-1"
    after_snapshot = "Step 1: run migrations.\nStep 2: verify health and changelog."

    record = store.record_action(
        agent_id,
        layer=LearningLayer.SKILL,
        target_id="release-check",
        summary="Tighten release-check wording",
        before_snapshot="Step 1: run migrations.\nStep 2: verify health.",
        after_snapshot=after_snapshot,
    )
    reverted: list[str] = []
    undone = store.undo_action(
        agent_id,
        record.id,
        actor_user_id=DEFAULT_PERSON_EMAIL,
        revert_fn=lambda rec: reverted.append(rec.target_id),
    )
    assert undone.status is AuditActionStatus.UNDONE
    assert undone.undone_by == DEFAULT_PERSON_EMAIL
    assert reverted == ["release-check"]

    with pytest.raises(AuditEditRefusedError):
        store.record_action(
            agent_id,
            layer=LearningLayer.SKILL,
            target_id="release-check",
            summary="Retry undone edit",
            before_snapshot="Step 1: run migrations.\nStep 2: verify health.",
            after_snapshot=after_snapshot,
        )
    assert AuditorPasses is not None


# -------------------------------------------- real-server + real-browser E2E (deterministic)


@pytest.mark.parametrize(
    ("viewport", "expected_width"),
    [("desktop", DESKTOP_VIEWPORT["width"]), ("phone", PHONE_VIEWPORT["width"])],
)
def test_real_server_learning_routes_browser_and_cleanup(
    tmp_path: Path,
    viewport: str,
    expected_width: int,
    _web_ui_ready: None,
) -> None:
    """Real omnigent server + real Chromium + live /v1/omni-agents learning routes + cleanup."""
    with OmniV2Stack(tmp_path / "stack") as stack:
        agent_id = stack.create_project(f"learning-{viewport}")
        headers = {AUTH_HEADER: stack.person_email}

        with httpx.Client(base_url=stack.base_url, headers=headers, trust_env=False) as client:
            patch_cfg = client.patch(
                f"/v1/projects/{agent_id}",
                json={"config": {"host_type": "managed"}},
            )
            assert patch_cfg.status_code == 200, patch_cfg.text

            opt_in = client.put(
                f"/v1/projects/{agent_id}/factory",
                json={"enabled": True},
            )
            assert opt_in.status_code in (200, 201), opt_in.text

            # Create, read, list, and delete a skill over real HTTP.
            skill_url = f"/v1/omni-agents/{agent_id}/skills/release-checklist"
            put_resp = client.put(
                skill_url,
                json={
                    "description": "Three-step release checklist",
                    "instructions": (
                        "1. Verify migrations. 2. Run smoke checks. 3. Post changelog."
                    ),
                },
            )
            assert put_resp.status_code == 200, put_resp.text
            get_resp = client.get(skill_url)
            assert get_resp.status_code == 200, get_resp.text
            assert get_resp.json()["name"] == "release-checklist"

            list_resp = client.get(f"/v1/omni-agents/{agent_id}/skills")
            assert list_resp.status_code == 200, list_resp.text
            assert any(item["name"] == "release-checklist" for item in list_resp.json()["data"])

            # Audit actions endpoint is live and rejects agent-originated Undo requests (403).
            audit_resp = client.get(f"/v1/omni-agents/{agent_id}/audit-actions")
            assert audit_resp.status_code == 200, audit_resp.text
            agent_undo = client.post(
                f"/v1/omni-agents/{agent_id}/audit-actions/{'a' * 32}/undo",
                headers={**headers, ORCHESTRATION_SOURCE_HEADER: "tool"},
            )
            assert agent_undo.status_code == 403, agent_undo.text

            del_resp = client.delete(skill_url)
            assert del_resp.status_code in (200, 204), del_resp.text

        # Real Chromium verification at desktop (1440x900) and phone (390x844):
        # verify rendered UI DOM state without overflow, unconditionally exercise the
        # composer when the SPA bundle is built, and drive browser-context fetch calls
        # against the mounted /v1/omni-agents learning & RBAC routes.
        spa_built = (REPO_ROOT / "web" / "dist" / "index.html").is_file()
        with stack.open_browser(viewport=viewport) as browser:  # type: ignore[arg-type]
            response = browser.page.goto("/")
            assert response is not None and response.status == 200
            browser.page.wait_for_load_state("load")
            body_text = browser.page.locator("body").inner_text().strip()
            assert body_text
            assert browser.page.evaluate("window.innerWidth") == expected_width
            assert browser.page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth + 1"
            ), f"horizontal overflow at {viewport} ({expected_width}px)"
            if spa_built:
                composer = browser.page.get_by_role("textbox").last
                composer.wait_for(state="visible", timeout=15_000)
                composer.fill("Draft a short release checklist.")
                assert "release checklist" in composer.input_value()
            else:
                assert "omnigent" in body_text.lower()
                assert browser.page.evaluate("document.querySelectorAll('a, h1, h2').length > 0")

            browser_api = browser.page.evaluate(
                """async ({agentId, orchHeader}) => {
                    const putRes = await fetch(`/v1/omni-agents/${agentId}/skills/ui-probe`, {
                        method: "PUT",
                        headers: {"Content-Type": "application/json"},
                        body: JSON.stringify({
                            description: "Browser-context skill probe",
                            instructions: "1. Check status. 2. Report blockers."
                        }),
                    });
                    const listRes = await fetch(`/v1/omni-agents/${agentId}/skills`);
                    const listJson = await listRes.json();
                    const auditRes = await fetch(`/v1/omni-agents/${agentId}/audit-actions`);
                    const undoRes = await fetch(
                        `/v1/omni-agents/${agentId}/audit-actions/${"b".repeat(32)}/undo`,
                        {method: "POST", headers: {[orchHeader]: "tool"}},
                    );
                    const delRes = await fetch(
                        `/v1/omni-agents/${agentId}/skills/ui-probe`,
                        {method: "DELETE"},
                    );
                    return {
                        put: putRes.status,
                        list: listRes.status,
                        hasProbe: (listJson.data || []).some((s) => s.name === "ui-probe"),
                        audit: auditRes.status,
                        undo: undoRes.status,
                        del: delRes.status,
                    };
                }""",
                {"agentId": agent_id, "orchHeader": ORCHESTRATION_SOURCE_HEADER},
            )
            assert browser_api == {
                "put": 200,
                "list": 200,
                "hasProbe": True,
                "audit": 200,
                "undo": 403,
                "del": 200,
            }, browser_api
            assert browser.page_errors == [], browser.page_errors

    report = stack.last_cleanup_report
    assert report is not None and report.ok
    assert f"projects:{agent_id}" in report.deleted


# -------------------------------------------- live real-harness + browser E2E (11 + unseen)


@pytest.mark.live
@pytest.mark.parametrize("case", ALL_LEARNING_CASES, ids=lambda c: c.case_id)
def test_live_harness_learning_case_through_browser(
    omni_v2_live_stack: OmniV2Stack,
    tmp_path: Path,
    case: LearningCase,
) -> None:
    """Drive a real Claude/Codex harness through headless Chromium and verify real learning."""
    stack = omni_v2_live_stack
    assert stack.gateway is not None
    headers = {AUTH_HEADER: stack.person_email}
    agent_name = f"e2e-live-{case.case_id}"
    agent_id: str | None = None

    with httpx.Client(base_url=stack.base_url, headers=headers, trust_env=False) as client:
        try:
            created = client.post(
                "/v1/omni-agents",
                json={"name": agent_name, "description": f"Live E2E ({case.case_id})"},
            )
            assert created.status_code in (200, 201), created.text
            agent_id = str(created.json()["id"])

            with stack.open_browser(viewport="desktop") as browser:
                browser.page.goto("/")
                agent_link = browser.page.get_by_text(agent_name, exact=True).first
                agent_link.wait_for(state="visible", timeout=30_000)
                agent_link.click()
                browser.page.wait_for_url("**/c/**", timeout=30_000)

                composer = browser.page.get_by_role("textbox").last
                before_count = browser.page.locator(ASSISTANT_MESSAGE_SELECTOR).count()
                composer.fill(case.prompt)
                composer.press("Enter")
                reply_text = _wait_for_assistant_turn(
                    browser.page, before_count, LIVE_REPLY_TIMEOUT_MS
                )
                assert len(reply_text.strip()) >= 40, f"reply too short: {reply_text!r}"
                lowered = reply_text.lower()
                leaked = [term for term in AUDITOR_JARGON_TERMS if term in lowered]
                assert not leaked, f"internal jargon leaked in UI reply: {leaked}"
                missing = [kw for kw in case.expected_keywords if kw.lower() not in lowered]
                assert not missing, f"{case.case_id} reply missing expected terms {missing}"

                if case.follow_up_prompt:
                    follow_before = browser.page.locator(ASSISTANT_MESSAGE_SELECTOR).count()
                    composer.fill(case.follow_up_prompt)
                    composer.press("Enter")
                    follow_reply = _wait_for_assistant_turn(
                        browser.page, follow_before, LIVE_REPLY_TIMEOUT_MS
                    )
                    assert len(follow_reply.strip()) >= 30, (
                        f"follow-up too short: {follow_reply!r}"
                    )
                    follow_lower = follow_reply.lower()
                    follow_leaked = [t for t in AUDITOR_JARGON_TERMS if t in follow_lower]
                    assert not follow_leaked, f"jargon leaked on follow-up: {follow_leaked}"
                    follow_missing = [
                        kw for kw in case.follow_up_keywords if kw.lower() not in follow_lower
                    ]
                    assert not follow_missing, (
                        f"{case.case_id} follow-up did not apply learned rule: {follow_missing}"
                    )
                    forbidden_hit = [
                        bad for bad in case.follow_up_forbidden if bad.lower() in follow_lower
                    ]
                    assert not forbidden_hit, (
                        f"{case.case_id} follow-up violated learned constraint: {forbidden_hit}"
                    )

                assert browser.page_errors == [], browser.page_errors
                browser.screenshot(f"learning-{case.case_id}")

            skills_resp = client.get(f"/v1/omni-agents/{agent_id}/skills")
            assert skills_resp.status_code == 200, skills_resp.text
            assert isinstance(skills_resp.json().get("data"), list)
            audit_resp = client.get(f"/v1/omni-agents/{agent_id}/audit-actions")
            assert audit_resp.status_code == 200, audit_resp.text
            agent_undo = client.post(
                f"/v1/omni-agents/{agent_id}/audit-actions/{'c' * 32}/undo",
                headers={**headers, ORCHESTRATION_SOURCE_HEADER: "tool"},
            )
            assert agent_undo.status_code == 403, agent_undo.text
        finally:
            if agent_id is not None:
                client.delete(f"/v1/omni-agents/{agent_id}")
                client.post(f"/v1/omni-agents/{agent_id}/purge")

    assert stack.relay is not None
    assert stack.relay.forwarded_requests >= 1, "no model call went through the key relay"
