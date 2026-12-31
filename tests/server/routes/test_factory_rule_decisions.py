"""A person's answer to a rule-conflict ask becomes a project decision that later workers follow.

Runs the real app: a worker raises the ask over HTTP, a person answers it over HTTP, and a
second worker on the same project gets the decision in its startup text, with the line that
tells it to follow the decision rather than ask again.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from omnigent.factory.beta import memory as memory_module
from omnigent.factory.beta.memory import (
    SCAN_PAGE,
    MemoryList,
    ProjectMemory,
    role_memory_guidance,
)
from omnigent.factory.beta.store import BetaStoreError
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.instructions import one_read_per_pass
from omnigent.factory.role_guidance import TICKET_WORK_INSTRUCTIONS
from omnigent.factory.runtime import RoleMemoryGuidance
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_routes import (  # noqa: F401 -- shared fixture
    AS_ALICE,
    AS_BOB,
    _from_agent,
    _project,
    server,
)
from tests.server.routes.test_task_sub_tasks import _patch, _ticket, _ticket_view
from tests.server.test_project_access_provider import ALICE, BOB

pytestmark = pytest.mark.asyncio

CAROL = "carol@example.com"
DECISIONS = "/project/decisions/rule-conflicts"
FOLLOW_LINE = (
    "Before asking a person to settle a rule conflict, check the project's decisions; "
    "if one covers it, follow it and don't ask."
)
CONFLICT_LABEL = "Footer line vs no-footer rule"
CONFLICT_QUESTION = (
    "@{bob} A required footer line conflicts with a no-footer rule. "
    "Add the footer or leave it out?"
)


def _grant(db_uri: str, project_id: str, user: str, level: int) -> None:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, user, level, actor=ALICE)


def _identity(db_uri: str, project_id: str) -> Any:
    return SqlAlchemyProjectIdentityStore(db_uri).create_identity(
        project_id, actor_user_id=ALICE, name="Builder", instructions="Build the work."
    )


def _labels(view: dict[str, Any]) -> dict[str, str]:
    return {label["key"]: label["value"] for label in view["labels"]}


def _texts(events: list[dict[str, Any]]) -> list[str]:
    return [str(event["payload"].get("text", "")) for event in events]


def _decisions(app: Any, db_uri: str, project_id: str) -> list[dict[str, Any]]:
    memory = ProjectMemory(app.state.factory.beta, project_id)
    listed = memory.list_entries(MemoryList(path_prefix=DECISIONS, page_size=50))
    entries = [memory.read(entry["path"]) for entry in listed["entries"]]
    return [entry for entry in entries if entry is not None and "decision" in entry]


def _guidance(app: Any, db_uri: str, project_id: str, ticket_id: str) -> str:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    identity = _identity(db_uri, project_id)
    guidance = role_memory_guidance(app.state.factory, project, identity, ticket_id=ticket_id)
    return _guidance_text(guidance)


def _guidance_text(guidance: RoleMemoryGuidance) -> str:
    """The checkpoint and the shared index, where the project's decisions are listed."""
    return "\n\n".join(part for part in guidance if part)


async def _raise_conflict(
    client: httpx.AsyncClient, db_uri: str, board: str, ticket: str, *, bob: str = BOB
) -> None:
    """A worker raises the rule-conflict ask, mentioning the person who may decide."""
    await _patch(
        client,
        board,
        ticket,
        {
            "add_labels": [
                {"key": "needs-human", "value": CONFLICT_LABEL},
                {"key": "rule-conflict", "value": ""},
            ],
            "comment": CONFLICT_QUESTION.format(bob=bob),
        },
        headers=_from_agent(db_uri, ALICE),
    )


async def test_a_person_answer_to_a_rule_conflict_becomes_a_decision_for_later_workers(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Release notes")
    second = await _ticket(client, board, "Changelog entry")

    await _raise_conflict(client, db_uri, board, first)
    assert _decisions(app, db_uri, board) == []
    answer = "Leave the footer out for this project. Use the no-footer rule."
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{first}", headers=AS_BOB, json={"comment": answer}
    )
    assert answered.status_code == 200, answered.text

    [decision] = _decisions(app, db_uri, board)
    assert decision["decision"]["answered_by"] == BOB
    assert decision["decision"]["ticket"] == first
    assert answer in decision["text"]

    guidance = _guidance(app, db_uri, board, second)
    assert answer in guidance
    assert FOLLOW_LINE in TICKET_WORK_INSTRUCTIONS
    assert "## Project decisions" in guidance


