"""The Usage page's model chart labels and its empty range in the built SPA."""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests.browser_ui.chat.session_contract import chat_session_handle
from tests.browser_ui.conftest import BrowserContract

PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}


def _open_usage(page: Page, contract: BrowserContract, sessions: list[dict[str, Any]]) -> None:
    contract.json("/v1/info", {"single_user": True, "features": {"usage_page": True}})
    contract.json(
        "/v1/usage",
        {
            "cost_today": 0,
            "cost_last_7d": 0,
            "cost_last_30d": 0,
            "total_cost_usd": 0,
            "daily_costs": [],
            "sessions": sessions,
        },
    )
    page.goto(f"{contract.base_url}/usage")
    expect(page.get_by_role("heading", name="Usage", exact=True)).to_be_visible()


def _session(session_id: str, models: dict[str, float]) -> dict[str, Any]:
    now = int(time.time())
    return {
        "id": session_id,
        "created_at": now,
        "updated_at": now - 3600,
        "title": session_id,
        "cost_usd": sum(models.values()),
        "models": models,
        "harness": "codex",
        "other_harnesses": None,
        "llm_model": None,
        "agent_name": None,
    }


@pytest.mark.timeout(90)
@pytest.mark.parametrize("viewport", [PHONE, DESKTOP], ids=["phone", "desktop"])
def test_cost_by_model_shows_friendly_names_inside_the_chart(
    page: Page, browser_contract: BrowserContract, viewport: dict[str, int]
) -> None:
    with contextmanager(chat_session_handle)(page, browser_contract):
        page.set_viewport_size(viewport)
        _open_usage(
            page,
            browser_contract,
            [
                _session("one", {"us.anthropic.claude-sonnet-4-5-20250929-v1:0": 9.0}),
                _session("two", {"claude-opus-5-5": 4.0, "acme-custom-finetune-v2": 2.0}),
                _session("three", {"x" * 80: 1.0}),
            ],
        )
        chart = page.get_by_role("heading", name="Cost by model").locator("xpath=..")
        chart.scroll_into_view_if_needed()
        labels = chart.get_by_test_id("usage-breakdown-label")
        expect(labels).to_have_count(4)
        shown = [labels.nth(i).evaluate("e => e.lastChild.textContent") for i in range(4)]
        assert shown[:3] == ["Claude Sonnet 4.5", "Claude Opus 5.5", "Acme Custom Finetune v2"]
        # An id too long for the axis ends in an ellipsis rather than spilling off the left.
        assert shown[3].endswith("…")

        box = chart.bounding_box()
        assert box is not None
        for i in range(4):
            label = labels.nth(i).bounding_box()
            assert label is not None
            assert label["x"] >= box["x"] - 0.5, f"label {shown[i]!r} clipped on the left"


@pytest.mark.timeout(90)
def test_empty_range_is_one_compact_state_with_phone_sized_date_inputs(
    page: Page, browser_contract: BrowserContract
) -> None:
    with contextmanager(chat_session_handle)(page, browser_contract):
        page.set_viewport_size(PHONE)
        _open_usage(page, browser_contract, [])

        empty = page.get_by_test_id("usage-empty")
        expect(empty).to_have_count(1)
        expect(empty).to_have_text("No usage in this date range")
        for text in ("No data", "No sessions", "No cost data yet"):
            expect(page.get_by_text(text)).to_have_count(0)
        empty_box = empty.bounding_box()
        assert empty_box is not None and empty_box["height"] <= 96

        page.get_by_test_id("usage-range-custom").click()
        inputs = page.locator("input[type=date]")
        expect(inputs).to_have_count(2)
        for i in range(2):
            input_box = inputs.nth(i).bounding_box()
            assert input_box is not None
            assert input_box["height"] >= 44
            assert input_box["x"] + input_box["width"] <= PHONE["width"]
        expect(page.get_by_test_id("usage-empty")).to_have_count(1)
