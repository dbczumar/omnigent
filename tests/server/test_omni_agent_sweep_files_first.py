"""A sweep files a task for each item it lists, and a run its cost budget stopped fails.

Run against the real server's stores: the sweep is made through the scheduled-tasks API,
as the skills make it, and each sweep run is recorded as the server records it. A source's
items reach the sweep as the lines its reply lists them on; no real source is read.
"""

from __future__ import annotations

import dataclasses
import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.omni_agents.automations import (
    AGENT_RUN_BRIEF_MARKER,
    SOURCE_LINK_TICKET_LABEL_KEY,
    SOURCE_UNREACHABLE_ERROR_CODE,
    agent_run_brief,
    earlier_handled_items,
    install_match_run_requester,
    install_pull_request_title_reader,
    match_source,
    match_trigger_key,
    outcome_label_keys,
    previous_run_note,
    read_agent_project,
    resolve_run_outcome,
)
from omnigent.omni_agents.failure_watch import _own_work as is_own_work
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.server import github_pr_status
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store import SCHEDULED_TASK_COST_BUDGET_DENIED_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server import test_omni_agent_sweep_added as sweep_added
from tests.server.test_omni_agent_sweep_added import (
    ALICE,
    AS_ALICE,
    _agent,
    make_sweep,
    retire_back_office,
)

pytestmark = pytest.mark.asyncio

# The same real server and client as the sweep's own tests.
app = sweep_added.app
client = sweep_added.client

# The run history names this failure by its code (web/src/lib/scheduleText.ts).
COST_CAP_ERROR_CODE = "cost_budget_reached"

REVIEW_ONE_LINK = "https://github.com/example-org/widgets/pull/4417"
REVIEW_TWO_LINK = "https://github.com/example-org/widgets/pull/4420"
REVIEW_ONE = f"{REVIEW_ONE_LINK} review requested: Fix the retry"
REVIEW_TWO = f"{REVIEW_TWO_LINK} review requested: Add metrics"
INVITE = "Uploader design review invite on Friday, waiting on your reply"
# What the sweep files each item's task under while GitHub isn't read (tests/conftest.py):
# its words as a sentence, without its link.
REVIEW_ONE_TITLE = "Review requested: Fix the retry"
REVIEW_TWO_TITLE = "Review requested: Add metrics"
LISTED = f"Three new items.\nMATCH: {REVIEW_ONE}\nMATCH: {REVIEW_TWO}\nMATCH: {INVITE}"
# What the cost-budget policy has the agent relay once a run's spend reaches its cap.
BUDGET_LINE = (
    "You've hit the $1.00 cost budget. High-cost models (opus) are blocked over budget — "
    "switch to a cheaper model to continue."
)


async def _sweep(app: FastAPI, client: httpx.AsyncClient, db_uri: str) -> tuple[str, Any]:
    """A new agent board with its sweep: the agent's id and the sweep."""
    agent_id = _agent(db_uri)
    sweep = app.state.scheduled_task_store.get(await make_sweep(client, db_uri, agent_id))
    assert sweep is not None and sweep.max_cost_usd == 1.0
    return agent_id, sweep


def _run_turn(
    db_uri: str,
    sweep: Any,
    reply: str,
    *,
    conversation_id: str | None = None,
    match: str | None = None,
) -> tuple[str, str]:
    """A finished agent turn of *sweep* that replied *reply*: its session and run ids."""
    conversations = SqlAlchemyConversationStore(db_uri)
    if conversation_id is None:
        conversation_id = conversations.create_conversation(title="sweep run").id
        SqlAlchemyPermissionStore(db_uri).grant(ALICE, conversation_id, LEVEL_OWNER)
    turn = uuid.uuid4().hex
    conversations.append(
        conversation_id,
        [
            NewConversationItem(
                type="message",
                response_id=turn,
                data=MessageData(
                    role="user",
                    content=[
                        {
                            "type": "input_text",
                            "text": f"{sweep.prompt}\n\n{agent_run_brief(sweep, match=match)}",
                        }
                    ],
                ),
            ),
            NewConversationItem(
                type="message",
                response_id=turn,
                data=MessageData(
                    role="assistant",
                    agent="triage",
                    content=[{"type": "output_text", "text": reply}],
                ),
            ),
        ],
    )
    run_id = uuid.uuid4().hex
    SqlAlchemyScheduledTaskStore(db_uri).create_run(
        run_id,
        sweep.id,
        "succeeded",
        scheduled_at=1,
        conversation_id=conversation_id,
        finished_at=2,
    )
    return conversation_id, run_id


