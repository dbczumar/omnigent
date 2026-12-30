"""The composer's model chip keeps naming the model through a new chat's first send."""

from __future__ import annotations

import re

from playwright.async_api import Route, async_playwright, expect

from tests.e2e_ui.start_session.test_start_session import (
    _HOST_ID,
    _register_common_routes,
    _run_in_fresh_loop,
)

_MODEL = "claude-opus-5-5"
_ROWS = [{"id": _MODEL, "model": _MODEL, "displayName": "Opus 5.5", "isDefault": True}]


def test_model_chip_names_model_across_first_send(seeded_session: tuple[str, str]) -> None:
    _run_in_fresh_loop(_drive(*seeded_session))


async def _drive(base_url: str, session_id: str) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        try:
            await _register_common_routes(page, created_session_id=session_id, create_bodies=[])
            await page.route(
                re.compile(r"/v1/sessions\?(?!.*pinned=).*visibility=mine"),
                lambda route: route.fulfill(json={"data": []}),
            )
            await page.route(
                f"**/v1/hosts/{_HOST_ID}/harnesses/claude-native/model-options",
                lambda route: route.fulfill(json={"models": _ROWS}),
            )

            async def snapshot(route: Route) -> None:
                if route.request.method != "GET":
                    await route.fallback()
                    return
                response = await route.fetch()
                body = await response.json()
                # A just-created session: the runner's own catalog hasn't landed yet.
                body.update(
                    harness="claude",
                    llm_model=_MODEL,
                    host_id=_HOST_ID,
                    model_options=[],
                    reasoning_effort="medium",
                )
                body["labels"] = {
                    **body.get("labels", {}),
                    "omnigent.wrapper": "claude-code-native-ui",
                }
                await route.fulfill(response=response, json=body)

            await page.route(re.compile(rf"/v1/sessions/{session_id}(?:\?.*)?$"), snapshot)
            await page.add_init_script(
                "localStorage.setItem('omnigent:recent-workspaces', "
                f"JSON.stringify({{{_HOST_ID}: ['/work/repo']}}))"
            )
            await page.goto(base_url)
            await expect(page.locator("[data-composer-card]").first).to_contain_text("Opus 5.5")
            await page.evaluate("""() => {
              window.chipSamples = [];
              const capture = () => {
                const label = document.querySelector(
                  '[data-testid="composer-agent-config-value"]');
                if (label) window.chipSamples.push({
                  path: location.pathname, text: label.textContent,
                });
              };
              new MutationObserver(capture).observe(document.body,
                {subtree: true, childList: true, characterData: true, attributes: true});
            }""")
            await page.get_by_test_id("new-chat-landing-input").fill("First message")
            await page.get_by_test_id("new-chat-landing-submit").click()
            await page.wait_for_url(f"{base_url}/c/{session_id}")
            chip = page.get_by_test_id("composer-agent-config-value")
            await expect(chip).to_contain_text("Opus 5.5")
            await expect(chip).to_contain_text("Medium")
            samples = await page.evaluate("window.chipSamples")
            assert any(sample["path"].startswith("/c/temp") for sample in samples), samples
            # From the send to the bound chat, the chip never drops the model's name.
            assert all("Opus 5.5" in sample["text"] for sample in samples), samples
        finally:
            await page.unroute_all(behavior="wait")
            await browser.close()
