r"""UI journey: an agent chat's model survives every reload on a phone, even on a cold host.

An agent's first chat opens on the new-session page, which shows the model the
server will launch, the strongest one the host lists. Right after a server
restart, the host's model probe can still be cold. While it is, the server
answers the agent-defaults request with no model. A reload that landed then
used to show Claude Code's own default model, while the effort picked before the
send was kept. The page now asks again until the model arrives.

Real SPA on a spawned server, an agent made through the API, and a real
``omnigent host`` whose Claude Code lists its models. Only the first
agent-defaults answer after each reload is replaced, with the body the server
sends while the probe is cold.
"""

from __future__ import annotations

import re
import subprocess
import time
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.start_session.test_agent_first_chat_defaults import (  # noqa: F401
    _close_menus,
    claude_host,
)

_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
_RELOADS = 5

# The page's first agent-defaults answer is what the server sends while the
# host's model probe is cold; later answers are the server's own.
_COLD_PROBE_ON_FIRST_ANSWER = """(() => {
  const realFetch = window.fetch.bind(window);
  let coldAnswered = false;
  window.fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    if (!coldAnswered && url.includes("/agent-defaults")) {
      coldAnswered = true;
      return new Response(JSON.stringify({ model: null, effort: "medium" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return realFetch(input, init);
  };
})();"""


def _open_models(page: Page) -> None:
    """Open the Claude Code model and effort menu from a phone's new-chat landing.

    A phone keeps the landing's picker out of the bar: it sits in the ⋯ menu, which
    opens the harness menu, so the bar's picker button stays hidden.
    """
    expect(page.get_by_test_id("new-chat-landing-agent-select")).to_be_hidden(timeout=30_000)
    page.get_by_test_id("header-landing-actions").click()
    page.get_by_test_id("header-harness-entry").click()
    claude_row = page.get_by_role("menuitem", name=re.compile(r"^Claude Code"))
    expect(claude_row.first).to_be_visible(timeout=30_000)
    claude_row.first.get_by_text("Edit", exact=True).click()
    expect(page.get_by_test_id("new-chat-landing-agent-models")).to_be_visible(timeout=30_000)


def _online_host(base_url: str) -> str:
    """This test's host: the server outlives each test's host, so earlier ones linger offline."""
    deadline = time.time() + 60
    hosts: list[dict[str, object]] = []
    while time.time() < deadline:
        hosts = httpx.get(f"{base_url}/v1/hosts", timeout=5.0).json()["hosts"]
        online = [str(host["host_id"]) for host in hosts if host.get("status") == "online"]
        if online:
            return online[0]
        time.sleep(1.0)
    raise AssertionError(f"no online host: {hosts}")


@_PHONE
@pytest.mark.timeout(600)
@pytest.mark.parametrize("pick", ["effort only", "model and effort"])
def test_an_agent_chats_model_survives_reloads_while_the_host_probe_is_cold(
    pick: str,
    page: Page,
    live_server: str,
    claude_host: subprocess.Popen[str],  # noqa: F811
) -> None:
    base_url = live_server
    name = f"Reload agent {uuid.uuid4().hex[:6]}"
    created = httpx.post(f"{base_url}/v1/omni-agents", json={"name": name}, timeout=15.0)
    created.raise_for_status()
    host_id = _online_host(base_url)
    strongest = httpx.get(
        f"{base_url}/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults",
        params={"project_id": created.json()["project_id"]},
        timeout=60.0,
    ).json()["model"]
    assert strongest, "the host lists no launchable model"

    page.goto(f"{base_url}/?project={name}")
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    _open_models(page)
    expect(page.get_by_test_id(f"new-chat-landing-agent-model-{strongest}")).to_have_attribute(
        "aria-checked", "true", timeout=30_000
    )
    _close_menus(page)
    # The reported case is "effort only": the strongest model was already checked,
    # so only High was clicked.
    if pick == "model and effort":
        _open_models(page)
        page.get_by_test_id(f"new-chat-landing-agent-model-{strongest}").click()
        _close_menus(page)
    _open_models(page)
    page.get_by_test_id("new-chat-landing-agent-effort-high").click()
    _close_menus(page)

    page.add_init_script(_COLD_PROBE_ON_FIRST_ANSWER)
    for attempt in range(_RELOADS):
        page.reload()
        expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
        _open_models(page)
        expect(page.get_by_test_id("new-chat-landing-agent-effort-high")).to_have_attribute(
            "aria-checked", "true", timeout=30_000
        )
        expect(
            page.get_by_test_id(f"new-chat-landing-agent-model-{strongest}"),
            f"reload {attempt + 1}",
        ).to_have_attribute("aria-checked", "true", timeout=30_000)
        _close_menus(page)
