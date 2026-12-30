"""Omni's landing shows every starter card in full, clear of the composer."""

from __future__ import annotations

import os
import re

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.browser_ui.chat.session_contract import ChatSessionContract, list_payload

_OMNI = {
    "object": "omni_agent",
    "id": "omni_proj",
    "project_id": "omni_proj",
    "name": "Omni",
    "description": "your built-in agent",
    "instructions": "",
    "builtin": "omni",
    "owner": "local",
    "icon": "starfish",
    "can_manage": True,
    "created_at": 0,
    "updated_at": 0,
}

# Sub-pixel rounding between boxes.
_TOLERANCE = 1.0


def _box(locator: Locator) -> dict[str, float]:
    box = locator.bounding_box()
    assert box is not None
    return box


def _bottom(box: dict[str, float]) -> float:
    return box["y"] + box["height"]


def _open_omni_landing(page: Page, chat: ChatSessionContract) -> None:
    contract = chat.contract
    contract.json("/v1/omni-agents", {"data": [_OMNI]})
    contract.json(
        "/v1/sessions/projects",
        [{"id": "omni_proj", "name": "Omni", "omni_agent_id": "omni_proj"}],
    )
    contract.json("/v1/omni-agents/working", {"agents": [], "tasks": []})
    # No chat yet, so the landing stays up instead of opening one.
    contract.json(
        re.compile(r"/v1/omni-agents/omni_proj/thread(\?.*)?$"),
        {"agent_id": "omni_proj", "conversation_id": None},
    )
    contract.json(
        re.compile(rf"/v1/hosts/{re.escape(chat.host_id)}/filesystem(\?.*)?$"), list_payload([])
    )
    # The header's project lookups have nothing to show on a first visit.
    for path in (
        "/v1/projects/omni_proj",
        "/v1/projects/omni_proj/waiting-sessions",
        "/v1/omni-agents/omni_proj/spend",
        "/v1/factory/tasks",
    ):
        contract.json(path, {"detail": "Not found"}, status=404)
    page.goto(f"{chat.base_url}/?project=Omni&agent=omni_proj")
    expect(page.get_by_test_id("agent-starter")).to_have_count(4)
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible()
    # Late rows (the workspace chip, header lookups) can still resize the area, so measure only
    # once its box and the composer's have held still for a few frames.
    page.wait_for_function(
        """() => {
          const ids = ["agent-landing-area", "new-chat-landing-input"];
          const key = ids
            .map((id) => document.querySelector(`[data-testid="${id}"]`)?.getBoundingClientRect())
            .map((r) => (r ? [r.y, r.height].join(",") : "none"))
            .join("|");
          const state = (window.__landingLayout ??= { key: "", frames: 0 });
          state.frames = state.key === key ? state.frames + 1 : 0;
          state.key = key;
          return state.frames >= 10;
        }""",
        polling="raf",
    )


def _screenshot(page: Page, name: str) -> None:
    if directory := os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR"):
        page.screenshot(path=os.path.join(directory, name))


def _composer_top(page: Page) -> float:
    """The top of what sits below the greeting: the workspace chip row or the composer."""
    tops = [_box(page.get_by_test_id("new-chat-landing-input"))["y"]]
    for test_id in ("new-chat-landing-workspace-controls", "new-chat-landing-workspace-chip"):
        chip = page.get_by_test_id(test_id).first
        if chip.count() and chip.is_visible():
            tops.append(_box(chip)["y"])
    return min(tops)


@pytest.mark.parametrize(
    ("width", "height"), [(1500, 900), (1280, 800)], ids=["1500x900", "1280x800"]
)
def test_desktop_shows_every_starter_card_above_the_composer(
    page: Page, chat_session_contract: ChatSessionContract, width: int, height: int
) -> None:
    page.set_viewport_size({"width": width, "height": height})
    _open_omni_landing(page, chat_session_contract)
    area = page.get_by_test_id("agent-landing-area")
    area_box = _box(area)
    composer_top = _composer_top(page)
    # Every card is whole without scrolling, and none reaches under the composer.
    for card in page.get_by_test_id("agent-starter").all():
        card_box = _box(card)
        assert card_box["y"] >= area_box["y"] - _TOLERANCE
        assert _bottom(card_box) <= _bottom(area_box) + _TOLERANCE
        assert _bottom(card_box) <= composer_top + _TOLERANCE
    assert area.evaluate("el => el.scrollHeight <= el.clientHeight + 1")
    _screenshot(page, f"omni-landing-{width}x{height}.png")
    # The composer sits at the bottom of the window, not centred under the cards.
    input_box = _box(page.get_by_test_id("new-chat-landing-input"))
    assert height - _bottom(input_box) < 120


def test_phone_scrolls_the_last_starter_card_fully_clear(
    page: Page, chat_session_contract: ChatSessionContract
) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    _open_omni_landing(page, chat_session_contract)
    area = page.get_by_test_id("agent-landing-area")
    area.evaluate("el => { el.scrollTop = el.scrollHeight; }")
    page.wait_for_function(
        "el => Math.abs(el.scrollHeight - el.clientHeight - el.scrollTop) <= 1",
        arg=area.element_handle(),
    )
    area_box = _box(area)
    last = _box(page.get_by_test_id("agent-starter").last)
    assert _bottom(last) <= _bottom(area_box) + _TOLERANCE
    assert _bottom(last) <= _composer_top(page) + _TOLERANCE
    _screenshot(page, "omni-landing-phone-scrolled.png")
