"""Give one agent its own Slack app, so it has a real @-handle in Slack.

"Add to Slack" creates the app from a manifest (Slack's ``apps.manifest.create``,
which takes an app configuration token), keeps its credentials in the encrypted
credential store under the agent itself, and records the app's public state on
the agent. A Slack admin then installs it through the app's OAuth link, and the
callback stores the bot token and marks the agent installed. Slack then sends
the app's events to this server, signed with the app's signing secret (see
:mod:`omnigent.omni_agents.slack_app_events`).

States: ``"none"`` (no app), ``"waiting"`` (created, waiting for an admin to
install it) and ``"installed"``. Tokens and client secrets never leave the
credential store: the agent's record and every response hold only the app id,
handle, team name and, for its Managers, the install link.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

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
#: Where Slack sends each agent app's events.
EVENTS_PATH = "/v1/omni-agents/{agent_id}/slack/events"
#: How old a signed request may be, so a captured one can't be replayed later.
SIGNATURE_MAX_AGE_SECONDS = 300
#: The agent block key holding the app's public state.
SLACK_APP_KEY = "slack_app"
#: The credential store provider; each agent's app is one account under :data:`SECRET_HOLDER`.
SECRET_PROVIDER = "slack-agent-app"
#: The app belongs to the agent, not a person, so it outlives a change of owner.
SECRET_HOLDER = "omni-agent"
#: The agent's Slack-filed tasks whose questions and result go back to their threads.
FOLLOWS_PROVIDER = "slack-agent-app-follows"
#: How many tasks one agent's threads follow at once, the oldest dropped past it.
FOLLOWS_MAX = 100
#: The most JSON a follows row holds, so it stays within a MySQL TEXT column once
#: encrypted and encoded; the oldest follows are dropped past it.
FOLLOWS_MAX_BYTES = 32_000
BOT_SCOPES = (
    "app_mentions:read",
    "channels:history",
    "chat:write",
    "groups:history",
    "im:history",
    "im:read",
    "im:write",
    "users:read",
    # People are matched to their Omnigent account by their Slack email.
    "users:read.email",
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


def manifest(name: str, redirect_url: str, events_url: str) -> dict[str, Any]:
    """The app manifest for an agent called *name*, sending its events to *events_url*."""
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
            "event_subscriptions": {"request_url": events_url, "bot_events": list(BOT_EVENTS)},
            # Socket Mode needs an app-level token, which only Slack's own pages mint.
            "socket_mode_enabled": False,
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


#: ``users.info`` flags of people the agent won't take work from.
_NOT_A_MEMBER = (
    "deleted",
    "is_app_user",
    "is_bot",
    "is_restricted",
    "is_stranger",
    "is_ultra_restricted",
)


def verify_signature(
    signing_secret: str, timestamp: str, body: bytes, signature: str, *, now: float
) -> bool:
    """Whether *signature* is Slack's v0 signature of *body*, made recently."""
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    if not signing_secret or abs(now - sent_at) > SIGNATURE_MAX_AGE_SECONDS:
        return False
    base = b"v0:" + timestamp.encode() + b":" + body
    expected = "v0=" + hmac.new(signing_secret.encode(), base, hashlib.sha256).hexdigest()
    # As bytes: a header can carry characters a str comparison raises on.
    return hmac.compare_digest(expected.encode(), signature.encode("utf-8", "replace"))


@dataclass(frozen=True)
class AppCredentials:
    """What handling an installed app's events needs; secrets are kept out of ``repr``."""

    app_id: str
    team_id: str | None
    signing_secret: str = field(repr=False)
    bot_token: str | None = field(repr=False)


