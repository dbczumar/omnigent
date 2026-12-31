"""New automation's Agent picker: a long list scrolls, any row picks, and the pick is saved."""

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, Request, expect

from tests.browser_ui.chat.session_contract import chat_session_handle
from tests.browser_ui.conftest import BrowserContract

_AGENT_COUNT = 23


def _agent(agent_id: str, name: str, builtin: str | None = None) -> dict[str, Any]:
    return {
        "object": "omni_agent",
        "id": agent_id,
        "project_id": f"project-{agent_id}",
        "name": name,
        "description": "",
        "instructions": "",
        "builtin": builtin,
        "owner": "local",
        "managers": [],
        "access": "owner",
        "icon": "starfish" if builtin else "bot",
        "worker_harness": None,
        "created_at": 1,
        "updated_at": 1,
    }


_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)


@pytest.mark.parametrize(
    ("width", "height"),
    [(1280, 800), pytest.param(390, 844, marks=_PHONE)],
    ids=["desktop", "phone"],
)
def test_long_agent_list_scrolls_and_any_row_picks(
    page: Page, browser_contract: BrowserContract, width: int, height: int
) -> None:
    page.set_viewport_size({"width": width, "height": height})
    with contextmanager(chat_session_handle)(page, browser_contract) as chat:
        contract = chat.contract
        contract.json(
            "/v1/info",
            {
                "single_user": True,
                "automations_enabled": True,
                "scheduled_task_subhour": True,
                "features": {"automations_v2": True},
            },
        )
        agents = [_agent("agent-omni", "Omni", "omni")] + [
            _agent(f"agent-{index:02d}", f"Worker {index:02d}") for index in range(_AGENT_COUNT)
        ]
        contract.json("/v1/omni-agents", {"object": "list", "data": agents})
        # The sidebar's agent rows read these; nothing is running and no thread is open.
        contract.json("/v1/omni-agents/working", {"agents": [], "tasks": []})
        for agent in agents:
            contract.json(
                f"/v1/omni-agents/{agent['id']}/thread",
                {"agent_id": agent["id"], "conversation_id": None},
            )
        created: list[dict[str, Any]] = []

        def create(request: Request) -> dict[str, Any]:
            body = request.post_data_json
            created.append(body)
            return {
                "id": "picked",
                "owner_user_id": "local",
                "created_at": 1,
                "updated_at": 1,
                "session_mode": "new",
                "state": "active",
                "next_run_at": None,
                **body,
            }

        contract.json("/v1/scheduled-tasks", {"scheduled_tasks": []})
        contract.json("/v1/scheduled-tasks", create, method="POST")
        page.goto(f"{contract.base_url}/automations")
        page.get_by_role("button", name="Maybe later", exact=True).click()
        page.get_by_role("button", name="New automation", exact=True).click()
        page.get_by_label("Automation title", exact=True).fill("Nightly digest")
        page.get_by_label("Instructions", exact=True).fill("Summarize the day.")

        trigger = page.get_by_test_id("task-omni-agent-trigger")
        expect(trigger).to_contain_text("Omni")
        trigger.click()
        last = page.get_by_test_id(f"task-omni-agent-option-agent-{_AGENT_COUNT - 1:02d}")
        expect(last).to_be_attached()
        omni_row = page.get_by_test_id("task-omni-agent-option-agent-omni")
        expect(omni_row).to_be_visible()
        _wait_for_still(page, omni_row)
        # The row starts out of view, so only a real scroll of the list reaches it.
        assert not _in_view(page, last)

        # Scroll from over the list's first row, Omni's.
        box = omni_row.bounding_box()
        assert box is not None
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        touch = width < 768
        cdp = page.context.new_cdp_session(page) if touch else None
        page.mouse.move(x, y)
        for _ in range(20):
            if _in_view(page, last):
                break
            if cdp is not None:
                # A finger's swipe up the list, as a phone scrolls it.
                _swipe_up(cdp, x, y, 200)
            else:
                page.mouse.wheel(0, 200)
            page.wait_for_timeout(50)
        assert _in_view(page, last), "the agent list didn't scroll"
        if touch:
            last.tap()
        else:
            last.click()
        expect(trigger).to_contain_text(f"Worker {_AGENT_COUNT - 1:02d}")
        expect(page.get_by_test_id("task-omni-agent-menu")).to_have_count(0)

        # Past eight agents the list searches, as the composer's model list does.
        if touch:
            trigger.tap()
        else:
            trigger.click()
        search = page.get_by_label("Search agents", exact=True)
        if touch:
            # Touch keeps the keyboard down until the field is tapped.
            expect(search).to_be_visible()
            search.tap()
        expect(search).to_be_focused()
        search.fill("worker 1")
        expect(page.get_by_test_id("task-omni-agent-option-agent-10")).to_be_visible()
        expect(page.get_by_test_id("task-omni-agent-option-agent-02")).to_have_count(0)
        _shoot(page, f"agent-picker-search-{width}x{height}.png")
        search.fill("")
        _shoot(page, f"agent-picker-open-{width}x{height}.png")
        page.keyboard.press("Escape")
        expect(page.get_by_test_id("create-scheduled-task-dialog")).to_be_visible()
        expect(trigger).to_contain_text(f"Worker {_AGENT_COUNT - 1:02d}")

        page.get_by_test_id("create-scheduled-task-submit").click()
        expect(page.get_by_role("dialog")).to_have_count(0)
        assert created and created[0]["omni_agent_id"] == f"agent-{_AGENT_COUNT - 1:02d}"


def _swipe_up(cdp: Any, x: float, y: float, distance: float) -> None:
    """A finger dragged up the screen by `distance` pixels, in small steps."""
    points = lambda at: [{"x": x, "y": at}]  # noqa: E731
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": points(y)})
    for step in range(1, 11):
        cdp.send(
            "Input.dispatchTouchEvent",
            {"type": "touchMove", "touchPoints": points(y - distance * step / 10)},
        )
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def _wait_for_still(page: Page, locator: Locator) -> None:
    """Waits out the menu's placement and open animation, so its rows are where they'll stay."""
    page.wait_for_function(
        """el => {
          const r = el.getBoundingClientRect();
          const key = [r.x, r.y, r.width, r.height].join(",");
          const same = el.__lastBox === key;
          el.__lastBox = key;
          el.__stillFrames = same ? (el.__stillFrames || 0) + 1 : 0;
          return el.__stillFrames >= 5;
        }""",
        arg=locator.element_handle(),
        polling="raf",
    )


def _in_view(page: Page, locator: Any) -> bool:
    """Whether the element's centre is the topmost element there, inside the viewport."""
    return bool(
        locator.evaluate(
            """el => {
              const r = el.getBoundingClientRect();
              const x = r.left + r.width / 2, y = r.top + r.height / 2;
              if (y < 0 || y > window.innerHeight) return false;
              const hit = document.elementFromPoint(x, y);
              return !!hit && el.contains(hit);
            }"""
        )
    )


def _shoot(page: Page, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(folder) / name))
