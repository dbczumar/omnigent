"""A task filed through an agent's own Slack app tells its thread its questions and result.

Runs through the real server app against the fake Slack Web API of
``test_omni_agent_slack_app_events``: Bob mentions Alice's shared agent, and the
follower posts, as the agent's bot, what the task later asks and its result.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import pytest

from omnigent.omni_agents import slack_tags
from omnigent.omni_agents.slack_app import (
    FOLLOWS_MAX,
    FOLLOWS_MAX_BYTES,
    FOLLOWS_PROVIDER,
    SECRET_HOLDER,
    SlackApiError,
    SlackApps,
)
from omnigent.omni_agents.slack_app_events import SLACK_MESSAGE_MAX_CHARS, result_text
from omnigent.omni_agents.slack_app_follows import (
    FOLLOW_MAX_AGE_SECONDS,
    AppThreadFollower,
    new_follow,
)
from omnigent.server.omni_agents import OmniAgentService
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_sharing import BOB, _as, _start_thread
from tests.server.test_omni_agent_slack_app import BOT_TOKEN, SIGNING_SECRET
from tests.server.test_omni_agent_slack_app_events import (
    FakeWorkspace,
    _deliver,
    _event,
    _installed_agent,
    _multi_user,
    _replies,
    workspace,  # noqa: F401
)
from tests.server.test_omni_agent_slack_tags import FINAL

QUESTION = "Should the notes cover the <!channel> beta features too?"
RESULT = FINAL + " Questions & edits go to <@U0CAROL>."


def test_a_long_result_fits_one_slack_message() -> None:
    text = result_text("<b>" + "every change merged this week. " * 200)
    assert text.startswith("&lt;b&gt;every") and text.endswith("\n\n[truncated]")
    assert len(text) <= SLACK_MESSAGE_MAX_CHARS


def _follower(client: Any) -> AppThreadFollower:
    return client._transport.app.state.omni_agent_slack_follower


def _apps(client: Any) -> SlackApps:
    return _follower(client)._slack_apps


async def _file(client: Any, slack: FakeWorkspace, agent: dict[str, Any], **event: Any) -> str:
    """File a message from Bob; the filed task's id."""
    before = len(slack.replies)
    sent = await _deliver(
        client, agent["id"], _event(event.pop("event_id"), user="U0BOB", **event)
    )
    assert sent.status_code == 200, sent.text
    [reply] = (await _replies(slack, before + 1))[before:]
    assert reply["text"].startswith("On it: "), reply
    return _apps(client).follows(agent["id"])[-1]["ticket_id"]


async def _patch(client: Any, agent: dict[str, Any], ticket_id: str, **body: Any) -> None:
    patched = await client.patch(
        f"/v1/projects/{agent['project_id']}/tickets/{ticket_id}", headers=_as(ALICE), json=body
    )
    assert patched.status_code == 200, patched.text


