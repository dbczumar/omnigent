"""A task's source: its builders, its label encoding and what a sub-task copies."""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnigent.entities import ScheduledTask
from omnigent.factory import tickets
from omnigent.factory.intake import _intake_source
from omnigent.factory.sub_tasks import add_sub_task
from omnigent.omni_agents.task_source import (
    LABEL_VALUE_MAX_CHARS,
    QUOTE_MAX_CHARS,
    SOURCE_KIND_NAMES,
    TASK_SOURCE_LABEL,
    TASK_SOURCE_META_LABEL,
    TASK_SOURCE_QUOTE_LABEL,
    TASK_SOURCE_URL_LABEL,
    TaskSource,
    agent_source,
    automation_source,
    chat_source,
    inherited_source_labels,
    person_source,
    task_source,
)
from omnigent.server.scheduled.trigger_templates import TRIGGER_SOURCES
from tests.factory.test_agent_board_wakes import _agent_board
from tests.factory.test_notifications import _Board


def _task(prompt: str, **overrides: Any) -> ScheduledTask:
    fields: dict[str, Any] = {
        "id": "a" * 32,
        "name": "Deploy watch",
        "prompt": prompt,
        "rrule": "FREQ=DAILY",
        "user_id": "alice@example.com",
        "agent_id": "agent",
        "timezone": "UTC",
        "created_at": 0,
    }
    return ScheduledTask(**{**fields, **overrides})


def _trigger_prompt(source: str, service: str, event: str, scope: str) -> str:
    header = json.dumps({"source": source, "event": event, "scope": scope})
    return (
        f"<!-- omnigent-trigger v1 {header} -->\n"
        f"This automation watches {service} and starts one Omnigent session per new item.\n"
    )


def test_every_trigger_service_is_a_source_kind() -> None:
    assert LABEL_VALUE_MAX_CHARS == tickets.LABEL_VALUE_MAX_CHARS
    assert set(TRIGGER_SOURCES) <= set(SOURCE_KIND_NAMES)


def test_a_source_round_trips_through_its_labels() -> None:
    source = TaskSource(
        kind="slack",
        name="Slack",
        where="#deploys",
        who="Dana",
        when=1_767_000_000,
        url="https://chat.example.com/archives/C1/p2",
        quote="Can someone look at the deploy?",
        automation_id="a" * 32,
        automation_name="Deploy watch",
    )
    labels = source.labels()
    assert [label["key"] for label in labels] == [
        TASK_SOURCE_LABEL,
        TASK_SOURCE_META_LABEL,
        TASK_SOURCE_URL_LABEL,
        TASK_SOURCE_QUOTE_LABEL,
    ]
    assert task_source(labels) == {
        "kind": "slack",
        "name": "Slack",
        "where": "#deploys",
        "who": "Dana",
        "when": 1_767_000_000,
        "url": "https://chat.example.com/archives/C1/p2",
        "quote": "Can someone look at the deploy?",
        "automation": {"id": "a" * 32, "name": "Deploy watch"},
    }


def test_a_task_filed_before_sources_has_none() -> None:
    assert task_source([]) is None
    assert task_source([{"key": "source", "value": "via Slack · Deploy watch"}]) is None
    # Only the kind makes a source; a stray meta label alone isn't one.
    assert task_source([{"key": TASK_SOURCE_META_LABEL, "value": '{"name":"Slack"}'}]) is None


def test_a_damaged_meta_label_still_reads_the_kind() -> None:
    read = task_source(
        [
            {"key": TASK_SOURCE_LABEL, "value": "github"},
            {"key": TASK_SOURCE_META_LABEL, "value": "{not json"},
        ]
    )
    assert read is not None
    assert (read["kind"], read["name"], read["who"], read["automation"]) == (
        "github",
        "GitHub",
        None,
        None,
    )


@pytest.mark.parametrize("filler", ["x", '"', "\\", "\u2603", "\n"])
def test_every_label_stays_within_the_boards_cap(filler: str) -> None:
    long = filler * 2000
    source = TaskSource(
        kind="gmail",
        name=long,
        where=long,
        who=long,
        when=1_767_000_000,
        url="https://mail.example.com/" + "p" * 200,
        quote=long,
        automation_id="b" * 32,
        automation_name=long,
    )
    labels = source.labels()
    assert all(len(label["value"]) <= LABEL_VALUE_MAX_CHARS for label in labels), labels
    read = task_source(labels)
    assert read is not None
    assert read["kind"] == "gmail" and read["when"] == 1_767_000_000
    assert read["automation"] is not None and read["automation"]["id"] == "b" * 32
    if filler.strip():
        assert read["quote"] is not None and len(read["quote"]) == QUOTE_MAX_CHARS
        assert read["quote"].endswith("…")


