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
from omnigent.omni_agents.task_outcomes import (
    TASK_OUTCOME_EVENT_TYPE,
    post_outcome,
    task_result,
)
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


_FIRST_NOTE = (
    "Wrote the first note to fe6-d3-one.md. It lists the release steps in the order the team "
    "runs them, with an owner for each step and the date someone last checked it against the "
    "running system."
)
_SECOND_NOTE = (
    "Wrote the second note to fe6-d3-two.md. It lists the rollback steps in the order to run "
    "them, with the command for each step and where its output is kept for the on-call person."
)


_START_NOTE = (
    "I've started on the first note. When it's done, I'll ask you which color the second "
    "note should use, and I won't pick one for you."
)
_CLOSING_NOTE = (
    "Both notes are written, and the rollback steps are the ones to check first. Tell me if "
    "anything in them needs changing."
)


async def test_writes_no_listener_heard_reach_the_chat_on_the_next_catch_up(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a sub-task finishing and another asking, while nothing was listening (a
    restart, or a read that failed), still reach the chat that recorded the task on the next
    catch-up: its count, the finished part's card and the Waiting card, each posted once,
    and only by the replica that owns the board."""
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
        failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title="Plan the offsite")
        assert not failed, receipt
        task = receipt["id"]
        one = await _sub_task(client, office, board, task, "Break down the request")
        two = await _sub_task(client, office, board, task, "Book the venue")
        await _finish(client, office, one, _FINAL)
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=two,
            add_labels=[{"key": "needs-human", "value": "Which city?"}],
            comment=f"@{ALICE} Which city should the venue be in?",
        )
        assert not failed, asked
        # Nothing heard those writes, so the chat still shows the plan only.
        before = [entry["card"]["state"] for entry in _cards(db_uri, chat_id)]
        assert "waiting" not in before, before

        async def owns_nothing(projects: Any) -> set[str]:
            return set()

        elsewhere = TaskBriefs(factory, _Delivery(), owned_projects=owns_nothing)  # type: ignore[arg-type]
        assert await elsewhere.catch_up_once() == 0
        assert [entry["card"]["state"] for entry in _cards(db_uri, chat_id)] == before

        async def owns_all(projects: Any) -> set[str]:
            return set(projects)

        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery, owned_projects=owns_all)  # type: ignore[arg-type]
        assert await briefs.catch_up_once() == 1
        cards = _cards(db_uri, chat_id)
        latest = cards[-1]["card"]
        assert latest["state"] == "waiting", [entry["card"]["state"] for entry in cards]
        assert (latest["done"], latest["total"]) == (1, 2)
        assert latest["ask"]["ticket_id"] == two
        assert any(
            entry["card"]["state"] == "progress" and entry["card"]["done"] == 1 for entry in cards
        ), [entry["card"]["state"] for entry in cards]

        # The board and the chat now agree, so another pass writes nothing, nor starts a turn.
        def history() -> list[list[str]]:
            return [
                [event.id for event in factory.tickets.list_events(board, ticket, limit=200).items]
                for ticket in (task, one, two)
            ]

        events = history()
        assert await briefs.catch_up_once() == 1
        assert len(_cards(db_uri, chat_id)) == len(cards)
        assert history() == events
        assert delivery.sent == []
    finally:
        for remove in unregister:
            remove()


_GREETED_SECOND_NOTE = f"Thanks, Sam! {_SECOND_NOTE}"


class _Delivery:
    """Records the turns the task watcher sends, in place of starting a model's turn."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []
        #: What the next delivery does: started (True), nothing saved (None), or deferred.
        self.result: bool | type[Exception] | None = True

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
        # Nothing is planned yet: the New card waits for the plan, so it's posted once.
        assert receipt["card_posted"] is False
        assert _cards(db_uri, chat_id) == []

        ramp = await _sub_task(client, office, board, task, "Merge the ramp to 0%")
        check = await _sub_task(
            client, office, board, task, "Check new exports skip the old queue"
        )
        await TaskBriefs(factory, _Delivery()).sync_cards(board, task)  # type: ignore[arg-type]
        [new] = _cards(db_uri, chat_id)
        assert new["event_type"] == PROGRESS_CARD_EVENT_TYPE
        assert new["card"]["state"] == "new"
        assert (new["card"]["done"], new["card"]["total"]) == (0, 2)
        assert new["card"]["next"] == "Merge the ramp to 0%"
        # Each card leads with what changed, and its state is the task's own.
        assert (new["card"]["change"], new["card"]["task_state"]) == (
            "Planned 2 steps",
            "in_progress",
        )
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
        # The part's own result, from its final update, is the card's take.
        assert progress["take"] == "The export is at 0% (merged at 11:43 AM)"
        assert progress["questions"] == 0
        assert progress["change"] == "Finished 1 step"
        assert progress["planned"] == []
        assert len(_cards(db_uri, chat_id)) == 2
        # Heard again, it isn't posted twice.
        await briefs.heard(board, ramp)
        assert len(_cards(db_uri, chat_id)) == 2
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
        assert (done["card"]["change"], done["card"]["task_state"]) == (
            "Finished the task",
            "done",
        )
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
        [new] = _cards(db_uri, chat_id)
        assert new["card"]["state"] == "new"

        # The task closes, and no one posts its line: the notifier skipped that event.
        await _finish(client, office, check, _CHECKED)
        assert await briefs.reconcile(board, task) == "closed"
        assert [item["card"]["state"] for item in _cards(db_uri, chat_id)] == ["new"]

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
        # The plan filed after the task was recorded is on its one New card.
        cards = _cards(db_uri, chat_id)
        assert [card["card"]["state"] for card in cards] == ["new"]
        planned = cards[-1]["card"]
        assert (planned["done"], planned["total"]) == (0, 2)
        assert planned["planned"] == ["Write the notes", "Tag the release"]
        # The task is being worked on, so the line says what happened, not "New".
        assert planned["task_state"] == "in_progress"
        assert planned["change"] == "Planned 2 steps"
        assert cards[-1]["text"].startswith(
            f"T-{receipt['number']}: 0 of 2 done. Planned 2 steps."
        )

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
        assert len(_cards(db_uri, chat_id)) == 2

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
        assert [entry["card"]["state"] for entry in cards] == ["new", "waiting", "answered"]
        done = cards[-1]["card"]
        assert done["ask"]["key"] == ask["key"]
        assert done["ask"]["answer"] == "Use 2.4"
        assert done["ask"]["answered_by_you"] is True
        assert cards[-1]["text"].startswith(f"T-{receipt['number']}: Answered.")
        await briefs.heard(board, notes)
        assert len(_cards(db_uri, chat_id)) == 3
    finally:
        for remove in unregister:
            remove()


async def test_a_task_opened_in_its_own_chat_gets_its_waiting_card_there(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a sub-task's question is carded in the person's own chat about the task,
    the chat they open it in, as the task's Done card is."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, _recorded, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        factory = client._transport.app.state.factory
        task = receipt["id"]
        own = _agent_in(db_uri, board)
        own_id = own[ORCHESTRATION_SOURCE_HEADER]
        claimed = await client.put(
            f"/v1/omni-agents/{board}/tasks/{task}/chat",
            json={"conversation_id": own_id},
            headers=HEADERS,
        )
        assert claimed.status_code == 200, claimed.text
        assert claimed.json()["conversation_id"] == own_id
        notes = await _sub_task(client, office, board, task, "Write the notes")
        await _sub_task(client, office, board, task, "Tag the release")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await briefs.heard(board, notes)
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
        # The task's own chat opens on its live card, so its plan gets no New card there.
        assert [entry["card"]["state"] for entry in _cards(db_uri, own_id)] == ["waiting"]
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


async def test_a_card_takes_what_its_part_delivered_and_done_takes_the_whole_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a progress card's take is the result of the part it lists, from that part's
    own final update, and that the Done card's take covers every part, not only the first."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Write two notes")
        factory = client._transport.app.state.factory
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        first = await _sub_task(client, office, board, task, "Write test note fe6-d3-one")
        second = await _sub_task(client, office, board, task, "Write test note fe6-d3-two")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await _finish(client, office, first, _FIRST_NOTE)
        await briefs.heard(board, first)
        progress = _cards(db_uri, chat_id)[-1]["card"]
        assert progress["state"] == "progress"
        assert progress["take"].startswith("Wrote the first note to fe6-d3-one.md")
        # The task's own comment, written while the second part still runs, says only what
        # the first part delivered.
        failed, note = await _call(
            client, office, "ticket_update", ticket_id=task, comment=_FIRST_NOTE
        )
        assert not failed, note
        await _finish(client, office, second, _SECOND_NOTE)
        # The task is moved to Done by its worker, not closed by its sub-tasks.
        failed, moved = await _call(
            client, office, "ticket_update", ticket_id=task, stage_id="done"
        )
        assert not failed, moved
        project = factory.project(board, refresh_gate=False)
        closed = next(
            event
            for event in factory.tickets.list_events(board, task, newest_first=True).items
            if event.kind == "updated"
            and (event.payload.get("changes") or {}).get("stage_id") == "done"
        )
        post_outcome(factory, project, closed)
        done = _cards(db_uri, chat_id)[-1]["card"]
        assert done["state"] == "done"
        # One sentence per part, never a part's whole result cut at the card's limit.
        assert done["take"] == (
            "Wrote the first note to fe6-d3-one.md; Wrote the second note to fe6-d3-two.md"
        ), done["take"]
    finally:
        for remove in unregister:
            remove()


async def test_a_done_take_is_the_agents_own_final_update_when_it_wrote_one(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task's Done take is its own final update when its agent wrote one, and
    that a card's take keeps the file a part names as inline code, so the card can link it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Write two notes")
        factory = client._transport.app.state.factory
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        first = await _sub_task(client, office, board, task, "Write test note fe6-d3-one")
        second = await _sub_task(client, office, board, task, "Write test note fe6-d3-two")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await _finish(
            client,
            office,
            first,
            _FIRST_NOTE.replace("fe6-d3-one.md", "`fe6-d3-one.md`"),
        )
        await briefs.heard(board, first)
        progress = _cards(db_uri, chat_id)[-1]["card"]
        assert progress["take"] == "Wrote the first note to `fe6-d3-one.md`", progress["take"]
        await _finish(client, office, second, _SECOND_NOTE)
        # The agent's own final update of the task says what it delivered, and it wins.
        agent_final = (
            "Both notes are written: the release steps are in the first one and the rollback "
            "steps are in the second. Each has an owner and a date, and the team can follow "
            "them as they stand."
        )
        failed, closing = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            stage_id="done",
            comment=agent_final,
            final=True,
        )
        assert not failed, closing
        project = factory.project(board, refresh_gate=False)
        closed = next(
            event
            for event in factory.tickets.list_events(board, task, newest_first=True).items
            if event.kind == "updated"
            and (event.payload.get("changes") or {}).get("stage_id") == "done"
        )
        post_outcome(factory, project, closed)
        done = _cards(db_uri, chat_id)[-1]["card"]
        assert done["take"] == agent_final, done["take"]
    finally:
        for remove in unregister:
            remove()


def _closing_event(factory: Any, board: str, task: str) -> Any:
    """The event that moved *task* to done."""
    return next(
        event
        for event in factory.tickets.list_events(board, task, newest_first=True).items
        if event.kind == "updated"
        and (event.payload.get("changes") or {}).get("stage_id") == "done"
    )


async def test_a_note_the_agent_left_when_it_started_is_not_the_done_result(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a promise the agent left the person before any work started isn't appended
    to the result of a task its parts closed: only what it said after the work is."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, _chat, office, receipt = await _task_chat(client, db_uri, "Write two notes")
        factory = client._transport.app.state.factory
        task = receipt["id"]
        first = await _sub_task(client, office, board, task, "Write test note fe6-d3-one")
        second = await _sub_task(client, office, board, task, "Write test note fe6-d3-two")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        failed, started = await _call(
            client, office, "ticket_update", ticket_id=task, comment=_START_NOTE, audience="human"
        )
        assert not failed, started
        await _finish(client, office, first, _FIRST_NOTE)
        await briefs.heard(board, first)
        await _finish(client, office, second, _SECOND_NOTE)
        await briefs.heard(board, second)
        project = factory.project(board, refresh_gate=False)
        ticket = factory.tickets.get_ticket(board, task)
        assert ticket is not None
        assert ticket.stage_id == "done", "the parts should have closed the task"
        result = task_result(factory, project, ticket, "done")
        assert _START_NOTE not in result, result
        assert result == f"{_FIRST_NOTE}\n\n{_SECOND_NOTE}", result
    finally:
        for remove in unregister:
            remove()


async def test_a_note_the_agent_left_after_the_parts_finished_is_the_done_result(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a note the agent leaves once its parts are done still follows their results
    in the Done result, and that the start note before the work stays out of it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, _chat, office, receipt = await _task_chat(client, db_uri, "Write two notes")
        factory = client._transport.app.state.factory
        task = receipt["id"]
        first = await _sub_task(client, office, board, task, "Write test note fe6-d3-one")
        second = await _sub_task(client, office, board, task, "Write test note fe6-d3-two")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        failed, started = await _call(
            client, office, "ticket_update", ticket_id=task, comment=_START_NOTE, audience="human"
        )
        assert not failed, started
        await _finish(client, office, first, _FIRST_NOTE)
        await briefs.heard(board, first)
        await _finish(client, office, second, _SECOND_NOTE)
        await briefs.heard(board, second)
        failed, closing = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            comment=_CLOSING_NOTE,
            audience="human",
        )
        assert not failed, closing
        project = factory.project(board, refresh_gate=False)
        ticket = factory.tickets.get_ticket(board, task)
        assert ticket is not None
        result = task_result(factory, project, ticket, "done")
        assert _START_NOTE not in result, result
        delivered = f"{_FIRST_NOTE}\n\n{_SECOND_NOTE}"
        assert result == f"{delivered}\n\n{_CLOSING_NOTE}", result
    finally:
        for remove in unregister:
            remove()


async def test_a_part_update_opening_with_a_greeting_gives_its_delivered_sentence_as_the_take(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a part whose update opens with a greeting to the person gives the sentence
    saying what it delivered as the Done take, not the greeting."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Write two notes")
        factory = client._transport.app.state.factory
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        first = await _sub_task(client, office, board, task, "Write test note fe6-d3-one")
        second = await _sub_task(client, office, board, task, "Write test note fe6-d3-two")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await _finish(client, office, first, _FIRST_NOTE)
        await briefs.heard(board, first)
        await _finish(client, office, second, _GREETED_SECOND_NOTE)
        failed, moved = await _call(
            client, office, "ticket_update", ticket_id=task, stage_id="done"
        )
        assert not failed, moved
        project = factory.project(board, refresh_gate=False)
        closed = _closing_event(factory, board, task)
        post_outcome(factory, project, closed)
        done = _cards(db_uri, chat_id)[-1]["card"]
        assert done["state"] == "done"
        assert done["take"] == (
            "Wrote the first note to fe6-d3-one.md; Wrote the second note to fe6-d3-two.md"
        ), done["take"]
    finally:
        for remove in unregister:
            remove()


@pytest.mark.parametrize(
    ("update", "take"),
    [
        ("Thanks, Sam! Wrote the note to fe6-d3-one.md.", "Wrote the note to fe6-d3-one.md"),
        (
            "Thanks, Sam! Wrote the note. It has three lines.",
            "Wrote the note",
        ),
    ],
)
def test_a_greeting_before_the_delivered_sentence_is_skipped(update: str, take: str) -> None:
    """Guards that the delivered sentence is the take even when it's the update's last one."""
    from omnigent.omni_agents.task_briefs import _first_sentence

    assert _first_sentence(update) == take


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


async def test_a_question_the_new_card_counted_stops_counting_once_an_agent_clears_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the New card's "questions waiting" count comes down once the question
    it counted is cleared, here by an agent with a note, as a board's Lead clears one."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        task = receipt["id"]
        notes = await _sub_task(client, office, board, task, "Write the notes")
        await _sub_task(client, office, board, task, "Tag the release")
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=notes,
            add_labels=[{"key": "needs-human", "value": "Which version?"}],
            comment=f"@{ALICE} Which version goes in the notes?",
        )
        assert not failed, asked
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await briefs.sync_cards(board, task)
        news = [e["card"] for e in _cards(db_uri, chat_id) if e["card"]["state"] == "new"]
        assert [card["questions"] for card in news] == [1]
        failed, cleared = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=notes,
            remove_labels=["needs-human"],
            comment="Use 2.4.",
        )
        assert not failed, cleared
        await briefs.sync_cards(board, task)
        news = [e["card"] for e in _cards(db_uri, chat_id) if e["card"]["state"] == "new"]
        assert news[-1]["questions"] == 0, news
        assert news[-1]["plan_ids"] == news[0]["plan_ids"]
        # Read again, nothing more is posted.
        count = len(_cards(db_uri, chat_id))
        await briefs.sync_cards(board, task)
        assert len(_cards(db_uri, chat_id)) == count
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
        assert [card["total"] for card in news] == [2, 1, 2]
        assert news[-1]["planned"] == ["Write the notes", "Tag the release"]
        await briefs.sync_cards(board, task)
        assert len(_cards(db_uri, chat_id)) == 3
    finally:
        for remove in unregister:
            remove()


async def test_a_plan_that_reads_the_same_posts_no_second_card_and_a_started_step_says_so(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a card is posted only for a change the person can read, and that a plan
    whose first step is already underway says it started rather than that it's new."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        task = receipt["id"]
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        notes = await _sub_task(client, office, board, task, "Write the notes")
        tag = await _sub_task(client, office, board, task, "Tag the release")
        await briefs.sync_cards(board, task)
        assert [card["card"]["change"] for card in _cards(db_uri, chat_id)] == ["Planned 2 steps"]
        # The same step filed again: the plan's ids change, but nothing the card says does.
        removed = await client.delete(
            f"/v1/projects/{board}/tickets/{task}/children/{tag}", headers=HEADERS
        )
        assert removed.status_code == 200, removed.text
        await _sub_task(client, office, board, task, "Tag the release")
        await briefs.sync_cards(board, task)
        assert len(_cards(db_uri, chat_id)) == 1

        failed, moved = await _call(
            client, office, "ticket_update", ticket_id=notes, stage_id="in_progress"
        )
        assert not failed, moved
        project = factory.project(board, refresh_gate=False)
        started = build_card(factory, project, factory.tickets.get_ticket(board, task), "new")
        assert (started["change"], started["task_state"]) == (
            "Started: Write the notes",
            "in_progress",
        )
        assert "New" not in card_line(started)
    finally:
        for remove in unregister:
            remove()


async def test_a_task_with_no_plan_yet_waits_for_it_to_post_its_new_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the New card is posted once, with its plan: work starting with nothing
    planned posts nothing, and the first sub-task posts it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Write the update")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await briefs.sync_cards(board, receipt["id"])
        assert _cards(db_uri, chat_id) == []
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
        assert _cards(db_uri, chat_id) == []
        await _sub_task(client, office, board, receipt["id"], "Draft the three lines")
        await briefs.sync_cards(board, receipt["id"])
        await briefs.sync_cards(board, receipt["id"])
        [new] = _cards(db_uri, chat_id)
        assert new["card"]["state"] == "new"
        assert new["card"]["planned"] == ["Draft the three lines"]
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
        [waiting] = _cards(db_uri, chat_id)
        assert waiting["card"]["state"] == "waiting"
        assert waiting["card"]["ask"]["ticket_id"] == filed["id"]
        # No New card yet: the task has no plan.
        await briefs.heard(board, filed["id"])
        assert len(_cards(db_uri, chat_id)) == 1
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
        assert len(_cards(db_uri, chat_id)) == 1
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
        [new] = _cards(db_uri, chat_id)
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
        assert [entry["card"]["state"] for entry in _cards(db_uri, chat_id)] == [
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


async def test_a_chat_filed_task_keeps_its_cards_once_its_own_chat_opens(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task the chat filed itself, once the person opens their own chat about
    it, posts nothing already in the chat that filed it: no second New card, no repeat of an
    answered question, and a question replaced by a newer one on its ticket is settled where
    its card is, while the newer one's card goes to the person's own chat."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        filed_in = chat[ORCHESTRATION_SOURCE_HEADER]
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
        first = await _sub_task(client, office, board, task, "Write the draft")
        await _sub_task(client, office, board, task, "Check the draft")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]

        async def ask(question: str) -> None:
            failed, asked = await _call(
                client,
                office,
                "ticket_update",
                ticket_id=first,
                add_labels=[{"key": "needs-human", "value": question}],
                comment=f"@{ALICE} {question}",
            )
            assert not failed, asked
            await briefs.heard(board, first)

        await briefs.heard(board, first)
        assert [entry["card"]["state"] for entry in _cards(db_uri, filed_in)] == ["new"]
        await ask("Which repo should I work in?")
        answered = await client.post(
            f"/v1/projects/{board}/tickets/{first}/comments",
            headers=HEADERS,
            json={"text": "The docs repo"},
        )
        assert answered.status_code in (200, 201), answered.text
        await briefs.heard(board, first)
        await ask("Which branch?")

        own = _agent_in(db_uri, board)
        own_id = own[ORCHESTRATION_SOURCE_HEADER]
        claimed = await client.put(
            f"/v1/omni-agents/{board}/tasks/{task}/chat",
            json={"conversation_id": own_id},
            headers=HEADERS,
        )
        assert claimed.status_code == 200, claimed.text
        await briefs.heard(board, first)
        assert len(_cards(db_uri, filed_in)) == 4, _cards(db_uri, filed_in)
        assert _cards(db_uri, own_id) == []

        await ask("How would you like to go on?")
        await briefs.heard(board, first)
        await briefs.heard(board, first)
        # The replacing question updates the Waiting card in the chat that holds it.
        filed_cards = _cards(db_uri, filed_in)
        filed_states = [entry["card"]["state"] for entry in filed_cards]
        assert filed_states == ["new", "waiting", "answered", "waiting", "waiting"], filed_states
        assert filed_cards[-1]["card"]["ask"]["question"].endswith(
            "How would you like to go on?"
        ), filed_cards[-1]
        assert _cards(db_uri, own_id) == []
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
        assert post_new_card(factory, project, chat_id, receipt["id"]) is None
        assert _cards(db_uri, chat_id) == []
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


def test_a_step_on_another_board_of_the_same_person_shows_its_title_without_its_suffix() -> None:
    """A step handed to another of the task owner's agents keeps its title on the card, and
    the "(for <agent> T-n)" its filer added never shows."""
    from types import SimpleNamespace

    from omnigent.factory.sub_tasks import SubTask, _title, shown_title
    from omnigent.factory.ticket_store import TicketRef
    from omnigent.omni_agents.progress_cards import sub_task_title

    ticket = SimpleNamespace(title="Build the CLI on a new branch (for UX test p27 T-1)")
    ref = TicketRef("p1", "t1")
    handed = SubTask(ref, ticket, None, False, None, editable=False, same_owner=True)
    assert sub_task_title(handed) == "Build the CLI on a new branch"
    assert _title(handed) == "“Build the CLI on a new branch”"
    # Someone else's agent's board still shows only the placeholder.
    others = SubTask(ref, ticket, None, False, None, editable=False)
    assert sub_task_title(others) == "A sub-task on another board"
    # Nor does a board of the same owner that the reader can't open.
    unreadable = SubTask(
        ref, ticket, None, False, None, editable=False, hidden=True, same_owner=True
    )
    assert _title(unreadable) == "a sub-task on another board"
    assert shown_title("Plan (for the launch)") == "Plan (for the launch)"
    assert shown_title("(for Ship T-1)") == "(for Ship T-1)"


async def test_a_question_asked_again_is_not_no_longer_needed_while_it_is_open(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task's question raised again, such as when it's marked stuck, leaves no
    "No longer needed" card while the task still waits on the person; that card comes only
    once the question goes away or the task ends."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        factory = client._transport.app.state.factory
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            add_labels=[{"key": "needs-human", "value": "Which repo?"}],
            comment=f"@{ALICE} Which repo should I work in?",
        )
        assert not failed, asked
        await briefs.sync_cards(board, task)
        assert _cards(db_uri, chat_id)[-1]["card"]["state"] == "waiting"
        failed, again = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            add_labels=[{"key": "needs-human", "value": "Stuck: which repo?"}],
            comment=f"@{ALICE} I'm stuck until I know which repo to work in.",
        )
        assert not failed, again
        await briefs.sync_cards(board, task)
        states = [entry["card"]["state"] for entry in _cards(db_uri, chat_id)]
        assert "retired" not in states, states
        assert states[-1] == "waiting", states

        failed, dropped = await _call(
            client, office, "ticket_update", ticket_id=task, stage_id="canceled"
        )
        assert not failed, dropped
        await briefs.sync_cards(board, task)
        asks = [entry["card"] for entry in _cards(db_uri, chat_id) if entry["card"].get("ask")]
        assert [card["state"] for card in asks].count("retired") == 2, asks
    finally:
        for remove in unregister:
            remove()


async def test_a_question_raised_again_in_the_same_words_keeps_one_waiting_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a question raised again with the same words, while its card still waits,
    is that card: no second Waiting card beside it, and the one card is the one answered."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        factory = client._transport.app.state.factory
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        question = f"@{ALICE} Which repo should I work in?"
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            add_labels=[{"key": "needs-human", "value": "Which repo?"}],
            comment=question,
        )
        assert not failed, asked
        await briefs.sync_cards(board, task)
        failed, again = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            add_labels=[{"key": "needs-human", "value": "Which repo? Asking again."}],
            comment=question,
        )
        assert not failed, again
        await briefs.sync_cards(board, task)
        states = [entry["card"]["state"] for entry in _cards(db_uri, chat_id)]
        assert states == ["waiting"], states

        answered = await client.post(
            f"/v1/projects/{board}/tickets/{task}/comments",
            headers=HEADERS,
            json={"text": "The docs repo"},
        )
        assert answered.status_code in (200, 201), answered.text
        await briefs.sync_cards(board, task)
        states = [entry["card"]["state"] for entry in _cards(db_uri, chat_id)]
        assert states == ["waiting", "answered"], states
    finally:
        for remove in unregister:
            remove()