async def test_an_answer_posted_as_a_comment_also_becomes_a_decision(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """The board's comment route, which the web app answers with, settles an ask the same way."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    ticket = await _ticket(client, board, "Answered by comment")
    await _raise_conflict(client, db_uri, board, ticket)
    answer = "Leave the footer out for this project."
    posted = await client.post(
        f"/v1/projects/{board}/tickets/{ticket}/comments", headers=AS_BOB, json={"text": answer}
    )
    assert posted.status_code == 200, posted.text
    [decision] = _decisions(app, db_uri, board)
    assert answer in decision["text"]
    assert decision["decision"]["answered_by"] == BOB


async def test_an_editor_or_an_agent_answer_does_not_become_a_decision(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Each scenario gets its own project: an open conflict makes a repeat raise wait, so
    the three asks can't stand together on one board."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    _grant(db_uri, board, CAROL, LEVEL_EDIT)

    editor_ticket = await _ticket(client, board, "Editor answers")
    await _raise_conflict(client, db_uri, board, editor_ticket)
    commented = await client.patch(
        f"/v1/projects/{board}/tickets/{editor_ticket}",
        headers={"X-Forwarded-Email": CAROL},
        json={"comment": "Keep the footer."},
    )
    assert commented.status_code == 200, commented.text
    assert _decisions(app, db_uri, board) == []

    agent_board = await _project(client, db_uri)
    _grant(db_uri, agent_board, BOB, LEVEL_MANAGE)
    agent_ticket = await _ticket(client, agent_board, "Agent answers")
    await _raise_conflict(client, db_uri, agent_board, agent_ticket)
    agent_answer = await client.patch(
        f"/v1/projects/{agent_board}/tickets/{agent_ticket}",
        headers=_from_agent(db_uri, ALICE),
        json={"comment": "Leave the footer out."},
    )
    assert agent_answer.status_code == 200, agent_answer.text
    assert _decisions(app, db_uri, agent_board) == []

    # A person who may decide still does, so the two rejected answers above are the only gap.
    manager_board = await _project(client, db_uri)
    _grant(db_uri, manager_board, BOB, LEVEL_MANAGE)
    manager_ticket = await _ticket(client, manager_board, "Manager answers")
    await _raise_conflict(client, db_uri, manager_board, manager_ticket)
    manager = await client.patch(
        f"/v1/projects/{manager_board}/tickets/{manager_ticket}",
        headers=AS_BOB,
        json={"comment": "Use the footer."},
    )
    assert manager.status_code == 200, manager.text
    [decision] = _decisions(app, db_uri, manager_board)
    assert "Use the footer." in decision["text"]

    probe = await _ticket(client, manager_board, "Later worker")
    guidance = _guidance(app, db_uri, manager_board, probe)
    assert "Keep the footer." not in guidance
    assert "Leave the footer out." not in guidance


async def test_a_decision_applies_only_to_its_own_project(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    decided = await _project(client, db_uri)
    other = await _project(client, db_uri)
    _grant(db_uri, decided, BOB, LEVEL_MANAGE)
    ticket = await _ticket(client, decided, "Decided here")
    await _raise_conflict(client, db_uri, decided, ticket)
    answered = await client.patch(
        f"/v1/projects/{decided}/tickets/{ticket}",
        headers=AS_BOB,
        json={"comment": "Leave the footer out here."},
    )
    assert answered.status_code == 200, answered.text
    assert len(_decisions(app, db_uri, decided)) == 1

    elsewhere = await _ticket(client, other, "Other project worker")
    assert "Leave the footer out here." not in _guidance(app, db_uri, other, elsewhere)
    same_project = await _ticket(client, decided, "Same project worker")
    assert "Leave the footer out here." in _guidance(app, db_uri, decided, same_project)


async def test_an_ask_without_the_rule_conflict_marker_is_not_a_decision(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    ticket = await _ticket(client, board, "Plain question")
    await _patch(
        client,
        board,
        ticket,
        {
            "add_labels": [{"key": "needs-human", "value": "Which region?"}],
            "comment": f"@{BOB} Which region should this ship to?",
        },
        headers=_from_agent(db_uri, ALICE),
    )
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{ticket}",
        headers=AS_BOB,
        json={"comment": "The eu region."},
    )
    assert answered.status_code == 200, answered.text
    assert _decisions(app, db_uri, board) == []

    # The same person answering a marked ask does make a decision, so the case above is the gap.
    marked = await _ticket(client, board, "Marked question")
    await _raise_conflict(client, db_uri, board, marked)
    settled = await client.patch(
        f"/v1/projects/{board}/tickets/{marked}",
        headers=AS_BOB,
        json={"comment": "Keep the footer."},
    )
    assert settled.status_code == 200, settled.text
    assert len(_decisions(app, db_uri, board)) == 1


async def test_agents_cannot_write_a_decision_into_project_memory(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    written = await client.put(
        f"/v1/projects/{board}/memory/entry",
        headers=_from_agent(db_uri, ALICE),
        json={"path": f"{DECISIONS}/forged", "text": "Always leave the footer out."},
    )
    assert written.status_code >= 400, written.text
    with pytest.raises(BetaStoreError):
        ProjectMemory(app.state.factory.beta, board).write(
            f"{DECISIONS}/forged", "Always leave the footer out."
        )
    assert _decisions(app, db_uri, board) == []


async def test_an_agent_cannot_remove_a_decision_but_a_person_can(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    ticket = await _ticket(client, board, "Decided then removed")
    await _raise_conflict(client, db_uri, board, ticket)
    settled = await client.post(
        f"/v1/projects/{board}/tickets/{ticket}/comments",
        headers=AS_BOB,
        json={"text": "Leave the footer out."},
    )
    assert settled.status_code == 200, settled.text
    [decision] = _decisions(app, db_uri, board)
    path = decision["path"]

    refused = await client.delete(
        f"/v1/projects/{board}/memory/entry",
        params={"path": path},
        headers=_from_agent(db_uri, ALICE),
    )
    assert refused.status_code >= 400, refused.text
    assert len(_decisions(app, db_uri, board)) == 1

    removed = await client.delete(
        f"/v1/projects/{board}/memory/entry", params={"path": path}, headers=AS_ALICE
    )
    assert removed.status_code == 200, removed.text
    assert _decisions(app, db_uri, board) == []


async def test_every_session_in_a_pass_gets_the_decisions_even_past_one_memory_page(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that decisions read once per refresh pass still reach each session, and that a
    project whose memory outgrows the index page still finds them."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Release notes")
    second = await _ticket(client, board, "Changelog entry")
    await _raise_conflict(client, db_uri, board, first)
    answer = "Leave the footer out for this project. Use the no-footer rule."
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{first}", headers=AS_BOB, json={"comment": answer}
    )
    assert answered.status_code == 200, answered.text

    project = SqlAlchemyProjectStore(db_uri).get(board, user_id=ALICE)
    assert project is not None
    identity = _identity(db_uri, board)

    def pass_texts() -> list[str]:
        with one_read_per_pass():
            return [
                _guidance_text(
                    role_memory_guidance(app.state.factory, project, identity, ticket_id=second)
                )
                for _ in range(2)
            ]

    # Counted, not replaced, so the test knows which path found the decision.
    fallbacks: list[str] = []
    read_decisions = memory_module._decisions_or_none

    def counted(runtime: Any, project: Any) -> str | None:
        fallbacks.append(project.id)
        return read_decisions(runtime, project)

    patch = pytest.MonkeyPatch()
    patch.setattr(memory_module, "_decisions_or_none", counted)
    try:
        assert all(answer in text for text in pass_texts())
        assert fallbacks == []

        # The write limit is lifted only while seeding: it's per second, and months of notes
        # aren't.
        memory = ProjectMemory(app.state.factory.beta, board)
        with pytest.MonkeyPatch.context() as seeding:
            seeding.setattr(app.state.factory.beta, "_take_write", lambda *_: None)
            for index in range(SCAN_PAGE + 1):
                memory.write(f"/project/notes/note-{index}", f"Note {index}.")
        assert all(answer in text and "memory index" in text for text in pass_texts())
        assert fallbacks == [board]
    finally:
        patch.undo()


async def test_a_second_worker_waits_on_an_open_rule_conflict_instead_of_asking(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """The refusal names the open conflict, and the second worker's wait points at it with
    no needs-human of its own. A different conflict still gets an ask."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Release notes")
    second = await _ticket(client, board, "Changelog entry")
    await _raise_conflict(client, db_uri, board, first)
    first_number = (await _ticket_view(client, board, first))["number"]

    refused = await client.patch(
        f"/v1/projects/{board}/tickets/{second}",
        headers=_from_agent(db_uri, ALICE),
        json={
            "add_labels": [
                {"key": "needs-human", "value": CONFLICT_LABEL},
                {"key": "rule-conflict", "value": ""},
            ],
            "comment": CONFLICT_QUESTION.format(bob=BOB),
        },
    )
    assert refused.status_code >= 400, refused.text
    assert f"T-{first_number}" in refused.text
    assert "`waiting`" in refused.text
    assert "needs-human" not in _labels(await _ticket_view(client, board, second))

    await _patch(
        client,
        board,
        second,
        {"add_labels": [{"key": "waiting", "value": f"on T-{first_number}"}]},
        headers=_from_agent(db_uri, ALICE),
    )
    waiting = _labels(await _ticket_view(client, board, second))
    assert waiting["waiting"] == f"on T-{first_number}"
    assert "needs-human" not in waiting

    other = await _ticket(client, board, "Docs page")
    await _patch(
        client,
        board,
        other,
        {
            "add_labels": [{"key": "needs-human", "value": "Which docs site?"}],
            "comment": f"@{BOB} Which docs site should this go to?",
        },
        headers=_from_agent(db_uri, ALICE),
    )
    assert "needs-human" in _labels(await _ticket_view(client, board, other))


