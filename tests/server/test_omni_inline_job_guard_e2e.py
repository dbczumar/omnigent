"""A person's chat hands a job that outgrew a quick change off as a task.

Runs through the real server app. A person's own message starts the turn in their chat
with an Omni Agent, as the server marks it, and the native tool hook's policy check
sees each tool call. Once that turn has been writing for the limit, its next write is
refused with a reason that has the agent record the rest as a task, with the work it
already did; reads, and the task tool itself, still run. A person who asked for the work
in the chat keeps it there.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from typing import Any

import pytest

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.native.policy_allow_cache import ALLOW_CACHE_FIELD
from omnigent.omni_agents.inline_jobs import (
    INLINE_JOB_ASK_MESSAGE,
    INLINE_JOB_GUARD_LABEL_KEY,
    INLINE_JOB_MESSAGE,
    INLINE_JOB_WRITE_LIMIT_S,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.activity_logging import install_server_activity_observer
from omnigent.server.activity_measures import INLINE_JOB_GUARD
from omnigent.server.routes._sessions.common import _TURN_PERSON_STARTED_LABEL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.turn_source import marked_at
from tests.server.helpers import observe_activity, policy_tool_call_request
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_person_automations import _agent_chat, _forward, _native
from tests.server.test_omni_agent_scope import _shared_agent
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

_EDIT = ("Edit", {"file_path": "docs/guide.md", "old_string": "a", "new_string": "b"})
_COMMIT = ("Bash", {"command": "git commit -am 'Add the guide'"})
_READ = ("Read", {"file_path": "docs/guide.md"})
_SEARCH = ("Bash", {"command": "rg -n 'guide' docs"})
_ASK = (
    "AskUserQuestion",
    {
        "questions": [
            {
                "question": "How should I run the rest?",
                "options": [{"label": "Track it as a task"}, {"label": "Leave it for now"}],
            }
        ]
    },
)


async def _evaluate(client: Any, chat: dict[str, str], tool: tuple[str, dict]) -> dict:
    name, arguments = tool
    response = await client.post(
        f"/v1/sessions/{chat[ORCHESTRATION_SOURCE_HEADER]}/policies/evaluate",
        json=policy_tool_call_request(name, arguments),
        headers=chat,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _age_turn(db_uri: str, session_id: str, seconds: float) -> None:
    """Move the person's turn mark *seconds* into the past, as if the turn ran that long."""
    store = SqlAlchemyConversationStore(db_uri)
    mark = store.get_labels(session_id, (_TURN_PERSON_STARTED_LABEL,))[_TURN_PERSON_STARTED_LABEL]
    started = marked_at(mark)
    assert started is not None, mark
    kind = mark.split(":", 1)[0]
    store.set_labels(session_id, {_TURN_PERSON_STARTED_LABEL: f"{kind}:{started - seconds}"})


