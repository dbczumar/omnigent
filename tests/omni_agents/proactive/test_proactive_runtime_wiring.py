"""Server wiring for the proactive tools: the discoveries route, the Goal and launcher seams,
live-watch rehydration on startup, the skill, and the app lifespan."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.omni_agents.proactive.category_discovery import (
    READ_ONLY_TOOL_ALLOWLIST,
    InvestigationLaunch,
)
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager
from omnigent.omni_agents.proactive.models import (
    CategoryDiscoveryState,
    LiveWatchKind,
    LiveWatchRecord,
    LiveWatchState,
)
from omnigent.omni_agents.proactive.server_wiring import (
    mount_proactive,
    rehydrate_proactive_watches,
    stop_proactive_watches,
)
from omnigent.omni_agents.proactive.skill import PROACTIVE_WORK_SKILL_TEXT
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.spec.skill_sources import framework_skills
from omnigent.spec.types import AgentSpec, ToolGroupsConfig

AGENT = "agent-1"
BASE = f"/v1/omni-agents/{AGENT}/proactive"


class _Launcher:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def launch_read_only_investigation(self, **kwargs: Any) -> InvestigationLaunch:
        self.calls.append(kwargs)
        return InvestigationLaunch(task_id=f"inv-{len(self.calls)}", read_only_enforced=True)


class _Adopter:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def create_goal_for_category(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return "goal-1"


def _category(name: str = "Payment retries") -> dict[str, Any]:
    return {
        "category_name": name,
        "source": "jira",
        "evidence_refs": ["T-1", "T-2"],
        "recurrence_count": 3,
    }


def _app(db_path: str, **kwargs: Any) -> FastAPI:
    app = FastAPI()
    mount_proactive(app, storage_location=db_path, **kwargs)
    return app


def _now() -> int:
    return int(time.time())


def _watch_record(watch_id: str, *, created_at: int, ttl_seconds: int = 3600) -> LiveWatchRecord:
    return LiveWatchRecord(
        id=watch_id,
        agent_id=AGENT,
        kind=LiveWatchKind.INCIDENT,
        target_ref=f"incident:{watch_id}",
        source="pagerduty",
        title=f"Watch {watch_id}",
        check_interval_seconds=120,
        ttl_seconds=ttl_seconds,
        created_at=created_at,
    )


# The discoveries route and the Goal and launcher seams.


def test_discoveries_route_fails_closed_without_a_launcher(tmp_path: Path) -> None:
    db = f"sqlite:///{tmp_path / 'p.db'}"
    client = TestClient(_app(db))

    response = client.post(f"{BASE}/discoveries", json=_category())

    assert response.status_code == 503
    assert "no read-only investigation launcher" in response.json()["detail"]
    assert ProactiveStore(db).list_category_discoveries(agent_id=AGENT) == []


def test_discoveries_route_starts_a_read_only_look_and_asks_once(tmp_path: Path) -> None:
    launcher = _Launcher()
    client = TestClient(_app(f"sqlite:///{tmp_path / 'p.db'}", investigation_launcher=launcher))

    first = client.post(f"{BASE}/discoveries", json=_category())
    second = client.post(f"{BASE}/discoveries", json=_category())

    assert first.status_code == 200
    assert first.json()["investigation_started"] is True
    assert first.json()["discovery"]["state"] == CategoryDiscoveryState.PROPOSED.value
    assert second.json()["suppressed_reason"] == "already_proposed"
    (call,) = launcher.calls
    assert call["read_only"] is True
    assert call["allowed_tools"] == READ_ONLY_TOOL_ALLOWLIST
    assert call["evidence_refs"] == ("T-1", "T-2")


def test_an_active_goal_covering_the_category_suppresses_the_ask(tmp_path: Path) -> None:
    launcher = _Launcher()
    app = _app(
        f"sqlite:///{tmp_path / 'p.db'}",
        investigation_launcher=launcher,
        active_goal_titles=lambda agent_id: ["Payment Retries"] if agent_id == AGENT else [],
    )

    response = TestClient(app).post(f"{BASE}/discoveries", json=_category("payment retries"))

    assert response.json()["suppressed_reason"] == "already_active_goal"
    assert launcher.calls == []


def test_a_discovery_body_that_breaks_the_schema_is_422(tmp_path: Path) -> None:
    client = TestClient(_app(f"sqlite:///{tmp_path / 'p.db'}", investigation_launcher=_Launcher()))

    assert client.post(f"{BASE}/discoveries", json={"category_name": ""}).status_code == 422
    assert client.post(f"{BASE}/discoveries", json={**_category(), "extra": 1}).status_code == 422


def test_adopting_a_category_needs_a_wired_goal_adopter(tmp_path: Path) -> None:
    client = TestClient(_app(f"sqlite:///{tmp_path / 'p.db'}", investigation_launcher=_Launcher()))
    discovery_id = client.post(f"{BASE}/discoveries", json=_category()).json()["discovery"]["id"]

    refused = client.post(f"{BASE}/discoveries/{discovery_id}/resolve", json={"decision": "adopt"})

    assert refused.status_code == 422
    assert "goal adopter" in refused.json()["detail"]


def test_adopting_a_category_creates_a_goal_through_the_wired_adopter(tmp_path: Path) -> None:
    adopter = _Adopter()
    client = TestClient(
        _app(
            f"sqlite:///{tmp_path / 'p.db'}",
            investigation_launcher=_Launcher(),
            goal_adopter=adopter,
        )
    )
    discovery_id = client.post(f"{BASE}/discoveries", json=_category()).json()["discovery"]["id"]

    adopted = client.post(
        f"{BASE}/discoveries/{discovery_id}/resolve",
        json={"decision": "adopt", "goal_title": "Payment retries"},
    )

    assert adopted.status_code == 200
    assert adopted.json()["discovery"]["state"] == CategoryDiscoveryState.ADOPTED.value
    assert adopted.json()["discovery"]["adopted_goal_id"] == "goal-1"
    (call,) = adopter.calls
    assert call["idempotency_key"] == discovery_id
    assert call["title"] == "Payment retries"


def test_mount_passes_the_launcher_through_to_the_engine(tmp_path: Path) -> None:
    without = _app(f"sqlite:///{tmp_path / 'a.db'}")
    with_launcher = _app(f"sqlite:///{tmp_path / 'b.db'}", investigation_launcher=_Launcher())

    assert without.state.omni_proactive_discovery_engine.has_investigation_launcher is False
    assert with_launcher.state.omni_proactive_discovery_engine.has_investigation_launcher is True


# Rehydration and shutdown of live watches.


@pytest.mark.asyncio
async def test_rehydrate_rearms_active_watches_and_expires_stale_ones(tmp_path: Path) -> None:
    db = f"sqlite:///{tmp_path / 'p.db'}"
    seeded = ProactiveStore(db)
    fresh = _watch_record("fresh", created_at=_now())
    stale = _watch_record("stale", created_at=_now() - 7200, ttl_seconds=3600)
    seeded.create_live_watch(fresh)
    seeded.create_live_watch(stale)
    app = _app(db)
    manager: LiveWatchManager = app.state.omni_proactive_watch_manager

    rearmed = rehydrate_proactive_watches(app)

    assert rearmed == 1
    assert manager.armed_watch_ids == {"fresh"}
    watch_stale = seeded.get_live_watch("stale")
    assert watch_stale is not None and watch_stale.state is LiveWatchState.EXPIRED
    stop_proactive_watches(app)
    assert manager.armed_watch_ids == frozenset()
    watch_fresh = seeded.get_live_watch("fresh")
    assert watch_fresh is not None and watch_fresh.state is LiveWatchState.ACTIVE


def test_rehydrate_and_stop_are_no_ops_on_an_app_without_proactive(tmp_path: Path) -> None:
    app = FastAPI()

    assert rehydrate_proactive_watches(app) == 0
    stop_proactive_watches(app)


def test_rehydrate_failure_is_logged_and_does_not_stop_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(f"sqlite:///{tmp_path / 'p.db'}")

    def _broken(agent_id: str | None = None) -> int:
        raise RuntimeError("watch store unavailable")

    monkeypatch.setattr(
        app.state.omni_proactive_watch_manager, "rehydrate_active_watches", _broken
    )

    assert rehydrate_proactive_watches(app) == 0


# The framework skill.


def test_the_proactive_skill_loads_as_a_framework_skill_for_agents_with_the_group() -> None:
    spec = AgentSpec(spec_version=1, tool_groups=ToolGroupsConfig(proactive=True))
    skills = {s.name: s for s in framework_skills(spec)}

    skill = skills["omni-proactive-work"]
    assert skill.content.strip() == PROACTIVE_WORK_SKILL_TEXT.strip()
    assert skill.user_invocable is False


def test_the_proactive_skill_is_dropped_when_the_group_is_off() -> None:
    spec = AgentSpec(spec_version=1, tool_groups=ToolGroupsConfig(proactive=False))

    assert "omni-proactive-work" not in {s.name for s in framework_skills(spec)}
