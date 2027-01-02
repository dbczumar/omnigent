"""Pillar 3 authentic real-server + real-browser E2E suite.

Uses T-6's self-serve E2E runner (``OmniV2Stack`` + real headless Playwright Chromium)
to verify:
1. Goals CRUD & trajectory updates (agent goals + personal goals, pause pauses linked
   scheduled automations, delete preserves linked tasks with ``goal_id=None``).
2. 2-primitive specialization (specialist Omni Agent appears immediately in
   ``GET /v1/omni-agents`` sidebar feed, zero hidden persistent internal roles,
   ephemeral single-task workers stay out of the sidebar).
3. Dig-in-first mission sizing without copying the user's raw ask or spawning a lone
   restating child sub-task, plus compact active-goals startup context & ``GoalToolSet``.
4. Typed ``inline <-> task <-> project`` transitions (including asking once before
   folding an active Project back into a Task).
5. Fail-safe automatic cleanup of throwaway Omni Agents and Goals even on failure.
6. ``@pytest.mark.live`` real-harness + browser test using ``omni_v2_live_stack``.
"""

from __future__ import annotations

import os
import secrets
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import expect
from sqlalchemy import select
from sqlalchemy.orm import Session

from omnigent.db import enum_codecs
from omnigent.db.db_models import SqlProjectTicket, SqlScheduledTask, current_workspace_id
from omnigent.db.utils import get_or_create_engine, now_epoch
from omnigent.omni_agents.goal_context import render_active_goals_context
from omnigent.omni_agents.goal_tools import GoalToolSet
from omnigent.omni_agents.goals import GoalStore
from omnigent.omni_agents.mission_sizing import (
    MissionFormFactor,
    MissionProbeEvidence,
    ProposedSubtask,
    SizingOutcome,
    assess_mission_sizing,
    validate_distinct_subtasks,
    validate_task_title_not_copying_ask,
)
from omnigent.omni_agents.specialists import (
    ExecutionPrimitive,
    HiddenInternalRoleError,
    validate_execution_primitive,
)
from omnigent.omni_agents.transitions import (
    ArtifactKind,
    ConfirmationRequiredError,
    DeliverableItem,
    FormFactorTransitionService,
    InMemoryTransitionStore,
    RestatingSubtaskError,
    SubtaskStepMetadata,
    SubtaskStepRole,
    TaskSourceAttribution,
    TaskSourceKind,
    TransitionKind,
    curate_deliverables,
    validate_subtask_structure,
)
from tests.e2e.omni_v2._browser import DESKTOP_VIEWPORT, PHONE_VIEWPORT
from tests.e2e.omni_v2._stack import HARNESS_AGENT_NAMES, REPO_ROOT, OmniV2Stack

PHONE_TAP_TARGET_SELECTOR = "button, [role='button']"
ASSISTANT_MESSAGE_SELECTOR = '[data-role="assistant"]'
LIVE_REPLY_TIMEOUT_MS = 300_000
UI_TIMEOUT_MS = 15_000
_FORBIDDEN_INTERNAL_ROLES = frozenset({"pm", "reviewer", "researcher", "coder", "manager"})


def _require_web_ui_bundle() -> None:
    """Skip real-SPA DOM tests only when no built web bundle exists on disk."""
    dist_override = os.environ.get("OMNIGENT_WEB_UI_DIST")
    dist_dir = (
        Path(dist_override)
        if dist_override
        else REPO_ROOT / "omnigent" / "server" / "static" / "web-ui"
    )
    if not (dist_dir / "index.html").is_file():
        pytest.skip(
            "Built web SPA not found at omnigent/server/static/web-ui/index.html; "
            "build web/ or run without OMNIGENT_SKIP_WEB_UI=true."
        )