async def test_answering_the_open_conflict_releases_every_worker_waiting_on_it(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Release notes")
    second = await _ticket(client, board, "Changelog entry")
    third = await _ticket(client, board, "Migration notes")
    unrelated = await _ticket(client, board, "Blocked on the changelog")
    await _raise_conflict(client, db_uri, board, first)
    first_number = (await _ticket_view(client, board, first))["number"]
    for waiter in (second, third):
        await _patch(
            client,
            board,
            waiter,
            {"add_labels": [{"key": "waiting", "value": f"on T-{first_number}"}]},
            headers=_from_agent(db_uri, ALICE),
        )
    second_number = (await _ticket_view(client, board, second))["number"]
    await _patch(
        client,
        board,
        unrelated,
        {"add_labels": [{"key": "waiting", "value": f"on T-{second_number}"}]},
        headers=_from_agent(db_uri, ALICE),
    )

    answer = "Leave the footer out for this project."
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{first}", headers=AS_BOB, json={"comment": answer}
    )
    assert answered.status_code == 200, answered.text

    [decision] = _decisions(app, db_uri, board)
    assert answer in decision["text"]
    assert "needs-human" not in _labels(await _ticket_view(client, board, first))
    for waiter in (second, third):
        assert "waiting" not in _labels(await _ticket_view(client, board, waiter))
        events = (
            await client.get(f"/v1/projects/{board}/tickets/{waiter}/events", headers=AS_ALICE)
        ).json()["data"]
        assert any(
            f"No longer waiting: the rule-conflict question on T-{first_number} was answered"
            == text
            for text in _texts(events)
        )
    # One later worker sees the decision in its startup text; _guidance creates an identity.
    assert answer in _guidance(app, db_uri, board, second)
    # A wait on a ticket that wasn't answered stays until that ticket is done.
    assert _labels(await _ticket_view(client, board, unrelated))["waiting"] == (
        f"on T-{second_number}"
    )