def _later(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Run the guard's clock *seconds* ahead, as if the turn had run that long."""
    from omnigent.omni_agents import inline_jobs

    real = time.time
    monkeypatch.setattr(
        inline_jobs, "time", type("Clock", (), {"time": staticmethod(lambda: real() + seconds)})
    )


async def _person_says(client: Any, db_uri: str, chat_id: str, text: str) -> None:
    await _forward(client, db_uri, chat_id, person=True)
    if text:
        # _forward sends a fixed request; record the person's words as the latest message.
        content = [{"type": "input_text", "text": text}]
        item = NewConversationItem(
            type="message",
            response_id="resp-1",
            data=MessageData(role="user", content=content, user_authored=True),
        )
        SqlAlchemyConversationStore(db_uri).append(chat_id, [item])


async def test_a_long_running_write_in_a_persons_turn_becomes_a_task_with_its_done_work(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    observer = observe_activity()
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        await _forward(client, db_uri, chat_id, person=True)

        # Early in the turn, a quick change writes freely.
        assert (await _evaluate(client, chat, _EDIT))["result"] == "POLICY_ACTION_ALLOW"

        _later(monkeypatch, INLINE_JOB_WRITE_LIMIT_S + 5)
        for write in (_EDIT, _COMMIT):
            refused = await _evaluate(client, chat, write)
            assert refused == {"result": "POLICY_ACTION_DENY", "reason": INLINE_JOB_MESSAGE}
        assert "branch and the files you changed" in INLINE_JOB_MESSAGE
        for read in (_READ, _SEARCH):
            assert (await _evaluate(client, chat, read))["result"] == "POLICY_ACTION_ALLOW"

        # Doing what the reason says: the task records the half-done change, so its
        # worker carries on from the branch instead of starting over.
        done_so_far = (
            "Already done in the chat: branch guide-draft, docs/guide.md edited with the "
            "outline and first section."
        )
        failed, receipt = await _call(
            client,
            chat,
            "omni_task_record",
            title="Write the setup guide",
            details=done_so_far,
        )
        assert not failed, receipt
        ticket = await client.get(
            f"/v1/projects/{project_id}/tickets/{receipt['id']}",
            headers={"X-Forwarded-Email": ALICE},
        )
        assert ticket.status_code == 200, ticket.text
        assert done_so_far in ticket.json()["description"]

        await asyncio.sleep(0)
        guarded = [log for log in observer.logs if log.name == INLINE_JOB_GUARD]
        assert [(log.attributes["outcome"], log.attributes["tool"]) for log in guarded] == [
            ("refused", "Edit"),
            ("refused", "Bash"),
        ]
        assert guarded[0].session_id == chat_id
    finally:
        install_server_activity_observer(None)
        for undo in unregister:
            undo()


async def test_a_refused_turn_hands_the_rest_off_without_asking_the_person(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        await _forward(client, db_uri, chat_id, person=True)
        before = await _evaluate(client, chat, _ASK)
        assert before.get("reason") != INLINE_JOB_ASK_MESSAGE, before

        _later(monkeypatch, INLINE_JOB_WRITE_LIMIT_S + 5)
        assert (await _evaluate(client, chat, _EDIT))["reason"] == INLINE_JOB_MESSAGE
        assert "Don't ask the person" in INLINE_JOB_MESSAGE
        # The refusal decided the rest is a task, so a question about how to run it is
        # turned back, and the agent records it instead.
        asked = await _evaluate(client, chat, _ASK)
        assert asked == {"result": "POLICY_ACTION_DENY", "reason": INLINE_JOB_ASK_MESSAGE}
        failed, receipt = await _call(
            client, chat, "omni_task_record", title="Add the validate command", details="x"
        )
        assert not failed, receipt
    finally:
        for undo in unregister:
            undo()


async def test_an_earlier_turns_refusal_doesnt_stop_a_question_now(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        old_turn = int(time.time()) - 600
        SqlAlchemyConversationStore(db_uri).set_labels(
            chat_id, {INLINE_JOB_GUARD_LABEL_KEY: f'{{"n":[1,0],"t":[[{old_turn},"r"]]}}'}
        )
        await _person_says(client, db_uri, chat_id, "Which format should the export use?")
        asked = await _evaluate(client, chat, _ASK)
        assert asked.get("reason") != INLINE_JOB_ASK_MESSAGE, asked
    finally:
        for undo in unregister:
            undo()


async def test_a_person_who_asked_for_it_here_keeps_the_work_in_the_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    observer = observe_activity()
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        await _person_says(client, db_uri, chat_id, "Just do it here, please.")
        _later(monkeypatch, INLINE_JOB_WRITE_LIMIT_S + 5)

        assert (await _evaluate(client, chat, _EDIT))["result"] == "POLICY_ACTION_ALLOW"
        await asyncio.sleep(0)
        assert [
            log.attributes["outcome"] for log in observer.logs if log.name == INLINE_JOB_GUARD
        ] == ["overridden"]
    finally:
        install_server_activity_observer(None)
        for undo in unregister:
            undo()


async def test_a_turn_a_person_didnt_start_is_never_refused(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        # An automation's run in the same chat, however long it writes.
        await _forward(client, db_uri, chat_id, person=False)
        store = SqlAlchemyConversationStore(db_uri)
        store.set_labels(chat_id, {_TURN_PERSON_STARTED_LABEL: f"pending:{time.time() - 3600}"})
        assert (await _evaluate(client, chat, _EDIT))["result"] == "POLICY_ACTION_ALLOW"
    finally:
        for undo in unregister:
            undo()


async def test_a_mark_a_stopped_turn_left_doesnt_time_the_persons_next_request(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        await _forward(client, db_uri, chat_id, person=True)
        # The turn was stopped without clearing its mark; ten minutes later the person
        # asks for something new.
        _age_turn(db_uri, chat_id, 600)
        await _person_says(client, db_uri, chat_id, "Rename the heading in the guide.")
        assert (await _evaluate(client, chat, _EDIT))["result"] == "POLICY_ACTION_ALLOW"
    finally:
        for undo in unregister:
            undo()


async def test_a_reused_allow_in_a_persons_turn_ends_at_the_limit(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.server.routes import sessions as session_routes

    caps = session_routes.get_caps()
    monkeypatch.setattr(
        session_routes,
        "get_caps",
        lambda: dataclasses.replace(caps, native_hook_allow_cache_seconds=lambda: 300.0),
    )
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        await _forward(client, db_uri, chat_id, person=True)
        _later(monkeypatch, 100)

        read = await _evaluate(client, chat, _READ)
        assert read["result"] == "POLICY_ACTION_ALLOW"
        assert 0 < read[ALLOW_CACHE_FIELD] <= INLINE_JOB_WRITE_LIMIT_S - 100

        _later(monkeypatch, 200)
        assert ALLOW_CACHE_FIELD not in await _evaluate(client, chat, _READ)
    finally:
        for undo in unregister:
            undo()


async def test_the_scorecard_counts_each_guarded_turn_once_per_session(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused turn retrying its writes is one trigger; an override is counted apart."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        await _forward(client, db_uri, chat_id, person=True)
        _later(monkeypatch, INLINE_JOB_WRITE_LIMIT_S + 5)
        for write in (_EDIT, _COMMIT, _EDIT):
            assert (await _evaluate(client, chat, write))["result"] == "POLICY_ACTION_DENY"

        # The turn was stopped, leaving its mark; the person's next request is its own turn.
        # Turns are told apart by the second they started in.
        # custom-lint: disable-next=sleep-then-assert -- turns are told apart by their start second
        await asyncio.sleep(1.1)
        SqlAlchemyConversationStore(db_uri).append(
            chat_id,
            [
                NewConversationItem(
                    type="message",
                    response_id="resp-2",
                    data=MessageData(
                        role="user",
                        content=[{"type": "input_text", "text": "Now add the FAQ."}],
                        user_authored=True,
                    ),
                )
            ],
        )
        _later(monkeypatch, INLINE_JOB_WRITE_LIMIT_S + 5)
        assert (await _evaluate(client, chat, _EDIT))["result"] == "POLICY_ACTION_DENY"

        await _person_says(client, db_uri, chat_id, "Just do it here, please.")
        _later(monkeypatch, INLINE_JOB_WRITE_LIMIT_S + 5)
        for write in (_EDIT, _COMMIT):
            assert (await _evaluate(client, chat, write))["result"] == "POLICY_ACTION_ALLOW"

        health = await client.get(
            "/v1/factory/orchestration-health", headers={"X-Forwarded-Email": ALICE}
        )
        assert health.status_code == 200, health.text
        guard = health.json()["hand_off_guard"]
        assert guard["refused"] == 2
        assert guard["overridden"] == 1
        assert guard["truncated"] is False
        assert [
            (entry["session_id"], entry["board_id"], entry["refused"], entry["overridden"])
            for entry in guard["sessions"]
        ] == [(chat_id, project_id, 2, 1)]

        # Only the guard writes its counts.
        forged = await client.patch(
            f"/v1/sessions/{chat_id}",
            json={"labels": {INLINE_JOB_GUARD_LABEL_KEY: '{"n":[0,9],"t":[]}'}},
            headers={"X-Forwarded-Email": ALICE},
        )
        assert forged.status_code == 400, forged.text
        assert "long-turn guard" in forged.text
    finally:
        for undo in unregister:
            undo()
