"""A task the chat recorded posts its progress there as cards the server fills in.

A new task gets its card as it's recorded. A finished part wakes the chat, whose agent
posts one card with ``omni_task_progress`` if it's news. The task's last completion is
its Done card, on the outcome line. A question the task waits on the person for always gets
a Waiting card, marked answered once it is.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent.factory.stages import project_stages
from omnigent.factory.system_actors import TASK_PROGRESS_AGENT_ID
from omnigent.omni_agents import progress_cards
from omnigent.omni_agents.guidance import PROGRESS_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.progress_cards import (
    DONE_TAKE_MAX_CHARS,
    PROGRESS_CARD_EVENT_TYPE,
    FiledChats,
    build_card,
    card_line,
    post_card,
    post_new_card,
    short_take,
    sync_task_cards,
)
from omnigent.omni_agents.task_briefs import MARKER_KEY, TaskBriefs
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE, post_outcome
from omnigent.planes.project_records import EventActor, factory_settings
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio

_FINAL = (
    "The export is at 0% (merged at 11:43 AM). New exports stop using the old queue over "
    "the next hour, and exports already running there finish as they are. The merged change "
    "and the export dashboard show it."
)
_CHECKED = (
    "New exports skip the old queue: the last hour's exports all ran on the new one. The "
    "export dashboard shows no new jobs on the old queue, and nothing else changed for the "
    "people using it."
)


class _Delivery:
    """Records the turns the task watcher sends, in place of starting a model's turn."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []
        #: What the next delivery does: started (True), nothing saved (None), or deferred.
        self.result: bool | None | type[Exception] = True

    async def deliver(self, session_id: str, request: Any) -> bool | None:
        self.sent.append((session_id, request))
        if isinstance(self.result, type):
            raise self.result()
        return self.result


def _cards(db_uri: str, chat: str) -> list[dict[str, Any]]:
    """The cards in *chat*, oldest first: progress cards and the outcome lines' cards."""
    items = SqlAlchemyConversationStore(db_uri).list_items(chat, limit=200, type="resource_event")
    cards = []
    for item in items.data:
        resource = getattr(item.data, "resource", None) or {}
        if item.data.event_type in (PROGRESS_CARD_EVENT_TYPE, TASK_OUTCOME_EVENT_TYPE) and (
            "card" in resource
        ):
            cards.append({"event_type": item.data.event_type, **resource})
    return cards


def _cards_for(db_uri: str, chat: str, ticket_id: str) -> list[dict[str, Any]]:
    """The cards in *chat* about the task *ticket_id*, oldest first."""
    return [card for card in _cards(db_uri, chat) if card["card"]["ticket_id"] == ticket_id]


async def _sub_task(
    client: httpx.AsyncClient, office: dict[str, str], board: str, task: str, title: str
) -> str:
    failed, step = await _call(client, office, "ticket_create", title=title)
    assert not failed, step
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=HEADERS,
        json={"child_ticket_id": step["id"]},
    )
    assert placed.status_code == 200, placed.text
    return step["id"]


async def _finish(
    client: httpx.AsyncClient, office: dict[str, str], ticket: str, final: str
) -> None:
    failed, done = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=ticket,
        stage_id="done",
        comment=final,
        final=True,
    )
    assert not failed, done


