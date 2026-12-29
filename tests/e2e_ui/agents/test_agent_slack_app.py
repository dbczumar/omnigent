"""E2E: Add to Slack on an agent's page gives it its own app, then its @-handle.

Real multi-user server and SPA, against a local stand-in for Slack's Web API that a
``sitecustomize`` shim points the server at (with a test cipher for the credential
store). The owner adds the agent to Slack from its settings page and sees it
waiting for a Slack admin; an admin with no access to the agent finishes the
install through the app's link; the page then shows the agent's handle. Someone
without access can't add it, and no token reaches the page.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from playwright.sync_api import Browser, Page, expect

from tests._helpers.browser import user_page
from tests.e2e_ui.collaboration._multi_user_server import (
    ADMIN_EMAIL,
    MultiUserServer,
    spawn_multi_user_server,
)
from tests.e2e_ui.conftest import _REPO_ROOT

_OWNER = {"X-Forwarded-Email": ADMIN_EMAIL}
_STRANGER = {"X-Forwarded-Email": "pat@ui.test"}
_SLACK_ADMIN = {"X-Forwarded-Email": "slack-admin@ui.test"}
_BOT_TOKEN = "xoxb-e2e-bot-token"
_CLIENT_SECRET = "e2e-client-secret"
_PHONE = {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True}
# Imported at the server's startup: Slack calls go to the stand-in, and the
# credential store gets a reversible test cipher in place of KMS or Vault.
_SITECUSTOMIZE = """
import base64
import json
import os

from omnigent.omni_agents import slack_app


class _TestCipher:
    def encrypt(self, plaintext, *, context):
        blob = {"c": dict(context), "p": plaintext}
        return base64.b64encode(json.dumps(blob).encode()).decode()

    def decrypt(self, ciphertext, *, context):
        blob = json.loads(base64.b64decode(ciphertext))
        return blob["p"] if blob["c"] == dict(context) else None


slack_app.SLACK_API_BASE = os.environ["FAKE_SLACK_API"]
slack_app.build_secret_cipher = _TestCipher
"""


class _FakeSlack(BaseHTTPRequestHandler):
    """``apps.manifest.create`` and ``oauth.v2.access``; anything else fails."""

    calls: list[tuple[str, dict[str, str]]] = []

    def do_POST(self) -> None:
        method = self.path.rsplit("/", 1)[-1]
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        type(self).calls.append((method, form))
        if method == "apps.manifest.create":
            body = {
                "ok": True,
                "app_id": "A0E2E",
                "credentials": {
                    "client_id": "123.456",
                    "client_secret": _CLIENT_SECRET,
                    "signing_secret": "e2e-signing-secret",
                },
            }
        elif method == "oauth.v2.access" and form.get("code") == "admin-code":
            body = {
                "ok": True,
                "access_token": _BOT_TOKEN,
                "bot_user_id": "U0E2E",
                "team": {"id": "T0E2E", "name": "Example Team"},
            }
        else:
            body = {"ok": False, "error": "invalid_request"}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture(scope="module")
def fake_slack() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeSlack)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/api/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def slack_server(
    built_spa: None,
    mock_llm_server_url: str,
    fake_slack: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MultiUserServer]:
    root = tmp_path_factory.mktemp("e2e_ui_agent_slack_app")
    shim = root / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    pythonpath = [
        str(shim),
        str(_REPO_ROOT),
        str(_REPO_ROOT / "sdks" / "python-client"),
        str(_REPO_ROOT / "sdks" / "ui"),
    ]
    yield from spawn_multi_user_server(
        mock_llm_server_url,
        root,
        extra_server_env={
            "OMNIGENT_FEATURES": "factory",
            "PYTHONPATH": os.pathsep.join(pythonpath),
            "FAKE_SLACK_API": fake_slack,
            "OMNIGENT_SLACK_APP_CONFIG_TOKEN": "xoxe.e2e-config-token",
        },
    )


def _shot(page: Page, name: str) -> None:
    if shots := os.environ.get("SLACK_APP_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / name))


def test_add_to_slack_waits_for_an_admin_then_shows_the_handle(
    browser: Browser, slack_server: MultiUserServer
) -> None:
    server = slack_server
    name = f"Release helper {uuid.uuid4().hex[:4]}"
    created = httpx.post(
        f"{server.base_url}/v1/omni-agents",
        json={"name": name, "description": "Ships releases."},
        headers=_OWNER,
        timeout=30.0,
    )
    created.raise_for_status()
    agent_id = created.json()["id"]
    app_path = f"{server.base_url}/v1/omni-agents/{agent_id}/slack/app"

    # Without access, nobody can add it.
    httpx.get(f"{server.base_url}/v1/me", headers=_STRANGER, timeout=30.0).raise_for_status()
    refused = httpx.post(app_path, headers=_STRANGER, timeout=30.0)
    assert refused.status_code in (403, 404), refused.text
    assert _FakeSlack.calls == []

    with user_page(browser, headers=_OWNER) as page:
        page.goto(f"{server.public_url}/agents/{agent_id}")
        group = page.get_by_test_id("agent-settings-slack")
        group.get_by_role("button", name="Add to Slack").click()
        status = group.get_by_test_id("agent-settings-slack-status")
        expect(status).to_contain_text("Waiting for a Slack admin to approve", timeout=30_000)
        install = group.get_by_role("link", name="install link").get_attribute("href")
        assert install is not None
        group.scroll_into_view_if_needed()
        _shot(page, "slack-waiting-desktop.png")

    assert [method for method, _ in _FakeSlack.calls] == ["apps.manifest.create"]
    manifest = json.loads(_FakeSlack.calls[0][1]["manifest"])
    assert manifest["display_information"]["name"] == name
    state = parse_qs(urlsplit(install).query)["state"][0]

    # Slack sends the admin back with a code; they needn't have access to the agent.
    callback = f"{server.base_url}/v1/omni-agents/slack/oauth/callback"
    done = httpx.get(
        callback,
        params={"code": "admin-code", "state": state},
        headers=_SLACK_ADMIN,
        timeout=30.0,
    )
    assert done.status_code == 303, done.text
    assert done.headers["location"] == f"/agents/{agent_id}?slack=installed"
    assert [method for method, _ in _FakeSlack.calls][-1] == "oauth.v2.access"

    for context, shot in (
        ({}, "slack-installed-desktop.png"),
        (_PHONE, "slack-installed-phone.png"),
    ):
        with user_page(browser, headers=_OWNER, **context) as page:
            page.goto(f"{server.public_url}/agents/{agent_id}?slack=installed")
            status = page.get_by_test_id("agent-settings-slack-status")
            expect(status).to_contain_text(
                f"In Slack as @{manifest['features']['bot_user']['display_name']}", timeout=30_000
            )
            expect(status).to_contain_text("Example Team")
            assert _BOT_TOKEN not in page.content()
            assert _CLIENT_SECRET not in page.content()
            status.scroll_into_view_if_needed()
            _shot(page, shot)

    shown = httpx.get(app_path, headers=_OWNER, timeout=30.0).json()
    assert shown["state"] == "installed"
    assert _BOT_TOKEN not in json.dumps(shown)
