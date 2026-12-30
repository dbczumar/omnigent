"""A scrolled agent thread fades out under the chat header instead of showing around it.

Real server, built web app. On a wide window an agent's round orb hangs below the chat
header, over the thread, so the header's frost must reach the orb's bottom edge. On a
phone the header is a solid bar instead, so no text shows around the agent's name.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1440, "height": 900})

_ORB = ".chat-header > [data-factory-lead-avatar='round']"

#: Enough long replies that the thread scrolls well past the orb.
_REPLIES = 24
_REPLY = "Checked the incident queue and read every new page before writing this. " * 4

#: How far the frost's fade runs past where it stops being solid (index.css).
_FROST_FADE_PX = 16

#: Where the header's frost ends, against the orb's bottom edge and the text under the
#: orb, in viewport pixels.
_FROST_AND_ORB = """(orbSelector) => {
    const header = document.querySelector('.chat-header');
    const orb = document.querySelector(orbSelector).firstElementChild;
    const frost = getComputedStyle(header, '::before');
    const headerBox = header.getBoundingClientRect();
    const orbBox = orb.getBoundingClientRect();
    const textUnder = [...document.querySelectorAll('[data-testid="assistant-text-section"]')]
        .some((el) => {
            const box = el.getBoundingClientRect();
            return box.top < orbBox.bottom && box.bottom > orbBox.top;
        });
    return {
        frostBottom: headerBox.bottom - parseFloat(frost.bottom),
        frostMask: frost.maskImage || frost.webkitMaskImage,
        orbBottom: orbBox.bottom,
        textUnder,
    };
}"""


@pytest.fixture(scope="module")
def agent_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with agents on; yields its URL."""
    root: Path = tmp_path_factory.mktemp("agent_orb_scroll_fade_server")
    with isolated_local_server(
        root,
        env={
            "OMNIGENT_FEATURES": "factory,project_kanban",
            "OMNIGENT_WEB_UI_DIST": str(_BUILD_OUTPUT),
            "PYTHONPATH": server_pythonpath(_REPO_ROOT),
        },
        executable=server_executable(),
        cwd=compat_server_cwd(),
        health_timeout=180.0,
    ) as base_url:
        yield base_url


