"""Give one agent its own Slack app, so it has a real @-handle in Slack.

"Add to Slack" creates the app from a manifest (Slack's ``apps.manifest.create``,
which takes an app configuration token), keeps its credentials in the encrypted
credential store under the agent itself, and records the app's public state on
the agent. A Slack admin then installs it through the app's OAuth link, and the
callback stores the bot token and marks the agent installed.

States: ``"none"`` (no app), ``"waiting"`` (created, waiting for an admin to
install it) and ``"installed"``. Tokens and client secrets never leave the
credential store: the agent's record and every response hold only the app id,
handle, team name and, for its Managers, the install link.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
from typing import Any
from urllib.parse import urlencode

import httpx

from omnigent.db.utils import now_epoch
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.stores.credential_store.secret_cipher import build_secret_cipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

_logger = logging.getLogger(__name__)

#: Slack's Web API; tests point it at a local stand-in.
SLACK_API_BASE = "https://slack.com/api/"
#: The app configuration token ``apps.manifest.create`` needs, from a Slack admin.
CONFIG_TOKEN_ENV = "OMNIGENT_SLACK_APP_CONFIG_TOKEN"
#: Where Slack sends the admin back after an install; defaults to this server's own URL.
REDIRECT_URL_ENV = "OMNIGENT_SLACK_APP_REDIRECT_URL"
CALLBACK_PATH = "/v1/omni-agents/slack/oauth/callback"
#: The agent block key holding the app's public state.
SLACK_APP_KEY = "slack_app"
#: The credential store provider; each agent's app is one account under :data:`SECRET_HOLDER`.
SECRET_PROVIDER = "slack-agent-app"
#: The app belongs to the agent, not a person, so it outlives a change of owner.
SECRET_HOLDER = "omni-agent"
BOT_SCOPES = (
    "app_mentions:read",
    "channels:history",
    "chat:write",
    "groups:history",
    "im:history",
    "im:read",
    "im:write",
    "users:read",
)
BOT_EVENTS = ("app_mention", "message.im")
# Slack caps an app's name at 35 characters and a bot's display name at 80.
_APP_NAME_MAX = 35
_HANDLE_MAX = 80
_TIMEOUT = 20.0


def handle_for(name: str) -> str:
    """The bot's @-handle for an agent called *name*: lowercase, dashes for spaces."""
    handle = re.sub(r"[^a-z0-9._-]+", "-", name.casefold()).strip("-._")
    return handle[:_HANDLE_MAX].rstrip("-._") or "agent"


def manifest(name: str, redirect_url: str) -> dict[str, Any]:
    """The app manifest for an agent called *name*."""
    app_name = name.strip()[:_APP_NAME_MAX].strip() or "Agent"
    return {
        "display_information": {"name": app_name},
        "features": {
            "app_home": {"messages_tab_enabled": True, "messages_tab_read_only_enabled": False},
            "bot_user": {"display_name": handle_for(name), "always_online": True},
        },
        "oauth_config": {
            "redirect_urls": [redirect_url],
            "scopes": {"bot": list(BOT_SCOPES)},
        },
        "settings": {
            "event_subscriptions": {"bot_events": list(BOT_EVENTS)},
            "socket_mode_enabled": True,
            "org_deploy_enabled": False,
            "token_rotation_enabled": False,
        },
    }


def public_state(block: dict[str, Any] | None, *, manager: bool) -> dict[str, Any]:
    """What a viewer may see of an agent's app; the install link is for Managers only."""
    app = block if isinstance(block, dict) else {}
    state = app.get("state") if app.get("state") in ("waiting", "installed") else "none"
    shown: dict[str, Any] = {"state": state}
    if state != "none":
        shown["handle"] = app.get("handle")
        shown["app_id"] = app.get("app_id")
    if state == "installed":
        shown["team"] = app.get("team")
        shown["installed_at"] = app.get("installed_at")
    if state == "waiting" and manager:
        shown["install_url"] = app.get("install_url")
    return shown


class SlackApiError(OmnigentError):
    """Slack answered ``ok: false``, or couldn't be reached."""