def _record(
    app: FastAPI, db_uri: str, sweep: Any, run_id: str, *, trigger_key: str | None = None
) -> None:
    """Record the run's outcome as the server does; *trigger_key* makes it an item's run."""
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    run = tasks.get_run(run_id)
    assert run is not None and sweep.project_id is not None
    if trigger_key is not None:
        run = dataclasses.replace(run, trigger_key=trigger_key)
    project = read_agent_project(app.state.factory, sweep.project_id, owner=sweep.user_id)
    assert project is not None
    assert resolve_run_outcome(
        task=sweep,
        run=run,
        conversation_store=SqlAlchemyConversationStore(db_uri),
        factory=app.state.factory,
        project=project,
        task_store=tasks,
    )


def _outcome(db_uri: str, conversation_id: str, run_id: str) -> str | None:
    key = outcome_label_keys(run_id)[0]
    return SqlAlchemyConversationStore(db_uri).get_labels(conversation_id, (key,)).get(key)


def _board(app: FastAPI, agent_id: str) -> list[Any]:
    return list(app.state.factory.tickets.list_tickets(agent_id, limit=100).items)


def _links(tickets: list[Any]) -> set[str]:
    return {
        label["value"]
        for ticket in tickets
        for label in ticket.labels
        if label["key"] == SOURCE_LINK_TICKET_LABEL_KEY
    }


async def test_two_review_requests_and_an_invite_are_three_tasks_after_one_sweep_run(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, sweep = await _sweep(app, client, db_uri)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, LISTED)
        _record(app, db_uri, sweep, run_id)
    finally:
        install_match_run_requester(None)
    # Filed when the sweep listed them, before any item's own run has started.
    tickets = _board(app, agent_id)
    assert sorted(ticket.title for ticket in tickets) == sorted(
        [REVIEW_ONE_TITLE, REVIEW_TWO_TITLE, INVITE]
    )
    assert _links(tickets) == {REVIEW_ONE_LINK, REVIEW_TWO_LINK}
    assert _outcome(db_uri, conversation_id, run_id) == "Found 3 items and filed a task for each."
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.status == "succeeded"
    # The back office's worker does each routed item, so none starts a run of its own.
    assert requested == []
    # The linked items are handled, so a later sweep skips them.
    assert set(
        earlier_handled_items(
            SqlAlchemyScheduledTaskStore(db_uri), SqlAlchemyConversationStore(db_uri), sweep, None
        )
    ) == {REVIEW_ONE_LINK, REVIEW_TWO_LINK}


