"""The left nav's Sessions list shows the person's plain sessions, from any client.

Real server with agents on, built web app: a session started from the command line and
one started on the web, neither in a project, both list under Sessions.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})


@pytest.fixture(scope="module")
def agents_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    root: Path = tmp_path_factory.mktemp("plain_sessions_server")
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


def _session(base_url: str, title: str, *, client: str) -> str:
    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        headers={"x-omnigent-client": client},
        timeout=30.0,
    )
    created.raise_for_status()
    session_id = created.json()["session_id"]
    httpx.patch(
        f"{base_url}/v1/sessions/{session_id}", json={"title": title}, timeout=10.0
    ).raise_for_status()
    return session_id


@_DESKTOP
@pytest.mark.timeout(300)
def test_sessions_lists_plain_sessions_from_the_command_line_and_the_web(
    page: Page, agents_server: str
) -> None:
    unique = uuid.uuid4().hex[:6]
    from_cli = f"Reply confirmation {unique}"
    from_web = f"Arithmetic check {unique}"
    cli_id = _session(agents_server, from_cli, client="cli")
    web_id = _session(agents_server, from_web, client="web")
    for session_id in (cli_id, web_id):
        stored = httpx.get(f"{agents_server}/v1/sessions/{session_id}", timeout=10.0).json()
        assert stored.get("project_id") is None, stored

    page.goto(f"{agents_server}/")
    sidebar = page.get_by_role("complementary", name="Conversations")
    sessions_header = sidebar.get_by_role("button", name="Sessions", exact=True)
    expect(sessions_header).to_be_visible(timeout=60_000)
    # Scoped to the Sessions section: a row under an agent or project group doesn't count.
    sessions = sidebar.locator("section").filter(
        has=page.get_by_role("button", name="Sessions", exact=True)
    )
    for session_id, title in ((cli_id, from_cli), (web_id, from_web)):
        row = sessions.locator(f'a[href="/c/{session_id}"]')
        expect(row).to_be_visible(timeout=30_000)
        expect(row).to_contain_text(title)
    if shots := os.environ.get("LEFT_NAV_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "left-nav-plain-sessions.png"))