class SlackApps:
    """Creates and installs per-agent Slack apps.

    :param secrets: The credential store for app credentials and bot tokens, or
        ``None`` when this server has no cipher, which turns the feature off.
    :param config_token: The app configuration token, or ``None`` to turn it off.
    :param transport: An ``httpx`` transport, for tests.
    """

    def __init__(
        self,
        secrets_store: CredentialStore | None,
        config_token: str | None,
        *,
        redirect_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._secrets = secrets_store
        self._config_token = config_token or None
        self._redirect_url = redirect_url or None
        self._transport = transport

    @classmethod
    def from_env(cls, storage_location: str) -> SlackApps:
        """Built from the server's credential cipher and Slack env; off when either is missing."""
        token = os.environ.get(CONFIG_TOKEN_ENV, "").strip() or None
        store = None
        try:
            cipher = build_secret_cipher()
        except ValueError:
            _logger.exception("Agent Slack apps are off: the credential cipher is misconfigured")
            cipher = None
        if cipher is not None:
            store = CredentialStore(storage_location, cipher)
        return cls(store, token, redirect_url=os.environ.get(REDIRECT_URL_ENV, "").strip())

    @property
    def available(self) -> bool:
        return self._secrets is not None and self._config_token is not None

    def unavailable_reason(self) -> str | None:
        if self._secrets is None:
            return "This server has no secret store, so it can't keep a Slack app's tokens"
        if self._config_token is None:
            return "This server has no Slack app configuration token"
        return None

    def redirect_url(self, base_url: str) -> str:
        return self._redirect_url or base_url.rstrip("/") + CALLBACK_PATH

    async def _call(
        self, method: str, *, token: str | None = None, data: dict[str, str]
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with httpx.AsyncClient(
                base_url=SLACK_API_BASE, timeout=_TIMEOUT, transport=self._transport
            ) as client:
                resp = await client.post(method, data=data, headers=headers)
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SlackApiError(
                f"Couldn't reach Slack ({method})", code=ErrorCode.CONFLICT
            ) from exc
        if not isinstance(body, dict) or not body.get("ok"):
            error = body.get("error") if isinstance(body, dict) else None
            # Slack's error codes are short identifiers, never secrets.
            raise SlackApiError(
                f"Slack refused {method}: {error or 'unknown error'}",
                code=ErrorCode.CONFLICT,
            )
        return body

    async def create(self, agent_id: str, name: str, base_url: str) -> dict[str, Any]:
        """Create the agent's app; returns the agent block to store, in state ``waiting``."""
        if not self.available:
            raise OmnigentError(
                self.unavailable_reason() or "Slack apps are off", code=ErrorCode.CONFLICT
            )
        assert self._secrets is not None
        redirect = self.redirect_url(base_url)
        created = await self._call(
            "apps.manifest.create",
            token=self._config_token,
            data={"manifest": json.dumps(manifest(name, redirect))},
        )
        credentials = created.get("credentials") or {}
        app_id = created.get("app_id")
        client_id = credentials.get("client_id")
        client_secret = credentials.get("client_secret")
        if not (isinstance(app_id, str) and client_id and client_secret):
            raise SlackApiError(
                "Slack created the app without its credentials", code=ErrorCode.CONFLICT
            )
        nonce = secrets.token_urlsafe(24)
        self._secrets.upsert(
            SECRET_HOLDER,
            SECRET_PROVIDER,
            account_id=agent_id,
            secret={
                "client_id": client_id,
                "client_secret": client_secret,
                "signing_secret": credentials.get("signing_secret"),
                "state": nonce,
            },
            metadata={"app_id": app_id},
        )
        query = urlencode(
            {
                "client_id": client_id,
                "scope": ",".join(BOT_SCOPES),
                "redirect_uri": redirect,
                "state": f"{agent_id}.{nonce}",
            }
        )
        return {
            "state": "waiting",
            "app_id": app_id,
            "handle": handle_for(name),
            "install_url": f"https://slack.com/oauth/v2/authorize?{query}",
            "created_at": now_epoch(),
        }

    async def exchange(
        self, agent_id: str, block: dict[str, Any], code: str, nonce: str, base_url: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Trade an admin's install code for the bot token.

        :returns: the agent block to store, in state ``installed``, and the secret to
            keep with :meth:`keep_install` once that block is stored.
        """
        if self._secrets is None:
            raise OmnigentError("Slack apps are off", code=ErrorCode.CONFLICT)
        row = self._secrets.get(
            SECRET_HOLDER, SECRET_PROVIDER, account_id=agent_id, with_secret=True
        )
        stored = row.secret if row is not None else None
        # The credentials must be the same app the agent is waiting on.
        if (
            not stored
            or row is None
            or row.metadata.get("app_id") != block.get("app_id")
            or not hmac.compare_digest(str(stored.get("state", "")), nonce)
        ):
            raise OmnigentError("This install link is no longer valid", code=ErrorCode.FORBIDDEN)
        granted = await self._call(
            "oauth.v2.access",
            data={
                "client_id": str(stored["client_id"]),
                "client_secret": str(stored["client_secret"]),
                "code": code,
                "redirect_uri": self.redirect_url(base_url),
            },
        )
        bot_token = granted.get("access_token")
        if not isinstance(bot_token, str) or not bot_token:
            raise SlackApiError("Slack returned no bot token", code=ErrorCode.CONFLICT)
        team = granted.get("team") if isinstance(granted.get("team"), dict) else {}
        installed = {k: v for k, v in block.items() if k != "install_url"}
        new_block = {
            **installed,
            "state": "installed",
            "bot_user_id": granted.get("bot_user_id"),
            "team": team.get("name"),
            "installed_at": now_epoch(),
        }
        # A new state makes the install link single-use.
        secret = {**stored, "bot_token": bot_token, "state": secrets.token_urlsafe(24)}
        return new_block, {"secret": secret, "team_id": team.get("id")}

    def keep_install(self, agent_id: str, app_id: str | None, install: dict[str, Any]) -> None:
        """Store what :meth:`exchange` returned, after the agent shows it installed."""
        assert self._secrets is not None
        self._secrets.upsert(
            SECRET_HOLDER,
            SECRET_PROVIDER,
            account_id=agent_id,
            secret=install["secret"],
            metadata={"app_id": app_id, "team_id": install.get("team_id")},
        )

    def forget(self, agent_id: str) -> None:
        """Drop the agent's app credentials, so it can be added again."""
        if self._secrets is not None:
            self._secrets.delete(SECRET_HOLDER, SECRET_PROVIDER, account_id=agent_id)


__all__ = [
    "BOT_EVENTS",
    "BOT_SCOPES",
    "CALLBACK_PATH",
    "CONFIG_TOKEN_ENV",
    "REDIRECT_URL_ENV",
    "SECRET_HOLDER",
    "SECRET_PROVIDER",
    "SLACK_API_BASE",
    "SLACK_APP_KEY",
    "SlackApiError",
    "SlackApps",
    "handle_for",
    "manifest",
    "public_state",
]