@dataclass
class Pillar3Cleanup:
    """Track and delete throwaway Pillar 3 resources on exit, even after a failure."""

    stack: OmniV2Stack
    goal_ids: list[str] = field(default_factory=list)
    omni_agent_ids: list[str] = field(default_factory=list)

    @property
    def run_prefix(self) -> str:
        assert self.stack.registry is not None
        return self.stack.registry.run_prefix

    def track_goal(self, goal_id: str) -> None:
        if goal_id not in self.goal_ids:
            self.goal_ids.append(goal_id)

    def track_omni_agent(self, agent_id: str) -> None:
        if agent_id not in self.omni_agent_ids:
            self.omni_agent_ids.append(agent_id)

    def __enter__(self) -> Pillar3Cleanup:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        headers = self.stack.identity_headers(self.stack.person_email)
        with httpx.Client(
            base_url=self.stack.base_url,
            headers=headers,
            timeout=15.0,
            trust_env=False,
        ) as client:
            for goal_id in list(self.goal_ids):
                resp = client.delete(f"/v1/goals/{goal_id}")
                if resp.status_code in (200, 202, 204, 404):
                    self.goal_ids.remove(goal_id)
            for agent_id in list(self.omni_agent_ids):
                client.delete(f"/v1/omni-agents/{agent_id}")
                purge = client.post(f"/v1/omni-agents/{agent_id}/purge")
                if purge.status_code in (200, 202, 204, 404):
                    self.omni_agent_ids.remove(agent_id)

            # Sweep any prefix-matched goals or omni agents that were not tracked explicitly.
            goals_resp = client.get("/v1/goals")
            if goals_resp.status_code == 200:
                for item in goals_resp.json().get("data", []):
                    title = str(item.get("title") or "")
                    if title.startswith(self.run_prefix):
                        client.delete(f"/v1/goals/{item['id']}")

            agents_resp = client.get("/v1/omni-agents")
            if agents_resp.status_code == 200:
                for item in agents_resp.json().get("data", []):
                    name = str(item.get("name") or "")
                    if name.startswith(self.run_prefix):
                        agent_id = str(item["id"])
                        client.delete(f"/v1/omni-agents/{agent_id}")
                        client.post(f"/v1/omni-agents/{agent_id}/purge")