async def test_a_task_posts_its_new_card_a_card_per_completion_and_its_done_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards the cards' content: the New card as it's recorded, a progress card the agent
    posts only after a part finished, and the Done card in place of the done line."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = _agent_project(db_uri)
        chat = _agent_in(db_uri, board)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        office = _session(db_uri, board, ALICE, role=True)

        failed, receipt = await _call(
            client, chat, TASK_TOOL_NAME, title="Turn off the export ramp"
        )
        assert not failed, receipt
        assert receipt["reply"] == (
            'I\'ve added "Turn off the export ramp" to your tasks. '
            "I'll post an update here as parts of it finish."
        )
        task = receipt["id"]
        # Nothing is planned yet, and the New card is posted at once: the title alone.
        assert receipt["card_posted"] is True
        [recorded] = _cards(db_uri, chat_id)
        assert recorded["card"]["state"] == "new"
        assert (recorded["card"]["done"], recorded["card"]["total"]) == (0, 0)
        assert (recorded["card"]["planned"], recorded["card"]["next"]) == ([], None)
        assert recorded["text"] == f"T-{receipt['number']}: New."

        ramp = await _sub_task(client, office, board, task, "Merge the ramp to 0%")
        check = await _sub_task(
            client, office, board, task, "Check new exports skip the old queue"
        )
        await TaskBriefs(factory, _Delivery()).sync_cards(board, task)  # type: ignore[arg-type]
        # The plan that landed since is on the next New card.
        [_, new] = _cards(db_uri, chat_id)
        assert new["event_type"] == PROGRESS_CARD_EVENT_TYPE
        assert new["card"]["state"] == "new"
        assert (new["card"]["done"], new["card"]["total"]) == (0, 2)
        assert new["card"]["next"] == "Merge the ramp to 0%"
        assert new["card"]["number"] == receipt["number"]
        assert isinstance(new["card"]["posted_at"], int)
        assert new["text"] == card_line(new["card"])
        project = factory.project(board, refresh_gate=False)
        ticket = factory.tickets.get_ticket(board, task)
        planned = build_card(factory, project, ticket, "new")
        # Planned sub-tasks show on a New card; the first one is what's next.
        assert planned["planned"] == [
            "Merge the ramp to 0%",
            "Check new exports skip the old queue",
        ]
        assert (planned["done"], planned["total"], planned["finished"]) == (0, 2, [])
        assert planned["next"] == "Merge the ramp to 0%"

        # Before anything finishes, a card would say nothing new.
        failed, refused = await _call(
            client,
            chat,
            PROGRESS_TOOL_NAME,
            parse_json=False,
            task=f"T-{receipt['number']}",
            take="Started.",
        )
        assert failed and "Nothing of" in refused, refused

        # A part finishes: its card posts from the board, and no turn starts in the chat.
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]
        await _finish(client, office, ramp, _FINAL)
        await briefs.heard(board, ramp)
        assert delivery.sent == []
        progress = _cards(db_uri, chat_id)[-1]["card"]
        assert progress["state"] == "progress"
        assert progress["finished"] == ["Merge the ramp to 0%"]
        assert (progress["done"], progress["total"]) == (1, 2)
        assert progress["next"] == "Check new exports skip the old queue"
        assert progress["take"] == ""
        assert progress["questions"] == 0
        assert progress["planned"] == []
        assert len(_cards(db_uri, chat_id)) == 3
        # Heard again, it isn't posted twice.
        await briefs.heard(board, ramp)
        assert len(_cards(db_uri, chat_id)) == 3
        assert delivery.sent == []

        # Between completions nothing more posts.
        failed, again = await _call(
            client,
            chat,
            PROGRESS_TOOL_NAME,
            parse_json=False,
            task=f"T-{receipt['number']}",
            take="Still going.",
        )
        assert failed and "Nothing of" in again, again
        # Another chat can't post on this chat's task.
        other = _agent_in(db_uri, board)
        failed, elsewhere = await _call(
            client,
            other,
            PROGRESS_TOOL_NAME,
            parse_json=False,
            task=f"T-{receipt['number']}",
            take="Done.",
        )
        assert failed and "isn't a task this chat recorded" in elsewhere, elsewhere

        # The last part finishes the task: its Done card is the outcome line.
        await _finish(client, office, check, _CHECKED)
        assert await briefs.reconcile(board, task) == "closed"
        # The server's notifier says how each task ended; these test apps skip its startup.
        closed = next(
            event
            for event in factory.tickets.list_events(board, task, newest_first=True).items
            if event.kind == "updated"
            and (event.payload.get("changes") or {}).get("stage_id") == "done"
        )
        post_outcome(factory, project, closed)
        done = _cards(db_uri, chat_id)[-1]
        assert done["event_type"] == TASK_OUTCOME_EVENT_TYPE
        assert done["outcome"] == "done"
        assert done["card"]["state"] == "done"
        assert (done["card"]["done"], done["card"]["total"]) == (2, 2)
        assert done["card"]["finished"] == ["Check new exports skip the old queue"]
        assert done["card"]["next"] is None
        assert done["card"]["take"]
        failed, finished = await _call(
            client,
            chat,
            PROGRESS_TOOL_NAME,
            parse_json=False,
            task=f"T-{receipt['number']}",
            take="All done.",
        )
        assert failed and "Done card" in finished, finished
    finally:
        for remove in unregister:
            remove()