async def test_replaced_questions_settle_too_and_the_live_one_has_the_answer(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a question replaced by another on its ticket still settles its own card:
    each Waiting card of the ticket gets a settle item, the replaced one retired, and the live
    question's card, written last, carries the answer."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        factory = client._transport.app.state.factory
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        for label, comment in (
            ("Which repo?", "Which repo should I work in?"),
            ("Which branch?", "Which branch should I use?"),
        ):
            failed, asked = await _call(
                client,
                office,
                "ticket_update",
                ticket_id=task,
                add_labels=[{"key": "needs-human", "value": label}],
                comment=f"@{ALICE} {comment}",
            )
            assert not failed, asked
            await briefs.sync_cards(board, task)
        answered = await client.post(
            f"/v1/projects/{board}/tickets/{task}/comments",
            headers=HEADERS,
            json={"text": "The main branch"},
        )
        assert answered.status_code in (200, 201), answered.text
        await briefs.sync_cards(board, task)
        cards = _cards(db_uri, chat_id)
        assert [entry["card"]["state"] for entry in cards] == [
            "waiting",
            "waiting",
            "retired",
            "answered",
        ], [entry["card"]["state"] for entry in cards]
        assert cards[2]["card"]["ask"]["question"].endswith("Which repo should I work in?"), cards[
            2
        ]
        assert cards[3]["card"]["ask"]["question"].endswith("Which branch should I use?"), cards[3]
        assert cards[3]["card"]["ask"]["answer"] == "The main branch", cards[3]
    finally:
        for remove in unregister:
            remove()


async def test_an_answer_before_a_newer_question_is_answered_without_a_sync_between(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a question answered and then followed by a newer one, with no sync in
    between, still shows its answer: the newer question gets its own card after it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        factory = client._transport.app.state.factory
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        failed, asked = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            add_labels=[{"key": "needs-human", "value": "Which repo?"}],
            comment=f"@{ALICE} Which repo should I work in?",
        )
        assert not failed, asked
        await briefs.sync_cards(board, task)
        answered = await client.post(
            f"/v1/projects/{board}/tickets/{task}/comments",
            headers=HEADERS,
            json={"text": "The docs repo"},
        )
        assert answered.status_code in (200, 201), answered.text
        failed, again = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=task,
            add_labels=[{"key": "needs-human", "value": "Which branch?"}],
            comment=f"@{ALICE} Which branch should I use?",
        )
        assert not failed, again
        await briefs.sync_cards(board, task)
        cards = _cards(db_uri, chat_id)
        assert [entry["card"]["state"] for entry in cards] == [
            "waiting",
            "answered",
            "waiting",
        ], [entry["card"]["state"] for entry in cards]
        assert cards[1]["card"]["ask"]["answer"] == "The docs repo", cards[1]
        assert cards[2]["card"]["ask"]["question"].endswith("Which branch should I use?")
    finally:
        for remove in unregister:
            remove()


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


