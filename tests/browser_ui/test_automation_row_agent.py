"""An automation's list row keeps its agent's name in view, even on a phone."""

from contextlib import contextmanager
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.browser_ui.chat.session_contract import chat_session_handle
from tests.browser_ui.conftest import BrowserContract

_LONG_NAME = "Weekly release notes and changelog reviewer for every repository"


def _task(task_id: str, agent: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    return {
        "id": task_id,
        "name": f"Automation {task_id}",
        "prompt": "Summarize what changed.",
        "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=30",
        "timezone": "UTC",
        "agent_id": "agent-claude",
        "owner_user_id": "local",
        "created_at": 1,
        "updated_at": 1,
        "session_mode": "new",
        "state": "active",
        "next_run_at": "2099-01-01T09:30:00Z",
        "omni_agent_id": agent["id"],
        "omni_agent": agent,
        **overrides,
    }


def _right(locator: Locator) -> float:
    box = locator.bounding_box()
    assert box is not None
    return box["x"] + box["width"]


@pytest.mark.parametrize("width", [1280, 390], ids=["desktop", "phone"])
def test_row_keeps_the_agent_name_in_view(
    page: Page, browser_contract: BrowserContract, width: int
) -> None:
    page.set_viewport_size({"width": width, "height": 844})
    with contextmanager(chat_session_handle)(page, browser_contract) as chat:
        contract = chat.contract
        contract.json(
            "/v1/info",
            {
                "single_user": True,
                "automations_enabled": True,
                "features": {"automations_v2": True},
            },
        )
        omni = {"id": "agent-omni", "name": "Omni", "builtin": "omni", "can_manage": True}
        created = {"id": "agent-long", "name": _LONG_NAME, "builtin": None, "can_manage": True}
        contract.json(
            "/v1/scheduled-tasks",
            {"scheduled_tasks": [_task("omni", omni), _task("long", created)]},
        )
        page.goto(f"{contract.base_url}/automations")
        page.get_by_role("button", name="Maybe later", exact=True).click()
        rows = page.get_by_test_id("scheduled-task-row")
        expect(rows).to_have_count(2)

        for row in rows.all():
            line = row.get_by_test_id("task-schedule-line")
            agent = row.get_by_test_id("task-agent")
            # Nothing spills out of the line, and the line itself hides nothing.
            assert _right(agent) <= _right(line) + 0.5
            assert _right(line) <= _right(row)
            assert line.evaluate("el => el.scrollWidth <= el.clientWidth")
            # The schedule still shows, ahead of the agent.
            text = row.get_by_test_id("task-schedule-text")
            box = text.bounding_box()
            assert box is not None and box["width"] > 80
            expect(text).to_contain_text("Weekdays at 9:30 AM")

        name = rows.filter(has_text="Automation omni").get_by_test_id("task-agent").locator("span")
        expect(name).to_have_text("Omni")
        assert name.evaluate("el => el.scrollWidth <= el.clientWidth")
        if width == 390:
            # The case under test: the schedule is what shortens on a phone.
            schedule = rows.filter(has_text="Automation omni").get_by_test_id("task-schedule-text")
            assert schedule.evaluate("el => el.scrollWidth > el.clientWidth")
