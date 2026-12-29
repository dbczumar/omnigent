"""Tagging an agent in Slack files a task as the tagger, then reads back only its ask and result.

Runs through the real server app. Alice owns the agent and shares it: Bob is an
Editor, Carol a Viewer and Erin a Manager; Dave has no access.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents import slack_tags
from omnigent.omni_agents.slack_tags import (
    NO_THREAD,
    NOT_SHARED,
    SLACK_THREAD_LABEL,
    TAG_MAX_CHARS,
    THREAD_URL_MAX_CHARS,
    VIA_SLACK_LABEL,
    chief_of_staff,
    tag_title,
)
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _agent_project, _register
from tests.server.test_omni_agent_sharing import (
    BOB,
    CAROL,
    DAVE,
    ERIN,
    _as,
    _shared_agent,
    _start_thread,
)

pytestmark = pytest.mark.asyncio

FRANK = "frank@example.com"
THREAD_URL = "https://example.test/archives/C1/p1700000000000100"
FINAL = (
    "The release notes are drafted and linked from the task. They cover every change "
    "merged this week, call out the two breaking changes, and name the people to ask "
    "about each one. Nothing else is needed before the release goes out."
)


async def _tag(client: Any, user: str, agent_id: str, text: str, **extra: Any) -> dict[str, Any]:
    response = await client.post(
        f"/v1/omni-agents/{agent_id}/slack/tags",
        json={"text": text, **extra},
        headers=_as(user),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _status(client: Any, user: str, agent_id: str, ticket_id: str) -> Any:
    return await client.get(
        f"/v1/omni-agents/{agent_id}/slack/tasks/{ticket_id}", headers=_as(user)
    )


async def test_an_editors_tag_files_a_task_with_a_link_and_reads_back_ask_then_result(
    client_for: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _shared_agent(client)
        await _start_thread(client, BOB, agent)

        filed = await _tag(
            client,
            BOB,
            agent["id"],
            "Draft the release notes\nCover everything merged this week.",
            thread_url=THREAD_URL,
        )
        assert filed["status"] == "filed", filed
        task = filed["task"]
        assert task["title"] == "Draft the release notes"
        assert task["path"] == f"/projects/{agent['id']}/{task['reference']}"

        # The longest tag with the longest link still fits in a task.
        longest = await _tag(
            client,
            BOB,
            agent["id"],
            "word " * (TAG_MAX_CHARS // 5),
            thread_url="https://example.test/" + "p" * (THREAD_URL_MAX_CHARS - 21),
        )
        assert longest["status"] == "filed", longest

        ticket_path = f"/v1/projects/{agent['project_id']}/tickets/{task['id']}"
        ticket = (await client.get(ticket_path, headers=_as(ALICE))).json()
        labels = {label["key"]: label.get("value") for label in ticket["labels"]}
        assert labels[VIA_SLACK_LABEL] == "slack"
        assert labels[SLACK_THREAD_LABEL] == THREAD_URL
        assert THREAD_URL in ticket["description"]

        # The task is Bob's: another Editor can't read it back.
        shared = await client.put(
            f"/v1/projects/{agent['project_id']}/factory/shares/{FRANK}",
            headers=_as(ALICE),
            json={"level": "editor"},
        )
        assert shared.status_code == 200, shared.text
        await _start_thread(client, FRANK, agent)
        hidden = await _status(client, FRANK, agent["id"], task["id"])
        assert hidden.status_code == 404, hidden.text

        read = await _status(client, BOB, agent["id"], task["id"])
        assert read.status_code == 200, read.text
        assert read.json() == {
            "object": "omni_agent.slack_task",
            "id": task["id"],
            "done": False,
            "question": None,
            "result": None,
        }

        asked = await client.patch(
            ticket_path,
            headers=_as(ALICE),
            json={
                "add_labels": [{"key": "needs-human"}],
                "comment": "Should the notes cover the beta features too?",
            },
        )
        assert asked.status_code == 200, asked.text
        question = (await _status(client, BOB, agent["id"], task["id"])).json()["question"]
        assert question["text"] == "Should the notes cover the beta features too?"
        again = (await _status(client, BOB, agent["id"], task["id"])).json()["question"]
        assert again["key"] == question["key"]

        finished = await client.patch(
            ticket_path,
            headers=_as(ALICE),
            json={"stage_id": "done", "comment": FINAL, "final": True},
        )
        assert finished.status_code == 200, finished.text
        done = (await _status(client, BOB, agent["id"], task["id"])).json()
        assert done["done"] is True and done["question"] is None
        assert done["result"]["text"] == FINAL and done["result"]["key"]

        # Once the Tasks list stops carrying it (finished long ago, or past its
        # read cap), Bob still gets its result and Frank still can't read it.
        monkeypatch.setattr(slack_tags.global_tasks, "list_tasks", lambda *_a, **_k: {"data": []})
        aged = (await _status(client, BOB, agent["id"], task["id"])).json()
        assert aged == {**done, "question": None}
        assert (await _status(client, FRANK, agent["id"], task["id"])).status_code == 404
    finally:
        for stop in unregister:
            stop()


async def test_tags_from_people_who_cant_give_it_work_are_refused(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _shared_agent(client)
        for user in (CAROL, DAVE):
            refused = await _tag(client, user, agent["id"], "Ship it")
            assert refused == {"status": "refused", "message": NOT_SHARED}
            unseen = await _status(client, user, agent["id"], "0" * 32)
            assert unseen.status_code == 404, unseen.text
        # A Manager who never opened their chat with it has no thread to file from.
        assert await _tag(client, ERIN, agent["id"], "Ship it") == {
            "status": "refused",
            "message": NO_THREAD,
        }
        missing = await _tag(client, BOB, "0" * 32, "Ship it")
        assert missing == {"status": "refused", "message": NOT_SHARED}
    finally:
        for stop in unregister:
            stop()


async def test_someone_elses_built_in_omni_answers_as_their_chief_of_staff(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        alices_omni = _agent_project(db_uri, owner=ALICE)
        refused = await _tag(client, BOB, alices_omni, "What's on Alice's calendar?")
        assert refused["status"] == "refused"
        assert refused["message"] == chief_of_staff(ALICE)
    finally:
        for stop in unregister:
            stop()


async def test_a_tag_is_rejected_when_empty_or_too_long(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    for text in ("", "  \n ", "x" * (TAG_MAX_CHARS + 1)):
        response = await client.post(
            f"/v1/omni-agents/{agent['id']}/slack/tags",
            json={"text": text},
            headers=_as(BOB),
        )
        assert response.status_code in (400, 422), response.text


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("  Fix   the build \nmore", "Fix the build"),
        ("word " * 40, ("word " * 23).strip() + "…"),
        ("x" * 200, "x" * 119 + "…"),
    ],
)
async def test_a_tags_title_is_its_first_line_cut_at_a_word(text: str, title: str) -> None:
    assert tag_title(text) == title