async def test_a_filed_tasks_question_then_result_go_back_to_its_thread_once(
    client_for: Any,  # noqa: F811
    workspace: FakeWorkspace,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    client = _multi_user(client_for)
    unregister = _register(client)
    try:
        agent = await _installed_agent(client)
        await _start_thread(client, BOB, agent)
        thread = "1700000000.000050"
        ticket_id = await _file(
            client,
            workspace,
            agent,
            event_id="Ev0NOTES",
            type="app_mention",
            text="<@U0BOT> Draft the release notes",
            thread_ts=thread,
        )
        [follow] = _apps(client).follows(agent["id"])
        assert follow["user_id"] == BOB and follow["channel"] == "C0CHAN"
        assert follow["thread_ts"] == thread
        url = follow["task_url"]

        # Nothing new yet: the thread hears nothing.
        follower = _follower(client)
        await follower.follow_once()
        assert len(workspace.replies) == 1

        await _patch(
            client, agent, ticket_id, add_labels=[{"key": "needs-human"}], comment=QUESTION
        )
        await follower.follow_once()
        await follower.follow_once()
        asked = workspace.replies[1:]
        assert len(asked) == 1, asked
        assert asked[0]["channel"] == "C0CHAN" and asked[0]["thread_ts"] == thread
        # Escaped, so the question can't ping the channel.
        assert asked[0]["text"] == (
            ":question: Should the notes cover the &lt;!channel&gt; beta features too?\n"
            f"Answer it in the task: {url}"
        )
        posts = [c for c in workspace.calls if c[0] == "chat.postMessage"]
        assert {auth for _, _, auth in posts} == {f"Bearer {BOT_TOKEN}"}

        # Restarted, the server picks the thread back up from what it stored.
        await _patch(client, agent, ticket_id, stage_id="done", comment=RESULT, final=True)
        restarted = AppThreadFollower(
            client._transport.app, _apps(client), OmniAgentService(_project_store(client))
        )
        await restarted.follow_once()
        await restarted.follow_once()
        told = workspace.replies[2:]
        assert len(told) == 1, told
        assert told[0]["thread_ts"] == thread
        assert told[0]["text"] == FINAL + " Questions &amp; edits go to &lt;@U0CAROL&gt;."
        assert _apps(client).follows(agent["id"]) == []
        assert _apps(client).followed_agents() == []

        logged = caplog.text
        assert BOT_TOKEN not in logged and SIGNING_SECRET not in logged
    finally:
        for stop in unregister:
            stop()


async def test_a_dm_reply_under_a_followed_task_points_to_the_task(
    client_for: Any,  # noqa: F811
    workspace: FakeWorkspace,  # noqa: F811
) -> None:
    client = _multi_user(client_for)
    unregister = _register(client)
    try:
        agent = await _installed_agent(client)
        await _start_thread(client, BOB, agent)
        dm = {"type": "message", "channel_type": "im", "channel": "D0BOB"}
        await _file(client, workspace, agent, event_id="Ev0DM", text="Book the room", **dm)
        [follow] = _apps(client).follows(agent["id"])
        answered = await _deliver(
            client,
            agent["id"],
            _event(
                "Ev0ANSWER",
                user="U0BOB",
                text="Room 4, please",
                ts="1700000000.000900",
                thread_ts=follow["thread_ts"],
                **dm,
            ),
        )
        assert answered.status_code == 200, answered.text
        [_, pointed] = await _replies(workspace, 2)
        assert pointed["text"] == f"Answer it in the task: {follow['task_url']}"
        # Not filed as a task of its own.
        assert len(_apps(client).follows(agent["id"])) == 1
    finally:
        for stop in unregister:
            stop()


async def test_follows_expire_and_end_with_the_agents_app(
    client_for: Any,  # noqa: F811
    workspace: FakeWorkspace,  # noqa: F811
) -> None:
    client = _multi_user(client_for)
    unregister = _register(client)
    try:
        agent = await _installed_agent(client)
        await _start_thread(client, BOB, agent)
        apps = _apps(client)
        first = await _file(
            client, workspace, agent, event_id="Ev0OLD", type="app_mention", text="<@U0BOT> Old"
        )
        await _patch(client, agent, first, add_labels=[{"key": "needs-human"}], comment=QUESTION)
        follower = _follower(client)
        # A month on, the thread isn't waited on any more; nothing is posted.
        await follower.follow_once(now=time.time() + FOLLOW_MAX_AGE_SECONDS + 60)
        assert apps.follows(agent["id"]) == [] and len(workspace.replies) == 1

        await _file(
            client, workspace, agent, event_id="Ev0NEW", type="app_mention", text="<@U0BOT> New"
        )
        assert apps.followed_agents() == [agent["id"]]
        # Removing the app (as "Start over" and a reinstall do) ends its follows.
        apps.forget(agent["id"])
        assert apps._secrets is not None
        assert apps._secrets.get(SECRET_HOLDER, FOLLOWS_PROVIDER, account_id=agent["id"]) is None
        # A follow left without the app's token is dropped unread.
        apps.add_follow(agent["id"], new_follow(first, BOB, "C0CHAN", "1.1", "http://test/t"))
        await follower.follow_once()
        assert len(workspace.replies) == 2 and apps.follows(agent["id"]) == []
    finally:
        for stop in unregister:
            stop()


async def test_one_bad_task_holds_up_none_and_lost_access_ends_a_follow(
    client_for: Any,  # noqa: F811
    workspace: FakeWorkspace,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _multi_user(client_for)
    unregister = _register(client)
    try:
        agent = await _installed_agent(client)
        await _start_thread(client, BOB, agent)
        apps, follower = _apps(client), _follower(client)
        broken = await _file(
            client, workspace, agent, event_id="Ev0BAD", type="app_mention", text="<@U0BOT> Bad"
        )
        fine = await _file(
            client, workspace, agent, event_id="Ev0OK", type="app_mention", text="<@U0BOT> Fine"
        )
        real_status = slack_tags.tag_status

        def status(factory: Any, allowed: Any, user_id: str, ticket_id: str) -> dict:
            if ticket_id == broken:
                raise RuntimeError("this task's record is damaged")
            return real_status(factory, allowed, user_id, ticket_id)

        monkeypatch.setattr(slack_tags, "tag_status", status)
        await _patch(client, agent, fine, stage_id="done", comment=FINAL, final=True)
        await follower.follow_once()
        await follower.follow_once()
        assert [r["text"] for r in workspace.replies[2:]] == [FINAL]
        assert [f["ticket_id"] for f in apps.follows(agent["id"])] == [broken]

        # Only one replica follows an agent, so each post is made once.
        unowned = AppThreadFollower(
            client._transport.app, apps, OmniAgentService(_project_store(client))
        )

        async def owns_none(project_ids: Any) -> list[str]:
            return []

        unowned.start(owned_projects=owns_none)
        monkeypatch.setattr(slack_tags, "tag_status", real_status)
        await _patch(client, agent, broken, add_labels=[{"key": "needs-human"}], comment=QUESTION)
        await unowned.follow_once()
        await unowned.stop()
        assert len(workspace.replies) == 3

        # Bob is now only a Viewer: the thread hears nothing more of it.
        shares = f"/v1/projects/{agent['project_id']}/factory/shares/{BOB}"
        lowered = await client.put(shares, headers=_as(ALICE), json={"level": "viewer"})
        assert lowered.status_code == 200, lowered.text
        await follower.follow_once()
        assert len(workspace.replies) == 3 and apps.follows(agent["id"]) == []
    finally:
        for stop in unregister:
            stop()


async def test_a_thread_slack_says_is_gone_is_no_longer_followed(
    client_for: Any,  # noqa: F811
    workspace: FakeWorkspace,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _multi_user(client_for)
    unregister = _register(client)
    try:
        agent = await _installed_agent(client)
        await _start_thread(client, BOB, agent)
        apps, follower = _apps(client), _follower(client)
        ticket_id = await _file(
            client, workspace, agent, event_id="Ev0GONE", type="app_mention", text="<@U0BOT> Go"
        )
        await _patch(
            client, agent, ticket_id, add_labels=[{"key": "needs-human"}], comment=QUESTION
        )
        error = "ratelimited"

        async def refuse(*_args: Any) -> None:
            refused = SlackApiError("Slack refused chat.postMessage")
            refused.slack_error = error
            raise refused

        monkeypatch.setattr(apps, "reply", refuse)
        # A passing refusal keeps the thread followed; the question isn't asked twice.
        await follower.follow_once()
        assert [f["ticket_id"] for f in apps.follows(agent["id"])] == [ticket_id]
        error = "channel_not_found"
        await _patch(client, agent, ticket_id, stage_id="done", comment=FINAL, final=True)
        await follower.follow_once()
        assert apps.follows(agent["id"]) == []
    finally:
        for stop in unregister:
            stop()


def _project_store(client: Any) -> Any:
    return _follower(client)._service._projects


def test_a_follows_row_drops_its_oldest_to_stay_small(tmp_path: Any) -> None:
    from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore
    from tests.server.test_databricks_store import SecretBox

    apps = SlackApps(CredentialStore(f"sqlite:///{tmp_path}/c.db", SecretBox("k")), None)
    url = "https://omnigent.example.com/projects/" + "p" * 400
    for n in range(150):
        apps.add_follow("a1", new_follow(f"t{n}", f"person{n}@example.com", "C1", "1.1", url))
    kept = apps.follows("a1")
    # Past the byte cap well before the count cap.
    assert kept[-1]["ticket_id"] == "t149" and 1 < len(kept) < FOLLOWS_MAX
    assert len(json.dumps(kept).encode()) <= FOLLOWS_MAX_BYTES


def test_the_follower_stops_and_restarts_across_event_loops() -> None:
    """An app served again on a new loop neither awaits nor keeps the old loop's task."""
    import asyncio
    import threading

    follower = AppThreadFollower(object(), object(), object(), interval=3600)  # type: ignore[arg-type]
    loop_a = asyncio.new_event_loop()
    thread = threading.Thread(target=loop_a.run_forever, daemon=True)
    thread.start()
    try:

        async def start_on_a() -> asyncio.Task[None]:
            follower.start()
            assert follower._task is not None
            return follower._task

        old = asyncio.run_coroutine_threadsafe(start_on_a(), loop_a).result(5)

        async def on_b() -> asyncio.Task[None]:
            follower.start()  # The stale task is replaced with one on this loop.
            fresh = follower._task
            assert fresh is not None and fresh is not old
            assert fresh.get_loop() is asyncio.get_running_loop()
            await follower.stop()
            await follower.stop()  # A second stop is a no-op.
            return fresh

        fresh = asyncio.run(on_b())
        assert fresh.cancelled()
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loop_a).result(5)
        assert old.cancelled()

        asyncio.run_coroutine_threadsafe(start_on_a(), loop_a).result(5)
        asyncio.run(follower.stop())  # Started on A, stopped from B: cancelled on A, no raise.
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loop_a).result(5)
    finally:
        loop_a.call_soon_threadsafe(loop_a.stop)
        thread.join(5)
        loop_a.close()