async def test_a_conflict_closed_without_a_decision_still_releases_its_waiters(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Closing the ask by removing needs-human, with no answer, ends the waits too."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Release notes")
    waiter = await _ticket(client, board, "Changelog entry")
    await _raise_conflict(client, db_uri, board, first)
    first_number = (await _ticket_view(client, board, first))["number"]
    await _patch(
        client,
        board,
        waiter,
        {"add_labels": [{"key": "waiting", "value": f"on T-{first_number}"}]},
        headers=_from_agent(db_uri, ALICE),
    )

    closed = await client.patch(
        f"/v1/projects/{board}/tickets/{first}",
        headers=AS_BOB,
        json={"remove_labels": ["needs-human"]},
    )
    assert closed.status_code == 200, closed.text
    assert "waiting" not in _labels(await _ticket_view(client, board, waiter))
    events = (
        await client.get(f"/v1/projects/{board}/tickets/{waiter}/events", headers=AS_ALICE)
    ).json()["data"]
    assert f"No longer waiting: the rule-conflict question on T-{first_number} was closed" in (
        _texts(events)
    )


async def test_a_rule_conflict_marker_added_to_an_open_ask_is_refused_while_one_stands(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Adding the marker to a ticket that already has a plain ask opens a conflict ask,
    so it's refused the same way as a fresh raise."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Release notes")
    await _raise_conflict(client, db_uri, board, first)
    plain = await _ticket(client, board, "Region question")
    await _patch(
        client,
        board,
        plain,
        {
            "add_labels": [{"key": "needs-human", "value": "Which region?"}],
            "comment": f"@{BOB} Which region should this ship to?",
        },
        headers=_from_agent(db_uri, ALICE),
    )
    refused = await client.patch(
        f"/v1/projects/{board}/tickets/{plain}",
        headers=_from_agent(db_uri, ALICE),
        json={"add_labels": [{"key": "rule-conflict", "value": ""}]},
    )
    assert refused.status_code >= 400, refused.text
    assert "rule-conflict question is already open" in refused.text


ATTRIBUTION_QUESTION = "@{bob} OK to publish with the required attribution lines?"


async def _ask(
    client: httpx.AsyncClient,
    db_uri: str,
    board: str,
    ticket: str,
    *,
    extra: list[dict[str, str]] | None = None,
) -> httpx.Response:
    """A worker asks the attribution question, without the rule-conflict marker."""
    return await client.patch(
        f"/v1/projects/{board}/tickets/{ticket}",
        headers=_from_agent(db_uri, ALICE),
        json={
            "add_labels": [
                {"key": "needs-human", "value": "OK to publish with the attribution lines?"},
                *(extra or []),
            ],
            "comment": ATTRIBUTION_QUESTION.format(bob=BOB),
        },
    )


async def test_a_dont_ask_again_answer_stops_the_same_question_on_every_task(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A plain question answered "don't ask again" holds for the project: a running worker
    that asks it again, on the same task or another, is refused and shown the answer, and a
    new worker gets it in its startup text."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Stale PRs, first pass")
    second = await _ticket(client, board, "Stale PRs, second pass")
    asked = await _ask(client, db_uri, board, first)
    assert asked.status_code == 200, asked.text

    answer = "Yes you can always push don\u2019t ask again"
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{first}", headers=AS_BOB, json={"comment": answer}
    )
    assert answered.status_code == 200, answered.text
    [decision] = _decisions(app, db_uri, board)
    assert answer in decision["text"]
    assert "a question answered for good" in decision["text"]

    for ticket in (first, second):
        refused = await _ask(client, db_uri, board, ticket)
        assert refused.status_code >= 400, refused.text
        message = json.dumps(refused.json(), ensure_ascii=False)
        assert answer in message
        assert "act on it now and don't ask" in message
        assert "needs-human" not in _labels(await _ticket_view(client, board, ticket))
    assert answer in _guidance(app, db_uri, board, second)

    # A question the answer doesn't cover still reaches the person once the worker says so.
    other = await _ticket(client, board, "Docs page")
    passed = await _ask(
        client, db_uri, board, other, extra=[{"key": "decisions-checked", "value": ""}]
    )
    assert passed.status_code == 200, passed.text
    assert "needs-human" in _labels(await _ticket_view(client, board, other))


