"""The Usage page's Sessions table in the built SPA, on a phone and on a desktop."""

from __future__ import annotations

import time
from contextlib import contextmanager

import pytest
from playwright.sync_api import Page, expect

from tests.browser_ui.chat.session_contract import chat_session_handle
from tests.browser_ui.conftest import BrowserContract

LONG_TITLE = "Investigate why the nightly import job retries forever after a partial upload"


def _open_usage(page: Page, contract: BrowserContract) -> None:
    contract.json("/v1/info", {"single_user": True, "features": {"usage_page": True}})
    now = int(time.time())
    base = {"created_at": now, "llm_model": None, "agent_name": None}
    contract.json(
        "/v1/usage",
        {
            "cost_today": 0,
            "cost_last_7d": 0,
            "cost_last_30d": 0,
            "total_cost_usd": 0,
            "daily_costs": [],
            "sessions": [
                {
                    **base,
                    "id": "long",
                    "updated_at": now - 7200,
                    "title": LONG_TITLE,
                    "cost_usd": 1234.56,
                    "models": {"example-provider.default.example-large-model-5-5": 1234.56},
                    "harness": "claude-code-native",
                    "other_harnesses": ["codex"],
                },
                {
                    **base,
                    "id": "older",
                    # Old enough to show a full date, the widest "Last active" value.
                    "updated_at": now - 20 * 86400,
                    "title": "unbroken_" * 12,
                    "cost_usd": 0.5,
                    "models": {},
                    "harness": "codex",
                    "other_harnesses": None,
                },
            ],
        },
    )
    page.goto(f"{contract.base_url}/usage")
    expect(page.get_by_role("link", name=LONG_TITLE)).to_be_visible()


# Below 1181px the app shows its mobile layout, so a tablet-width window stacks too.
@pytest.mark.timeout(90)
@pytest.mark.parametrize("width,height", [(390, 844), (1000, 800)], ids=["phone", "tablet"])
def test_phone_sessions_read_in_full_without_sideways_scroll(
    page: Page, browser_contract: BrowserContract, width: int, height: int
) -> None:
    with contextmanager(chat_session_handle)(page, browser_contract):
        page.set_viewport_size({"width": width, "height": height})
        _open_usage(page, browser_contract)

        table = page.get_by_role("table")
        overflow = table.evaluate("t => t.parentElement.scrollWidth - t.parentElement.clientWidth")
        assert overflow <= 0
        expect(table.get_by_role("columnheader")).to_have_text(["Session", "Cost", "Last active"])

        row = table.get_by_role("row").filter(has_text=LONG_TITLE)
        # The charts above push the table below the fold on a phone; scroll down to it.
        row.scroll_into_view_if_needed()
        title_cell = row.get_by_role("cell").first
        # Nothing is clipped: the title wraps, and the model and harness sit below it.
        assert title_cell.evaluate("c => c.scrollWidth <= c.clientWidth")
        expect(title_cell.get_by_text("claude-code-native")).to_be_visible()
        for text in ("$1234.56", "2h ago"):
            cell = row.get_by_role("cell", name=text)
            expect(cell).to_be_in_viewport(ratio=1)


@pytest.mark.timeout(90)
def test_desktop_sessions_keep_the_harness_column(
    page: Page, browser_contract: BrowserContract
) -> None:
    with contextmanager(chat_session_handle)(page, browser_contract):
        page.set_viewport_size({"width": 1280, "height": 800})
        _open_usage(page, browser_contract)

        table = page.get_by_role("table")
        expect(table.get_by_role("columnheader")).to_have_text(
            ["Session", "Harness", "Cost", "Last active"]
        )
        row = table.get_by_role("row").filter(has_text=LONG_TITLE)
        title_cell = row.get_by_role("cell").first
        expect(title_cell.get_by_text("claude-code-native")).to_be_hidden()
        expect(row.get_by_role("cell").nth(1)).to_contain_text("claude-code-native")
        # Long titles stay on one truncated line.
        assert title_cell.evaluate("c => getComputedStyle(c).whiteSpace") == "nowrap"
        assert title_cell.evaluate("c => c.scrollWidth > c.clientWidth")
