"""Personal agent ordering in the sidebar, saved on the server like the project order."""

import re
import uuid

import httpx
from playwright.sync_api import Browser, Page, expect


def _agent_rows(page: Page, ids: list[str]) -> list[str]:
    rows = page.get_by_test_id("sidebar-agents").locator("[data-agent-order-id]")
    return [
        id
        for id in rows.evaluate_all("rows => rows.map(r => r.dataset.agentOrderId)")
        if id in ids
    ]


def _expect_order(page: Page, ids: list[str], expected: list[str]) -> None:
    rows = page.get_by_test_id("sidebar-agents").locator("[data-agent-order-id]")
    expect(rows.first).to_be_visible(timeout=30_000)
    page.wait_for_function(
        "([ids, expected]) => JSON.stringify([...document.querySelectorAll("
        "'[data-testid=sidebar-agents] [data-agent-order-id]')].map(r => r.dataset.agentOrderId)"
        ".filter(id => ids.includes(id))) === JSON.stringify(expected)",
        arg=[ids, expected],
    )


def test_drag_agent_order_persists_across_reloads_and_browsers(
    page: Page, browser: Browser, live_server: str
) -> None:
    prefix = f"Agent-{uuid.uuid4().hex[:6]}"
    names = [f"{prefix} {suffix}" for suffix in ("Alpha", "Bravo", "Charlie")]
    ids = []
    for name in names:
        created = httpx.post(f"{live_server}/v1/omni-agents", json={"name": name}, timeout=30)
        created.raise_for_status()
        ids.append(created.json()["id"])
    try:
        page.goto(live_server)
        section = page.get_by_test_id("sidebar-agents")
        expect(section.get_by_test_id(f"sidebar-agent-{ids[2]}")).to_be_visible(timeout=30_000)
        before = _agent_rows(page, ids)
        assert sorted(before) == sorted(ids)
        # Omni is always first.
        expect(
            section.locator("[data-agent-order-id]").first.get_by_test_id("sidebar-agent-omni")
        ).to_be_visible()

        source = section.get_by_test_id(f"sidebar-agent-{before[2]}")
        target = section.get_by_test_id(f"sidebar-agent-{before[0]}")
        start, end = source.bounding_box(), target.bounding_box()
        assert start and end
        page.mouse.move(start["x"] + start["width"] / 2, start["y"] + start["height"] / 2)
        page.mouse.down()
        page.mouse.move(start["x"] + start["width"] / 2, start["y"] - 8, steps=3)
        page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] / 2, steps=10)
        expect(page.get_by_test_id("agent-order-insertion")).to_be_visible()
        # The source row fades in place while its card is lifted, as projects and sessions do.
        source_item = section.locator(f'[data-agent-order-id="{before[2]}"]')
        expect(source_item).to_have_class(re.compile(r"\bopacity-40\b"))
        with page.expect_response(
            lambda r: r.url.endswith("/v1/omni-agents/order") and r.request.method == "PUT"
        ) as saved:
            page.mouse.up()
        expect(source_item).not_to_have_class(re.compile(r"\bopacity-40\b"))
        assert saved.value.ok
        dragged = [before[2], before[0], before[1]]
        _expect_order(page, ids, dragged)
        page.reload()
        _expect_order(page, ids, dragged)

        # Keyboard sorting shares the same save.
        keyboard_row = section.get_by_test_id(f"sidebar-agent-{dragged[0]}")
        keyboard_row.focus()
        keyboard_row.press("Space")
        expect(keyboard_row).to_have_attribute("aria-pressed", "true")
        # dnd-kit attaches its keydown listener after a macrotask; yield before ArrowDown.
        page.evaluate(
            "() => new Promise((r) => setTimeout(() => requestAnimationFrame(() => r(null)), 0))"
        )
        keyboard_row.press("ArrowDown")
        expect(page.get_by_test_id("agent-order-insertion")).to_be_visible()
        with page.expect_response(
            lambda r: r.url.endswith("/v1/omni-agents/order") and r.request.method == "PUT"
        ) as saved:
            keyboard_row.press("Space")
        assert saved.value.ok
        keyed = [dragged[1], dragged[0], dragged[2]]
        _expect_order(page, ids, keyed)

        # A second browser, with nothing shared but the account, shows the same order.
        other = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
        try:
            phone = other.new_page()
            phone.goto(live_server)
            phone.get_by_role("button", name="Open sidebar").click()
            _expect_order(phone, ids, keyed)
            # Touch keeps scrolling, so a phone moves agents from the row menu, as with projects.
            phone_section = phone.get_by_test_id("sidebar-agents")
            phone_section.get_by_test_id(f"sidebar-agent-{keyed[2]}-menu").click()
            phone.get_by_test_id(f"sidebar-agent-{keyed[2]}-move").click()
            with phone.expect_response(
                lambda r: r.url.endswith("/v1/omni-agents/order") and r.request.method == "PUT"
            ) as moved:
                phone.get_by_role("menuitem", name="Move to top", exact=True).click()
            assert moved.value.ok
            _expect_order(phone, ids, [keyed[2], keyed[0], keyed[1]])
        finally:
            other.close()
        # The first browser follows without a reload.
        _expect_order(page, ids, [keyed[2], keyed[0], keyed[1]])
    finally:
        for id in ids:
            httpx.delete(f"{live_server}/v1/omni-agents/{id}", timeout=30)