async def test_a_task_closed_without_its_notifier_still_gets_its_done_card_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task whose closing event the notifier never reached still ends with a
    Done card, written by the chat's card sync from the board, and only one."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = _agent_project(db_uri)
        chat = _agent_in(db_uri, board)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        office = _session(db_uri, board, ALICE, role=True)
        failed, receipt = await _call(
            client, chat, TASK_TOOL_NAME, title="Turn off the export ramp"
        )
        assert not failed, receipt
        task = receipt["id"]
        check = await _sub_task(
            client, office, board, task, "Check new exports skip the old queue"
        )
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await briefs.sync_cards(board, task)
        [_, new] = _cards(db_uri, chat_id)
        assert new["card"]["state"] == "new"

        # The task closes, and no one posts its line: the notifier skipped that event.
        await _finish(client, office, check, _CHECKED)
        assert await briefs.reconcile(board, task) == "closed"
        assert [item["card"]["state"] for item in _cards(db_uri, chat_id)] == ["new", "new"]

        # The card sync reads the board: the task's Done card is written, once.
        await briefs.sync_cards(board, task)
        await briefs.sync_cards(board, task)
        [done] = [item for item in _cards(db_uri, chat_id) if item["card"]["state"] == "done"]
        assert done["event_type"] == TASK_OUTCOME_EVENT_TYPE
        assert done["outcome"] == "done"
        assert (done["card"]["done"], done["card"]["total"]) == (1, 1)
        assert done["card"]["number"] == receipt["number"]
    finally:
        for remove in unregister:
            remove()


async def test_a_new_card_counts_waiting_questions_and_a_given_next(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a card links the questions waiting on the person and takes the agent's
    own next step over the next sub-task's title."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = _agent_project(db_uri)
        chat = _agent_in(db_uri, board)
        activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        office = _session(db_uri, board, ALICE, role=True)
        failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title="Ship the release")
        assert not failed, receipt
        notes = await _sub_task(client, office, board, receipt["id"], "Write the notes")
        await _sub_task(client, office, board, receipt["id"], "Tag the release")
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=notes,
            add_labels=[{"key": "needs-human", "value": "Which version?"}],
            comment=f"@{ALICE} Which version?",
        )
        assert not failed, asked
        project = factory.project(board, refresh_gate=False)
        ticket = factory.tickets.get_ticket(board, receipt["id"])
        card = build_card(
            factory, project, ticket, "progress", take="Notes drafted.", next_step="Tag it"
        )
        assert card["questions"] == 1
        assert card["next"] == "Tag it"
        assert card_line(card) == f"T-{receipt['number']}: 0 of 2 done. Next: Tag it."
    finally:
        for remove in unregister:
            remove()


async def test_a_question_posts_its_waiting_card_and_its_answer_marks_it_answered(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a sub-task's question always gets one Waiting card in the chat that
    recorded the task, with the asking ticket to answer on, and that the person's reply
    there adds the item that turns it Answered."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = _agent_project(db_uri)
        chat = _agent_in(db_uri, board)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        office = _session(db_uri, board, ALICE, role=True)
        failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title="Ship the release")
        assert not failed, receipt
        task = receipt["id"]
        notes = await _sub_task(client, office, board, task, "Write the notes")
        await _sub_task(client, office, board, task, "Tag the release")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await briefs.heard(board, notes)
        # The plan filed after the task was recorded is on the New card after the first.
        cards = _cards(db_uri, chat_id)
        assert [card["card"]["state"] for card in cards] == ["new", "new"]
        planned = cards[-1]["card"]
        assert (planned["done"], planned["total"]) == (0, 2)
        assert planned["planned"] == ["Write the notes", "Tag the release"]
        assert cards[-1]["text"].startswith(f"T-{receipt['number']}: New, 0 of 2 done.")

        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=notes,
            add_labels=[{"key": "needs-human", "value": "Which version?"}],
            comment=f"@{ALICE} Which version goes in the notes?",
        )
        assert not failed, asked
        await briefs.heard(board, notes)
        waiting = _cards(db_uri, chat_id)[-1]
        assert waiting["event_type"] == PROGRESS_CARD_EVENT_TYPE
        card = waiting["card"]
        assert card["state"] == "waiting"
        assert (card["done"], card["total"], card["next"]) == (0, 2, None)
        ask = card["ask"]
        assert (ask["ticket_id"], ask["project_id"], ask["title"]) == (
            notes,
            board,
            "Write the notes",
        )
        assert ask["reason"] == "question"
        assert ask["needs_human"] == "Which version?"
        assert waiting["text"] == (
            f"T-{receipt['number']}: Waiting on you. Write the notes: {ask['question']}"
        )
        # Heard again, or swept again, it isn't posted twice.
        await briefs.heard(board, notes)
        project = factory.project(board, refresh_gate=False)
        assert sync_task_cards(factory, project, factory.tickets.get_ticket(board, task)) == 0
        assert len(_cards(db_uri, chat_id)) == 3

        # The person answers on the asking ticket, as the card's Reply and the Tasks row do.
        answered = await client.post(
            f"/v1/projects/{board}/tickets/{notes}/comments",
            headers=HEADERS,
            json={"text": "Use 2.4"},
        )
        assert answered.status_code in (200, 201), answered.text
        labels = factory.tickets.get_ticket(board, notes).labels
        assert all(label["key"] != "needs-human" for label in labels), labels
        await briefs.heard(board, notes)
        cards = _cards(db_uri, chat_id)
        assert [entry["card"]["state"] for entry in cards] == [
            "new",
            "new",
            "waiting",
            "answered",
        ]
        done = cards[-1]["card"]
        assert done["ask"]["key"] == ask["key"]
        assert done["ask"]["answer"] == "Use 2.4"
        assert done["ask"]["answered_by_you"] is True
        assert cards[-1]["text"].startswith(f"T-{receipt['number']}: Answered.")
        await briefs.heard(board, notes)
        assert len(_cards(db_uri, chat_id)) == 4
    finally:
        for remove in unregister:
            remove()