class SlackApiError(OmnigentError):
    """Slack answered ``ok: false``, or couldn't be reached.

    :ivar slack_error: Slack's error code, such as ``channel_not_found``; ``None``
        when Slack couldn't be reached or didn't say.
    """

    slack_error: str | None = None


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
        self._follows_lock = threading.Lock()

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

    def events_url(self, base_url: str, agent_id: str) -> str:
        """The agent app's events URL, on the same public origin as the install callback."""
        parts = urlsplit(self.redirect_url(base_url))
        return f"{parts.scheme}://{parts.netloc}" + EVENTS_PATH.format(agent_id=agent_id)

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
            refused = SlackApiError(
                f"Slack refused {method}: {error or 'unknown error'}",
                code=ErrorCode.CONFLICT,
            )
            refused.slack_error = error if isinstance(error, str) else None
            raise refused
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
            data={
                "manifest": json.dumps(
                    manifest(name, redirect, self.events_url(base_url, agent_id))
                )
            },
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

    def credentials(self, agent_id: str) -> AppCredentials | None:
        """The agent app's signing secret and bot token, or ``None`` without an app."""
        if self._secrets is None:
            return None
        row = self._secrets.get(
            SECRET_HOLDER, SECRET_PROVIDER, account_id=agent_id, with_secret=True
        )
        stored = row.secret if row is not None else None
        app_id = row.metadata.get("app_id") if row is not None else None
        if not stored or not isinstance(app_id, str) or not stored.get("signing_secret"):
            return None
        team_id = row.metadata.get("team_id") if row is not None else None
        token = stored.get("bot_token")
        return AppCredentials(
            app_id=app_id,
            team_id=team_id if isinstance(team_id, str) else None,
            signing_secret=str(stored["signing_secret"]),
            bot_token=token if isinstance(token, str) and token else None,
        )

    async def member_email(self, token: str, user: str, team_id: str) -> str | None:
        """The Slack email of a full member of *team_id*, the app's own workspace.

        ``None`` for guests, bots, deactivated people and anyone from another
        workspace, such as a Slack Connect partner, whose admins set its emails.
        """
        info = (await self._call("users.info", token=token, data={"user": user})).get("user")
        if not isinstance(info, dict) or info.get("team_id") != team_id:
            return None
        if any(info.get(flag) for flag in _NOT_A_MEMBER):
            return None
        email = (info.get("profile") or {}).get("email")
        return email.strip().casefold() if isinstance(email, str) and email.strip() else None

    async def reply(self, token: str, channel: str, thread_ts: str, text: str) -> None:
        """Post *text* in the thread as the agent's bot."""
        await self._call(
            "chat.postMessage",
            token=token,
            data={"channel": channel, "thread_ts": thread_ts, "text": text},
        )

    async def permalink(self, token: str, channel: str, ts: str) -> str | None:
        """The message's link, for the task's details; ``None`` if Slack won't say."""
        try:
            found = await self._call(
                "chat.getPermalink", token=token, data={"channel": channel, "message_ts": ts}
            )
        except SlackApiError:
            return None
        link = found.get("permalink")
        return link if isinstance(link, str) and link.startswith("https://") else None

    def forget(self, agent_id: str) -> None:
        """Drop the agent's app credentials, so it can be added again."""
        if self._secrets is not None:
            self._secrets.delete(SECRET_HOLDER, SECRET_PROVIDER, account_id=agent_id)
            with self._follows_lock:
                self._secrets.delete(SECRET_HOLDER, FOLLOWS_PROVIDER, account_id=agent_id)

    # -- Threads waiting on their task's questions and result ----------------------
    #
    # Kept encrypted, like the tokens: they name who asked and where. One row per
    # agent, rewritten whole under a lock. The lock is per process, so with several
    # replicas a follow added on one while another rewrites the row can be lost.

    def follows(self, agent_id: str) -> list[dict[str, Any]]:
        """The agent's followed tasks, oldest first."""
        if self._secrets is None:
            return []
        row = self._secrets.get(
            SECRET_HOLDER, FOLLOWS_PROVIDER, account_id=agent_id, with_secret=True
        )
        found = (row.secret or {}).get("follows") if row is not None else None
        return [f for f in found if isinstance(f, dict)] if isinstance(found, list) else []

    def _write_follows(self, agent_id: str, follows: list[dict[str, Any]]) -> None:
        assert self._secrets is not None
        if not follows:
            self._secrets.delete(SECRET_HOLDER, FOLLOWS_PROVIDER, account_id=agent_id)
            return
        kept = follows[-FOLLOWS_MAX:]
        while len(kept) > 1 and len(json.dumps(kept).encode()) > FOLLOWS_MAX_BYTES:
            kept = kept[1:]
        self._secrets.upsert(
            SECRET_HOLDER,
            FOLLOWS_PROVIDER,
            account_id=agent_id,
            secret={"follows": kept},
            metadata={},
        )

    def add_follow(self, agent_id: str, follow: dict[str, Any]) -> None:
        """Follow a task filed from a thread, so its questions and result go back there."""
        if self._secrets is None:
            return
        with self._follows_lock:
            kept = [f for f in self.follows(agent_id) if f.get("ticket_id") != follow["ticket_id"]]
            self._write_follows(agent_id, [*kept, follow])

    def update_follow(self, agent_id: str, ticket_id: str, **changes: Any) -> None:
        if self._secrets is None:
            return
        with self._follows_lock:
            follows = self.follows(agent_id)
            for follow in follows:
                if follow.get("ticket_id") == ticket_id:
                    follow.update(changes)
            self._write_follows(agent_id, follows)

    def drop_follows(self, agent_id: str, ticket_ids: set[str] | None = None) -> None:
        """Stop following *ticket_ids*, or every task of the agent's when ``None``."""
        if self._secrets is None:
            return
        with self._follows_lock:
            kept = (
                []
                if ticket_ids is None
                else [f for f in self.follows(agent_id) if f.get("ticket_id") not in ticket_ids]
            )
            self._write_follows(agent_id, kept)

    def followed_agents(self) -> list[str]:
        """The agents in the current workspace with tasks followed."""
        if self._secrets is None:
            return []
        rows = self._secrets.list_all(provider=FOLLOWS_PROVIDER)
        return [row.account_id for row in rows if row.user_id == SECRET_HOLDER]

    def follow_workspaces(self) -> list[int]:
        """The workspaces with any agent's tasks followed."""
        if self._secrets is None:
            return []
        return self._secrets.workspaces_with(FOLLOWS_PROVIDER)


__all__ = [
    "BOT_EVENTS",
    "BOT_SCOPES",
    "CALLBACK_PATH",
    "CONFIG_TOKEN_ENV",
    "EVENTS_PATH",
    "FOLLOWS_MAX",
    "FOLLOWS_MAX_BYTES",
    "FOLLOWS_PROVIDER",
    "REDIRECT_URL_ENV",
    "SECRET_HOLDER",
    "SECRET_PROVIDER",
    "SIGNATURE_MAX_AGE_SECONDS",
    "SLACK_API_BASE",
    "SLACK_APP_KEY",
    "AppCredentials",
    "SlackApiError",
    "SlackApps",
    "handle_for",
    "manifest",
    "public_state",
    "verify_signature",
]