async def test_a_one_time_answer_is_not_kept_and_later_questions_still_reach_the_person(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "First")
    second = await _ticket(client, board, "Second")
    assert (await _ask(client, db_uri, board, first)).status_code == 200
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{first}",
        headers=AS_BOB,
        json={"comment": "Yes, this once. Ask me again next time."},
    )
    assert answered.status_code == 200, answered.text
    assert _decisions(app, db_uri, board) == []
    asked = await _ask(client, db_uri, board, second)
    assert asked.status_code == 200, asked.text


async def test_a_dont_ask_again_answer_releases_the_workers_waiting_on_that_task(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Permission chip")
    joined = await _ticket(client, board, "Automation chip")
    assert (await _ask(client, db_uri, board, first)).status_code == 200
    first_number = (await _ticket_view(client, board, first))["number"]
    await _patch(
        client,
        board,
        joined,
        {"add_labels": [{"key": "waiting", "value": f"on T-{first_number}"}]},
        headers=_from_agent(db_uri, ALICE),
    )
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{first}",
        headers=AS_BOB,
        json={"comment": "Yes don\u2019t ever ask me again you can just do it"},
    )
    assert answered.status_code == 200, answered.text
    assert "waiting" not in _labels(await _ticket_view(client, board, joined))
    events = (
        await client.get(f"/v1/projects/{board}/tickets/{joined}/events", headers=AS_ALICE)
    ).json()["data"]
    assert f"No longer waiting: the question on T-{first_number} was answered" in _texts(events)


