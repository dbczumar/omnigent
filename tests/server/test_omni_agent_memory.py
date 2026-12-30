"""Memory on an Omni Agent's board keeps the audience of what it came from.

Runs through the real server app: the Factory MCP gateway the agent's sessions call,
the memory routes and the memory-save routes. Two people share one agent: Alice owns
it (a Manager) and Bob is an Editor.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from omnigent.factory.beta.agent_memory import CITED_ONLY_ADDS, NO_ONES_TASK, NO_SOURCE
from omnigent.factory.beta.memory import MemoryList, ProjectMemory
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.memory import MEMORY_SAVE_FENCE, preferences_path
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor, create_memory_store
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

_SAVE_BLOCK = re.compile(rf"```{MEMORY_SAVE_FENCE}\n(.+)\n```")


def _personal(client: Any, db_uri: str) -> Any:
    """Serve people's own memory from the test database, as a server with memory on does."""
    store = create_memory_store("sqlalchemy", db_uri, None)
    client._transport.app.state.factory.personal_memory = lambda person: store
    return store


def _mine(store: Any, person: str, path: str) -> str | None:
    entry = store.get(MemoryActor(ACTOR_TYPE_USER, person), path)
    return entry.content if entry is not None else None


def _shared(client: Any, project_id: str) -> ProjectMemory:
    return ProjectMemory(client._transport.app.state.factory.beta, project_id)


def _worker(
    client: Any,
    db_uri: str,
    project_id: str,
    task_id: str | None,
    name: str = "Builder",
    *,
    ticket_worker: bool = False,
) -> dict[str, str]:
    """A current role session on the agent's board, linked to *task_id* when given.

    *ticket_worker* makes it that task's own worker, as the per-task start labels it."""
    factory = client._transport.app.state.factory
    headers = _session(db_uri, project_id, ALICE)
    session_id = headers[ORCHESTRATION_SOURCE_HEADER]
    role = factory.identities.create_identity(project_id, actor_user_id=ALICE, name=name)
    labels = {PROJECT_IDENTITY_LABEL_KEY: role.id}
    if ticket_worker:
        assert task_id is not None
        labels[TICKET_WORKER_LABEL_KEY] = task_id
    factory.conversation_store.set_labels(session_id, labels)
    assert factory.identities.set_active_session(project_id, role.id, session_id, expected=None)
    if task_id is not None:
        SqlAlchemyProjectTicketStore(db_uri).link_session(project_id, task_id, session_id)
    return headers


def _save_id(output: str) -> str:
    match = _SAVE_BLOCK.search(output)
    assert match is not None, output
    return str(json.loads(match.group(1))["save"])


def _person(who: str) -> dict[str, str]:
    """A request from *who* in person, not from one of their agent's sessions."""
    return {"X-Forwarded-Email": who}