async def test_a_completed_part_posts_one_card_however_often_the_task_is_read(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a finished part's card is written once, from the board, however many
    reads of the task follow, and that no turn starts for it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = _agent_project(db_uri)
        chat = _agent_in(db_uri, board)
        activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        office = _session(db_uri, board, ALICE, role=True)
        failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title="Ship the release")
        assert not failed, receipt
        notes = await _sub_task(client, office, board, receipt["id"], "Write the notes")
        await _sub_task(client, office, board, receipt["id"], "Tag the release")
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]
        await _finish(client, office, notes, _FINAL)
        for _ in range(3):
            await briefs.heard(board, notes)
        assert delivery.sent == []
        completions = [
            entry["card"]
            for entry in _cards(db_uri, chat[ORCHESTRATION_SOURCE_HEADER])
            if entry["card"]["state"] == "progress"
        ]
        assert [card["finished"] for card in completions] == [["Write the notes"]]
    finally:
        for remove in unregister:
            remove()


async def test_a_question_that_goes_unanswered_is_no_longer_needed_not_answered(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a question that only went away, its sub-task finished with the label
    still on, retires its Waiting card instead of calling it answered, and that the card
    for one question keeps its id as the task's count moves."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = _agent_project(db_uri)
        chat = _agent_in(db_uri, board)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        office = _session(db_uri, board, ALICE, role=True)
        failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title="Ship the release")
        assert not failed, receipt
        task = receipt["id"]
        notes = await _sub_task(client, office, board, task, "Write the notes")
        tag = await _sub_task(client, office, board, task, "Tag the release")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=notes,
            add_labels=[{"key": "needs-human", "value": "Which version?"}],
            comment=f"@{ALICE} Which version goes in the notes?",
        )
        assert not failed, asked
        await briefs.heard(board, notes)
        waiting = _cards(db_uri, chat_id)[-1]["card"]
        assert waiting["state"] == "waiting"

        # The same question read at another count is the same card.
        await _finish(client, office, tag, _CHECKED)
        project = factory.project(board, refresh_gate=False)
        again = build_card(
            factory,
            project,
            factory.tickets.get_ticket(board, task),
            "waiting",
            ask=waiting["ask"],
        )
        assert again["done_ids"] != waiting["done_ids"]
        assert post_card(factory, project, chat_id, again) is False

        await _finish(client, office, notes, _FINAL)
        labels = factory.tickets.get_ticket(board, notes).labels
        assert any(label["key"] == "needs-human" for label in labels), labels
        await briefs.heard(board, notes)
        retired = [entry for entry in _cards(db_uri, chat_id) if entry["card"].get("ask")]
        assert [entry["card"]["state"] for entry in retired] == ["waiting", "retired"]
        assert "answer" not in retired[-1]["card"]["ask"]
        assert retired[-1]["text"].startswith(f"T-{receipt['number']}: No longer needed.")
    finally:
        for remove in unregister:
            remove()


async def test_a_tasks_own_question_ends_with_the_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task's own question retires its card once the task ends, even with
    its label still on."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = _agent_project(db_uri)
        chat = _agent_in(db_uri, board)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        office = _session(db_uri, board, ALICE, role=True)
        failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title="Ship the release")
        assert not failed, receipt
        task = receipt["id"]
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]

        failed, own = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            add_labels=[{"key": "needs-human", "value": "Ship it?"}],
            comment=f"@{ALICE} Ship it now?",
        )
        assert not failed, own
        await briefs.sync_cards(board, task)
        assert _cards(db_uri, chat_id)[-1]["card"]["state"] == "waiting"
        failed, dropped = await _call(
            client, office, "ticket_update", ticket_id=task, stage_id="canceled"
        )
        assert not failed, dropped
        await briefs.sync_cards(board, task)
        assert _cards(db_uri, chat_id)[-1]["card"]["state"] == "retired"
    finally:
        for remove in unregister:
            remove()


