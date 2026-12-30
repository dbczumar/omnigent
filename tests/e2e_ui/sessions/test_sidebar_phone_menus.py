"""Sidebar touch sizing and drawer behavior on a phone, and the desktop section carets."""

from __future__ import annotations

import re
import uuid

import httpx
import pytest
from playwright.sync_api import Locator, Page, expect

PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1500, "height": 900}
ROTATED = re.compile(r"\brotate-90\b")


def _create_agent(live_server: str) -> tuple[str, str]:
    name = f"Phone menus {uuid.uuid4().hex[:6]}"
    response = httpx.post(f"{live_server}/v1/omni-agents", json={"name": name}, timeout=20)
    response.raise_for_status()
    return name, response.json()["id"]


def _open_phone_sidebar(page: Page, live_server: str) -> None:
    page.set_viewport_size(PHONE)
    page.goto(f"{live_server}/inbox")
    page.get_by_role("button", name="Open sidebar", exact=True).click()
    expect(page.get_by_test_id("sidebar-more-nav")).to_be_visible(timeout=30_000)


def _assert_touch_rows(menu: Locator) -> None:
    items = menu.get_by_role("menuitem")
    expect(items.first).to_be_visible()
    for index in range(items.count()):
        item = items.nth(index)
        # offsetHeight ignores the menu's opening zoom, which scales bounding boxes.
        height = item.evaluate("el => el.offsetHeight")
        assert height >= 44, (item.inner_text(), height)
        # The menu is wide enough for every label: none is cut off.
        assert item.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), item.inner_text()


@pytest.mark.sidebar_product_default
def test_phone_sidebar_rows_and_menus_are_touch_sized(page: Page, live_server: str) -> None:
    name, agent_id = _create_agent(live_server)
    _open_phone_sidebar(page, live_server)

    for locator in (
        page.get_by_test_id("inbox-button"),
        page.get_by_test_id("sidebar-more-nav"),
        page.get_by_test_id(f"sidebar-agent-{agent_id}"),
        page.get_by_test_id("sidebar-agents-new"),
        page.get_by_role("button", name="Agents", exact=True),
    ):
        box = locator.bounding_box()
        assert box is not None and box["height"] >= 44 and box["width"] >= 44, box

    page.get_by_test_id("sidebar-more-nav").click()
    more = page.get_by_test_id("sidebar-more-nav-menu")
    expect(more.get_by_role("menuitem", name="Edit sidebar…")).to_be_visible()
    _assert_touch_rows(more)
    page.keyboard.press("Escape")

    page.get_by_role("button", name=f"{name} actions").click()
    agent_menu = page.get_by_role("menu")
    expect(agent_menu.get_by_role("menuitem", name="Delete", exact=True)).to_be_visible()
    _assert_touch_rows(agent_menu)


@pytest.mark.sidebar_product_default
def test_tapping_an_agent_on_a_phone_closes_the_drawer(page: Page, live_server: str) -> None:
    name, agent_id = _create_agent(live_server)
    _open_phone_sidebar(page, live_server)

    page.get_by_test_id(f"sidebar-agent-{agent_id}").click()

    expect(page).to_have_url(f"{live_server}/?project={name.replace(' ', '%20')}")
    expect(page.get_by_role("button", name="Open sidebar", exact=True)).to_be_visible()
    expect(page.get_by_test_id(f"sidebar-agent-{agent_id}")).not_to_be_in_viewport()


@pytest.mark.sidebar_product_default
def test_desktop_sessions_header_shows_its_caret_at_rest(page: Page, live_server: str) -> None:
    page.set_viewport_size(DESKTOP)
    page.goto(f"{live_server}/inbox")
    header = page.get_by_role("button", name="Sessions", exact=True)
    expect(header).to_have_attribute("aria-expanded", "false", timeout=30_000)
    # Nothing hovers the header, so a hover-revealed caret would be invisible here.
    page.mouse.move(DESKTOP["width"] - 10, DESKTOP["height"] - 10)
    caret = header.locator("[data-section-toggle]")
    expect(caret).to_be_visible()
    expect(caret).to_have_css("opacity", "1")
    expect(caret).not_to_have_class(ROTATED)

    header.click()
    expect(header).to_have_attribute("aria-expanded", "true")
    expect(caret).to_have_css("opacity", "1")
    expect(caret).to_have_class(ROTATED)