async def test_a_task_whose_chat_is_switched_keeps_its_cards_in_one_place(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that once the person opens their own chat about a task, the cards already in
    the recording chat aren't posted again in the new one, and that the answer to a question
    marks its Waiting card in the chat that holds it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        factory = client._transport.app.state.factory
        recorded_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        notes = await _sub_task(client, office, board, task, "Write the notes")
        await _sub_task(client, office, board, task, "Tag the release")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        await briefs.heard(board, notes)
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
        recorded_states = [entry["card"]["state"] for entry in _cards(db_uri, recorded_id)]
        assert recorded_states == ["new", "waiting"]

        own = _agent_in(db_uri, board)
        own_id = own[ORCHESTRATION_SOURCE_HEADER]
        claimed = await client.put(
            f"/v1/omni-agents/{board}/tasks/{task}/chat",
            json={"conversation_id": own_id},
            headers=HEADERS,
        )
        assert claimed.status_code == 200, claimed.text
        # The question is already carded in the recording chat, so the new chat gets no copy.
        await briefs.heard(board, notes)
        assert _cards(db_uri, own_id) == []

        answered = await client.post(
            f"/v1/projects/{board}/tickets/{notes}/comments",
            headers=HEADERS,
            json={"text": "Use 2.4"},
        )
        assert answered.status_code in (200, 201), answered.text
        await briefs.heard(board, notes)
        assert _cards(db_uri, own_id) == []
        cards = _cards(db_uri, recorded_id)
        assert [entry["card"]["state"] for entry in cards] == ["new", "waiting", "answered"]
        assert cards[-1]["card"]["ask"]["answer"] == "Use 2.4"
        # Heard again, nothing more posts in either chat.
        await briefs.heard(board, notes)
        assert len(_cards(db_uri, recorded_id)) == 3
        assert _cards(db_uri, own_id) == []
    finally:
        for remove in unregister:
            remove()


async def test_a_completed_part_in_the_opened_task_chat_skips_what_the_agent_listed(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the progress card a completed part posts in the chat the person opened
    about a task leaves out the parts the agent's own card there already listed, and that the
    agent's own card can be posted there too."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, _recorded, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        factory = client._transport.app.state.factory
        task = receipt["id"]
        own = _agent_in(db_uri, board)
        own_id = own[ORCHESTRATION_SOURCE_HEADER]
        claimed = await client.put(
            f"/v1/omni-agents/{board}/tasks/{task}/chat",
            json={"conversation_id": own_id},
            headers=HEADERS,
        )
        assert claimed.status_code == 200, claimed.text
        ramp = await _sub_task(client, office, board, task, "Merge the ramp")
        check = await _sub_task(client, office, board, task, "Check new exports")
        await _finish(client, office, ramp, _FINAL)
        failed, posted = await _call(
            client,
            own,
            PROGRESS_TOOL_NAME,
            task=f"T-{receipt['number']}",
            take="The ramp is merged.",
        )
        assert not failed, posted
        assert [entry["card"]["finished"] for entry in _cards(db_uri, own_id)] == [
            ["Merge the ramp"]
        ]

        await _finish(client, office, check, _CHECKED)
        await TaskBriefs(factory, _Delivery()).heard(board, check)  # type: ignore[arg-type]
        cards = _cards(db_uri, own_id)
        assert [entry["card"]["finished"] for entry in cards] == [
            ["Merge the ramp"],
            ["Check new exports"],
        ]
    finally:
        for remove in unregister:
            remove()


async def test_a_task_opened_in_its_own_chat_sends_the_recording_chat_only_its_done(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that once the person opens their own chat about a task, its later part cards stay
    there, while its Done card, with its time, reaches both the own chat and the recording chat."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        factory = client._transport.app.state.factory
        recorded_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        own = _agent_in(db_uri, board)
        own_id = own[ORCHESTRATION_SOURCE_HEADER]
        claimed = await client.put(
            f"/v1/omni-agents/{board}/tasks/{task}/chat",
            json={"conversation_id": own_id},
            headers=HEADERS,
        )
        assert claimed.status_code == 200, claimed.text
        notes = await _sub_task(client, office, board, task, "Write the notes")
        check = await _sub_task(client, office, board, task, "Check the notes")
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        recorded_before = len(_cards(db_uri, recorded_id))
        await _finish(client, office, notes, _FINAL)
        await briefs.heard(board, notes)
        assert _cards(db_uri, own_id)[-1]["card"]["finished"] == ["Write the notes"]
        # The part card is only in the own chat; the recording chat gets nothing until Done.
        assert len(_cards(db_uri, recorded_id)) == recorded_before

        await _finish(client, office, check, _CHECKED)
        assert await briefs.reconcile(board, task) == "closed"
        closed = next(
            event
            for event in factory.tickets.list_events(board, task, newest_first=True).items
            if event.kind == "updated"
            and (event.payload.get("changes") or {}).get("stage_id") == "done"
        )
        post_outcome(factory, factory.project(board, refresh_gate=False), closed)
        recorded = _cards(db_uri, recorded_id)
        assert len(recorded) == recorded_before + 1
        done = recorded[-1]
        assert done["event_type"] == TASK_OUTCOME_EVENT_TYPE
        assert done["card"]["state"] == "done"
        assert (done["card"]["done"], done["card"]["total"]) == (2, 2)
        assert isinstance(done["card"]["posted_at"], int)
        own_done = _cards(db_uri, own_id)[-1]
        assert own_done["event_type"] == TASK_OUTCOME_EVENT_TYPE
        assert own_done["card"]["state"] == "done"
    finally:
        for remove in unregister:
            remove()


async def test_a_done_card_says_when_it_was_posted_as_every_other_card_does(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task's Done card carries the time it was posted, which its header shows
    as it does for the other cards."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Turn off the export ramp")
        factory = client._transport.app.state.factory
        check = await _sub_task(client, office, board, receipt["id"], "Check new exports")
        await _finish(client, office, check, _CHECKED)
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        assert await briefs.reconcile(board, receipt["id"]) == "closed"
        closed = next(
            event
            for event in factory.tickets.list_events(board, receipt["id"], newest_first=True).items
            if event.kind == "updated"
            and (event.payload.get("changes") or {}).get("stage_id") == "done"
        )
        post_outcome(factory, factory.project(board, refresh_gate=False), closed)
        [done] = [
            entry
            for entry in _cards(db_uri, chat[ORCHESTRATION_SOURCE_HEADER])
            if entry["card"]["state"] == "done"
        ]
        assert isinstance(done["card"]["posted_at"], int)
    finally:
        for remove in unregister:
            remove()


async def test_a_closing_step_the_chat_filed_is_part_of_its_task_and_posts_no_done_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a sub-task the chat filed with its own chat label, a closing step, posts no
    Done card or line of its own: the task's Done card is the only one."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        board, chat, office, receipt = await _task_chat(client, db_uri, "Ship the release")
        factory = client._transport.app.state.factory
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        task = receipt["id"]
        draft = await _sub_task(client, office, board, task, "Write the draft")
        failed, filed = await _call(
            client,
            chat,
            "ticket_create",
            title="Outcome confirmed",
            related_ids=[task],
        )
        assert not failed, filed
        closing = filed["id"]
        placed = await client.put(
            f"/v1/projects/{board}/tickets/{task}/children",
            headers=HEADERS,
            json={"child_ticket_id": closing},
        )
        assert placed.status_code == 200, placed.text
        # Filed through the chat's hand-off, the closing step carries the chat's label too.
        failed, labelled = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=closing,
            add_labels=[{"key": "omni-via-chat", "value": chat_id}],
        )
        assert not failed, labelled
        await _finish(client, office, draft, _FINAL)
        await _finish(client, office, closing, _CHECKED)
        briefs = TaskBriefs(factory, _Delivery())  # type: ignore[arg-type]
        assert await briefs.reconcile(board, task) == "closed"
        project = factory.project(board, refresh_gate=False)
        for ticket_id in (closing, task):
            for event in factory.tickets.list_events(board, ticket_id, newest_first=True).items:
                if (
                    event.kind == "updated"
                    and (event.payload.get("changes") or {}).get("stage_id") == "done"
                ):
                    post_outcome(factory, project, event)
        done = [entry for entry in _cards(db_uri, chat_id) if entry["card"]["state"] == "done"]
        assert [entry["card"]["ticket_id"] for entry in done] == [task]
        # The task's Done card carries what its parts delivered, the closing step's included.
        assert "New exports skip the old queue" in done[0]["card"]["take"]
        closing_number = factory.tickets.get_ticket(board, closing).number
        lines = [
            str(item.data.resource.get("text"))
            for item in SqlAlchemyConversationStore(db_uri)
            .list_items(chat_id, limit=200, type="resource_event")
            .data
            if item.data.event_type == TASK_OUTCOME_EVENT_TYPE
        ]
        # A part that's done says nothing of its own: the task's line is the one.
        assert [line for line in lines if line.startswith(f"T-{closing_number} ")] == []
        assert [line for line in lines if line.startswith(f"T-{receipt['number']} ")]
    finally:
        for remove in unregister:
            remove()


def test_a_take_clipped_inside_a_code_span_drops_the_open_tick() -> None:
    """Guards that a take clipped in the middle of a file name it links doesn't leave the
    rest of the card in code: the words before the name stay, the open span goes."""
    lead = "Wrote the note to " + "w" * (DONE_TAKE_MAX_CHARS - 40)
    take = short_take(f"{lead} `fe6-d3-one-and-a-longer-name.md` and more words after it.")
    assert take.endswith("…")
    assert "`" not in take
    assert take.startswith("Wrote the note to ww")


def test_a_take_clipped_inside_a_file_link_drops_the_partial_link() -> None:
    """Guards that a take clipped in the middle of a markdown link to a file it made doesn't
    show the link's raw brackets or a cut path: the words before it stay, the link goes."""
    lead = "Wrote the second note, " + "w" * (DONE_TAKE_MAX_CHARS - 50)
    take = short_take(f"{lead} [fe6-two.md](/v1/projects/p/files/f/content) and more.")
    assert take.endswith("…")
    assert "[" not in take and "](" not in take
    assert take.startswith("Wrote the second note, ww")
    # A whole link before the cut is kept.
    kept = short_take("See [a.md](/v1/x) then " + "w" * DONE_TAKE_MAX_CHARS)
    assert "[a.md](/v1/x)" in kept


def test_a_clipped_link_goes_whole_even_with_brackets_in_its_name_or_path() -> None:
    """Guards that a cut through a link whose name or path holds brackets, or between its name
    and path, still drops the whole link rather than leaving a stray bracket."""
    assert progress_cards.closed_link("see [notes [draft].md](/v1/p") == "see"
    assert progress_cards.closed_link("see [a.md]") == "see"
    assert progress_cards.closed_link("see [a.md](/v1/p[1") == "see"
    assert progress_cards.closed_link("- [x] done, a[0] kept") == "- [x] done, a[0] kept"