async def _task_chat(client: Any, db_uri: str, title: str) -> tuple[Any, ...]:
    """An agent board with a chat that recorded a task titled *title*."""
    board = _agent_project(db_uri)
    chat = _agent_in(db_uri, board)
    activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    office = _session(db_uri, board, ALICE, role=True)
    failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title=title)
    assert not failed, receipt
    return board, chat, office, receipt


async def test_a_task_briefed_before_wakes_were_kept_wakes_only_for_new_finishes(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task whose last brief predates the woken and reported lists doesn't
    wake its chat for the parts that were already done, and still wakes it for the next."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        task = receipt["id"]
        steps = [
            await _sub_task(client, office, board, task, title)
            for title in ("Write the notes", "Tag the release", "Announce it")
        ]
        await _finish(client, office, steps[0], _FINAL)
        # The brief a server before this one wrote: a count, no lists of sub-tasks.
        project = factory.project(board, refresh_gate=False)
        factory.tickets.append_event(
            board,
            task,
            kind="execution",
            payload={
                "text": "1 of 3 sub-tasks done.",
                MARKER_KEY: {"state": "progress", "done": 1, "total": 3},
            },
            actor=EventActor(user_id=project.user_id, agent_id=TASK_PROGRESS_AGENT_ID),
        )
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]
        await briefs.heard(board, steps[0])
        assert delivery.sent == []

        await _finish(client, office, steps[1], _CHECKED)
        await briefs.heard(board, steps[1])
        assert delivery.sent == []
        assert _cards(db_uri, chat_id)[-1]["card"]["finished"] == ["Tag the release"]
    finally:
        for remove in unregister:
            remove()


async def test_each_completed_part_posts_one_card_and_no_turn_starts(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that every finished part gets its own card from the board, and that the chat
    gets no turn for it, so no assistant message says the same thing again."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        factory = client._transport.app.state.factory
        task = receipt["id"]
        notes = await _sub_task(client, office, board, task, "Write the notes")
        tag = await _sub_task(client, office, board, task, "Tag the release")
        await _sub_task(client, office, board, task, "Announce it")
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]
        await _finish(client, office, notes, _FINAL)
        await briefs.heard(board, notes)
        await _finish(client, office, tag, _CHECKED)
        await briefs.heard(board, tag)
        assert delivery.sent == []
        completions = [
            entry["card"]
            for entry in _cards(db_uri, chat[ORCHESTRATION_SOURCE_HEADER])
            if entry["card"]["state"] == "progress"
        ]
        assert [card["finished"] for card in completions] == [
            ["Write the notes"],
            ["Tag the release"],
        ]
        assert [card["done"] for card in completions] == [1, 2]
    finally:
        for remove in unregister:
            remove()


async def test_a_part_whose_result_lands_after_a_later_parts_card_still_gets_its_own(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a part moved to done before its result was written isn't folded into
    another part's card: once its result lands, it gets a card of its own."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        factory = client._transport.app.state.factory
        task = receipt["id"]
        notes = await _sub_task(client, office, board, task, "Write the notes")
        tag = await _sub_task(client, office, board, task, "Tag the release")
        await _sub_task(client, office, board, task, "Announce it")
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]
        # Done on the board, but with no result yet.
        failed, moved = await _call(
            client, office, "ticket_update", ticket_id=notes, stage_id="done"
        )
        assert not failed, moved
        await briefs.heard(board, notes)
        await _finish(client, office, tag, _CHECKED)
        await briefs.heard(board, tag)
        failed, result = await _call(
            client, office, "ticket_update", ticket_id=notes, comment=_FINAL, final=True
        )
        assert not failed, result
        await briefs.heard(board, notes)
        await briefs.heard(board, notes)
        completions = [
            entry["card"]
            for entry in _cards(db_uri, chat[ORCHESTRATION_SOURCE_HEADER])
            if entry["card"]["state"] == "progress"
        ]
        assert [card["finished"] for card in completions] == [
            ["Tag the release"],
            ["Write the notes"],
        ]
        assert delivery.sent == []
    finally:
        for remove in unregister:
            remove()


