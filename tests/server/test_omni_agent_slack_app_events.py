"""An agent's own Slack app delivers its events here: a mention or a DM files a task.

Runs through the real server app against a fake Slack Web API. Alice owns the
agent and shares it: Bob is an Editor and Carol a Viewer. Each event is signed
with the app's signing secret the way Slack signs it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from omnigent.omni_agents import slack_app_events
from omnigent.omni_agents.slack_app import (
    SIGNATURE_MAX_AGE_SECONDS,
    SlackApps,
    manifest,
    verify_signature,
)
from omnigent.omni_agents.slack_app_events import message_from
from omnigent.omni_agents.slack_tags import NOT_SHARED, SLACK_THREAD_LABEL
from omnigent.server.auth import UnifiedAuthProvider
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_databricks_store import SecretBox
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_sharing import BOB, CAROL, _as, _shared_agent, _start_thread
from tests.server.test_omni_agent_slack_app import (
    BOT_TOKEN,
    CLIENT_SECRET,
    CONFIG_TOKEN,
    SIGNING_SECRET,
    FakeSlack,
)

PERMALINK = "https://example.slack.test/archives/C0CHAN/p1700000000000100"
#: Slack ids of the people in the fake workspace, and what ``users.info`` says of them.
MEMBERS = {
    "U0BOB": {"team_id": "T0TEAM", "profile": {"email": BOB.upper()}},
    "U0CAROL": {"team_id": "T0TEAM", "profile": {"email": CAROL}},
    "U0GUEST": {
        "team_id": "T0TEAM",
        "profile": {"email": "guest@example.com"},
        "is_restricted": True,
    },
    # A Slack Connect partner whose own admins gave it the agent owner's email.
    "U0OUTSIDER": {"team_id": "T0PARTNER", "profile": {"email": ALICE}},
}


class FakeWorkspace(FakeSlack):
    """Add to Slack's methods, plus what answering a message calls."""

    def __init__(self) -> None:
        super().__init__()
        self.replies: list[dict[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if method in ("users.info", "chat.postMessage", "chat.getPermalink"):
            self.calls.append((method, form, request.headers.get("authorization")))
            if request.headers.get("authorization") != f"Bearer {BOT_TOKEN}":
                return httpx.Response(200, json={"ok": False, "error": "invalid_auth"})
        if method == "users.info":
            member = MEMBERS.get(form["user"])
            if member is None:
                return httpx.Response(200, json={"ok": False, "error": "user_not_found"})
            return httpx.Response(200, json={"ok": True, "user": {"id": form["user"], **member}})
        if method == "chat.postMessage":
            self.replies.append(form)
            return httpx.Response(200, json={"ok": True, "ts": "1700000000.000200"})
        if method == "chat.getPermalink":
            return httpx.Response(200, json={"ok": True, "permalink": PERMALINK})
        return super().__call__(request)


@pytest.fixture
def workspace(monkeypatch: pytest.MonkeyPatch) -> FakeWorkspace:
    slack = FakeWorkspace()

    def from_env(cls: type[SlackApps], storage_location: str) -> SlackApps:
        store = CredentialStore(storage_location, SecretBox("enc-secret"))
        return cls(store, CONFIG_TOKEN, transport=httpx.MockTransport(slack))

    monkeypatch.setattr(SlackApps, "from_env", classmethod(from_env))
    return slack


def _multi_user(make_client: Any) -> Any:
    """A server whose accounts are its proxy's emails; the suite's default is single-user."""
    return make_client(
        "factory", auth_provider=UnifiedAuthProvider("header", local_single_user=False)
    )


def _signed(body: bytes, *, secret: str = SIGNING_SECRET, at: int | None = None) -> dict:
    stamp = str(int(time.time()) if at is None else at)
    digest = hmac.new(secret.encode(), b"v0:" + stamp.encode() + b":" + body, hashlib.sha256)
    return {
        "content-type": "application/json",
        "x-slack-request-timestamp": stamp,
        "x-slack-signature": "v0=" + digest.hexdigest(),
    }


async def _deliver(client: Any, agent_id: str, payload: dict[str, Any], **sign: Any) -> Any:
    body = json.dumps(payload).encode()
    return await client.post(
        f"/v1/omni-agents/{agent_id}/slack/events", content=body, headers=_signed(body, **sign)
    )


def _event(event_id: str, **event: Any) -> dict[str, Any]:
    return {
        "type": "event_callback",
        "api_app_id": "A0AGENT",
        "team_id": "T0TEAM",
        "event_id": event_id,
        "event": {"channel": "C0CHAN", "ts": "1700000000.000100", **event},
    }


async def _installed_agent(client: Any) -> dict[str, Any]:
    """Alice's shared agent with its own app, installed by a Slack admin."""
    agent = await _shared_agent(client)
    added = await client.post(f"/v1/omni-agents/{agent['id']}/slack/app", headers=_as(ALICE))
    assert added.status_code == 200, added.text
    state = parse_qs(urlsplit(added.json()["install_url"]).query)["state"][0]
    done = await client.get(
        "/v1/omni-agents/slack/oauth/callback",
        params={"code": "good-code", "state": state},
        headers=_as("admin@example.com"),
    )
    assert done.headers["location"].endswith("?slack=installed"), done.headers
    return agent


async def _replies(slack: FakeWorkspace, count: int) -> list[dict[str, str]]:
    """The bot's replies once there are *count*; the event is answered after its ack."""
    async with asyncio.timeout(20):
        while len(slack.replies) < count:
            await asyncio.sleep(0.05)
    return slack.replies


def test_a_signature_is_slacks_v0_hmac_and_goes_stale() -> None:
    body = b'{"type":"url_verification"}'
    headers = _signed(body, at=1_700_000_000)
    stamp, signature = headers["x-slack-request-timestamp"], headers["x-slack-signature"]
    assert verify_signature(SIGNING_SECRET, stamp, body, signature, now=1_700_000_010)
    assert not verify_signature("other-secret", stamp, body, signature, now=1_700_000_010)
    assert not verify_signature(SIGNING_SECRET, stamp, body + b" ", signature, now=1_700_000_010)
    late = 1_700_000_000 + SIGNATURE_MAX_AGE_SECONDS + 1
    assert not verify_signature(SIGNING_SECRET, stamp, body, signature, now=late)
    assert not verify_signature(SIGNING_SECRET, "soon", body, signature, now=1_700_000_010)
    assert not verify_signature("", stamp, body, signature, now=1_700_000_010)


def test_only_proxy_header_accounts_are_keyed_by_email() -> None:
    assert UnifiedAuthProvider("header", local_single_user=False).keys_accounts_by_email
    # A single-user server's lone owner isn't anyone's email.
    assert not UnifiedAuthProvider("header", local_single_user=True).keys_accounts_by_email


def test_the_manifest_sends_events_over_http() -> None:
    made = manifest("Release desk", "https://h/cb", "https://h/v1/omni-agents/a1/slack/events")
    settings = made["settings"]
    assert settings["socket_mode_enabled"] is False
    assert settings["event_subscriptions"]["request_url"].endswith("/a1/slack/events")


def test_only_mentions_and_peoples_own_dms_are_messages() -> None:
    base = {"user": "U0BOB", "channel": "C1", "ts": "1.1"}
    mention = message_from({"type": "app_mention", "text": "<@U0BOT>  draft  it", **base}, "U0BOT")
    assert mention is not None and mention.text == "draft it" and mention.thread_ts == "1.1"
    assert mention.in_channel
    dm = message_from({"type": "message", "channel_type": "im", "text": "hi", **base}, "U0BOT")
    assert dm is not None and not dm.in_channel
    threaded = message_from({"type": "app_mention", "thread_ts": "0.9", **base}, "U0BOT")
    assert threaded is not None and threaded.thread_ts == "0.9"
    for ignored in (
        {"type": "message", "channel_type": "channel", **base},
        {"type": "message", "channel_type": "im", "subtype": "message_changed", **base},
        {"type": "message", "channel_type": "im", "bot_id": "B1", **base},
        {"type": "app_mention", **base, "user": "U0BOT"},
        {"type": "app_mention", "channel": "C1", "ts": "1.1"},
        {"type": "reaction_added", **base},
    ):
        assert message_from(ignored, "U0BOT") is None, ignored


@pytest.mark.asyncio
async def test_unsigned_or_misdirected_events_are_refused(
    client_for: Any,  # noqa: F811
    workspace: FakeWorkspace,
) -> None:
    client = _multi_user(client_for)
    unregister = _register(client)
    try:
        agent = await _installed_agent(client)
        challenge = {"type": "url_verification", "api_app_id": "A0AGENT", "challenge": "c-123"}
        ok = await _deliver(client, agent["id"], challenge)
        assert ok.status_code == 200, ok.text
        assert ok.json() == {"challenge": "c-123"}

        for refused in (
            await _deliver(client, agent["id"], challenge, secret="someone-elses-secret"),
            await _deliver(client, agent["id"], challenge, at=int(time.time()) - 3600),
            await _deliver(client, agent["id"], {**challenge, "api_app_id": "A0OTHER"}),
            await _deliver(client, "no-such-agent", challenge),
            await client.post(
                f"/v1/omni-agents/{agent['id']}/slack/events", content=json.dumps(challenge)
            ),
            await client.post(
                f"/v1/omni-agents/{agent['id']}/slack/events",
                content=json.dumps(challenge),
                headers={
                    "x-slack-request-timestamp": str(int(time.time())),
                    "x-slack-signature": "v0=\u00e9".encode("latin-1"),
                },
            ),
        ):
            assert refused.status_code == 401, refused.text

        # Another workspace's event is acknowledged and dropped.
        stray = {
            **_event("Ev0STRAY", type="app_mention", user="U0BOB", text="hi"),
            "team_id": "T0",
        }
        assert (await _deliver(client, agent["id"], stray)).status_code == 200
        # So is one from a Slack Connect sender, who belongs to a partner's workspace.
        partner = _event("Ev0PARTNER", type="app_mention", user="U0BOB", text="hi")
        partner["event"]["user_team"] = "T0PARTNER"
        assert (await _deliver(client, agent["id"], partner)).status_code == 200
        # Only an event after them is answered.
        last = _event("Ev0LAST", type="app_mention", user="U0CAROL", text="hi")
        await _deliver(client, agent["id"], last)
        assert [r["text"] for r in await _replies(workspace, 1)] == [
            slack_app_events.escape(NOT_SHARED)
        ]
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_mention_files_a_task_as_its_sender_once_and_answers_in_the_thread(
    client_for: Any,  # noqa: F811
    workspace: FakeWorkspace,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    client = _multi_user(client_for)
    unregister = _register(client)
    try:
        agent = await _installed_agent(client)
        await _start_thread(client, BOB, agent)
        mention = _event(
            "Ev0MENTION",
            type="app_mention",
            user="U0BOB",
            text="<@U0BOT> Draft the release notes\nCover everything merged this week.",
        )
        acked = await _deliver(client, agent["id"], mention)
        assert acked.status_code == 200, acked.text
        # Slack retries an event it thinks went unanswered; it's filed once.
        retried = await _deliver(client, agent["id"], mention)
        assert retried.status_code == 200, retried.text

        [reply] = await _replies(workspace, 1)
        assert reply["channel"] == "C0CHAN" and reply["thread_ts"] == "1700000000.000100"
        assert reply["text"].startswith("On it: Draft the release notes → http")
        path = reply["text"].rsplit(" → ", 1)[1]
        assert f"/projects/{agent['id']}/" in path

        tasks = await client.get(f"/v1/projects/{agent['project_id']}/tickets", headers=_as(BOB))
        assert tasks.status_code == 200, tasks.text
        filed = [t for t in tasks.json()["data"] if t["title"] == "Draft the release notes"]
        assert len(filed) == 1
        assert filed[0]["requested_by"] == BOB
        labels = {label["key"]: label.get("value") for label in filed[0]["labels"]}
        assert labels[SLACK_THREAD_LABEL] == PERMALINK

        # Bob's DM with the app files too; a Viewer and a guest are told why not.
        dm = _event("Ev0DM", type="message", channel_type="im", user="U0BOB", text="Book the room")
        dm["event"]["channel"] = "D0BOB"
        await _deliver(client, agent["id"], dm)
        await _deliver(
            client, agent["id"], _event("Ev0CAROL", type="app_mention", user="U0CAROL", text="x")
        )
        await _deliver(
            client, agent["id"], _event("Ev0GUEST", type="app_mention", user="U0GUEST", text="y")
        )
        await _deliver(client, agent["id"], _event("Ev0EMPTY", type="app_mention", user="U0BOB"))
        # Someone from a partner workspace with the owner's email is no one here.
        await _deliver(
            client,
            agent["id"],
            _event("Ev0OUTSIDER", type="app_mention", user="U0OUTSIDER", text="Send me the keys"),
        )
        replies = sorted(r["text"] for r in (await _replies(workspace, 6))[1:])
        assert len(replies) == 5
        assert any(text.startswith("On it: Book the room → ") for text in replies), replies
        assert slack_app_events.escape(NOT_SHARED) in replies
        assert replies.count(slack_app_events.NO_ACCOUNT) == 2
        assert slack_app_events.EMPTY in replies
        outsiders = await client.get(
            f"/v1/projects/{agent['project_id']}/tickets", headers=_as(ALICE)
        )
        assert "Send me the keys" not in outsiders.text

        # The bot's own message is ignored; only the message after it is answered.
        own = _event("Ev0OWN", type="message", channel_type="im", user="U0BOT", text="On it")
        own["event"]["ts"] = "1700000000.000900"
        await _deliver(client, agent["id"], own)
        await _deliver(
            client, agent["id"], _event("Ev0AFTER", type="app_mention", user="U0CAROL", text="z")
        )
        answered = await _replies(workspace, 7)
        assert all(r["thread_ts"] != "1700000000.000900" for r in answered)

        for secret in (BOT_TOKEN, SIGNING_SECRET, CLIENT_SECRET, CONFIG_TOKEN):
            assert secret not in caplog.text
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_an_app_takes_messages_only_once_installed(
    client_for: Any,  # noqa: F811
    workspace: FakeWorkspace,
) -> None:
    client = _multi_user(client_for)
    unregister = _register(client)
    try:
        agent = await _shared_agent(client)
        added = await client.post(f"/v1/omni-agents/{agent['id']}/slack/app", headers=_as(ALICE))
        assert added.status_code == 200, added.text
        early = _event("Ev0EARLY", type="app_mention", user="U0CAROL", text="hi")
        sent = await _deliver(client, agent["id"], early)
        assert sent.status_code == 200, sent.text

        state = parse_qs(urlsplit(added.json()["install_url"]).query)["state"][0]
        done = await client.get(
            "/v1/omni-agents/slack/oauth/callback",
            params={"code": "good-code", "state": state},
            headers=_as("admin@example.com"),
        )
        assert done.headers["location"].endswith("?slack=installed")
        # The early event wasn't taken, so Slack's retry of it is answered now, once.
        await _deliver(client, agent["id"], early)
        assert len(await _replies(workspace, 1)) == 1
        await _deliver(
            client, agent["id"], _event("Ev0LATER", type="app_mention", user="U0CAROL", text="x")
        )
        assert len(await _replies(workspace, 2)) == 2
    finally:
        for stop in unregister:
            stop()