def _agent_thread_with_replies(base_url: str, name: str = "Pager investigator") -> str:
    """A new agent's thread holding a long run of its replies."""
    agent = httpx.post(f"{base_url}/v1/omni-agents", json={"name": name}, timeout=20.0)
    agent.raise_for_status()
    agent_body = agent.json()
    created = post_session_bundle(
        httpx.post, f"{base_url}/v1/sessions", _build_hello_world_bundle(), timeout=30.0
    )
    created.raise_for_status()
    thread_id = str(created.json()["session_id"])
    httpx.patch(
        f"{base_url}/v1/sessions/{thread_id}",
        json={
            "project_id": agent_body["project_id"],
            "labels": {"omni_agent_thread": agent_body["id"]},
        },
        timeout=20.0,
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent_body['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()
    for number in range(_REPLIES):
        httpx.post(
            f"{base_url}/v1/sessions/{thread_id}/events",
            json={
                "type": "external_assistant_message",
                "data": {
                    "agent": "hello_world",
                    "response_id": f"resp_orb_fade_{number}",
                    "text": f"Reply {number}. {_REPLY}",
                },
            },
            timeout=10.0,
        ).raise_for_status()
    return thread_id


@_DESKTOP
@pytest.mark.timeout(300)
def test_scrolled_agent_thread_is_frosted_down_to_the_orbs_bottom_edge(
    page: Page, agent_server: str
) -> None:
    thread_id = _agent_thread_with_replies(agent_server)
    page.goto(f"{agent_server}/c/{thread_id}")
    expect(page.locator(_ORB)).to_be_visible(timeout=60_000)
    expect(page.get_by_text("Reply 0.", exact=False)).to_be_attached(timeout=30_000)
    # Scroll up from the latest reply, so replies sit under the orb.
    page.mouse.move(720, 500)
    page.mouse.wheel(0, -1200)
    page.wait_for_function(f"() => ({_FROST_AND_ORB})({_ORB!r}).textUnder", timeout=10_000)
    measured = page.evaluate(_FROST_AND_ORB, _ORB)
    if shots := os.environ.get("AGENT_ORB_FADE_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "scrolled.png"))
    assert f"calc(100% - {_FROST_FADE_PX}px)" in measured["frostMask"], (
        f"the frost's mask isn't solid until its last {_FROST_FADE_PX}px: {measured['frostMask']}"
    )
    solid_until = measured["frostBottom"] - _FROST_FADE_PX
    assert solid_until >= measured["orbBottom"] - 1, (
        f"the header's frost is solid only to {solid_until}px, above the orb's bottom "
        f"edge at {measured['orbBottom']}px, so text shows under the orb"
    )


_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
)

#: Where the phone header's frost ends, against the header's own bottom edge, and whether
#: thread text sits under the header, in viewport pixels.
_PHONE_FROST = """() => {
    const header = document.querySelector('.chat-header');
    const frost = getComputedStyle(header, '::before');
    const box = header.getBoundingClientRect();
    const textUnder = [...document.querySelectorAll('[data-testid="assistant-text-section"]')]
        .some((el) => {
            const text = el.getBoundingClientRect();
            return text.top < box.bottom && text.bottom > box.top;
        });
    return {
        glass: header.classList.contains('session-header-glass'),
        frostBottom: box.bottom - parseFloat(frost.bottom),
        frostMask: frost.maskImage || frost.webkitMaskImage,
        frostFill: frost.backgroundColor,
        frostImage: frost.backgroundImage,
        frostBlur: frost.backdropFilter || frost.webkitBackdropFilter,
        headerBottom: box.bottom,
        textUnder,
    };
}"""


@_PHONE
@pytest.mark.timeout(300)
def test_scrolled_agent_thread_is_hidden_behind_a_solid_phone_header(
    page: Page, agent_server: str
) -> None:
    thread_id = _agent_thread_with_replies(agent_server, "Phone investigator")
    page.goto(f"{agent_server}/c/{thread_id}")
    expect(page.locator(".chat-header [data-factory-lead-avatar]")).to_be_attached(timeout=60_000)
    expect(page.get_by_text("Reply 0.", exact=False)).to_be_attached(timeout=30_000)
    # Scroll up from the latest reply, so replies sit under the header.
    page.evaluate(
        """() => {
            const log = document.querySelector('.session-chat-transcript > [role="log"]');
            log.scrollTop = Math.max(0, log.scrollHeight - log.clientHeight - 1500);
        }"""
    )
    page.wait_for_function(f"() => ({_PHONE_FROST})().textUnder", timeout=10_000)
    measured = page.evaluate(_PHONE_FROST)
    if shots := os.environ.get("AGENT_ORB_FADE_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "phone-scrolled.png"))
    assert measured["glass"], "the phone header of an agent's chat has no bar behind it"
    assert f"calc(100% - {_FROST_FADE_PX}px)" in measured["frostMask"], (
        f"the frost's mask isn't solid until its last {_FROST_FADE_PX}px: {measured['frostMask']}"
    )
    # A frost lets text read through at phone size, so the bar is a solid fill.
    assert measured["frostImage"] == "none" and measured["frostBlur"] == "none", (
        f"the phone header is frosted, not solid: {measured}"
    )
    _assert_opaque(measured["frostFill"], "light")
    # The dark theme's frost rule has the same specificity, so the phone bar must follow it.
    dark = page.evaluate(
        f"() => {{ document.documentElement.classList.add('dark'); return ({_PHONE_FROST})(); }}"
    )
    assert dark["frostImage"] == "none" and dark["frostBlur"] == "none", (
        f"the dark phone header is frosted, not solid: {dark}"
    )
    _assert_opaque(dark["frostFill"], "dark")
    solid_until = measured["frostBottom"] - _FROST_FADE_PX
    assert solid_until >= measured["headerBottom"] - 1, (
        f"the header's frost is solid only to {solid_until}px, above its bottom edge at "
        f"{measured['headerBottom']}px, so text shows around the agent's name"
    )


def _assert_opaque(color: str, theme: str) -> None:
    alpha = re.fullmatch(r"rgba?\((?:[^,]+,){2}[^,)]+(?:,\s*([\d.]+))?\)", color)
    assert alpha and (alpha.group(1) is None or float(alpha.group(1)) == 1), (
        f"the {theme} phone header's fill isn't opaque: {color}"
    )