async def test_a_question_whose_label_is_only_edited_off_is_no_longer_needed(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that taking the label off without an answer doesn't read as answered."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        notes = await _sub_task(client, office, board, receipt["id"], "Write the notes")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=notes,
            add_labels=[{"key": "needs-human", "value": "Which version?"}],
            comment=f"@{ALICE} Which version goes in the notes?",
        )
        assert not failed, asked
        await briefs.heard(board, notes)
        assert _cards(db_uri, chat_id)[-1]["card"]["state"] == "waiting"
        failed, edited = await _call(
            client, office, "ticket_update", ticket_id=notes, remove_labels=["needs-human"]
        )
        assert not failed, edited
        await briefs.heard(board, notes)
        last = _cards(db_uri, chat_id)[-1]
        assert last["card"]["state"] == "retired", last
    finally:
        for remove in unregister:
            remove()


async def test_a_plan_that_goes_back_to_an_earlier_one_still_updates_the_new_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the New card keeps following the plan when it returns to a set it
    showed before: two parts, one taken out, then put back."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        task = receipt["id"]
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await _sub_task(client, office, board, task, "Write the notes")
        tag = await _sub_task(client, office, board, task, "Tag the release")
        await briefs.sync_cards(board, task)
        removed = await client.delete(
            f"/v1/projects/{board}/tickets/{task}/children/{tag}", headers=HEADERS
        )
        assert removed.status_code == 200, removed.text
        await briefs.sync_cards(board, task)
        placed = await client.put(
            f"/v1/projects/{board}/tickets/{task}/children",
            headers=HEADERS,
            json={"child_ticket_id": tag},
        )
        assert placed.status_code == 200, placed.text
        await briefs.sync_cards(board, task)
        news = [entry["card"] for entry in _cards(db_uri, chat_id)]
        assert [card["total"] for card in news] == [0, 2, 1, 2]
        assert news[-1]["planned"] == ["Write the notes", "Tag the release"]
        await briefs.sync_cards(board, task)
        assert len(_cards(db_uri, chat_id)) == 4
    finally:
        for remove in unregister:
            remove()


async def test_a_task_with_no_plan_gets_its_new_card_at_once_and_its_plan_in_the_next(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task recorded with nothing planned gets its New card as it's recorded,
    that work starting posts nothing more, and that the first sub-task gets a New card of
    its own after it, leaving the first as posted."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Write the update")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        recorded = _cards(db_uri, chat_id)
        assert [card["card"]["total"] for card in recorded] == [0]
        await briefs.sync_cards(board, receipt["id"])
        assert _cards(db_uri, chat_id) == recorded
        project = factory.project(board, refresh_gate=False)
        stages = project_stages(factory_settings(project.config))
        working = next(
            stage.id
            for stage in stages.stages
            if stage.id != stages.initial_stage_id and not stage.is_complete
        )
        failed, moved = await _call(
            client, office, "ticket_update", ticket_id=receipt["id"], stage_id=working
        )
        assert not failed, moved
        await briefs.sync_cards(board, receipt["id"])
        assert _cards(db_uri, chat_id) == recorded
        await _sub_task(client, office, board, receipt["id"], "Draft the three lines")
        await briefs.sync_cards(board, receipt["id"])
        await briefs.sync_cards(board, receipt["id"])
        [first, new] = _cards(db_uri, chat_id)
        assert first == recorded[0]
        assert new["card"]["state"] == "new"
        assert new["card"]["planned"] == ["Draft the three lines"]
    finally:
        for remove in unregister:
            remove()


async def test_a_task_closed_before_its_plan_was_carded_gets_no_late_new_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task recorded with no plan, then given a part and closed before the
    chat showed it, gets no New card for that part after it's done."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Write the update")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        await _sub_task(client, office, board, receipt["id"], "Draft the three lines")
        # Closed on the board directly, so the sync reaches it before any Done line does.
        factory.tickets.update_ticket(
            board, receipt["id"], actor=EventActor(user_id=ALICE), stage_id="done"
        )
        project = factory.project(board, refresh_gate=False)
        sync_task_cards(factory, project, factory.tickets.get_ticket(board, receipt["id"]))
        states = [card["card"]["state"] for card in _cards(db_uri, chat_id)]
        assert states.count("new") == 1, states
    finally:
        for remove in unregister:
            remove()