async def test_a_routed_item_is_filed_once_across_two_sweep_runs(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """A routed item is handled by the sweep that filed it, so a later sweep that lists it
    again finds its one task and starts no run for it."""
    agent_id, sweep = await _sweep(app, client, db_uri)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        _, first_run = _run_turn(db_uri, sweep, f"MATCH: {REVIEW_ONE}")
        _record(app, db_uri, sweep, first_run)
        assert requested == []
        _, second_run = _run_turn(db_uri, sweep, f"MATCH: {REVIEW_ONE}")
        _record(app, db_uri, sweep, second_run)
    finally:
        install_match_run_requester(None)
    assert [ticket.title for ticket in _board(app, agent_id)] == [REVIEW_ONE_TITLE]
    assert requested == []
    handled = earlier_handled_items(
        SqlAlchemyScheduledTaskStore(db_uri), SqlAlchemyConversationStore(db_uri), sweep, None
    )
    assert handled == [REVIEW_ONE_LINK]
    note = previous_run_note(
        SqlAlchemyScheduledTaskStore(db_uri), SqlAlchemyConversationStore(db_uri), sweep, None
    )
    assert note is not None and "aren't reported yet" not in note, note


async def test_an_item_a_budget_stopped_sweep_routed_stays_handled_for_the_next_sweep(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """The back office still does an item its sweep filed before the budget stopped it, so a
    later sweep skips it even after its task is closed."""
    _agent_id, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    try:
        _, run_id = _run_turn(db_uri, sweep, f"MATCH: {REVIEW_ONE}\n\n{BUDGET_LINE}")
        _record(app, db_uri, sweep, run_id)
    finally:
        install_match_run_requester(None)
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.status == "failed" and run.error_code == COST_CAP_ERROR_CODE
    handled = earlier_handled_items(
        SqlAlchemyScheduledTaskStore(db_uri), SqlAlchemyConversationStore(db_uri), sweep, None
    )
    assert handled == [REVIEW_ONE_LINK]


async def test_a_task_a_retired_back_office_had_runs_its_item_on_its_own(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """With the back office retired, no worker starts on its open task, so a later sweep
    listing the item again runs it rather than leaving it to nobody."""
    agent_id, sweep = await _sweep(app, client, db_uri)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        _, first_run = _run_turn(db_uri, sweep, f"MATCH: {INVITE}")
        _record(app, db_uri, sweep, first_run)
        assert requested == []
        retire_back_office(app, agent_id)
        _, second_run = _run_turn(db_uri, sweep, f"MATCH: {INVITE}")
        _record(app, db_uri, sweep, second_run)
    finally:
        install_match_run_requester(None)
    assert len(_board(app, agent_id)) == 1
    assert len(requested) == 1


async def test_a_task_a_sweep_files_is_the_back_offices_to_route(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """A review request the sweep found gets a worker, as a task the chat records does, so
    its review is drafted rather than left on the board for the person to do. As a
    recorded task, the failure watch starts its worker again or flags it if none starts."""
    agent_id, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    try:
        _conversation_id, run_id = _run_turn(db_uri, sweep, LISTED)
        _record(app, db_uri, sweep, run_id)
    finally:
        install_match_run_requester(None)
    tickets = _board(app, agent_id)
    assert len(tickets) == 3
    for ticket in tickets:
        labels = [{"key": label["key"], "value": label["value"]} for label in ticket.labels]
        assert {
            "key": ASSIGNEE_LABEL,
            "value": identity_assignee(BACK_OFFICE_IDENTITY_UUID),
        } in labels, ticket.title
        assert {"key": TASK_LABEL_KEY, "value": ""} in labels, ticket.title
        assert is_own_work(ticket), ticket.title


async def test_a_sweep_its_budget_stopped_fails_and_keeps_what_it_listed_as_tasks(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, sweep = await _sweep(app, client, db_uri)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, f"{LISTED}\n\n{BUDGET_LINE}")
        _record(app, db_uri, sweep, run_id)
    finally:
        install_match_run_requester(None)
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.status == "failed"
    assert run.error_code == COST_CAP_ERROR_CODE
    line = "Stopped at its $1.00 cost budget. Found 3 items and filed a task for each."
    assert run.error == line
    assert _outcome(db_uri, conversation_id, run_id) == line
    assert len(_board(app, agent_id)) == 3
    # The back office's workers do the routed items, so the budget stop starts no item run.
    assert requested == []


async def test_a_sweep_stopped_before_it_listed_anything_says_it_filed_nothing(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, sweep = await _sweep(app, client, db_uri)
    conversation_id, run_id = _run_turn(db_uri, sweep, BUDGET_LINE)
    _record(app, db_uri, sweep, run_id)
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.status == "failed" and run.error_code == COST_CAP_ERROR_CODE
    assert (
        _outcome(db_uri, conversation_id, run_id)
        == "Stopped at its $1.00 cost budget. It filed no tasks."
    )
    assert _board(app, agent_id) == []


async def test_a_sweep_its_budget_stopped_from_checking_is_a_budget_stop_not_a_source_one(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """Guards how a budget stop reads when the agent says it couldn't check: the budget
    stopped it, so the run fails at its budget and no source is named unreachable."""
    agent_id, sweep = await _sweep(app, client, db_uri)
    reply = f"{BUDGET_LINE}\n\nNOT CHECKED: all connected sources."
    conversation_id, run_id = _run_turn(db_uri, sweep, reply)
    _record(app, db_uri, sweep, run_id)
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.status == "failed" and run.error_code == COST_CAP_ERROR_CODE
    line = "Stopped at its $1.00 cost budget. Couldn't check: all connected sources."
    assert run.error == line
    assert _outcome(db_uri, conversation_id, run_id) == line
    assert _board(app, agent_id) == []


# How the agent worded real budget stops, which never relayed the policy's own line.
_LIMIT_WORDED = (
    "Not checked: the $1.00 cost limit per run blocked every lookup before any source "
    "could be read."
)
_BUDGET_WORDED = (
    "The sweep stopped on its $1.00 cost budget before reading GitHub or Gmail, so new "
    "work wasn't checked."
)
_STOPPED = "Stopped at its $1.00 cost budget. "
# The run a deny's mark names: the one being recorded, or one before it.
_THIS_RUN = "this run"
_EARLIER_RUN = "run_earlier"


@pytest.mark.parametrize(
    ("reply", "marked_run", "error_code", "line"),
    [
        (
            _LIMIT_WORDED,
            _THIS_RUN,
            COST_CAP_ERROR_CODE,
            _STOPPED + "Couldn't check: the $1.00 cost limit per run blocked every lookup before "
            "any source could be read.",
        ),
        (_BUDGET_WORDED, _THIS_RUN, COST_CAP_ERROR_CODE, _STOPPED + "It filed no tasks."),
        # A deny made in an earlier run of the session isn't this run's.
        (
            _LIMIT_WORDED,
            _EARLIER_RUN,
            SOURCE_UNREACHABLE_ERROR_CODE,
            "Couldn't check: the $1.00 cost limit per run blocked every lookup before any "
            "source could be read.",
        ),
        # With no deny, a source the run couldn't read is what stopped it.
        (
            "NOT CHECKED: GitHub (it refused the read).",
            None,
            SOURCE_UNREACHABLE_ERROR_CODE,
            "Couldn't check: GitHub (it refused the read).",
        ),
    ],
)
async def test_a_run_its_budget_denied_is_a_budget_stop_however_the_agent_words_it(
    app: FastAPI,
    client: httpx.AsyncClient,
    db_uri: str,
    reply: str,
    marked_run: str | None,
    error_code: str,
    line: str,
) -> None:
    """Guards a budget stop the agent words in its own way: the session's mark of the
    budget's deny, not the reply, says the budget stopped the run."""
    agent_id, sweep = await _sweep(app, client, db_uri)
    conversation_id, run_id = _run_turn(db_uri, sweep, reply)
    if marked_run is not None:
        SqlAlchemyConversationStore(db_uri).set_labels(
            conversation_id,
            {
                SCHEDULED_TASK_COST_BUDGET_DENIED_LABEL_KEY: (
                    run_id if marked_run == _THIS_RUN else marked_run
                )
            },
        )
    _record(app, db_uri, sweep, run_id)
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.status == "failed" and run.error_code == error_code
    assert _outcome(db_uri, conversation_id, run_id) == line
    assert _board(app, agent_id) == []


async def test_an_items_run_adds_its_work_to_the_task_the_sweep_filed(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """With no back office to route to, each item keeps its own run, which adds its work to
    the task the sweep filed for it."""
    agent_id, sweep = await _sweep(app, client, db_uri)
    retire_back_office(app, agent_id)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, LISTED)
        _record(app, db_uri, sweep, run_id)
        (first,) = requested
        source = match_source(first)
        assert source is not None and source.index == 0
        _, item_run = _run_turn(
            db_uri,
            sweep,
            "THREAD: https://github.com/example-org/widgets/pull/4417\n"
            "TASK: Review the retry fix\nIt changes the backoff; two tests to read.",
            conversation_id=conversation_id,
            match=REVIEW_ONE,
        )
        _record(
            app,
            db_uri,
            sweep,
            item_run,
            trigger_key=match_trigger_key(conversation_id, run_id, 0),
        )
    finally:
        install_match_run_requester(None)
    tickets = _board(app, agent_id)
    assert len(tickets) == 3
    # The run named the work, so its task carries that name now.
    (filed,) = [ticket for ticket in tickets if ticket.title == "Review the retry fix"]
    events = app.state.factory.tickets.list_events_of_kind(agent_id, filed.id, "comment").items
    assert [event.payload["text"] for event in events] == [
        "Worked on it: Review the retry fix\n\nIt changes the backoff; two tests to read."
    ]
    assert _outcome(db_uri, conversation_id, item_run) == "Added to Review the retry fix"
    # The next item runs once this one is recorded.
    second = match_source(requested[1])
    assert second is not None and second.index == 1


# A calendar invite as a sweep lists it: a long event link, then what it asks, cut to fit.
INVITE_LINK = "https://calendar.example.com/calendar/event?eid=" + "Q2FsZW5kYXJFdmVudA" * 4
INVITE_ITEM = (
    f"{INVITE_LINK} Invite to the Platform Offsite (Wed, Jan 6), waiting on your reply since "
    "Monday; the organizer asked everyone to answer by Friday so the venue headcount is final "
    "and catering can be ordered"
)


async def test_a_sweep_filed_task_is_titled_by_its_task_line_never_its_link(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, sweep = await _sweep(app, client, db_uri)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, f"MATCH: {INVITE_ITEM}")
        _record(app, db_uri, sweep, run_id)
        (filed,) = _board(app, agent_id)
        assert "http" not in filed.title
        assert filed.title.startswith("Invite to the Platform Offsite (Wed, Jan 6)")
        # The item reached the sweep cut mid-word; the title ends on a whole one.
        assert filed.title.split()[-1] in INVITE_ITEM.split()
        _, item_run = _run_turn(
            db_uri,
            sweep,
            f"THREAD: {INVITE_LINK}\nHANDLED: {INVITE_LINK}\n"
            "TASK: RSVP to the Platform Offsite (Wed, Jan 6)\nIt needs a yes or no by Friday.",
            conversation_id=conversation_id,
            match=INVITE_ITEM,
        )
        _record(
            app,
            db_uri,
            sweep,
            item_run,
            trigger_key=match_trigger_key(conversation_id, run_id, 0),
        )
    finally:
        install_match_run_requester(None)
    (task,) = _board(app, agent_id)
    assert task.id == filed.id
    assert task.title == "RSVP to the Platform Offsite (Wed, Jan 6)"
    assert _links([task]) == {INVITE_LINK}
    assert (
        _outcome(db_uri, conversation_id, item_run)
        == "Added to RSVP to the Platform Offsite (Wed, Jan 6)"
    )


async def test_a_sweep_filed_task_someone_renamed_keeps_their_title(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, f"MATCH: {INVITE_ITEM}")
        _record(app, db_uri, sweep, run_id)
        (filed,) = _board(app, agent_id)
        renamed = await client.patch(
            f"/v1/projects/{agent_id}/tickets/{filed.id}",
            json={"title": "Offsite RSVP"},
            headers=AS_ALICE,
        )
        assert renamed.status_code == 200, renamed.text
        _, item_run = _run_turn(
            db_uri,
            sweep,
            "TASK: RSVP to the Platform Offsite (Wed, Jan 6)",
            conversation_id=conversation_id,
            match=INVITE_ITEM,
        )
        _record(
            app,
            db_uri,
            sweep,
            item_run,
            trigger_key=match_trigger_key(conversation_id, run_id, 0),
        )
    finally:
        install_match_run_requester(None)
    (task,) = _board(app, agent_id)
    assert task.title == "Offsite RSVP"
    assert _outcome(db_uri, conversation_id, item_run) == "Added to Offsite RSVP"


async def test_an_item_without_a_link_keeps_one_task_after_its_run_names_the_work(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, f"MATCH: {INVITE}")
        _record(app, db_uri, sweep, run_id)
        _, item_run = _run_turn(
            db_uri,
            sweep,
            "TASK: Reply to the uploader design review invite",
            conversation_id=conversation_id,
            match=INVITE,
        )
        _record(
            app,
            db_uri,
            sweep,
            item_run,
            trigger_key=match_trigger_key(conversation_id, run_id, 0),
        )
        _, again = _run_turn(db_uri, sweep, f"MATCH: {INVITE}")
        _record(app, db_uri, sweep, again)
    finally:
        install_match_run_requester(None)
    # Its title is how a later sweep finds it, so the item's own words stay.
    assert [ticket.title for ticket in _board(app, agent_id)] == [INVITE]


async def test_an_item_a_later_sweep_lists_again_keeps_its_one_open_task(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    try:
        for reply in (f"MATCH: {REVIEW_ONE}", f"MATCH: {REVIEW_ONE}\nMATCH: {INVITE}"):
            _, run_id = _run_turn(db_uri, sweep, reply)
            _record(app, db_uri, sweep, run_id)
    finally:
        install_match_run_requester(None)
    titles = sorted(ticket.title for ticket in _board(app, agent_id))
    assert titles == sorted([REVIEW_ONE_TITLE, INVITE])


async def test_a_sweep_that_finished_with_its_outcome_stays_succeeded(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """A run that says nothing of its budget and ends with its outcome is left succeeded."""
    agent_id, sweep = await _sweep(app, client, db_uri)
    conversation_id, run_id = _run_turn(db_uri, sweep, "OUTCOME: Nothing new since the last run.")
    _record(app, db_uri, sweep, run_id)
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.status == "succeeded"
    assert _board(app, agent_id) == []
    assert AGENT_RUN_BRIEF_MARKER in agent_run_brief(sweep)
    assert _outcome(db_uri, conversation_id, run_id) is not None


@pytest.mark.parametrize(
    "quoted",
    [
        # An item's own text naming a budget, at the run's own cap.
        "MATCH: #finops says the team hit the $1.00 cost budget on the GPU pool",
        # The policy's words, but for some other cap.
        "You've hit the $500.00 cost budget. Raise it in the console.",
    ],
)
async def test_a_sweep_that_only_quotes_a_budget_stays_succeeded(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str, quoted: str
) -> None:
    _, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, f"MATCH: {INVITE}\n{quoted}")
        _record(app, db_uri, sweep, run_id)
    finally:
        install_match_run_requester(None)
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.status == "succeeded" and run.error_code is None
    outcome = _outcome(db_uri, conversation_id, run_id)
    assert outcome is not None and not outcome.startswith("Stopped")


async def _item_run(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str, item_reply: str, *, close: bool = False
) -> tuple[str, Any, str, str]:
    """A sweep that listed LISTED, then its first item's run replying *item_reply*.

    *close* closes that item's task first, as its owner would. Returns the agent's id,
    the item's pre-filed task, and the item run's session and id.
    """
    agent_id, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, LISTED)
        _record(app, db_uri, sweep, run_id)
        (filed,) = [ticket for ticket in _board(app, agent_id) if ticket.title == REVIEW_ONE_TITLE]
        if close:
            stages = await client.get(f"/v1/projects/{agent_id}/factory", headers=AS_ALICE)
            listed = stages.json()["stages"]
            listed = listed["stages"] if isinstance(listed, dict) else listed
            done = next(stage["id"] for stage in listed if stage.get("is_complete"))
            moved = await client.patch(
                f"/v1/projects/{agent_id}/tickets/{filed.id}",
                json={"stage_id": done},
                headers=AS_ALICE,
            )
            assert moved.status_code == 200, moved.text
        _, item_run = _run_turn(
            db_uri, sweep, item_reply, conversation_id=conversation_id, match=REVIEW_ONE
        )
        _record(
            app,
            db_uri,
            sweep,
            item_run,
            trigger_key=match_trigger_key(conversation_id, run_id, 0),
        )
    finally:
        install_match_run_requester(None)
    return agent_id, filed, conversation_id, item_run


async def test_an_items_run_its_budget_stopped_adds_what_it_found_and_fails(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, filed, conversation_id, item_run = await _item_run(
        app, client, db_uri, f"The retry change looks small; one test to read.\n{BUDGET_LINE}"
    )
    assert len(_board(app, agent_id)) == 3
    events = app.state.factory.tickets.list_events_of_kind(agent_id, filed.id, "comment").items
    assert len(events) == 1 and "one test to read" in events[0].payload["text"]
    line = f"Stopped at its $1.00 cost budget. Added to {REVIEW_ONE_TITLE}"
    assert _outcome(db_uri, conversation_id, item_run) == line
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(item_run)
    assert run is not None and run.status == "failed" and run.error_code == COST_CAP_ERROR_CODE


async def test_an_item_whose_task_was_closed_is_not_filed_again(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, _, conversation_id, item_run = await _item_run(
        app, client, db_uri, "OUTCOME: Read it; nothing to add.", close=True
    )
    assert len(_board(app, agent_id)) == 3
    assert (
        _outcome(db_uri, conversation_id, item_run) == "Its task was closed, so nothing was added."
    )


async def test_items_a_run_listed_but_never_filed_are_left_for_the_next_run(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """A run that matched but filed nothing doesn't mark its items as reported."""
    _, sweep = await _sweep(app, client, db_uri)
    # Its turn ended, but its outcome was never recorded, so nothing was filed.
    _run_turn(db_uri, sweep, LISTED)
    note = previous_run_note(
        SqlAlchemyScheduledTaskStore(db_uri), SqlAlchemyConversationStore(db_uri), sweep, None
    )
    assert note is not None
    record, _, pending = note.partition("they aren't reported yet")
    for item in (REVIEW_ONE, REVIEW_TWO, INVITE):
        assert item not in record, note
        assert f"  - {item}\n" in pending, note


async def test_items_a_run_filed_are_already_reported_to_the_next_run(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    _, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    try:
        _, run_id = _run_turn(db_uri, sweep, LISTED)
        _record(app, db_uri, sweep, run_id)
    finally:
        install_match_run_requester(None)
    note = previous_run_note(
        SqlAlchemyScheduledTaskStore(db_uri), SqlAlchemyConversationStore(db_uri), sweep, None
    )
    assert note is not None and "aren't reported yet" not in note
    assert f"> MATCH: {REVIEW_ONE}" in note


async def test_items_filed_where_they_cannot_run_on_their_own_are_already_reported(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    _, sweep = await _sweep(app, client, db_uri)
    _, run_id = _run_turn(db_uri, sweep, LISTED)
    _record(app, db_uri, sweep, run_id)
    note = previous_run_note(
        SqlAlchemyScheduledTaskStore(db_uri), SqlAlchemyConversationStore(db_uri), sweep, None
    )
    assert note is not None and "aren't reported yet" not in note, note


async def test_an_item_finished_before_is_neither_filed_again_nor_named_as_unreported(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """Items an earlier run finished are skipped, so the rest are filed under new positions."""
    agent_id, sweep = await _sweep(app, client, db_uri)
    first = REVIEW_ONE.split()[0]
    _, done_run = _run_turn(db_uri, sweep, f"HANDLED: {first}\nOUTCOME: Reviewed it")
    _record(app, db_uri, sweep, done_run)
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, LISTED)
        _record(app, db_uri, sweep, run_id)
    finally:
        install_match_run_requester(None)
    assert _outcome(db_uri, conversation_id, run_id) == (
        "Found 2 items and filed a task for each."
    )
    assert requested == []
    titles = sorted(ticket.title for ticket in _board(app, agent_id))
    assert titles == sorted([REVIEW_TWO_TITLE, INVITE])
    note = previous_run_note(
        SqlAlchemyScheduledTaskStore(db_uri), SqlAlchemyConversationStore(db_uri), sweep, None
    )
    assert note is not None and "aren't reported yet" not in note, note


@pytest.mark.parametrize("read_by_the_sweep", [True, False])
async def test_a_pr_item_s_task_is_named_by_the_pr_s_own_title_whatever_its_run_calls_it(
    app: FastAPI,
    client: httpx.AsyncClient,
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    read_by_the_sweep: bool,
) -> None:
    """The server reads each listed pull request's title as the agent's owner; one GitHub
    didn't answer when the sweep filed it takes its title once its own run reads it."""
    pr_titles = {
        "https://github.com/example-org/widgets/pull/4417": "Retry with a jittered backoff",
        "https://github.com/example-org/widgets/pull/4420": "Count the sweep's runs",
    }
    github_answers = [read_by_the_sweep]
    reads: list[tuple[list[str], str | None]] = []

    def read(app_state: Any, links: list[str], user_id: str | None, **_: Any) -> dict[str, str]:
        reads.append((list(links), user_id))
        if not github_answers[-1]:
            return {}
        return {link: pr_titles[link] for link in links if link in pr_titles}

    monkeypatch.setattr(github_pr_status, "read_pull_request_titles", read)
    agent_id, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    # As the server installs it when it starts its automations.
    install_pull_request_title_reader(
        lambda links, owner: github_pr_status.read_pull_request_titles(app.state, links, owner)
    )
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, LISTED)
        _record(app, db_uri, sweep, run_id)
        filed_titles = (
            [*pr_titles.values()] if read_by_the_sweep else [REVIEW_ONE_TITLE, REVIEW_TWO_TITLE]
        )
        assert sorted(ticket.title for ticket in _board(app, agent_id)) == sorted(
            [*filed_titles, INVITE]
        )
        assert reads == [(list(pr_titles), ALICE)]
        github_answers.append(True)
        _, item_run = _run_turn(
            db_uri,
            sweep,
            "TASK: review the retry fix\nIt changes the backoff; two tests to read.",
            conversation_id=conversation_id,
            match=REVIEW_ONE,
        )
        _record(
            app,
            db_uri,
            sweep,
            item_run,
            trigger_key=match_trigger_key(conversation_id, run_id, 0),
        )
    finally:
        install_match_run_requester(None)
        install_pull_request_title_reader(None)
    tickets = _board(app, agent_id)
    assert len(tickets) == 3
    assert "Retry with a jittered backoff" in {ticket.title for ticket in tickets}
    assert _outcome(db_uri, conversation_id, item_run) == "Added to Retry with a jittered backoff"


async def test_a_pr_item_whose_title_cant_be_read_is_named_by_its_run_as_a_sentence(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id, sweep = await _sweep(app, client, db_uri)
    install_match_run_requester(lambda _task, _key: None)
    install_pull_request_title_reader(lambda links, owner: {})
    try:
        conversation_id, run_id = _run_turn(db_uri, sweep, LISTED)
        _record(app, db_uri, sweep, run_id)
        _, item_run = _run_turn(
            db_uri,
            sweep,
            "TASK: review the retry fix\nIt changes the backoff; two tests to read.",
            conversation_id=conversation_id,
            match=REVIEW_ONE,
        )
        _record(
            app,
            db_uri,
            sweep,
            item_run,
            trigger_key=match_trigger_key(conversation_id, run_id, 0),
        )
    finally:
        install_match_run_requester(None)
        install_pull_request_title_reader(None)
    assert "Review the retry fix" in {ticket.title for ticket in _board(app, agent_id)}
    assert _outcome(db_uri, conversation_id, item_run) == "Added to Review the retry fix"