def _insert_linked_automation_and_ticket(
    database_uri: str,
    *,
    owner_user_id: str,
    project_id: str,
    goal_id: str,
    run_prefix: str,
) -> tuple[str, str]:
    """Insert a real active scheduled_task and project_ticket linked to *goal_id*."""
    task_id = uuid.uuid4().hex
    ticket_id = uuid.uuid4().hex
    now = now_epoch()
    engine = get_or_create_engine(database_uri)
    with Session(engine) as session:
        session.add(
            SqlScheduledTask(
                workspace_id=current_workspace_id(),
                id=task_id,
                name=f"{run_prefix}-linked-automation",
                prompt="Check release health",
                rrule="FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
                user_id=owner_user_id,
                agent_id=project_id,
                timezone="UTC",
                state=enum_codecs.encode_scheduled_task_state("active"),
                created_at=now,
                updated_at=now,
                goal_id=goal_id,
            )
        )
        session.add(
            SqlProjectTicket(
                workspace_id=current_workspace_id(),
                id=ticket_id,
                project_id=project_id,
                number=9901,
                title=f"{run_prefix}-linked-ticket",
                description="Linked task that must survive goal deletion",
                stage_id="backlog",
                labels="[]",
                related_ids=None,
                latest_update="",
                comment_count=0,
                next_event_position=1,
                goal_id=goal_id,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    return task_id, ticket_id


# ------------------------------------------------------------ 1. Goals CRUD & trajectory


@pytest.mark.parametrize(
    ("viewport", "expected_width"),
    [("desktop", DESKTOP_VIEWPORT["width"]), ("phone", PHONE_VIEWPORT["width"])],
)
def test_goals_crud_trajectory_pause_and_delete_in_real_browser(
    tmp_path: Path,
    viewport: str,
    expected_width: int,
    _web_ui_ready: None,
) -> None:
    """Real server + real Chromium UI: Goals CRUD, edit, pause, and unlink-on-delete in DOM."""
    _require_web_ui_bundle()
    with OmniV2Stack(tmp_path / "stack") as stack:
        with Pillar3Cleanup(stack) as cleanup:
            prefix = cleanup.run_prefix
            agent_name = f"{prefix}-release-specialist"
            agent_goal_title = f"{prefix}-Zero-flaky-releases"
            personal_goal_title = f"{prefix}-Personal-weekly-digest"
            updated_criteria = "Flake rate reduced to 0.8%; hold steady for two cycles."

            # Seed one throwaway specialist Omni Agent so the Goal Owner dropdown offers it.
            with httpx.Client(
                base_url=stack.base_url,
                headers=stack.identity_headers(stack.person_email),
                trust_env=False,
            ) as client:
                agent_resp = client.post(
                    "/v1/omni-agents",
                    json={
                        "name": agent_name,
                        "description": "Tracks weekly release reliability",
                        "instructions": "Keep release pipelines green and concise.",
                    },
                )
                assert agent_resp.status_code in (200, 201), agent_resp.text
                agent_id = agent_resp.json()["id"]
                cleanup.track_omni_agent(agent_id)

            with stack.open_browser(viewport=viewport) as browser:  # type: ignore[arg-type]
                page = browser.page
                resp = page.goto("/inbox")
                assert resp is not None and resp.status == 200
                page.wait_for_load_state("networkidle")
                assert page.evaluate("window.innerWidth") == expected_width

                # Switch to the Goals tab via real UI click.
                goals_tab = page.get_by_test_id("global-subtab-goals")
                expect(goals_tab).to_be_visible(timeout=UI_TIMEOUT_MS)
                goals_tab.click()

                # 1. Create an agent-scoped Goal through the real GoalFormDialog UI.
                new_goal_btn = page.get_by_role("button", name="+ New goal")
                expect(new_goal_btn).to_be_visible(timeout=UI_TIMEOUT_MS)
                new_goal_btn.click()

                dialog = page.get_by_role("dialog")
                expect(dialog).to_be_visible(timeout=UI_TIMEOUT_MS)
                dialog.get_by_label("Title").fill(agent_goal_title)
                dialog.get_by_label("Success criteria").fill(
                    "Keep nightly release checks under 1% flake rate."
                )
                dialog.get_by_label("Priority").select_option("high")
                dialog.get_by_label("Owner").select_option(label=agent_name)
                dialog.get_by_role("button", name="Create goal").click()
                expect(dialog).to_be_hidden(timeout=UI_TIMEOUT_MS)

                # Assert the created agent Goal renders in the DOM.
                expect(page.get_by_text(agent_goal_title)).to_be_visible(timeout=UI_TIMEOUT_MS)

                # 2. Create a Personal Goal through the real GoalFormDialog UI.
                new_goal_btn.click()
                expect(dialog).to_be_visible(timeout=UI_TIMEOUT_MS)
                dialog.get_by_label("Title").fill(personal_goal_title)
                dialog.get_by_label("Success criteria").fill(
                    "Keep weekly engineering notes crisp."
                )
                dialog.get_by_label("Owner").select_option(label="Personal")
                dialog.get_by_role("button", name="Create goal").click()
                expect(dialog).to_be_hidden(timeout=UI_TIMEOUT_MS)
                expect(page.get_by_text(personal_goal_title)).to_be_visible(timeout=UI_TIMEOUT_MS)

                # Look up the created agent goal's ID so we can link a real automation & ticket.
                with httpx.Client(
                    base_url=stack.base_url,
                    headers=stack.identity_headers(stack.person_email),
                    trust_env=False,
                ) as client:
                    goals_data = client.get(f"/v1/omni-agents/{agent_id}/goals").json()["data"]
                matching = [g for g in goals_data if g["title"] == agent_goal_title]
                assert len(matching) == 1
                agent_goal_id = matching[0]["id"]
                cleanup.track_goal(agent_goal_id)

                assert stack.runner is not None
                db_uri = stack.runner.database_uri
                sched_id, ticket_id = _insert_linked_automation_and_ticket(
                    db_uri,
                    owner_user_id=stack.person_email,
                    project_id=agent_id,
                    goal_id=agent_goal_id,
                    run_prefix=prefix,
                )

                # 3. Edit the Goal through the row action menu + GoalFormDialog UI.
                page.get_by_role("button", name=f"Actions for {agent_goal_title}").click()
                page.get_by_role("menuitem", name="Edit").click()
                expect(dialog).to_be_visible(timeout=UI_TIMEOUT_MS)
                dialog.get_by_label("Success criteria").fill(updated_criteria)
                dialog.get_by_role("button", name="Save changes").click()
                expect(dialog).to_be_hidden(timeout=UI_TIMEOUT_MS)
                expect(page.get_by_text(updated_criteria)).to_be_visible(timeout=UI_TIMEOUT_MS)

                # 4. Pause the Goal via row actions -> UI shows Paused & DB pauses automation.
                page.get_by_role("button", name=f"Actions for {agent_goal_title}").click()
                page.get_by_role("menuitem", name="Pause").click()
                expect(page.get_by_text(agent_goal_title)).to_be_hidden(timeout=UI_TIMEOUT_MS)

                page.get_by_role("button", name="Paused", exact=True).click()
                expect(page.get_by_text(agent_goal_title)).to_be_visible(timeout=UI_TIMEOUT_MS)

                engine = get_or_create_engine(db_uri)
                ws_id = current_workspace_id()
                with Session(engine) as session:
                    sched_row = session.get(SqlScheduledTask, (ws_id, sched_id))
                    assert sched_row is not None
                    assert enum_codecs.decode_scheduled_task_state(sched_row.state) == "paused"

                # 5. Delete the Goal via row actions -> removed from DOM, tasks survive.
                page.get_by_role("button", name=f"Actions for {agent_goal_title}").click()
                page.get_by_role("menuitem", name="Delete").click()
                expect(page.get_by_text(agent_goal_title)).to_be_hidden(timeout=UI_TIMEOUT_MS)
                cleanup.goal_ids.remove(agent_goal_id)

                with Session(engine) as session:
                    tk_row = session.execute(
                        select(SqlProjectTicket.id, SqlProjectTicket.goal_id).where(
                            SqlProjectTicket.workspace_id == ws_id,
                            SqlProjectTicket.project_id == agent_id,
                            SqlProjectTicket.id == ticket_id,
                        )
                    ).one_or_none()
                    st_row = session.execute(
                        select(SqlScheduledTask.id, SqlScheduledTask.goal_id).where(
                            SqlScheduledTask.workspace_id == ws_id,
                            SqlScheduledTask.id == sched_id,
                        )
                    ).one_or_none()
                    assert tk_row == (ticket_id, None)
                    assert st_row == (sched_id, None)

                assert browser.page_errors == [], browser.page_errors

        # Verify throwaway cleanup left zero prefix-matched goals or omni agents.
        with httpx.Client(
            base_url=stack.base_url,
            headers=stack.identity_headers(stack.person_email),
            trust_env=False,
        ) as client:
            remaining_goals = [
                g
                for g in client.get("/v1/goals").json()["data"]
                if str(g.get("title") or "").startswith(prefix)
            ]
            remaining_agents = [
                a
                for a in client.get("/v1/omni-agents").json()["data"]
                if str(a.get("name") or "").startswith(prefix)
            ]
            assert remaining_goals == []
            assert remaining_agents == []


# ------------------------------------------- 2. Two-primitive specialization & sidebar


def test_two_primitive_specialization_and_zero_hidden_internal_roles(
    tmp_path: Path,
    _web_ui_ready: None,
) -> None:
    """Specialist Omni Agents render in the sidebar DOM; ephemeral workers/hidden roles do not."""
    _require_web_ui_bundle()
    # Primitive guard enforces the 2-primitive invariant (zero hidden persistent internal roles).
    with pytest.raises(HiddenInternalRoleError):
        validate_execution_primitive(persistent=True, sidebar_visible=False)
    assert (
        validate_execution_primitive(persistent=True, sidebar_visible=True)
        == ExecutionPrimitive.SPECIALIST_AGENT
    )
    assert (
        validate_execution_primitive(persistent=False, sidebar_visible=False)
        == ExecutionPrimitive.EPHEMERAL_WORKER
    )

    with OmniV2Stack(tmp_path / "stack") as stack:
        with Pillar3Cleanup(stack) as cleanup:
            prefix = cleanup.run_prefix
            specialist_name = f"{prefix}-security-specialist"
            with httpx.Client(
                base_url=stack.base_url,
                headers=stack.identity_headers(stack.person_email),
                trust_env=False,
            ) as client:
                spec_resp = client.post(
                    "/v1/omni-agents",
                    json={
                        "name": specialist_name,
                        "description": "Audits auth and dependency security.",
                        "instructions": "Review PRs for credential leaks and injection bugs.",
                    },
                )
                assert spec_resp.status_code in (200, 201), spec_resp.text
                specialist_id = spec_resp.json()["id"]
                cleanup.track_omni_agent(specialist_id)

            # Create an ephemeral single-task worker session.
            ephemeral_session_id = stack.create_session(
                HARNESS_AGENT_NAMES["claude"], title_suffix="ephemeral-worker"
            )

            # GoalToolSet + compact startup context against the live server's SQLite DB.
            assert stack.runner is not None
            store = GoalStore(stack.runner.database_uri)
            tools = GoalToolSet(store)
            tool_goal_title = f"{prefix}-Zero-secret-leaks"
            created = tools.call(
                "sys_goal_create",
                {
                    "title": tool_goal_title,
                    "description": "Catch leaked tokens before merge.",
                    "agent_id": specialist_id,
                },
                caller_user_id=stack.person_email,
                current_agent_id=specialist_id,
                can_manage_agent=True,
            )
            created_id = created["goal"]["id"]
            cleanup.track_goal(created_id)
            tools.call(
                "sys_goal_update",
                {
                    "goal_id": created_id,
                    "description": (
                        "Catch leaked tokens before merge; add automated allowlist audit."
                    ),
                    "priority": "high",
                },
                caller_user_id=stack.person_email,
                current_agent_id=specialist_id,
                can_manage_agent=True,
            )
            startup_block = render_active_goals_context(store.list_agent_goals(specialist_id))
            assert tool_goal_title in startup_block
            assert "high" in startup_block.lower()

            with stack.open_browser(viewport="desktop") as browser:
                page = browser.page
                resp = page.goto("/")
                assert resp is not None and resp.status == 200
                page.wait_for_load_state("networkidle")

                # Assert the specialist Omni Agent renders in the Agents sidebar DOM.
                sidebar = page.get_by_test_id("sidebar-agents-section")
                expect(sidebar).to_be_visible(timeout=UI_TIMEOUT_MS)
                specialist_row = page.get_by_test_id(f"sidebar-agent-{specialist_id}")
                expect(specialist_row).to_be_visible(timeout=UI_TIMEOUT_MS)
                expect(specialist_row).to_contain_text(specialist_name)

                # Ephemeral single-task worker is NOT in the persistent Agents sidebar DOM,
                # and zero forbidden internal role names appear in the sidebar DOM.
                sidebar_text = sidebar.inner_text().lower()
                assert ephemeral_session_id.lower() not in sidebar_text
                assert "ephemeral-worker" not in sidebar_text
                rendered_agent_names = {
                    sidebar.locator("button").nth(i).inner_text().strip().lower()
                    for i in range(sidebar.locator("button").count())
                }
                assert rendered_agent_names.isdisjoint(_FORBIDDEN_INTERNAL_ROLES)

                # Navigate to /inbox -> Goals tab and assert the tool-created Goal renders in DOM.
                page.goto("/inbox")
                page.get_by_test_id("global-subtab-goals").click()
                expect(page.get_by_text(tool_goal_title)).to_be_visible(timeout=UI_TIMEOUT_MS)
                assert browser.page_errors == [], browser.page_errors


# ----------------------------------------- 3. Dig-in-first sizing & no restating subtasks


def test_dig_in_first_mission_sizing_and_no_restating_subtasks() -> None:
    """Mission sizing investigates first, picks the right form factor, and rejects restatements."""
    vague_ask = "Can you please help me look into why our release build keeps failing randomly?"

    # Refuses to size a vague/long mission without read-only investigation.
    with pytest.raises(ValueError, match="Investigate"):
        assess_mission_sizing(
            vague_ask,
            proposed_title="Fix flaky release build",
            evidence=MissionProbeEvidence(
                investigated=False,
                sources_checked=(),
                workstream_count=1,
                estimated_steps=3,
                ongoing_horizon=False,
            ),
        )

    # Rejects copying the user's raw ask verbatim as a task title.
    with pytest.raises(ValueError):
        validate_task_title_not_copying_ask(vague_ask, vague_ask)

    # Bounded small work -> INLINE.
    inline_decision = assess_mission_sizing(
        "Check the current Python version",
        proposed_title="Check Python version",
        evidence=MissionProbeEvidence(
            investigated=True,
            sources_checked=("pyproject.toml",),
            workstream_count=1,
            estimated_steps=1,
            ongoing_horizon=False,
        ),
    )
    assert inline_decision.outcome == SizingOutcome.SIZED
    assert inline_decision.form_factor == MissionFormFactor.INLINE

    # Multi-step single-owner work with genuinely distinct subtasks -> BACKGROUND_TASK.
    task_decision = assess_mission_sizing(
        vague_ask,
        proposed_title="Stabilize flaky release build",
        evidence=MissionProbeEvidence(
            investigated=True,
            sources_checked=("ci/logs", "tests/release"),
            workstream_count=1,
            estimated_steps=4,
            ongoing_horizon=False,
        ),
        subtasks=(
            ProposedSubtask(
                title="Capture failure logs from last 5 release runs",
                scope="ci/logs",
            ),
            ProposedSubtask(
                title="Fix race condition in artifact upload step",
                scope="ci/upload",
            ),
        ),
    )
    assert task_decision.outcome == SizingOutcome.SIZED
    assert task_decision.form_factor == MissionFormFactor.BACKGROUND_TASK

    # Ongoing / multi-workstream horizon -> LONG_RUNNING_PROJECT.
    project_decision = assess_mission_sizing(
        "Run continuous release reliability improvements across CI, packaging, and smoke tests",
        proposed_title="Release reliability program",
        evidence=MissionProbeEvidence(
            investigated=True,
            sources_checked=("ci", "packaging", "tests/e2e"),
            workstream_count=3,
            estimated_steps=10,
            ongoing_horizon=True,
        ),
    )
    assert project_decision.outcome == SizingOutcome.SIZED
    assert project_decision.form_factor == MissionFormFactor.LONG_RUNNING_PROJECT

    # Rejects a lone child sub-task that restates the parent task title.
    with pytest.raises(ValueError):
        validate_distinct_subtasks(
            "Stabilize flaky release build",
            (
                ProposedSubtask(
                    title="Stabilize the flaky release build",
                    scope="ci",
                ),
            ),
        )
    with pytest.raises(RestatingSubtaskError):
        validate_subtask_structure(
            "task_release",
            "Stabilize flaky release build",
            "Stabilize the flaky release build",
            SubtaskStepMetadata(step_key="restate", role=SubtaskStepRole.RESTATES_PARENT),
        )


# -------------------------------------------- 4. Typed inline <-> task <-> project transitions


def test_typed_form_factor_transitions_inline_task_project(
    tmp_path: Path,
    _web_ui_ready: None,
) -> None:
    """All 4 typed transitions preserve goal_id & context; folding an active Project asks once."""
    with OmniV2Stack(tmp_path / "stack") as stack:
        with Pillar3Cleanup(stack) as cleanup:
            prefix = cleanup.run_prefix
            with httpx.Client(
                base_url=stack.base_url,
                headers=stack.identity_headers(stack.person_email),
                trust_env=False,
            ) as client:
                agent = client.post(
                    "/v1/omni-agents",
                    json={"name": f"{prefix}-transition-agent"},
                ).json()
                agent_id = agent["id"]
                cleanup.track_omni_agent(agent_id)

                goal = client.post(
                    f"/v1/omni-agents/{agent_id}/goals",
                    json={"title": f"{prefix}-Ship-clean-transitions"},
                ).json()
                goal_id = goal["id"]
                cleanup.track_goal(goal_id)

            origin_session_id = stack.create_session(
                HARNESS_AGENT_NAMES["claude"], title_suffix="transitions"
            )
            store = InMemoryTransitionStore()
            svc = FormFactorTransitionService(store)

            # 1. inline -> task (preserves goal_id + source attribution + priority/target_date)
            t_inline = svc.escalate_inline_to_task(
                agent_id,
                origin_session_id,
                "Audit webhook retry backoff",
                "Verify exponential backoff under 429 bursts.",
                goal_id=goal_id,
                source=TaskSourceAttribution(
                    TaskSourceKind.CHAT, None, "Triggered from chat", origin_session_id
                ),
                priority="high",
                target_date="2027-02-01",
                idempotency_key="retry-audit-1",
            )
            assert t_inline.kind == TransitionKind.INLINE_TO_TASK
            assert t_inline.goal_id == goal_id
            task_id = t_inline.target_id

            # Curated deliverables filter strictly on producer-tagged ArtifactKind.
            curated = curate_deliverables(
                [
                    DeliverableItem(
                        name="PR #42",
                        path_or_url="https://github.com/org/repo/pull/42",
                        kind="pr",
                        artifact_kind=ArtifactKind.DELIVERABLE,
                    ),
                    DeliverableItem(
                        name="scratch.tmp",
                        path_or_url="/tmp/scratch.tmp",
                        kind="file",
                        artifact_kind=ArtifactKind.SCRATCH,
                    ),
                ]
            )
            assert [d.name for d in curated] == ["PR #42"]

            # 2. task -> project (inherits goal_id)
            t_scale = svc.scale_up_task_to_project(
                task_id,
                project_name="Webhook reliability program",
                owner_user_id=stack.person_email,
                inherited_skills=("code-review",),
                inherited_memory_scope=agent_id,
            )
            assert t_scale.kind == TransitionKind.TASK_TO_PROJECT
            assert t_scale.goal_id == goal_id
            project_id = t_scale.target_id

            # 3. project -> task (active Project must ask once before folding)
            with pytest.raises(ConfirmationRequiredError):
                svc.fold_project_to_task(
                    project_id,
                    target_agent_id=agent_id,
                    confirmed_by_user=False,
                )

            t_fold = svc.fold_project_to_task(
                project_id,
                target_agent_id=agent_id,
                confirmed_by_user=True,
            )
            assert t_fold.kind == TransitionKind.PROJECT_TO_TASK
            assert t_fold.goal_id == goal_id
            folded_task_id = t_fold.target_id

            # 4. task -> inline
            t_back = svc.simplify_task_to_inline(
                folded_task_id,
                target_session_id=origin_session_id,
                summary="Resolved inline in chat.",
            )
            assert t_back.kind == TransitionKind.TASK_TO_INLINE
            assert t_back.target_id == origin_session_id


# -------------------------------------------- 5. Auto-cleanup on failure


def test_pillar3_auto_cleanup_sweeps_throwaway_agents_and_goals_on_failure(
    tmp_path: Path,
    _web_ui_ready: None,
) -> None:
    """Throwaway specialist Omni Agents and Goals are removed even when a test raises."""
    with OmniV2Stack(tmp_path / "stack") as stack:
        assert stack.registry is not None
        prefix = stack.registry.run_prefix
        with pytest.raises(RuntimeError, match="simulated failure"):
            with Pillar3Cleanup(stack):
                with httpx.Client(
                    base_url=stack.base_url,
                    headers=stack.identity_headers(stack.person_email),
                    trust_env=False,
                ) as client:
                    agent = client.post(
                        "/v1/omni-agents",
                        json={"name": f"{prefix}-doomed-specialist"},
                    ).json()
                    client.post(
                        f"/v1/omni-agents/{agent['id']}/goals",
                        json={"title": f"{prefix}-doomed-goal"},
                    )
                raise RuntimeError("simulated failure")

        with httpx.Client(
            base_url=stack.base_url,
            headers=stack.identity_headers(stack.person_email),
            trust_env=False,
        ) as client:
            leaked_goals = [
                g
                for g in client.get("/v1/goals").json()["data"]
                if str(g.get("title") or "").startswith(prefix)
            ]
            leaked_agents = [
                a
                for a in client.get("/v1/omni-agents").json()["data"]
                if str(a.get("name") or "").startswith(prefix)
            ]
            assert leaked_goals == []
            assert leaked_agents == []


# -------------------------------------------- 6. Live real-harness + browser E2E


@pytest.mark.live
def test_live_harness_pillar3_goals_and_specialist_flow(
    omni_v2_live_stack: OmniV2Stack,
    tmp_path: Path,
) -> None:
    """Real harness (Claude/Codex) + real Chromium + throwaway specialist & goal with cleanup."""
    stack = omni_v2_live_stack
    assert stack.gateway is not None
    with Pillar3Cleanup(stack) as cleanup:
        prefix = cleanup.run_prefix
        session_id = stack.create_session(
            HARNESS_AGENT_NAMES[stack.gateway.harness], title_suffix="pillar3-live"
        )
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        stack.attach_runner(session_id, workspace)
        done = f"pillar3-{secrets.token_hex(4)}-ok"
        with stack.open_browser(viewport="desktop") as browser:
            spec_resp = browser.page.request.post(
                "/v1/omni-agents",
                data={"name": f"{prefix}-live-specialist"},
            )
            assert spec_resp.status in (200, 201), spec_resp.text()
            agent_id = spec_resp.json()["id"]
            cleanup.track_omni_agent(agent_id)

            goal_resp = browser.page.request.post(
                f"/v1/omni-agents/{agent_id}/goals",
                data={"title": f"{prefix}-live-goal"},
            )
            assert goal_resp.status in (200, 201), goal_resp.text()
            cleanup.track_goal(goal_resp.json()["id"])

            browser.page.goto(f"/sessions/{session_id}")
            composer = browser.page.get_by_role("textbox").last
            composer.fill(f"Reply with exactly this token and nothing else: {done}")
            composer.press("Enter")
            reply = browser.page.locator(ASSISTANT_MESSAGE_SELECTOR).filter(has_text=done)
            reply.wait_for(state="visible", timeout=LIVE_REPLY_TIMEOUT_MS)
            assert browser.page_errors == [], browser.page_errors