async def test_a_task_the_agents_chat_filed_itself_shows_its_question_there(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task the chat filed on the board directly, not through its task tool,
    still gets a Waiting card in that chat when it asks the person something."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Draft the update")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        failed, filed = await _call(
            client,
            chat,
            "ticket_create",
            title="Tidy the notes folder",
            related_ids=[receipt["id"]],
        )
        assert not failed, filed
        failed, asked = await _call(
            client,
            chat,
            "ticket_update",
            ticket_id=filed["id"],
            add_labels=[{"key": "needs-human", "value": "Drop it or keep it?"}],
            comment=f"@{ALICE} Should I drop it, or keep it?",
        )
        assert not failed, asked
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await briefs.heard(board, filed["id"])
        [waiting] = _cards_for(db_uri, chat_id, filed["id"])
        assert waiting["card"]["state"] == "waiting"
        assert waiting["card"]["ask"]["ticket_id"] == filed["id"]
        # No New card for it: it wasn't recorded, and it has no plan.
        await briefs.heard(board, filed["id"])
        assert len(_cards_for(db_uri, chat_id, filed["id"])) == 1
        # A ticket another session filed isn't this chat's to show.
        failed, other = await _call(client, office, "ticket_create", title="Rotate the keys")
        assert not failed, other
        await _call(
            client,
            office,
            "ticket_update",
            ticket_id=other["id"],
            add_labels=[{"key": "needs-human", "value": "Which keys?"}],
        )
        await briefs.heard(board, other["id"])
        assert len(_cards_for(db_uri, chat_id, other["id"])) == 0
    finally:
        for remove in unregister:
            remove()


async def test_a_task_the_agents_chat_filed_itself_gets_new_waiting_and_done_cards_there(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task the chat filed on the board itself, with sub-tasks, gets the same
    cards there as a recorded one: New as its plan lands, Waiting on its question, and Done
    on its outcome line."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        failed, filed = await _call(
            client,
            chat,
            "ticket_create",
            title="Draft the update",
            related_ids=[receipt["id"]],
        )
        assert not failed, filed
        task = filed["id"]
        draft = await _sub_task(client, office, board, task, "Write the draft")
        await _sub_task(client, office, board, task, "Check the draft")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await briefs.sync_cards(board, task)
        [new] = _cards_for(db_uri, chat_id, task)
        assert new["card"]["state"] == "new"
        assert (new["card"]["done"], new["card"]["total"]) == (0, 2)

        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            add_labels=[{"key": "needs-human", "value": "Ship it?"}],
            comment=f"@{ALICE} Ship it now?",
        )
        assert not failed, asked
        await briefs.sync_cards(board, task)
        assert _cards(db_uri, chat_id)[-1]["card"]["state"] == "waiting"
        answered = await client.post(
            f"/v1/projects/{board}/tickets/{task}/comments",
            headers=HEADERS,
            json={"text": "Ship it"},
        )
        assert answered.status_code in (200, 201), answered.text
        await briefs.sync_cards(board, task)
        assert _cards(db_uri, chat_id)[-1]["card"]["state"] == "answered"

        await _finish(client, office, draft, _FINAL)
        await _finish(client, office, task, _FINAL)
        closed = next(
            event
            for event in factory.tickets.list_events(board, task, newest_first=True).items
            if event.kind == "updated"
            and (event.payload.get("changes") or {}).get("stage_id") == "done"
        )
        post_outcome(factory, factory.project(board, refresh_gate=False), closed)
        assert [entry["card"]["state"] for entry in _cards_for(db_uri, chat_id, task)] == [
            "new",
            "waiting",
            "answered",
            "done",
        ]
        done = _cards(db_uri, chat_id)[-1]
        assert done["event_type"] == TASK_OUTCOME_EVENT_TYPE
        assert done["outcome"] == "done"
        assert (done["card"]["done"], done["card"]["total"]) == (1, 2)
    finally:
        for remove in unregister:
            remove()


async def test_a_task_recorded_with_a_finished_part_gets_no_new_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a New card is posted only while no part of the task has finished, as the
    sync's is."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        part = await _sub_task(client, office, board, receipt["id"], "Tag the release")
        await _finish(client, office, part, _FINAL)
        project = factory.project(board, refresh_gate=False)
        recorded = _cards(db_uri, chat_id)
        assert post_new_card(factory, project, chat_id, receipt["id"]) is None
        assert _cards(db_uri, chat_id) == recorded
    finally:
        for remove in unregister:
            remove()


def test_a_filed_chat_is_looked_up_once_per_task_and_bounded(monkeypatch: Any) -> None:
    """Guards that the filing chat is read once per ticket, misses included, and that the
    memory stays bounded by dropping the oldest."""
    looked_up: list[str] = []

    def creating(_factory: Any, _project: Any, task: Any) -> str | None:
        looked_up.append(task.id)
        return None if task.id == "b" else f"chat-{task.id}"

    monkeypatch.setattr(progress_cards, "creating_thread", creating)
    filed = FiledChats(limit=2)
    for ticket in ("a", "a", "b", "b", "c"):
        assert filed.chat(None, None, SimpleNamespace(id=ticket)) == (
            None if ticket == "b" else f"chat-{ticket}"
        )
    assert looked_up == ["a", "b", "c"]
    # "a" was the oldest past the bound, so it is read again.
    assert filed.chat(None, None, SimpleNamespace(id="a")) == "chat-a"
    assert looked_up == ["a", "b", "c", "a"]