async def test_a_worker_cant_wait_on_a_question_its_own_task_doesnt_have(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Nothing ends `waiting: question` on a task with no open question, so a worker joining
    another task's ask is told to name that task."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    ticket = await _ticket(client, board, "Automation chip")
    refused = await client.patch(
        f"/v1/projects/{board}/tickets/{ticket}",
        headers=_from_agent(db_uri, ALICE),
        json={"add_labels": [{"key": "waiting", "value": "question"}]},
    )
    assert refused.status_code >= 400, refused.text
    assert "`on T-<number>`" in refused.text
    assert "waiting" not in _labels(await _ticket_view(client, board, ticket))

    # With its own open question, the same wait is still accepted.
    asked = await client.patch(
        f"/v1/projects/{board}/tickets/{ticket}",
        headers=_from_agent(db_uri, ALICE),
        json={
            "add_labels": [
                {"key": "needs-human", "value": "Which icon?"},
                {"key": "waiting", "value": "question"},
            ],
            "comment": f"@{BOB} Which icon should the chip use?",
        },
    )
    assert asked.status_code == 200, asked.text
    assert _labels(await _ticket_view(client, board, ticket))["waiting"] == "question"


async def test_a_one_time_answer_also_releases_the_workers_waiting_on_that_task(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Permission chip")
    joined = await _ticket(client, board, "Automation chip")
    assert (await _ask(client, db_uri, board, first)).status_code == 200
    first_number = (await _ticket_view(client, board, first))["number"]
    await _patch(
        client,
        board,
        joined,
        {"add_labels": [{"key": "waiting", "value": f"on T-{first_number}"}]},
        headers=_from_agent(db_uri, ALICE),
    )
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{first}",
        headers=AS_BOB,
        json={"comment": "Yes, this once."},
    )
    assert answered.status_code == 200, answered.text
    assert _decisions(app, db_uri, board) == []
    assert "waiting" not in _labels(await _ticket_view(client, board, joined))
    events = (
        await client.get(f"/v1/projects/{board}/tickets/{joined}/events", headers=AS_ALICE)
    ).json()["data"]
    assert f"No longer waiting: the question on T-{first_number} was answered" in _texts(events)


async def test_filing_a_task_holds_to_the_same_question_rules(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A worker filing a new task can't re-ask a settled question or set a wait nothing ends,
    and the `decisions-checked` flag passes the ask without being stored."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _grant(db_uri, board, BOB, LEVEL_MANAGE)
    first = await _ticket(client, board, "Stale PRs, first pass")
    assert (await _ask(client, db_uri, board, first)).status_code == 200
    answer = "Yes you can always push don\u2019t ask again"
    answered = await client.patch(
        f"/v1/projects/{board}/tickets/{first}", headers=AS_BOB, json={"comment": answer}
    )
    assert answered.status_code == 200, answered.text

    question = [{"key": "needs-human", "value": "OK to publish with the attribution lines?"}]
    refused = await client.post(
        f"/v1/projects/{board}/tickets",
        headers=_from_agent(db_uri, ALICE),
        json={"title": "Stale PRs, third pass", "labels": question},
    )
    assert refused.status_code >= 400, refused.text
    assert answer in json.dumps(refused.json(), ensure_ascii=False)

    passed = await client.post(
        f"/v1/projects/{board}/tickets",
        headers=_from_agent(db_uri, ALICE),
        json={
            "title": "Docs page",
            "labels": [*question, {"key": "decisions-checked", "value": ""}],
        },
    )
    assert passed.status_code == 200, passed.text
    labels = _labels(await _ticket_view(client, board, passed.json()["id"]))
    assert "needs-human" in labels
    assert "decisions-checked" not in labels

    waits = await client.post(
        f"/v1/projects/{board}/tickets",
        headers=_from_agent(db_uri, ALICE),
        json={"title": "Icons", "labels": [{"key": "waiting", "value": "question"}]},
    )
    assert waits.status_code >= 400, waits.text
    assert "`on T-<number>`" in waits.text
