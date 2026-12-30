"""UI e2e: on a phone, every control on Settings › General and Manage memory is a 44px target.

Buttons, inputs and selects grow to the 44px floor. Switches and checkboxes keep their look
and get a 44px hit area around them instead. Desktop keeps its compact rows.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Browser, Page, expect

from tests._helpers.browser import user_page
from tests.e2e_ui.collaboration._multi_user_server import (
    ADMIN_EMAIL,
    MultiUserServer,
    spawn_multi_user_server,
)

_OWNER = {"X-Forwarded-Email": ADMIN_EMAIL}
_TAP_PX = 44

# Every visible control in the touch scope: its name, its box, and its hit area (its ::after,
# or for a native checkbox the label that wraps it).
_MEASURE_CONTROLS = """root => [...root.querySelectorAll(
    'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"],'
    + ' [role="combobox"], [role="switch"], [role="checkbox"]'
  )]
  .filter(el => el.getClientRects().length && !el.closest('[data-streamdown]'))
  .map(el => {
    const box = el.getBoundingClientRect();
    const after = getComputedStyle(el, '::after');
    const native = el.matches('input[type="checkbox"], input[type="radio"]');
    const label = native ? el.closest('label')?.getBoundingClientRect() : null;
    return {
      name: el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40) || el.tagName,
      role: el.getAttribute('role') || (native ? 'checkbox' : el.tagName.toLowerCase()),
      width: box.width,
      height: box.height,
      hitWidth: native ? label?.width ?? 0
        : after.content === 'none' ? 0 : parseFloat(after.width) || 0,
      hitHeight: native ? label?.height ?? 0
        : after.content === 'none' ? 0 : parseFloat(after.height) || 0,
    };
  })"""


# How far each switch beside a setting's label sits from the middle of the label's line.
_SWITCH_OFFSETS = """root => [
    ...root.querySelectorAll('[data-slot="settings-label"] + [role="switch"]'),
  ].map(el => {
    const line = el.previousElementSibling.firstElementChild.getBoundingClientRect();
    const box = el.getBoundingClientRect();
    return Math.abs(box.top + box.height / 2 - (line.top + line.height / 2));
  })"""


@pytest.fixture(scope="module")
def memory_server(
    built_spa: None,
    mock_llm_server_url: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MultiUserServer]:
    """A server with managed memory on, so Settings offers Manage memory."""
    server_tmp = tmp_path_factory.mktemp("e2e_ui_settings_tap_targets")
    yield from spawn_multi_user_server(
        mock_llm_server_url, server_tmp, extra_server_env={"OMNIGENT_FEATURES": "memory"}
    )


def _screenshot(page: Page, name: str) -> None:
    folder = os.environ.get("SETTINGS_TAP_TARGETS_SCREENSHOT_DIR")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"), full_page=True)


def _controls(page: Page) -> list[dict[str, object]]:
    return page.locator(".settings-touch").evaluate(_MEASURE_CONTROLS)


def _short_controls(controls: list[dict[str, object]]) -> list[dict[str, object]]:
    short = []
    for control in controls:
        toggle = control["role"] in ("switch", "checkbox")
        width = control["hitWidth"] if toggle else control["width"]
        height = control["hitHeight"] if toggle else control["height"]
        if width < _TAP_PX or height < _TAP_PX:  # type: ignore[operator]
            short.append(control)
    return short


@pytest.mark.parametrize(
    ("viewport", "phone"),
    [({"width": 1280, "height": 900}, False), ({"width": 390, "height": 844}, True)],
    ids=["desktop", "phone"],
)
def test_settings_controls_fit_a_thumb_on_a_phone(
    browser: Browser, memory_server: MultiUserServer, viewport: dict[str, int], phone: bool
) -> None:
    server = memory_server
    httpx.put(
        f"{server.base_url}/v1/memory/entry",
        json={
            "path": "/user/preferences/style",
            "content": "Prefers tabs",
            "description": "Style",
        },
        headers=_OWNER,
        timeout=30.0,
    ).raise_for_status()
    device = {"has_touch": True, "is_mobile": True} if phone else {}
    shot = "phone" if phone else "desktop"

    with user_page(browser, headers=_OWNER, viewport=viewport, **device) as page:
        page.goto(f"{server.public_url}/settings/general")
        expect(page.get_by_test_id("settings-group-composer")).to_be_visible(timeout=30_000)
        general = _controls(page)
        assert any(c["role"] == "switch" for c in general), general
        offsets = page.locator(".settings-touch").evaluate(_SWITCH_OFFSETS)
        assert offsets, "no switch beside a setting's label"
        if phone:
            assert max(offsets) <= 1, offsets
        _screenshot(page, f"settings-general-{shot}")

        page.goto(f"{server.public_url}/settings/managed-memory")
        expect(page.get_by_test_id("settings-group-managed-memory")).to_be_visible(timeout=30_000)
        group = page.get_by_test_id("settings-group-managed-memory")
        expect(group.get_by_role("checkbox").first).to_be_visible(timeout=30_000)
        memory = _controls(page)
        roles = {c["role"] for c in memory}
        assert {"switch", "checkbox"} <= roles, memory
        _screenshot(page, f"settings-memory-{shot}")

    controls = general + memory
    if phone:
        assert _short_controls(controls) == []
        # Switches and checkboxes keep their size; only their hit area grows.
        toggles = [c for c in controls if c["role"] in ("switch", "checkbox")]
        assert all(c["height"] < 30 for c in toggles), toggles  # type: ignore[operator]
    else:
        assert _short_controls(controls), controls