def test_a_done_cards_take_is_its_first_paragraph_and_short() -> None:
    """Guards that a Done card shows a short take; the whole result is behind Show result."""
    assert short_take("It's finished.\n\nThanks, here's the whole update: ...") == (
        "It's finished."
    )
    long = "word " * 200
    assert len(short_take(long)) <= DONE_TAKE_MAX_CHARS
    assert short_take("\n\n  ") == ""


async def test_an_execution_event_that_clears_a_question_is_heard() -> None:
    """Guards that a merge's ask clear, written as an execution event, still reaches the
    cards, while other execution events stay quiet."""
    briefs = TaskBriefs(SimpleNamespace())  # type: ignore[arg-type]
    briefs._loop = asyncio.get_running_loop()
    scheduled: list[str] = []

    def schedule(_workspace: int, _project: str, ticket: str) -> None:
        scheduled.append(ticket)

    briefs._schedule = schedule  # type: ignore[method-assign]

    def change(ticket: str, payload: dict[str, Any]) -> Any:
        events = [SimpleNamespace(kind="execution", payload=payload)]
        return SimpleNamespace(workspace_id=1, project_id="p", ticket_id=ticket, events=events)

    briefs._heard(change("quiet", {"text": "Ran the checks."}))
    briefs._heard(change("merged", {"text": "Merged.", "cleared_by": "merge"}))
    await asyncio.sleep(0)
    assert scheduled == ["merged"]


def test_a_moved_step_shows_its_title_and_another_agents_step_does_not() -> None:
    """A step moved to the project the task scaled up into keeps its title on the card;
    a step on another agent's board stays a placeholder."""
    from types import SimpleNamespace

    from omnigent.factory.sub_tasks import SubTask, _title
    from omnigent.factory.ticket_store import TicketRef
    from omnigent.omni_agents.progress_cards import sub_task_title

    ticket = SimpleNamespace(title="Draft the plan")
    ref = TicketRef("p1", "t1")
    moved = SubTask(ref, ticket, None, False, None, editable=False, realized=True)
    other = SubTask(ref, ticket, None, False, None, editable=False, hidden=True)
    assert sub_task_title(moved) == "Draft the plan"
    assert _title(moved) == "“Draft the plan”"
    assert sub_task_title(other) == "A sub-task on another board"
    assert _title(other) == "a sub-task on another board"


async def test_an_answer_given_while_a_part_runs_is_not_still_needed_on_the_next_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a question answered while another part runs is stated as answered, with
    its answer, on its card and on the next finished part's card, and that neither
    says it still waits on the person or names the answered part as what's next."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        task = receipt["id"]
        title, build, notes, _tag = [
            await _sub_task(client, office, board, task, name)
            for name in ("Pick the title", "Build the page", "Write the notes", "Tag it")
        ]
        project = factory.project(board, refresh_gate=False)
        stages = project_stages(factory_settings(project.config))
        working = next(
            stage.id
            for stage in stages.stages
            if stage.id != stages.initial_stage_id and not stage.is_complete
        )
        failed, moved = await _call(
            client, office, "ticket_update", ticket_id=build, stage_id=working
        )
        assert not failed, moved
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=title,
            add_labels=[{"key": "needs-human", "value": "Which title?"}],
            comment=f"@{ALICE} Which title should the release use?",
        )
        assert not failed, asked
        await briefs.heard(board, title)

        answered = await client.post(
            f"/v1/projects/{board}/tickets/{title}/comments",
            headers=HEADERS,
            json={"text": "Use title B"},
        )
        assert answered.status_code in (200, 201), answered.text
        # The answer lands while the build part still runs.
        await briefs.heard(board, title)
        card = _cards(db_uri, chat_id)[-1]
        assert card["card"]["state"] == "answered"
        assert card["text"].endswith("Answer: Use title B")

        ticket = factory.tickets.get_ticket(board, task)
        progress = build_card(factory, project, ticket, "progress", take="Title is set.")
        assert progress["questions"] == 0

        await _finish(client, office, notes, _FINAL)
        await briefs.heard(board, notes)
        assert delivery.sent == []
        completion = _cards(db_uri, chat_id)[-1]
        assert completion["card"]["state"] == "progress"
        assert completion["card"]["finished"] == ["Write the notes"]
        assert completion["card"]["questions"] == 0
        assert completion["text"] == card_line(completion["card"])
        assert "Waiting on you" not in completion["text"]
        assert "Which title" not in completion["text"]
    finally:
        for remove in unregister:
            remove()
