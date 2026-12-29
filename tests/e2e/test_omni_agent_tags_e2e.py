"""E2E: tagging an agent in chat files a task, acks once, then posts only its question and result.

Starts a real ``omnigent server`` subprocess with Factory on and header auth,
and drives the chat bot's own tag handling against it with a fake chat client.
Alice owns the agent; Bob is an Editor and Carol a Viewer. Each chat user's
requests carry their email header, as the server's header auth expects.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

_BOT_SRC = Path(__file__).resolve().parents[2] / "integrations" / "slack" / "src"
if str(_BOT_SRC) not in sys.path:
    sys.path.insert(0, str(_BOT_SRC))
pytest.importorskip("aiosqlite")
pytest.importorskip("slack_bolt")

from omnigent_slack.models import UserConfig  # noqa: E402
from omnigent_slack.omnigent import OmnigentClient, OmnigentClientPool  # noqa: E402
from omnigent_slack.service import SlackOmnigentService  # noqa: E402
from omnigent_slack.store import SQLiteStore  # noqa: E402
from omnigent_slack.tags import AgentTags, ack_text, question_text  # noqa: E402

from omnigent.omni_agents.slack_tags import NOT_SHARED  # noqa: E402
from omnigent.server.omni_agents import THREAD_LABEL_KEY  # noqa: E402
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: E402,F401
from tests.server.routes.test_factory_identity_sessions import (  # noqa: E402
    ALICE,
    IDENTITY_AGENT_ID,
)

BOB = "bob@example.com"
CAROL = "carol@example.com"
EMAILS = {"U-BOB": BOB, "U-CAROL": CAROL}
QUESTION = "Should the notes cover the beta features too?"
FINAL = (
    "The release notes are drafted and linked from the task. They cover every change "
    "merged this week, call out the two breaking changes, and name the people to ask "
    "about each one. Nothing else is needed before the release goes out."
)


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


class _HeaderAuthPool(OmnigentClientPool):
    """Clients that send each chat user's email header; the server under test uses header auth."""

    def __init__(self) -> None:
        super().__init__()
        self.opened: list[OmnigentClient] = []

    async def get(self, server_url: str, user_id: str = "") -> OmnigentClient:
        client = OmnigentClient(server_url)
        client._client.headers["X-Forwarded-Email"] = EMAILS[user_id.split(":")[-1]]
        self.opened.append(client)
        return client


class _Setup:
    async def prompt_unconfigured(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("every user here is set up")

    async def prompt_relogin(self, *args: Any, **kwargs: Any) -> bool:
        raise AssertionError("header auth never asks for a login")


class _Chat:
    """The chat client calls the bot makes for a tag."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []

    async def chat_postMessage(self, **kwargs: Any) -> dict[str, Any]:
        self.posts.append(kwargs)
        return {"ok": True, "ts": f"bot-{len(self.posts)}"}

    async def chat_getPermalink(self, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "permalink": f"https://chat.test/{kwargs['channel']}/p1"}

    def thread(self, ts: str) -> list[str]:
        return [post["text"] for post in self.posts if post.get("thread_ts") == ts]


async def _start_thread(client: httpx.AsyncClient, user: str, agent: dict[str, Any]) -> None:
    created = await client.post(
        "/v1/sessions",
        json={
            "project_id": agent["project_id"],
            "agent_id": IDENTITY_AGENT_ID,
            "labels": {THREAD_LABEL_KEY: agent["id"]},
        },
        headers=_as(user),
    )
    assert created.status_code == 201, created.text
    claimed = await client.put(
        f"/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": created.json()["id"]},
        headers=_as(user),
    )
    assert claimed.status_code == 200, claimed.text


async def test_an_editors_tag_acks_once_then_posts_its_question_and_result_and_a_viewer_is_refused(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
    tmp_path: Path,
) -> None:
    client, _ = factory_server
    server_url = str(client.base_url).rstrip("/")
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    for user, level in ((BOB, "editor"), (CAROL, "viewer")):
        granted = await client.put(
            f"/v1/projects/{agent['project_id']}/factory/shares/{user}",
            headers=_as(ALICE),
            json={"level": level},
        )
        assert granted.status_code == 200, granted.text
    await _start_thread(client, BOB, agent)

    store = SQLiteStore(tmp_path / "bot.sqlite3")
    await store.initialize()
    for user in EMAILS:
        await store.upsert_user_config(
            "T1", user, UserConfig(agent_id="unused", agent_name="x", workspace="", host_id="h")
        )
    pool = _HeaderAuthPool()
    setup = _Setup()
    tags = AgentTags(
        store=store,
        pool=pool,
        setup=setup,  # type: ignore[arg-type]
        server_url=server_url,
        agent_id=agent["id"],
    )
    service = SlackOmnigentService(
        store=store,
        pool=pool,
        setup=setup,  # type: ignore[arg-type]
        server_url=server_url,
        tags=tags,
    )
    chat = _Chat()

    async def mention(user: str, ts: str, text: str) -> None:
        await service.handle_app_mention(
            body={"team_id": "T1", "event_id": f"Ev-{ts}"},
            event={"channel": "C1", "ts": ts, "user": user, "text": f"<@B1> {text}"},
            client=chat,
            context={"bot_user_id": "B1"},
        )

    try:
        await mention("U-BOB", "100.1", "Draft the release notes\nCover this week's merges.")
        [ack] = chat.thread("100.1")
        [follow] = await store.list_tag_follows()
        ticket_path = f"/v1/projects/{agent['project_id']}/tickets/{follow.ticket_id}"
        ticket = await client.get(ticket_path, headers=_as(ALICE))
        assert ticket.status_code == 200, ticket.text
        task_url = f"{server_url}/projects/{agent['id']}/T-{ticket.json()['number']}"
        assert follow.task_url == task_url
        assert ack == ack_text("Draft the release notes", task_url)
        assert ticket.json()["requested_by"] == BOB

        # Nothing new: the follower posts nothing.
        await tags.follow_once(chat)
        assert chat.thread("100.1") == [ack]

        asked = await client.patch(
            ticket_path,
            headers=_as(ALICE),
            json={"add_labels": [{"key": "needs-human"}], "comment": QUESTION},
        )
        assert asked.status_code == 200, asked.text
        await tags.follow_once(chat)
        await tags.follow_once(chat)
        assert chat.thread("100.1") == [ack, question_text(QUESTION, task_url)]

        finished = await client.patch(
            ticket_path,
            headers=_as(ALICE),
            json={"stage_id": "done", "comment": FINAL, "final": True},
        )
        assert finished.status_code == 200, finished.text
        await tags.follow_once(chat)
        await tags.follow_once(chat)
        assert chat.thread("100.1") == [ack, question_text(QUESTION, task_url), FINAL]
        assert await store.list_tag_follows() == []

        await mention("U-CAROL", "200.1", "Ship it")
        assert chat.thread("200.1") == [NOT_SHARED]
        assert await store.list_tag_follows() == []
    finally:
        for opened_client in pool.opened:
            await opened_client.aclose()
