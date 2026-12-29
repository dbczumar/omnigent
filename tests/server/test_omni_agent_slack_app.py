"""An agent's own Slack app: Add to Slack, waiting for an admin, then installed.

Runs through the real server app against a fake Slack Web API. Alice owns the
agent and shares it: Bob is an Editor, Carol a Viewer and Erin a Manager.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from omnigent.errors import ErrorCode
from omnigent.omni_agents import slack_app
from omnigent.omni_agents.slack_app import (
    BOT_SCOPES,
    CALLBACK_PATH,
    SECRET_HOLDER,
    SECRET_PROVIDER,
    SlackApps,
    handle_for,
    manifest,
    public_state,
)
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_databricks_store import SecretBox
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_sharing import BOB, CAROL, ERIN, _as, _shared_agent

CONFIG_TOKEN = "xoxe.config-token-test"
CLIENT_SECRET = "client-secret-test"
SIGNING_SECRET = "signing-secret-test"
BOT_TOKEN = "xoxb-bot-token-test"


class FakeSlack:
    """The two Web API methods Add to Slack calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], str | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.calls.append((method, form, request.headers.get("authorization")))
        if method == "apps.manifest.create":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "app_id": "A0AGENT",
                    "credentials": {
                        "client_id": "111.222",
                        "client_secret": CLIENT_SECRET,
                        "signing_secret": SIGNING_SECRET,
                    },
                    "oauth_authorize_url": "https://slack.com/oauth/v2/authorize?client_id=111.222",
                },
            )
        if method == "oauth.v2.access":
            if form.get("code") != "good-code":
                return httpx.Response(200, json={"ok": False, "error": "invalid_code"})
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "access_token": BOT_TOKEN,
                    "bot_user_id": "U0BOT",
                    "team": {"id": "T0TEAM", "name": "Example Team"},
                },
            )
        return httpx.Response(200, json={"ok": False, "error": "unknown_method"})


@pytest.fixture
def fake_slack(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeSlack, list[CredentialStore]]:
    slack = FakeSlack()
    stores: list[CredentialStore] = []

    def from_env(cls: type[SlackApps], storage_location: str) -> SlackApps:
        store = CredentialStore(storage_location, SecretBox("enc-secret"))
        stores.append(store)
        return cls(store, CONFIG_TOKEN, transport=httpx.MockTransport(slack))

    monkeypatch.setattr(SlackApps, "from_env", classmethod(from_env))
    return slack, stores


def test_handle_and_manifest_follow_the_agents_name() -> None:
    assert handle_for("Release Notes Bot!") == "release-notes-bot"
    assert handle_for("  ") == "agent"
    assert len(handle_for("x" * 200)) == 80
    made = manifest(
        "A very long agent name that Slack would truncate", "https://h/cb", "https://h/ev"
    )
    assert len(made["display_information"]["name"]) <= 35
    assert made["features"]["bot_user"]["display_name"].startswith("a-very-long-agent-name")
    assert made["oauth_config"]["redirect_urls"] == ["https://h/cb"]
    assert set(made["oauth_config"]["scopes"]["bot"]) == set(BOT_SCOPES)


def test_public_state_shows_the_install_link_only_to_managers() -> None:
    waiting = {"state": "waiting", "handle": "h", "app_id": "A1", "install_url": "https://x"}
    assert public_state(waiting, manager=True)["install_url"] == "https://x"
    assert "install_url" not in public_state(waiting, manager=False)
    assert public_state(None, manager=True) == {"state": "none"}
    assert public_state({"state": "bogus"}, manager=True) == {"state": "none"}