def test_a_link_too_long_to_keep_whole_is_left_out() -> None:
    url = "https://example.com/" + "a" * LABEL_VALUE_MAX_CHARS
    labels = TaskSource(kind="github", name="GitHub", url=url).labels()
    assert TASK_SOURCE_URL_LABEL not in {label["key"] for label in labels}
    kept = TaskSource(kind="github", name="GitHub", url=url[:LABEL_VALUE_MAX_CHARS]).labels()
    assert {"key": TASK_SOURCE_URL_LABEL, "value": url[:LABEL_VALUE_MAX_CHARS]} in kept


def test_a_short_quote_is_kept_whole_on_one_line() -> None:
    labels = chat_source("alice", when=1, quote="  Fix the\n  login page ").labels()
    assert {"key": TASK_SOURCE_QUOTE_LABEL, "value": "Fix the login page"} in labels


def test_a_trigger_automation_is_its_service_with_where_it_watches() -> None:
    task = _task(_trigger_prompt("slack", "Slack", "posted", "#deploys"))
    source = automation_source(task, when=5, url="https://chat.example.com/p1", quote="Help")
    assert task_source(source.labels()) == {
        "kind": "slack",
        "name": "Slack",
        "where": "#deploys",
        "who": None,
        "when": 5,
        "url": "https://chat.example.com/p1",
        "quote": "Help",
        "automation": {"id": "a" * 32, "name": "Deploy watch"},
    }


def test_a_dm_triggers_sender_isnt_a_place() -> None:
    task = _task(_trigger_prompt("slack", "Slack", "dm", "@dana"))
    assert automation_source(task, when=5).where is None


def test_a_trigger_prompt_without_the_forms_header_still_names_its_service() -> None:
    prompt = "This automation watches Google Calendar and starts one Omnigent session per item."
    source = automation_source(_task(prompt), when=5)
    assert (source.kind, source.name, source.where) == ("google_calendar", "Google Calendar", None)


def test_a_plain_schedule_is_a_schedule() -> None:
    source = automation_source(_task("Check the queue."), when=5)
    assert (source.kind, source.name) == ("schedule", "Schedule")
    assert source.automation_id == "a" * 32 and source.automation_name == "Deploy watch"


def test_the_item_the_agent_names_overrides_only_what_it_gives() -> None:
    base = chat_source("alice", when=5, quote="Please look")
    assert base.with_item(url=None, who="  ", quote=None) == base
    given = base.with_item(url="https://x.example.com/1", who="Dana", quote="Original words")
    assert (given.url, given.who, given.quote) == (
        "https://x.example.com/1",
        "Dana",
        "Original words",
    )


def test_agent_and_person_sources() -> None:
    assert task_source(agent_source("Deploys", when=7).labels()) == {
        "kind": "agent",
        "name": "Deploys",
        "where": None,
        "who": "Deploys",
        "when": 7,
        "url": None,
        "quote": None,
        "automation": None,
    }
    assert agent_source(None, when=7).name == "Another agent"
    you = task_source(person_source("alice@example.com", when=8).labels())
    assert you is not None
    assert (you["kind"], you["name"], you["who"]) == ("person", "You", "alice@example.com")


def test_only_a_parent_with_a_kind_passes_its_source_on() -> None:
    parent = [
        {"key": "omni-task", "value": ""},
        *agent_source("Deploys", when=7).labels(),
        {"key": "category", "value": "Releases"},
    ]
    assert inherited_source_labels(parent) == agent_source("Deploys", when=7).labels()
    assert inherited_source_labels([{"key": TASK_SOURCE_META_LABEL, "value": "{}"}]) == []


@pytest.fixture
def board(db_uri: str) -> Any:
    board = _Board(db_uri)
    try:
        yield board
    finally:
        board.factory.close()


