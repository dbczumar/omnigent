"""Tagging an Omni Agent: one ack or refusal per tag, then only questions and the result.

Drives the real ``OmnigentClient`` against ``respx`` routes for the two tag
endpoints, with a :class:`RecordingSlackClient` for Slack.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fakes import RecordingSlackClient, resolve_test_auth
from omnigent_slack.models import UserConfig
from omnigent_slack.omnigent import OmnigentClientPool
from omnigent_slack.service import SlackOmnigentService
from omnigent_slack.store import SQLiteStore
from omnigent_slack.tags import (
    TAG_MAX_CHARS,
    AgentTags,
    ack_text,
    question_text,
)

_SERVER = "http://omnigent.test"
_AGENT = "ag_omni_1"
_TICKET = "tk_1"
_TASK_PATH = f"/projects/{_AGENT}/T-7"
_TASK_URL = _SERVER + _TASK_PATH


class _Setup:
    def __init__(self) -> None:
        self.unconfigured: list[str] = []
        self.relogin: list[str] = []

    async def prompt_unconfigured(self, client: object, user_id: str, **kwargs: object) -> None:
        self.unconfigured.append(user_id)

    async def prompt_relogin(self, client: object, user_id: str, **kwargs: object) -> bool:
        self.relogin.append(user_id)
        return True


class _TagServer:
    """The two tag endpoints, with knobs for each scenario."""

    def __init__(self) -> None:
        self.tag_reply: dict[str, Any] = {
            "status": "filed",
            "task": {
                "id": _TICKET,
                "number": 7,
                "reference": "T-7",
                "title": "Fix <the> export & retry",
                "path": _TASK_PATH,
            },
        }
        self.tag_status = 200
        self.task: dict[str, Any] | None = {"done": False, "question": None, "result": None}
        self.tags: list[tuple[httpx.Headers, Any]] = []
        self.reads: list[httpx.Headers] = []

    def install(self, mock: respx.MockRouter) -> None:
        def tag(request: httpx.Request) -> httpx.Response:
            self.tags.append((request.headers, json.loads(request.content)))
            if self.tag_status != 200:
                return httpx.Response(self.tag_status, json={"error": {"code": "x"}})
            return httpx.Response(200, json=self.tag_reply)

        def read(request: httpx.Request) -> httpx.Response:
            self.reads.append(request.headers)
            if self.task is None:
                return httpx.Response(404, json={"error": {"code": "not_found"}})
            return httpx.Response(200, json={"object": "omni_agent.slack_task", **self.task})

        mock.post(f"{_SERVER}/v1/omni-agents/{_AGENT}/slack/tags").mock(side_effect=tag)
        mock.get(f"{_SERVER}/v1/omni-agents/{_AGENT}/slack/tasks/{_TICKET}").mock(side_effect=read)


async def _service(tmp_path: Path, setup: _Setup) -> tuple[SlackOmnigentService, AgentTags, Any]:
    store = SQLiteStore(tmp_path / "store.sqlite3")
    await store.initialize()
    await store.upsert_user_config(
        "T1", "U1", UserConfig(agent_id="ag_1", agent_name="x", workspace="", host_id="h1")
    )
    pool = OmnigentClientPool(auth_resolver=resolve_test_auth)
    tags = AgentTags(store=store, pool=pool, setup=setup, server_url=_SERVER, agent_id=_AGENT)  # type: ignore[arg-type]
    service = SlackOmnigentService(
        store=store,
        pool=pool,
        setup=setup,
        server_url=_SERVER,
        tags=tags,  # type: ignore[arg-type]
    )
    return service, tags, pool


async def _mention(
    service: SlackOmnigentService, client: Any, text: str, *, user: str = "U1"
) -> None:
    await service.handle_app_mention(
        body={"team_id": "T1", "event_id": f"Ev-{text[:8]}-{user}"},
        event={"channel": "C1", "ts": "100.1", "user": user, "text": f"<@B1> {text}"},
        client=client,
        context={"bot_user_id": "B1"},
    )


def _thread_texts(client: RecordingSlackClient) -> list[str]:
    return [post["text"] for post in client.posts if post.get("thread_ts") == "100.1"]


@respx.mock
async def test_a_tag_files_a_task_acks_once_then_posts_only_its_question_and_result(
    tmp_path: Path,
) -> None:
    server = _TagServer()
    server.install(respx.mock)
    setup = _Setup()
    service, tags, pool = await _service(tmp_path, setup)
    client = RecordingSlackClient()
    try:
        await _mention(service, client, "the export bug is back")
        headers, body = server.tags[0]
        # Filed as the tagger, with their own credential.
        assert (
            headers["authorization"].startswith("Bearer test-")
            and "U1" in headers["authorization"]
        )
        assert body == {
            "text": "the export bug is back",
            "thread_url": "https://slack.test/archives/C1/p100.1",
        }
        # No chat session was started for it.
        assert not service._turn_tasks
        ack = ack_text("Fix <the> export & retry", _TASK_URL)
        assert ack == f"On it: Fix &lt;the&gt; export &amp; retry → {_TASK_URL}"
        assert _thread_texts(client) == [ack]

        # Nothing new: nothing posted.
        await tags.follow_once(client)
        assert _thread_texts(client) == [ack]

        server.task = {
            "done": False,
            "question": {"key": "tk_1:4", "text": "Which export: CSV or PDF?"},
            "result": None,
        }
        await tags.follow_once(client)
        await tags.follow_once(client)
        asked = question_text("Which export: CSV or PDF?", _TASK_URL)
        assert _thread_texts(client) == [ack, asked]

        server.task = {
            "done": True,
            "question": None,
            "result": {"key": "ev_9", "text": "Fixed: the CSV export retries now."},
        }
        await tags.follow_once(client)
        await tags.follow_once(client)
        assert _thread_texts(client) == [ack, asked, "Fixed: the CSV export retries now."]
        assert len(server.reads) == 4  # once its result is posted, the task is no longer read
    finally:
        await service.shutdown()
        await pool.aclose_all()


class _AckFailsSlack(RecordingSlackClient):
    """Slack refuses the first post, as when the bot was removed from the channel."""

    def __init__(self) -> None:
        super().__init__()
        self.refused = 0

    async def chat_postMessage(self, **kwargs: Any) -> dict[str, Any]:
        if not self.refused:
            self.refused += 1
            raise RuntimeError("not_in_channel")
        return await super().chat_postMessage(**kwargs)


@respx.mock
async def test_a_filed_tag_whose_ack_fails_is_still_followed_and_not_refiled(
    tmp_path: Path,
) -> None:
    server = _TagServer()
    server.install(respx.mock)
    service, tags, pool = await _service(tmp_path, _Setup())
    client = _AckFailsSlack()
    try:
        await _mention(service, client, "the export bug is back")
        # Slack redelivers the same event; it isn't filed twice.
        await _mention(service, client, "the export bug is back")
        server.task = {"done": True, "question": None, "result": {"key": "r", "text": "Done."}}
        await tags.follow_once(client)
    finally:
        await service.shutdown()
        await pool.aclose_all()
    assert len(server.tags) == 1
    assert _thread_texts(client) == ["Done."]


@respx.mock
async def test_a_result_cant_ping_the_channel(tmp_path: Path) -> None:
    server = _TagServer()
    server.install(respx.mock)
    service, tags, pool = await _service(tmp_path, _Setup())
    client = RecordingSlackClient()
    try:
        await _mention(service, client, "the export bug is back")
        server.task = {
            "done": True,
            "question": None,
            "result": {"key": "r", "text": "<!channel> fixed by <@U2> & co"},
        }
        await tags.follow_once(client)
    finally:
        await service.shutdown()
        await pool.aclose_all()
    assert _thread_texts(client)[-1] == "&lt;!channel&gt; fixed by &lt;@U2&gt; &amp; co"


@respx.mock
async def test_losing_access_to_a_task_stops_following_it(tmp_path: Path) -> None:
    server = _TagServer()
    server.install(respx.mock)
    service, tags, pool = await _service(tmp_path, _Setup())
    client = RecordingSlackClient()
    try:
        await _mention(service, client, "the export bug is back")
        respx.mock.get(f"{_SERVER}/v1/omni-agents/{_AGENT}/slack/tasks/{_TICKET}").mock(
            return_value=httpx.Response(403, json={"error": {"code": "permission_denied"}})
        )
        await tags.follow_once(client)
        assert await tags._store.list_tag_follows() == []
    finally:
        await service.shutdown()
        await pool.aclose_all()


async def test_the_follower_keeps_going_when_a_pass_fails(tmp_path: Path) -> None:
    _unused, tags, pool = await _service(tmp_path, _Setup())
    passes = 0

    async def flaky(client: Any) -> None:
        nonlocal passes
        passes += 1
        if passes == 1:
            raise RuntimeError("database is locked")
        raise asyncio.CancelledError

    tags.follow_once = flaky  # type: ignore[method-assign]
    try:
        with pytest.raises(asyncio.CancelledError):
            await tags.run(RecordingSlackClient(), interval=0)
    finally:
        await pool.aclose_all()
    assert passes == 2


@respx.mock
async def test_a_dm_reply_under_a_followed_task_points_to_the_task_instead_of_filing(
    tmp_path: Path,
) -> None:
    server = _TagServer()
    server.install(respx.mock)
    service, _tags, pool = await _service(tmp_path, _Setup())
    client = RecordingSlackClient()

    async def dm(ts: str, text: str, thread_ts: str | None = None) -> None:
        event = {"channel": "D1", "channel_type": "im", "ts": ts, "user": "U1", "text": text}
        if thread_ts:
            event["thread_ts"] = thread_ts
        await service.handle_message(
            body={"team_id": "T1", "event_id": f"Ev-{ts}"},
            event=event,
            client=client,
            context={"bot_user_id": "B1"},
        )

    try:
        await dm("100.1", "the export bug is back")
        await dm("100.2", "CSV", thread_ts="100.1")
    finally:
        await service.shutdown()
        await pool.aclose_all()
    assert len(server.tags) == 1
    assert _thread_texts(client)[-1] == f"Answer it in the task: {_TASK_URL}"


@respx.mock
async def test_a_refusal_is_posted_as_the_agents_reply_and_nothing_is_followed(
    tmp_path: Path,
) -> None:
    server = _TagServer()
    server.tag_reply = {
        "status": "refused",
        "message": "I'm not shared with you. Ask a Manager for access.",
    }
    server.install(respx.mock)
    service, tags, pool = await _service(tmp_path, _Setup())
    client = RecordingSlackClient()
    try:
        await _mention(service, client, "ship it")
        await tags.follow_once(client)
    finally:
        await service.shutdown()
        await pool.aclose_all()
    assert _thread_texts(client) == ["I'm not shared with you. Ask a Manager for access."]
    assert server.reads == []


@respx.mock
async def test_a_long_tag_is_cut_to_the_servers_limit(tmp_path: Path) -> None:
    server = _TagServer()
    server.install(respx.mock)
    service, _tags, pool = await _service(tmp_path, _Setup())
    try:
        await _mention(service, RecordingSlackClient(), "x" * (TAG_MAX_CHARS + 50))
    finally:
        await service.shutdown()
        await pool.aclose_all()
    assert len(server.tags[0][1]["text"]) == TAG_MAX_CHARS


@respx.mock
async def test_a_tag_keeps_its_lines_so_the_first_one_titles_the_task(tmp_path: Path) -> None:
    server = _TagServer()
    server.install(respx.mock)
    service, _tags, pool = await _service(tmp_path, _Setup())
    try:
        await _mention(service, RecordingSlackClient(), " Fix  the export \n\n Retry   it\n")
    finally:
        await service.shutdown()
        await pool.aclose_all()
    assert server.tags[0][1]["text"] == "Fix the export\n\nRetry it"


@respx.mock
async def test_a_task_gone_from_the_server_stops_being_followed(tmp_path: Path) -> None:
    server = _TagServer()
    server.install(respx.mock)
    service, tags, pool = await _service(tmp_path, _Setup())
    client = RecordingSlackClient()
    try:
        await _mention(service, client, "the export bug is back")
        server.task = None
        await tags.follow_once(client)
        await tags.follow_once(client)
    finally:
        await service.shutdown()
        await pool.aclose_all()
    assert len(server.reads) == 1
    assert len(_thread_texts(client)) == 1


@respx.mock
async def test_unconfigured_and_signed_out_taggers_are_sent_to_set_up(tmp_path: Path) -> None:
    server = _TagServer()
    server.install(respx.mock)
    setup = _Setup()
    service, _tags, pool = await _service(tmp_path, setup)
    client = RecordingSlackClient()
    try:
        await _mention(service, client, "who are you", user="U2")
        assert setup.unconfigured == ["U2"] and server.tags == []
        server.tag_status = 401
        await _mention(service, client, "the export bug is back")
        assert setup.relogin == ["U1"]
    finally:
        await service.shutdown()
        await pool.aclose_all()
    assert _thread_texts(client) == []


@pytest.mark.parametrize("status", [500, 400])
@respx.mock
async def test_a_server_error_posts_the_generic_failure(tmp_path: Path, status: int) -> None:
    server = _TagServer()
    server.tag_status = status
    server.install(respx.mock)
    service, _tags, pool = await _service(tmp_path, _Setup())
    client = RecordingSlackClient()
    try:
        await _mention(service, client, "the export bug is back")
    finally:
        await service.shutdown()
        await pool.aclose_all()
    [posted] = _thread_texts(client)
    assert "Something went wrong" in posted
