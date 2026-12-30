"""UI e2e: the top-level pages share the Tasks page's header.

Automations, Workflows, Usage and Settings › General each render the same title type, the
same content column and the same subtitle type (14px on desktop). On a phone the subtitle
sits under the title and a New button keeps the 44px tap height. Settings hides its
description on a phone, so only its title is checked there.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT

_DESKTOP = {"width": 1440, "height": 900}
_PHONE = {"width": 390, "height": 844}
_TAP_PX = 44
_EDGE_TOLERANCE_PX = 2

_REFERENCE = "/inbox"
# Path, title, and whether it has a primary New button.
_PAGES = [
    ("/automations", "Automations", True),
    ("/workflows", "Workflows", True),
    ("/usage", "Usage", False),
    ("/settings/general", "General", False),
]

_MEASURE = """header => {
    const title = header.querySelector('h1');
    const subtitle = header.querySelector(':scope > p');
    const button = header.querySelector('button[data-testid$="new"], button[data-testid^="new-"]');
    const titleStyle = getComputedStyle(title);
    const box = el => {
        if (!el || !el.getClientRects().length) return null;
        const r = el.getBoundingClientRect();
        return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, height: r.height };
    };
    return {
        fontSize: titleStyle.fontSize,
        fontWeight: titleStyle.fontWeight,
        header: box(header),
        title: box(title),
        subtitle: box(subtitle),
        subtitleFontSize: subtitle ? getComputedStyle(subtitle).fontSize : null,
        subtitleLines: subtitle && subtitle.getClientRects().length
            ? Math.round(subtitle.getBoundingClientRect().height
                / parseFloat(getComputedStyle(subtitle).lineHeight))
            : null,
        button: box(button),
        buttonIcon: !!button?.querySelector('svg.lucide-plus'),
    };
}"""


@pytest.fixture(scope="module")
def factory_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with Factory and Usage on, so /inbox is the Tasks page and /usage opens."""
    root = tmp_path_factory.mktemp("page_headers_server")
    with isolated_local_server(
        root,
        env={
            "OMNIGENT_FEATURES": "factory,usage_page",
            "OMNIGENT_WEB_UI_DIST": str(_BUILD_OUTPUT),
            "PYTHONPATH": server_pythonpath(_REPO_ROOT),
        },
        executable=server_executable(),
        cwd=compat_server_cwd(),
        health_timeout=180,
    ) as base_url:
        yield base_url


def _measure(page: Page, base_url: str, path: str, title: str, shot: str) -> dict[str, Any]:
    page.goto(f"{base_url}{path}")
    if path == "/automations":
        # A first visit opens the Automations guide over the page.
        page.get_by_role("button", name="Maybe later").click(timeout=30_000)
    header = page.get_by_test_id("page-header")
    expect(header.get_by_role("heading", name=title, exact=True)).to_be_visible(timeout=30_000)
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(folder) / f"{shot}.png"))
    return header.evaluate(_MEASURE)


@pytest.mark.parametrize(
    ("viewport", "phone"), [(_DESKTOP, False), (_PHONE, True)], ids=["desktop", "phone"]
)
def test_top_level_pages_share_the_tasks_header(
    page: Page, factory_server: str, viewport: dict[str, int], phone: bool
) -> None:
    """Each sibling page's header matches the Tasks page's at desktop and phone widths."""
    page.set_viewport_size(viewport)
    size = "phone" if phone else "desktop"
    tasks = _measure(page, factory_server, _REFERENCE, "Tasks", f"tasks-{size}")
    # A phone scales the interface type up, so 14px is the desktop size.
    if not phone:
        assert tasks["subtitleFontSize"] == "14px", tasks
    if phone:
        assert tasks["subtitle"]["top"] >= tasks["title"]["bottom"], tasks
        assert tasks["button"]["height"] >= _TAP_PX, tasks

    for path, title, has_new_button in _PAGES:
        slug = path.strip("/").replace("/", "-")
        got = _measure(page, factory_server, path, title, f"{slug}-{size}")
        context = {"page": path, "got": got, "tasks": tasks}
        assert got["fontSize"] == tasks["fontSize"], context
        assert got["fontWeight"] == tasks["fontWeight"], context
        assert abs(got["header"]["left"] - tasks["header"]["left"]) <= _EDGE_TOLERANCE_PX, context
        assert abs(got["header"]["right"] - tasks["header"]["right"]) <= _EDGE_TOLERANCE_PX, (
            context
        )
        # Settings hides its description on a phone; everywhere else the subtitle shows.
        if not (phone and path.startswith("/settings")):
            assert got["subtitle"] is not None, context
            assert got["subtitleFontSize"] == tasks["subtitleFontSize"], context
            if phone:
                assert got["subtitle"]["top"] >= got["title"]["bottom"], context
            else:
                assert got["subtitleLines"] == 1, context
        if has_new_button:
            assert got["button"] is not None, context
            assert got["buttonIcon"], context
            if phone:
                assert got["button"]["height"] >= _TAP_PX, context