@pytest.mark.asyncio
async def test_without_a_secret_store_add_to_slack_is_off(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _shared_agent(client)
        shown = await client.get(f"/v1/omni-agents/{agent['id']}/slack/app", headers=_as(ALICE))
        assert shown.status_code == 200, shown.text
        assert shown.json()["available"] is False
        assert "secret store" in shown.json()["unavailable_reason"]
        added = await client.post(f"/v1/omni-agents/{agent['id']}/slack/app", headers=_as(ALICE))
        assert added.status_code == 409, added.text
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_add_to_slack_waits_for_an_admin_then_shows_the_handle(
    client_for: Any,  # noqa: F811
    fake_slack: tuple[FakeSlack, list[CredentialStore]],
) -> None:
    slack, stores = fake_slack
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _shared_agent(client)
        path = f"/v1/omni-agents/{agent['id']}/slack/app"

        before = (await client.get(path, headers=_as(CAROL))).json()
        assert before["state"] == "none" and before["available"] is True
        assert before["can_add"] is False

        # Only its owner and Managers can add it.
        for user in (BOB, CAROL):
            refused = await client.post(path, headers=_as(user))
            assert refused.status_code in (403, 404), refused.text
        assert slack.calls == []

        added = await client.post(path, headers=_as(ERIN))
        assert added.status_code == 200, added.text
        body = added.json()
        assert body["state"] == "waiting"
        assert body["handle"] == handle_for(agent["name"])
        install = urlsplit(body["install_url"])
        query = parse_qs(install.query)
        assert query["client_id"] == ["111.222"]
        assert query["redirect_uri"][0].endswith(CALLBACK_PATH)
        state = query["state"][0]
        assert state.startswith(f"{agent['id']}.")

        method, form, auth = slack.calls[0]
        assert method == "apps.manifest.create"
        assert auth == f"Bearer {CONFIG_TOKEN}"
        sent = json.loads(form["manifest"])
        assert sent["display_information"]["name"] == agent["name"][:35]

        # Adding again keeps the same app.
        again = await client.post(path, headers=_as(ALICE))
        assert again.json()["install_url"] == body["install_url"]
        assert len(slack.calls) == 1

        # Viewers see it's waiting, without the install link.
        viewer = (await client.get(path, headers=_as(CAROL))).json()
        assert viewer["state"] == "waiting" and "install_url" not in viewer

        # A wrong nonce or a refused code leaves it waiting.
        callback = "/v1/omni-agents/slack/oauth/callback"
        forged = await client.get(
            callback,
            params={"code": "good-code", "state": f"{agent['id']}.wrong"},
            headers=_as(BOB),
        )
        assert forged.status_code == 303
        assert forged.headers["location"] == f"/agents/{agent['id']}?slack=failed"
        bad = await client.get(
            callback, params={"code": "bad-code", "state": state}, headers=_as(BOB)
        )
        assert bad.headers["location"].endswith("?slack=failed")
        assert (await client.get(path, headers=_as(ALICE))).json()["state"] == "waiting"

        # The admin who installs it needn't have access to the agent.
        done = await client.get(
            callback,
            params={"code": "good-code", "state": state},
            headers=_as("admin@example.com"),
        )
        assert done.status_code == 303, done.text
        assert done.headers["location"] == f"/agents/{agent['id']}?slack=installed"
        installed = (await client.get(path, headers=_as(CAROL))).json()
        assert installed["state"] == "installed"
        assert installed["handle"] == handle_for(agent["name"])
        assert installed["team"] == "Example Team"

        # The link is single-use.
        replay = await client.get(
            callback, params={"code": "good-code", "state": state}, headers=_as(ALICE)
        )
        assert replay.headers["location"].endswith("?slack=failed")

        # Tokens stay in the credential store, never in the agent or any response.
        row = stores[-1].get(
            SECRET_HOLDER, SECRET_PROVIDER, account_id=agent["id"], with_secret=True
        )
        assert row is not None and row.secret is not None
        assert row.secret["bot_token"] == BOT_TOKEN
        assert row.secret["client_secret"] == CLIENT_SECRET
        seen = json.dumps(
            [
                body,
                installed,
                (await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(ALICE))).json(),
            ]
        )
        for secret in (BOT_TOKEN, CLIENT_SECRET, SIGNING_SECRET, CONFIG_TOKEN):
            assert secret not in seen

        # An installed app is removed in Slack, not here.
        assert (await client.delete(path, headers=_as(ALICE))).status_code == 409
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_slack_refusing_the_manifest_leaves_no_app(
    client_for: Any,  # noqa: F811
    fake_slack: tuple[FakeSlack, list[CredentialStore]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _shared_agent(client)
        monkeypatch.setattr(slack_app, "SLACK_API_BASE", "https://slack.invalid/api/")

        async def refuse(self: SlackApps, method: str, **_: Any) -> dict[str, Any]:
            raise slack_app.SlackApiError(
                f"Slack refused {method}: invalid_auth", code=ErrorCode.CONFLICT
            )

        monkeypatch.setattr(SlackApps, "_call", refuse)
        path = f"/v1/omni-agents/{agent['id']}/slack/app"
        added = await client.post(path, headers=_as(ALICE))
        assert added.status_code == 409, added.text
        assert "invalid_auth" in added.text
        assert (await client.get(path, headers=_as(ALICE))).json()["state"] == "none"
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_slack_app_waiting_for_an_admin_can_start_over(
    client_for: Any,  # noqa: F811
    fake_slack: tuple[FakeSlack, list[CredentialStore]],
) -> None:
    slack, stores = fake_slack
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _shared_agent(client)
        path = f"/v1/omni-agents/{agent['id']}/slack/app"
        first = (await client.post(path, headers=_as(ERIN))).json()
        old_state = parse_qs(urlsplit(first["install_url"]).query)["state"][0]

        refused = await client.delete(path, headers=_as(CAROL))
        assert refused.status_code in (403, 404), refused.text

        reset = await client.delete(path, headers=_as(ERIN))
        assert reset.status_code == 200, reset.text
        assert reset.json()["state"] == "none"
        assert stores[-1].get(SECRET_HOLDER, SECRET_PROVIDER, account_id=agent["id"]) is None

        # The old link no longer installs anything.
        stale = await client.get(
            "/v1/omni-agents/slack/oauth/callback",
            params={"code": "good-code", "state": old_state},
            headers=_as(ALICE),
        )
        assert stale.headers["location"].endswith("?slack=failed")

        again = await client.post(path, headers=_as(ERIN))
        assert again.json()["state"] == "waiting"
        assert [method for method, _, _ in slack.calls].count("apps.manifest.create") == 2
    finally:
        for stop in unregister:
            stop()
