"""Real Chromium sessions for the self-serve E2E runner, at desktop and phone sizes."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

DESKTOP_VIEWPORT: dict[str, int] = {"width": 1440, "height": 900}
PHONE_VIEWPORT: dict[str, int] = {"width": 390, "height": 844}
Viewport = Literal["desktop", "phone"]

CHROMIUM_EXECUTABLE_ENV = "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"
_SYSTEM_CHROME_CANDIDATES = (
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)


def resolve_chromium_executable(playwright: Playwright) -> str | None:
    """Pick the browser binary: explicit override, then Playwright's own, then a system Chrome.

    Returning None lets Playwright launch its bundled Chromium.

    :raises FileNotFoundError: If the override path does not exist.
    """
    override = os.environ.get(CHROMIUM_EXECUTABLE_ENV)
    if override:
        if not Path(override).is_file():
            raise FileNotFoundError(f"{CHROMIUM_EXECUTABLE_ENV} points at a missing file")
        return override
    if Path(playwright.chromium.executable_path).is_file():
        return None
    for candidate in _SYSTEM_CHROME_CANDIDATES:
        if Path(candidate).is_file() or shutil.which(candidate):
            return candidate
    raise FileNotFoundError(
        f"No Chromium found: run `playwright install chromium` or set {CHROMIUM_EXECUTABLE_ENV}"
    )


def viewport_options(viewport: Viewport) -> dict[str, Any]:
    """Return context options for a desktop or phone-sized device."""
    if viewport == "desktop":
        return {"viewport": DESKTOP_VIEWPORT}
    if viewport == "phone":
        return {"viewport": PHONE_VIEWPORT, "is_mobile": True, "has_touch": True}
    raise ValueError(f"unknown viewport {viewport!r}")


@dataclass
class BrowserSession:
    """A page in a real browser, with the errors it raised while the test ran."""

    page: Page
    context: BrowserContext
    viewport: Viewport
    artifact_dir: Path | None = None
    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)

    def screenshot(self, name: str) -> Path | None:
        """Save a full-page PNG under the artifact directory; None when none is configured."""
        if self.artifact_dir is None:
            return None
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        path = self.artifact_dir / f"{self.viewport}-{name}.png"
        self.page.screenshot(path=str(path), full_page=True)
        return path

    def assert_min_tap_targets(
        self, selector: str, min_px: float = 44
    ) -> list[tuple[str, float, float]]:
        """Assert every visible element matching *selector* is at least *min_px* square.

        Hidden elements are skipped by Playwright's own visibility check, so a
        collapsed menu or an off-screen duplicate cannot fail the tap-target rule.

        :returns: ``(text, width, height)`` for each visible element measured.
        :raises AssertionError: If nothing visible matches, or any target is too small.
        """
        locator = self.page.locator(selector)
        visible: list[tuple[str, float, float]] = []
        for index in range(locator.count()):
            element = locator.nth(index)
            if not element.is_visible():
                continue
            box = element.bounding_box()
            if box is None:
                continue
            text = (element.text_content() or element.get_attribute("aria-label") or "").strip()
            visible.append((text[:40], box["width"], box["height"]))
        if not visible:
            raise AssertionError(f"no visible element matched {selector!r}")
        small = [(t, w, h) for t, w, h in visible if w < min_px or h < min_px]
        assert not small, f"tap targets under {min_px}px in {self.viewport}: {small}"
        return visible


@contextmanager
def open_browser_session(
    base_url: str,
    *,
    viewport: Viewport = "desktop",
    headers: Mapping[str, str] | None = None,
    artifact_dir: Path | None = None,
) -> Iterator[BrowserSession]:
    """Open headless Chromium at *viewport* with *headers* on every request.

    The browser and context close in ``finally`` even if the test body raises.

    :param base_url: Server root, e.g. ``"http://127.0.0.1:8080"``.
    :param viewport: ``"desktop"`` (1440x900) or ``"phone"`` (390x844, touch).
    :param headers: Extra headers for all requests, e.g. the identity header.
    :param artifact_dir: Where ``screenshot`` writes PNGs; None disables them.
    """
    with sync_playwright() as playwright:
        executable = resolve_chromium_executable(playwright)
        launch_args = ["--no-sandbox"] if hasattr(os, "geteuid") and os.geteuid() == 0 else []
        browser = playwright.chromium.launch(
            headless=True, executable_path=executable, args=launch_args
        )
        context: BrowserContext | None = None
        try:
            context = browser.new_context(
                base_url=base_url,
                extra_http_headers=dict(headers or {}),
                **viewport_options(viewport),
            )
            session = _attach(context, viewport, artifact_dir)
            yield session
        finally:
            _close_quietly(context, browser)


def _attach(
    context: BrowserContext, viewport: Viewport, artifact_dir: Path | None
) -> BrowserSession:
    page = context.new_page()
    session = BrowserSession(
        page=page, context=context, viewport=viewport, artifact_dir=artifact_dir
    )
    page.on(
        "console",
        lambda message: (
            session.console_errors.append(message.text) if message.type == "error" else None
        ),
    )
    page.on("pageerror", lambda error: session.page_errors.append(str(error)))
    return session


def _close_quietly(context: BrowserContext | None, browser: Browser) -> None:
    for closable in (context, browser):
        if closable is None:
            continue
        try:
            closable.close()
        except Exception:  # Closing a crashed browser must not mask the test's own failure.
            continue