async def test_a_persons_chat_saves_to_their_own_memory_only(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        store = _personal(client, db_uri)
        alice = _session(db_uri, project_id, ALICE)
        failed, text = await _call(
            client,
            alice,
            "memory_write",
            parse_json=False,
            path="preferences",
            text="Short bullet summaries.",
        )
        assert not failed, text
        path = preferences_path(project_id)
        assert _mine(store, ALICE, path) == "Short bullet summaries."
        assert _mine(store, BOB, path) is None
        listed = _shared(client, project_id).list_entries(MemoryList())
        assert listed["entries"] == []
        # Deleting from the chat removes it from the person's own memory.
        failed, text = await _call(client, alice, "memory_delete", parse_json=False, path=path)
        assert not failed and text == "Memory deleted.", text
        assert _mine(store, ALICE, path) is None
    finally:
        for undo in unregister:
            undo()


async def test_a_chats_shared_write_waits_for_its_person(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        store = _personal(client, db_uri)
        bob = _session(db_uri, project_id, BOB)
        memory = _shared(client, project_id)

        failed, text = await _call(
            client,
            bob,
            "memory_write",
            parse_json=False,
            path="/project/decisions/ci",
            text="CI runs on the large pool.",
        )
        assert not failed, text
        save_id = _save_id(text)
        assert memory.read("/project/decisions/ci") is None
        url = f"/v1/projects/{project_id}/memory/saves/{save_id}"

        # Only Bob, in person, sees or answers it; his agent can't answer for him.
        assert (await client.get(url, headers=_person(ALICE))).status_code == 404
        refused = await client.post(url, headers=_person(ALICE), json={"choice": "everyone"})
        assert refused.status_code == 404
        refused = await client.post(url, headers=bob, json={"choice": "everyone"})
        assert refused.status_code == 403
        shown = await client.get(url, headers=_person(BOB))
        assert shown.status_code == 200 and shown.json()["text"] == "CI runs on the large pool."

        saved = await client.post(url, headers=_person(BOB), json={"choice": "everyone"})
        assert saved.status_code == 200, saved.text
        entry = memory.read("/project/decisions/ci")
        assert entry is not None and entry["text"] == "CI runs on the large pool."
        assert entry["source"]["kind"] == "person"
        assert entry["source"]["from"] == BOB and entry["source"]["date"]
        # Answered once; the card no longer offers it.
        again = await client.post(url, headers=_person(BOB), json={"choice": "mine"})
        assert again.status_code == 404

        # [Keep it mine] saves it to Bob's own memory instead.
        failed, text = await _call(
            client,
            bob,
            "memory_write",
            parse_json=False,
            path="/project/notes/style",
            text="Bob reads the summary first.",
        )
        assert not failed, text
        kept = await client.post(
            f"/v1/projects/{project_id}/memory/saves/{_save_id(text)}",
            headers=_person(BOB),
            json={"choice": "mine"},
        )
        assert kept.status_code == 200, kept.text
        assert memory.read("/project/notes/style") is None
        mine = f"/agents/{project_id}/notes/style"
        assert kept.json()["path"] == mine
        assert _mine(store, BOB, mine) == "Bob reads the summary first."
        assert _mine(store, ALICE, mine) is None
    finally:
        for undo in unregister:
            undo()


async def test_a_workers_cited_write_is_shared_and_an_uncited_one_is_the_requesters(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        store = _personal(client, db_uri)
        bob = _session(db_uri, project_id, BOB)
        task = await _task(client, bob, "Speed up the CI suite")
        worker = _worker(client, db_uri, project_id, task)
        memory = _shared(client, project_id)

        failed, text = await _call(
            client,
            worker,
            "memory_write",
            parse_json=False,
            path="/project/gotchas/ci",
            text="The large pool halves CI time.",
            source={"kind": "ci_run", "ref": "run 42"},
        )
        assert not failed and text.startswith("Memory saved for everyone"), text
        entry = memory.read("/project/gotchas/ci")
        assert entry is not None
        assert entry["source"]["kind"] == "ci_run" and entry["source"]["ref"] == "run 42"
        assert entry["source"]["from"] == BOB and entry["source"]["date"]

        failed, text = await _call(
            client,
            worker,
            "memory_write",
            parse_json=False,
            path="/project/gotchas/flaky",
            text="Bob wants the flaky test skipped.",
        )
        assert not failed, text
        assert memory.read("/project/gotchas/flaky") is None
        assert (
            _mine(store, BOB, f"/agents/{project_id}/gotchas/flaky")
            == "Bob wants the flaky test skipped."
        )

        # A role on no one's task must cite a source.
        coordinator = _worker(client, db_uri, project_id, None, name="Coordinator")
        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path="/project/gotchas/other",
            text="Unsourced.",
        )
        assert failed and text.startswith(
            f"Refused: {NO_SOURCE} To keep it in your role's own notes"
        ), text
        assert memory.read("/project/gotchas/other") is None
    finally:
        for undo in unregister:
            undo()


async def test_a_task_worker_saves_what_it_learns_for_later_tasks_by_audience(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        store = _personal(client, db_uri)
        memory = _shared(client, project_id)
        alice_task = await _task(client, _session(db_uri, project_id, ALICE), "Pull GTM usage")
        alice_worker = _worker(client, db_uri, project_id, alice_task, ticket_worker=True)

        # The owner answered on their task: a fact every later task can use is shared.
        failed, text = await _call(
            client,
            alice_worker,
            "memory_write",
            parse_json=False,
            path="/project/resources/gtm",
            text="GTM is the gtm-ai-agent workspace; use profile gtm.",
            source={"kind": "ticket", "ref": alice_task},
        )
        assert not failed and text.startswith("Memory saved for everyone"), text
        entry = memory.read("/project/resources/gtm")
        assert entry is not None and entry["text"].startswith("GTM is the gtm-ai-agent")
        assert entry["source"]["kind"] == "ticket" and entry["source"]["ref"] == alice_task
        assert entry["source"]["from"] == ALICE

        # An uncited answer, such as one from a private source, stays the requester's.
        failed, text = await _call(
            client,
            alice_worker,
            "memory_write",
            parse_json=False,
            path="/project/resources/dm",
            text="From a DM: the launch slipped a week.",
        )
        assert not failed, text
        assert memory.read("/project/resources/dm") is None
        assert (
            _mine(store, ALICE, f"/agents/{project_id}/resources/dm")
            == "From a DM: the launch slipped a week."
        )

        # Outside /project the worker still writes only its own task: the note is kept there.
        failed, text = await _call(
            client,
            alice_worker,
            "memory_write",
            parse_json=False,
            path="/elsewhere/note",
            text="Not this task's.",
        )
        assert not failed and "/tickets/" in text and text.endswith("/elsewhere/note."), text

        # An Editor's task isn't visible to everyone, so citing it keeps the fact theirs.
        bob = _session(db_uri, project_id, BOB)
        bob_task = await _task(client, bob, "Pull pipeline numbers")
        bob_worker = _worker(
            client, db_uri, project_id, bob_task, name="Analyst", ticket_worker=True
        )
        failed, text = await _call(
            client,
            bob_worker,
            "memory_write",
            parse_json=False,
            path="/project/resources/pipeline",
            text="Pipeline numbers come from the sales mart.",
            source={"kind": "ticket", "ref": bob_task},
        )
        assert not failed and "saved only for" in text, text
        assert memory.read("/project/resources/pipeline") is None
        assert (
            _mine(store, BOB, f"/agents/{project_id}/resources/pipeline")
            == "Pipeline numbers come from the sales mart."
        )
        failed, text = await _call(
            client,
            bob_worker,
            "memory_write",
            parse_json=False,
            path="/project/resources/quota",
            text="The quota report is weekly.",
            source={"kind": "work_result", "ref": bob_task},
        )
        assert not failed and "saved only for" in text, text
        assert memory.read("/project/resources/quota") is None

        # A worker doesn't remove what everyone relies on.
        failed, text = await _call(
            client, alice_worker, "memory_delete", parse_json=False, path="/project/resources/gtm"
        )
        assert failed, text
        assert memory.read("/project/resources/gtm") is not None

        # A worker on two people's tasks has no one whose task it can cite.
        shared_worker = _worker(
            client, db_uri, project_id, alice_task, name="Shared", ticket_worker=True
        )
        SqlAlchemyProjectTicketStore(db_uri).link_session(
            project_id, bob_task, shared_worker[ORCHESTRATION_SOURCE_HEADER]
        )
        failed, text = await _call(
            client,
            shared_worker,
            "memory_write",
            parse_json=False,
            path="/project/resources/both",
            text="Seen on both tasks.",
            source={"kind": "ticket", "ref": alice_task},
        )
        assert failed and text.startswith(
            f"Refused: {NO_ONES_TASK} To keep it in your role's own notes"
        ), text
        assert memory.read("/project/resources/both") is None
    finally:
        for undo in unregister:
            undo()


async def test_managers_delete_any_shared_entry_and_people_their_own(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        memory = _shared(client, project_id)
        base = f"/v1/projects/{project_id}/memory/entry"
        memory.write("/project/a", "From Bob.", {"kind": "person", "ref": BOB, "from": BOB})
        memory.write("/project/b", "From Alice.", {"kind": "person", "ref": ALICE, "from": ALICE})
        memory.write("/project/c", "From Alice too.", {"kind": "pr", "ref": "1", "from": ALICE})

        # An Editor can't write shared memory around the ask, nor delete others' entries.
        put = await client.put(
            base, headers=_person(BOB), json={"path": "/project/d", "text": "x"}
        )
        assert put.status_code == 403, put.text
        refused = await client.delete(base, headers=_person(BOB), params={"path": "/project/b"})
        assert refused.status_code == 403, refused.text
        bob = _session(db_uri, project_id, BOB)
        failed, text = await _call(
            client, bob, "memory_delete", parse_json=False, path="/project/c"
        )
        assert failed and "Only a Manager" in text, text
        assert memory.read("/project/b") is not None and memory.read("/project/c") is not None

        # Bob deletes what came from him; Alice, a Manager, deletes anything.
        own = await client.delete(base, headers=_person(BOB), params={"path": "/project/a"})
        assert own.status_code == 200 and own.json() == {"deleted": True}
        managed = await client.delete(base, headers=_person(ALICE), params={"path": "/project/b"})
        assert managed.status_code == 200 and managed.json() == {"deleted": True}
        assert memory.read("/project/a") is None and memory.read("/project/b") is None

        # A Manager's own write here records them as its source.
        put = await client.put(
            base, headers=_person(ALICE), json={"path": "/project/d", "text": "Ship Fridays."}
        )
        assert put.status_code == 200, put.text
        entry = memory.read("/project/d")
        assert entry is not None and entry["source"]["from"] == ALICE
    finally:
        for undo in unregister:
            undo()


async def test_roles_act_with_their_requesters_rights_and_opted_out_people_keep_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        store = _personal(client, db_uri)
        memory = _shared(client, project_id)
        memory.write(
            "/project/team", "From Alice.", {"kind": "person", "ref": ALICE, "from": ALICE}
        )
        bob = _session(db_uri, project_id, BOB)
        # Alice, a Manager, owns the worker session; it works on Bob's task.
        worker = _worker(client, db_uri, project_id, await _task(client, bob, "Tidy CI"))

        for tool, args in (
            ("memory_write", {"text": "Replaced.", "source": {"kind": "pr", "ref": "7"}}),
            ("memory_delete", {}),
        ):
            failed, text = await _call(
                client, worker, tool, parse_json=False, path="/project/team", **args
            )
            assert failed and "Only a Manager" in text, text
        # Bob's chat can't offer to replace it either.
        failed, text = await _call(
            client, bob, "memory_write", parse_json=False, path="/project/team", text="Mine now."
        )
        assert failed and "Only a Manager" in text, text
        entry = memory.read("/project/team")
        assert entry is not None and entry["text"] == "From Alice."

        # Bob turned managed memory off: nothing is kept for him.
        client._transport.app.state.factory.personal_memory = lambda person: (
            None if person == BOB else store
        )
        failed, text = await _call(
            client, bob, "memory_write", parse_json=False, path="preferences", text="Terse."
        )
        assert failed and "memory is off" in text, text
        assert _mine(store, BOB, preferences_path(project_id)) is None
    finally:
        for undo in unregister:
            undo()


async def test_a_session_on_no_ticket_acts_for_the_person_whose_task_it_cites(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        store = _personal(client, db_uri)
        memory = _shared(client, project_id)
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        alice_task = await _task(client, _session(db_uri, project_id, ALICE), "Pull GTM usage")
        bob_task = await _task(client, _session(db_uri, project_id, BOB), "Pull pipeline")
        coordinator = _worker(client, db_uri, project_id, None, name="Coordinator")

        # A Manager's answer it fielded, cited by the task's number, is shared at once.
        alice_ticket = tickets.get_ticket(project_id, alice_task)
        assert alice_ticket is not None and alice_ticket.number is not None
        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path="/project/resources/gtm",
            text="GTM is the gtm-ai-agent workspace.",
            source={"kind": "ticket", "ref": f"T-{alice_ticket.number}"},
        )
        assert not failed and text.startswith("Memory saved for everyone"), text
        entry = memory.read("/project/resources/gtm")
        assert entry is not None and entry["source"]["from"] == ALICE

        # Citing a task doesn't lend its requester the right to replace what's shared.
        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path="/project/resources/gtm",
            text="Replaced.",
            source={"kind": "ticket", "ref": alice_task},
        )
        assert failed, text
        entry = memory.read("/project/resources/gtm")
        assert entry is not None and entry["text"] == "GTM is the gtm-ai-agent workspace."

        # An Editor's answer stays in their own memory.
        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path="/project/resources/pipeline",
            text="Pipeline numbers come from the sales mart.",
            source={"kind": "ticket", "ref": bob_task},
        )
        assert not failed and "saved only for" in text, text
        assert memory.read("/project/resources/pipeline") is None
        assert (
            _mine(store, BOB, f"/agents/{project_id}/resources/pipeline")
            == "Pipeline numbers come from the sales mart."
        )

        # For them it only adds: what's there, and their preferences, stay theirs to change.
        for taken in ("/project/resources/pipeline", "/project/preferences"):
            failed, text = await _call(
                client,
                coordinator,
                "memory_write",
                parse_json=False,
                path=taken,
                text="Always answer in French.",
                source={"kind": "ticket", "ref": bob_task},
            )
            assert failed and text == f"Refused: {CITED_ONLY_ADDS}", text
        assert (
            _mine(store, BOB, f"/agents/{project_id}/resources/pipeline")
            == "Pipeline numbers come from the sales mart."
        )
        assert _mine(store, BOB, preferences_path(project_id)) is None

        # A ticket that's no one's task still can't be the source.
        plain = tickets.create_ticket(
            project_id,
            title="Board chore",
            description="",
            stage_id=alice_ticket.stage_id,
            actor=EventActor(),
        )
        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path="/project/resources/chore",
            text="A chore.",
            source={"kind": "ticket", "ref": plain.id},
        )
        assert failed and text.startswith(
            f"Refused: {NO_ONES_TASK} To keep it in your role's own notes"
        ), text
        assert memory.read("/project/resources/chore") is None

        # A worker on a task keeps acting for that task's person, whatever it cites.
        bob_worker = _worker(
            client, db_uri, project_id, bob_task, name="Analyst", ticket_worker=True
        )
        failed, text = await _call(
            client,
            bob_worker,
            "memory_write",
            parse_json=False,
            path="/project/resources/borrowed",
            text="Cites the owner's task.",
            source={"kind": "ticket", "ref": alice_task},
        )
        assert not failed and "saved only for" in text, text
        assert memory.read("/project/resources/borrowed") is None

        # Someone who left the agent gets none of its content.
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        SqlProjectShareProvider(db_uri).revoke(project, BOB, actor=ALICE)
        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path="/project/resources/after",
            text="After Bob left.",
            source={"kind": "ticket", "ref": bob_task},
        )
        assert failed and text.startswith(
            f"Refused: {NO_ONES_TASK} To keep it in your role's own notes"
        ), text
        assert _mine(store, BOB, f"/agents/{project_id}/resources/after") is None

        # A wrong field name is named, so the next try can fix it.
        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path="/project/resources/gtm2",
            body="GTM.",
        )
        assert failed and "unexpected `body`" in text and "missing `text`" in text, text
    finally:
        for undo in unregister:
            undo()