def test_a_sub_task_and_a_follow_up_carry_their_parents_source(board: _Board) -> None:
    project = board.project()
    person = board.person(project)
    source = TaskSource(
        kind="pagerduty",
        name="PagerDuty",
        when=9,
        url="https://pd.example.com/incidents/1",
        quote="Database slow",
        automation_id="c" * 32,
        automation_name="Incident watch",
    )
    parent = tickets.create_ticket(
        board.factory, person, title="Fix the database", labels=source.labels()
    )
    expected = task_source(source.labels())

    listed = add_sub_task(board.factory, person, parent["id"], title="Add an index")
    (child,) = [row for row in listed["data"] if row["title"] == "Add an index"]
    stored = board.factory.tickets.get_ticket(project.id, child["ticket_id"])
    assert stored is not None and task_source(stored.labels) == expected

    follow_up = tickets.create_ticket(
        board.factory, person, title="Write the postmortem", source_ticket_id=parent["id"]
    )
    assert task_source(follow_up["labels"]) == expected
    placed = tickets.create_ticket(
        board.factory, person, title="Check replicas", parent_ticket_id=parent["id"]
    )
    assert task_source(placed["labels"]) == expected

    # A follow-up that names its own source keeps it; one for a sourceless task has none.
    own = tickets.create_ticket(
        board.factory,
        person,
        title="Tell the team",
        source_ticket_id=parent["id"],
        labels=person_source("bob", when=3).labels(),
    )
    assert task_source(own["labels"])["kind"] == "person"  # type: ignore[index]
    plain = tickets.create_ticket(board.factory, person, title="Plain")
    assert task_source(plain["labels"]) is None
    after_plain = tickets.create_ticket(
        board.factory, person, title="After plain", source_ticket_id=plain["id"]
    )
    assert task_source(after_plain["labels"]) is None


def test_a_ticket_an_agent_files_on_another_board_names_the_task_or_agent(
    board: _Board,
) -> None:
    agent = _agent_board(board)
    source = TaskSource(
        kind="jira",
        name="Jira",
        where="LOGIN",
        who="carol",
        when=4,
        url="https://jira.example.com/browse/LOGIN-1",
        quote="Login broken",
        automation_id="auto-1",
        automation_name="Triage",
    )
    task = tickets.create_ticket(
        board.factory, board.person(agent), title="Fix login", labels=source.labels()
    )
    # A back office filing for one of its tasks passes on the part of its source
    # that isn't who asked or what they said.
    shared = task_source(_intake_source(board.factory, agent, task["id"]))
    assert shared == {
        **task_source(source.labels()),  # type: ignore[dict-item]
        "who": None,
        "quote": None,
    }
    # Otherwise it's the filing agent's request.
    filed = task_source(_intake_source(board.factory, agent, None))
    assert filed is not None
    assert (filed["kind"], filed["name"], filed["who"]) == ("agent", agent.name, agent.name)
    # A board that isn't an agent's names no source.
    assert _intake_source(board.factory, board.project(), None) == []


def test_a_chats_words_and_asker_stay_off_the_board_its_work_is_filed_on(
    board: _Board,
) -> None:
    agent = _agent_board(board)
    source = TaskSource(
        kind="chat",
        name="Chat",
        who="alice@example.com",
        when=5,
        url="https://omni.example.com/chat/1",
        quote="Please look at my private notes",
    )
    task = tickets.create_ticket(
        board.factory, board.person(agent), title="Look at notes", labels=source.labels()
    )
    labels = _intake_source(board.factory, agent, task["id"])
    assert task_source(labels) == {
        "kind": "chat",
        "name": "Chat",
        "where": None,
        "who": None,
        "when": 5,
        "url": None,
        "quote": None,
        "automation": None,
    }
    assert "alice" not in json.dumps(labels)
    # A sub-task on the chat's own board keeps all of it.
    sub = tickets.create_ticket(
        board.factory, board.person(agent), title="Read notes", parent_ticket_id=task["id"]
    )
    assert task_source(sub["labels"]) == task_source(source.labels())


def test_a_persons_request_doesnt_read_as_you_on_another_board(board: _Board) -> None:
    agent = _agent_board(board)
    source = person_source("alice@example.com", when=7).with_item(
        url="https://omni.example.com/tasks/1", quote="Plan it before Friday"
    )
    task = tickets.create_ticket(
        board.factory,
        board.person(agent),
        title="Plan the offsite",
        labels=source.labels(),
    )
    shared = task_source(_intake_source(board.factory, agent, task["id"]))
    assert shared is not None
    # The other board names them neutrally, and keeps neither their words nor their link.
    assert (shared["kind"], shared["name"], shared["when"]) == ("person", "Someone", 7)
    assert shared["quote"] is None and shared["url"] is None
    assert shared["name"] != "You"
    assert "A person" not in json.dumps(shared)
    assert "alice" not in json.dumps(shared)
