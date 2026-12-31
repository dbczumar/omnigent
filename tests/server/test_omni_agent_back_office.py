"""An Omni Agent's back office, through the real server app.

Activation adds the back office once. A task the front lead records is assigned to it,
which starts a back-office session for that task with its guidance. That session adds
the role the work needs and files a child ticket for it, and a worker starts on the
child. A coordinator hands a misfiled ticket back to the back office with a reason,
which starts a back-office session for it. When the back office can't be added, the
task says so.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.access import FactoryCaller
from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    BACK_OFFICE_NAME,
    LEAD_IDENTITY_UUID,
    SqlAlchemyProjectIdentityStore,
)
from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.factory.role_guidance import COORDINATOR_SECTION, WORKER_CONFLICTS_SECTION
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.factory.tools import FactoryTools
from omnigent.omni_agents.auditor import AUDITOR_NAME
from omnigent.omni_agents.back_office import BACK_OFFICE_SECTION, BACK_OFFICE_SETUP_FAILED
from omnigent.omni_agents.tools import TASK_LABEL_KEY, OmniTaskTools
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER, token_bound_runner_id
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.server.session_instructions import (
    current_session_instructions,
    register_session_instructions_provider,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    PROJECT_AGENT_ID,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_ticket_workers import _settled, _Turns
from tests.server.test_factory_tools import RUNNER_TUNNEL_TOKEN_HEADER, _call

pytestmark = pytest.mark.asyncio


def _answer_as_repos(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the host's worktree listings and creates as a host whose folders are repos."""
    from omnigent.host.frames import (
        HostCreateWorktreeFrame,
        HostListWorktreesFrame,
        decode_host_frame,
    )

    answer = app.state.host_registry.send_text

    def answer_worktrees(connection: Any, payload: str) -> None:
        frame = decode_host_frame(payload)
        if isinstance(frame, HostListWorktreesFrame):
            pending = connection.pending_list_worktrees.pop(frame.request_id)
            pending.set_result({"status": "ok", "worktrees": []})
            return None
        if isinstance(frame, HostCreateWorktreeFrame):
            path = f"{frame.repo_path}-worktrees/{frame.branch_name}"
            pending = connection.pending_create_worktrees.pop(frame.request_id)
            pending.set_result(
                {
                    "status": "ok",
                    "error": None,
                    "worktree_path": path,
                    "workspace": path,
                    "branch": frame.branch_name,
                }
            )
            return None
        return answer(connection, payload)

    monkeypatch.setattr(app.state.host_registry, "send_text", answer_worktrees)


def _agent_project(db_uri: str) -> str:
    project = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex,
        name="Omni",
        user_id=ALICE,
        # A workspace on this server, so its roles' sessions can start.
        config={
            "omni_agent": {"v": 1, "instructions": "Help Alice ship code.", "builtin": "omni"},
            "agent_id": PROJECT_AGENT_ID,
            "workspace": "/work/omni",
        },
    )
    return project.id


async def _activated(client: Any, db_uri: str) -> tuple[str, TicketWorkers, _Turns, list[Any]]:
    """An activated agent with its ticket workers listening, as server startup sets up."""
    app = client._transport.app
    factory = app.state.factory
    stops = [
        register_session_instructions_provider(FactoryInstructionsProvider(factory)),
        factory.register_tool_provider(FactoryTools(factory)),
        factory.register_tool_provider(OmniTaskTools(factory)),
    ]
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    turns = _Turns()
    app.state.turn_delivery = turns
    workers = TicketWorkers(app, factory)
    workers.start()
    stops.append(workers.stop)
    return project_id, workers, turns, stops


async def _stop(stops: list[Any]) -> None:
    for stop in reversed(stops):
        result = stop()
        if result is not None:
            await result


def _as_session(db_uri: str, session_id: str) -> dict[str, str]:
    """The headers a running session's tool bridge sends."""
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(session_id, token_bound_runner_id(token))
    return {**HEADERS, ORCHESTRATION_SOURCE_HEADER: session_id, RUNNER_TUNNEL_TOKEN_HEADER: token}


def _assignee(db_uri: str, project_id: str, ticket_id: str) -> str | None:
    ticket = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, ticket_id)
    assert ticket is not None
    return next((label["value"] for label in ticket.labels if label["key"] == "assignee"), None)


async def test_activation_adds_the_back_office_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = _agent_project(db_uri)
    for _ in range(2):
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    listed = identities.list_identities(project_id, limit=50).items
    assert sorted(identity.name for identity in listed) == [AUDITOR_NAME, BACK_OFFICE_NAME, "Lead"]
    back_office = identities.get_identity(project_id, BACK_OFFICE_IDENTITY_UUID)
    assert back_office is not None and back_office.name == BACK_OFFICE_NAME

    # An agent activated before there was a back office gets one on its next visit.
    assert identities.delete_identity(project_id, BACK_OFFICE_IDENTITY_UUID, actor_user_id=ALICE)
    again = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert again.status_code == 200, again.text
    assert identities.identity_exists(project_id, BACK_OFFICE_IDENTITY_UUID)


async def test_a_task_goes_to_the_back_office_which_files_the_work_for_a_new_role(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id, workers, turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        # The person asks for a code change; the front lead records it as a task.
        front = _agent_in(db_uri, project_id)
        failed, receipt = await _call(
            client, front, "omni_task_record", title="Add a --dry-run flag to the deploy script"
        )
        assert not failed, receipt
        task_id = receipt["id"]
        assert _assignee(db_uri, project_id, task_id) == f"identity:{BACK_OFFICE_IDENTITY_UUID}"
        await _settled(workers)

        # The back office picks it up in a session of its own, with its guidance.
        project = factory.project(project_id)
        back_office = open_ticket_worker(factory, project, task_id, BACK_OFFICE_IDENTITY_UUID)
        assert back_office is not None
        assert any(
            session_id == back_office.id and f"T-{receipt['number']}" in text
            for session_id, text in turns.sent
        )
        # It routes the task and writes no code, so it gets no branch of its own.
        assert not back_office.git_branch
        text = current_session_instructions(back_office)
        assert text is not None
        assert BACK_OFFICE_SECTION in text
        assert WORKER_CONFLICTS_SECTION not in text

        # It adds the role the work needs and files the work as the task's child.
        office = _as_session(db_uri, back_office.id)
        failed, role = await _call(
            client,
            office,
            "identity_create",
            name="Engineer",
            instructions="Make code changes in the agent's repository.",
        )
        assert not failed, role
        failed, child = await _call(
            client,
            office,
            "ticket_create",
            title="Add --dry-run to deploy.sh",
            labels=[{"key": "assignee", "value": "Engineer"}],
        )
        assert not failed, child
        failed, placed = await _call(
            client, office, "ticket_child_place", ticket_id=task_id, child_ticket_id=child["id"]
        )
        assert not failed, placed
        failed, family = await _call(client, office, "ticket_children", ticket_id=task_id)
        assert not failed, family
        assert [item["ticket_id"] for item in family["children"]] == [child["id"]]
        await _settled(workers)

        # A worker from the new role starts on the child.
        project = factory.project(project_id)
        worker = open_ticket_worker(factory, project, child["id"], role["id"])
        assert worker is not None
        assert any(
            session_id == worker.id and f"T-{child['number']}" in text
            for session_id, text in turns.sent
        )
    finally:
        await _stop(stops)


async def test_a_coordinator_bounces_misfiled_work_to_the_back_office_with_a_reason(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id, workers, _turns, stops = await _activated(client, db_uri)
    app = client._transport.app
    factory = app.state.factory
    try:
        # The coordinator's guidance carries the rule.
        assert "misfiled" in COORDINATOR_SECTION and "back office" in COORDINATOR_SECTION
        writer = factory.identities.create_identity(
            project_id, actor_user_id=ALICE, name="Engineer", instructions="Change code."
        )
        caller = FactoryCaller(ALICE, factory.project(project_id), LEVEL_MANAGE)
        misfiled = tickets.create_ticket(
            factory,
            caller,
            title="Plan the team offsite",
            labels=[{"key": "assignee", "value": writer.id}],
        )
        await _settled(workers)
        assert open_ticket_worker(factory, factory.project(project_id), misfiled["id"], writer.id)

        # The coordinator (the Lead) hands it back to the back office, with a reason.
        lead = factory.identities.get_identity(project_id, LEAD_IDENTITY_UUID)
        assert lead is not None and lead.active_session_id is not None
        coordinator = _as_session(db_uri, lead.active_session_id)
        failed, said = await _call(
            client,
            coordinator,
            "ticket_update",
            ticket_id=misfiled["id"],
            add_labels=[{"key": "assignee", "value": f"identity:{BACK_OFFICE_IDENTITY_UUID}"}],
        )
        assert not failed, said
        reason = "Not code work: an offsite isn't this agent's kind; back office, please re-route."
        failed, said = await _call(
            client, coordinator, "ticket_comment", ticket_id=misfiled["id"], text=reason
        )
        assert not failed, said
        await _settled(workers)

        project = factory.project(project_id)
        assert open_ticket_worker(factory, project, misfiled["id"], writer.id) is None
        assert open_ticket_worker(factory, project, misfiled["id"], BACK_OFFICE_IDENTITY_UUID)
        events = SqlAlchemyProjectTicketStore(db_uri).list_events(
            project_id, misfiled["id"], limit=50
        )
        assert any(reason in str(event) for event in events.items)
    finally:
        await _stop(stops)


async def test_a_task_says_so_when_the_back_office_cant_be_added(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id, _workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        # Another role took the name, so the back office can't come back.
        identities = factory.identities
        assert identities.delete_identity(
            project_id, BACK_OFFICE_IDENTITY_UUID, actor_user_id=ALICE
        )
        identities.create_identity(project_id, actor_user_id=ALICE, name=BACK_OFFICE_NAME)

        front = _agent_in(db_uri, project_id)
        failed, receipt = await _call(client, front, "omni_task_record", title="Rotate the keys")
        assert not failed, receipt
        # It goes to the coordinator, the Lead, as every agent board's tickets do by default.
        assert _assignee(db_uri, project_id, receipt["id"]) == f"identity:{LEAD_IDENTITY_UUID}"
        ticket = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, receipt["id"])
        assert ticket is not None and TASK_LABEL_KEY in {label["key"] for label in ticket.labels}
        events = SqlAlchemyProjectTicketStore(db_uri).list_events(
            project_id, receipt["id"], limit=50
        )
        assert any(BACK_OFFICE_SETUP_FAILED in str(event) for event in events.items)
    finally:
        await _stop(stops)


async def test_a_retired_back_office_leaves_tasks_to_the_coordinator(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id, _workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        # A Manager retires the back office; the person's task is still recorded.
        factory.settings.set_retired(
            project_id,
            BACK_OFFICE_IDENTITY_UUID,
            actor_user_id=ALICE,
            retirement={"retired_at": 1, "reason": "Routing by hand for now"},
        )
        front = _agent_in(db_uri, project_id)
        failed, receipt = await _call(client, front, "omni_task_record", title="Rotate the keys")
        assert not failed, receipt
        # It goes to the coordinator, the Lead, as every agent board's tickets do by default.
        assert _assignee(db_uri, project_id, receipt["id"]) == f"identity:{LEAD_IDENTITY_UUID}"
    finally:
        await _stop(stops)


async def test_a_task_from_a_placed_chat_starts_its_workers_on_the_chats_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.server.routes.test_factory_identity_sessions import _online_host

    client = client_for("factory")
    app = client._transport.app

    def online_host() -> str:
        """A host whose folders are git repositories, so each worker gets a worktree."""
        host_id = _online_host(app, monkeypatch)
        _answer_as_repos(app, monkeypatch)
        return host_id

    project_id, workers, _turns, stops = await _activated(client, db_uri)
    factory = app.state.factory
    try:
        # The agent saves no host, so its workers run where the chat that recorded the task runs.
        host = online_host()
        front = _agent_in(db_uri, project_id, host_id=host)
        failed, receipt = await _call(
            client, front, "omni_task_record", title="Add a --dry-run flag to the deploy script"
        )
        assert not failed, receipt
        await _settled(workers)
        project = factory.project(project_id)
        back_office = open_ticket_worker(
            factory, project, receipt["id"], BACK_OFFICE_IDENTITY_UUID
        )
        assert back_office is not None
        # The folder the agent saves is kept; only the host comes from the chat.
        assert (back_office.host_id, back_office.workspace) == (host, "/work/omni")
        # So does the agent's coordinator, which that write started.
        lead = next(
            role
            for role in SqlAlchemyProjectIdentityStore(db_uri)
            .list_identities(project_id, limit=50)
            .items
            if role.name == "Lead"
        )
        assert lead.active_session_id is not None
        coordinator = SqlAlchemyConversationStore(db_uri).get_conversation(lead.active_session_id)
        assert coordinator is not None and coordinator.host_id == host

        # Work filed under the task starts on that host too.
        failed, role = await _call(
            client, front, "identity_create", name="Engineer", instructions="Change code."
        )
        assert not failed, role
        failed, child = await _call(
            client,
            front,
            "ticket_create",
            title="Add --dry-run to deploy.sh",
            labels=[{"key": "assignee", "value": "Engineer"}],
            related_ids=[receipt["id"]],
        )
        assert not failed, child
        failed, placed = await _call(
            client,
            front,
            "ticket_child_place",
            ticket_id=receipt["id"],
            child_ticket_id=child["id"],
        )
        assert not failed, placed
        await _settled(workers)
        worker = open_ticket_worker(factory, factory.project(project_id), child["id"], role["id"])
        assert worker is not None and worker.host_id == host

        # A host saved on the agent wins over the chat's.
        saved = online_host()
        projects = SqlAlchemyProjectStore(db_uri)
        stored = projects.get(project_id, user_id=ALICE)
        assert stored is not None
        projects.update(project_id, user_id=ALICE, config={**stored.config, "host_id": saved})
        failed, second = await _call(client, front, "omni_task_record", title="Rotate the keys")
        assert not failed, second
        await _settled(workers)
        later = open_ticket_worker(
            factory, factory.project(project_id), second["id"], BACK_OFFICE_IDENTITY_UUID
        )
        assert later is not None and later.host_id == saved
    finally:
        await _stop(stops)


async def test_a_task_filed_with_no_chat_starts_on_the_owners_online_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task filed from the Tasks page has no chat to take a host from, and the agent saves
    none: its sessions start on the owner's online host, and its kickoff is sent there."""
    from tests.server.routes.test_factory_identity_sessions import _online_host

    client = client_for("factory")
    app = client._transport.app
    project_id, workers, turns, stops = await _activated(client, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    try:
        host = _online_host(app, monkeypatch)
        filed = await client.post(
            f"/v1/projects/{project_id}/tickets",
            json={"title": "Plan the offsite", "description": "Ask me red or green first."},
            headers=HEADERS,
        )
        assert filed.status_code in (200, 201), filed.text
        ticket_id = filed.json()["id"]
        await _settled(workers)
        # It's the Lead's: the board's coordinator starts there and is briefed.
        assert _assignee(db_uri, project_id, ticket_id) == f"identity:{LEAD_IDENTITY_UUID}"
        lead = next(
            role
            for role in SqlAlchemyProjectIdentityStore(db_uri)
            .list_identities(project_id, limit=50)
            .items
            if role.name == "Lead"
        )
        assert lead.active_session_id is not None
        coordinator = conversations.get_conversation(lead.active_session_id)
        assert coordinator is not None and coordinator.host_id == host
        assert any(session_id == coordinator.id for session_id, _text in turns.sent)
    finally:
        await _stop(stops)


async def test_a_worker_and_coordinator_that_never_got_a_host_are_replaced_on_the_chats_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.factory import ticket_workers
    from tests.server.routes.test_factory_identity_sessions import _online_host

    client = client_for("factory")
    app = client._transport.app
    project_id, workers, _turns, stops = await _activated(client, db_uri)
    factory = app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)
    try:
        host = _online_host(app, monkeypatch)
        front = _agent_in(db_uri, project_id, host_id=host)
        # As before the chat's host was used: the task's sessions start with no host.
        task_placement = ticket_workers._task_placement
        monkeypatch.setattr(ticket_workers, "_task_placement", lambda *_: None)
        failed, receipt = await _call(client, front, "omni_task_record", title="Rotate the keys")
        assert not failed, receipt
        await _settled(workers)
        project = factory.project(project_id)
        stranded = open_ticket_worker(factory, project, receipt["id"], BACK_OFFICE_IDENTITY_UUID)
        assert stranded is not None and stranded.host_id is None
        lead = next(
            role
            for role in SqlAlchemyProjectIdentityStore(db_uri)
            .list_identities(project_id, limit=50)
            .items
            if role.name == "Lead"
        )
        assert lead.active_session_id is not None
        stranded_lead = lead.active_session_id
        assert conversations.get_conversation(stranded_lead).host_id is None

        # Once they've had time to place themselves, the next pass starts both again there.
        monkeypatch.setattr(ticket_workers, "_task_placement", task_placement)
        monkeypatch.setattr(ticket_workers, "STRANDED_AFTER_SECONDS", 0)
        # The first start of its replacement fails: it stays archived, not revived.
        start = workers._start
        failures = [RuntimeError("the host dropped")]

        async def flaky_start(*args: Any, **kwargs: Any) -> str | None:
            if failures:
                raise failures.pop()
            return await start(*args, **kwargs)

        monkeypatch.setattr(workers, "_start", flaky_start)
        await workers.reconcile(project_id, receipt["id"])
        await _settled(workers)
        assert conversations.get_conversation(stranded.id).archived
        await workers.reconcile(project_id, receipt["id"])
        await _settled(workers)
        # Read the links directly: both were linked within a second, so their order ties.
        links = factory.tickets.ticket_sessions(project_id, receipt["id"], limit=50).items
        linked = [conversations.get_conversation(link.session_id) for link in links]
        live = [session for session in linked if session is not None and not session.archived]
        assert [session.host_id for session in live] == [host]
        assert live[0].id != stranded.id
        assert conversations.get_conversation(stranded.id).archived
        lead = SqlAlchemyProjectIdentityStore(db_uri).get_identity(project_id, lead.id)
        assert lead is not None and lead.active_session_id != stranded_lead
        assert conversations.get_conversation(lead.active_session_id).host_id == host
    finally:
        await _stop(stops)


class _NoHostTurns:
    """A turn intake that, while ``hostless``, reports no host can take a turn."""

    def __init__(self) -> None:
        self.hostless = True
        self.sent: list[str] = []

    async def deliver(self, session_id: str, request: Any) -> bool | None:
        from omnigent.factory.notification_outcomes import no_host_retry

        if self.hostless:
            no_host_retry.set(True)
            return None
        self.sent.append(session_id)
        return True


async def test_a_kickoff_no_host_takes_is_sent_again_then_flags_the_task_stuck(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task's first turn isn't dropped when no host can take it: it's sent again, and
    a task none takes reads Stuck with why until one does."""
    import asyncio

    from omnigent.factory import ticket_workers
    from omnigent.factory.sub_tasks import STUCK_LABEL
    from omnigent.omni_agents.hand_offs import OWN_WORK_NO_HOST_REASON

    client = client_for("factory")
    app = client._transport.app
    project_id, workers, _turns, stops = await _activated(client, db_uri)
    tickets_store = SqlAlchemyProjectTicketStore(db_uri)
    turns = _NoHostTurns()
    app.state.turn_delivery = turns
    monkeypatch.setattr(ticket_workers, "KICKOFF_RETRY_SECONDS", (0.0, 0.0))
    monkeypatch.setattr(ticket_workers, "STRANDED_AFTER_SECONDS", 0)

    def stuck(ticket_id: str) -> str | None:
        ticket = tickets_store.get_ticket(project_id, ticket_id)
        assert ticket is not None
        return next(
            (label["value"] for label in ticket.labels if label["key"] == STUCK_LABEL), None
        )

    async def held() -> None:
        # The held re-sends run on tasks of their own.
        for _ in range(50):
            await _settled(workers)
            if not workers._tasks:
                return
            await asyncio.sleep(0)

    try:
        filed = await client.post(
            f"/v1/projects/{project_id}/tickets",
            json={"title": "Plan the offsite"},
            headers=HEADERS,
        )
        assert filed.status_code in (200, 201), filed.text
        ticket_id = filed.json()["id"]
        await held()
        assert stuck(ticket_id) == OWN_WORK_NO_HOST_REASON
        assert turns.sent == []

        # Once a host can take it, the next start sends it, and the flag clears.
        turns.hostless = False
        project = app.state.factory.project(project_id)
        session_id = await workers.keep_coordinator(project, ticket_id=ticket_id)
        if session_id is None:
            lead = next(
                role
                for role in SqlAlchemyProjectIdentityStore(db_uri)
                .list_identities(project_id, limit=50)
                .items
                if role.name == "Lead"
            )
            session_id = lead.active_session_id
            await workers._deliver(project, session_id, "Go", "coordinator", ticket_id)
        await held()
        assert session_id in turns.sent
        assert stuck(ticket_id) is None
    finally:
        await _stop(stops)


async def test_a_held_kickoff_leaves_a_finished_task_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task finished while its first turn waits for a host never reads Stuck."""
    import asyncio

    from omnigent.factory import ticket_workers
    from omnigent.factory.sub_tasks import STUCK_LABEL

    client = client_for("factory")
    app = client._transport.app
    project_id, workers, _turns, stops = await _activated(client, db_uri)
    tickets_store = SqlAlchemyProjectTicketStore(db_uri)
    turns = _NoHostTurns()
    turns.hostless = False
    app.state.turn_delivery = turns
    monkeypatch.setattr(ticket_workers, "KICKOFF_RETRY_SECONDS", (0.0, 0.0))
    monkeypatch.setattr(ticket_workers, "STRANDED_AFTER_SECONDS", 0)
    try:
        filed = await client.post(
            f"/v1/projects/{project_id}/tickets",
            json={"title": "Plan the offsite"},
            headers=HEADERS,
        )
        assert filed.status_code in (200, 201), filed.text
        ticket_id = filed.json()["id"]
        await _settled(workers)
        done = await client.patch(
            f"/v1/projects/{project_id}/tickets/{ticket_id}",
            json={"stage_id": "done"},
            headers=HEADERS,
        )
        assert done.status_code == 200, done.text
        await _settled(workers)
        lead = next(
            role
            for role in SqlAlchemyProjectIdentityStore(db_uri)
            .list_identities(project_id, limit=50)
            .items
            if role.name == "Lead"
        )
        assert lead.active_session_id is not None

        turns.hostless = True
        project = app.state.factory.project(project_id)
        await workers._deliver(project, lead.active_session_id, "Go", "coordinator", ticket_id)
        for _ in range(50):
            await _settled(workers)
            if not workers._tasks:
                break
            await asyncio.sleep(0)
        ticket = tickets_store.get_ticket(project_id, ticket_id)
        assert ticket is not None
        assert not any(label["key"] == STUCK_LABEL for label in ticket.labels)
    finally:
        await _stop(stops)


async def test_a_task_from_the_tasks_page_starts_its_sessions_on_the_agents_chat_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no chat recording the task, its Lead, back office and workers start on the host
    the person's chat with the agent uses, not on a quieter host they never picked."""
    from omnigent.host.frames import HostHelloFrame
    from tests.server.routes.test_factory_identity_sessions import _online_host

    client = client_for("factory")
    app = client._transport.app
    project_id, workers, _turns, stops = await _activated(client, db_uri)
    factory = app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)
    try:
        own = _online_host(app, monkeypatch)
        # Its folders are git repositories, so each worker gets a worktree.
        _answer_as_repos(app, monkeypatch)
        # Connected later, under its own name, and running nothing: on load alone it wins.
        quiet = uuid.uuid4().hex
        app.state.host_store.upsert_on_connect(quiet, f"{ALICE}-spare", ALICE)
        app.state.host_registry.register(
            quiet,
            type("FakeWS", (), {"send_text": lambda *_: None, "receive_text": lambda *_: ""})(),
            HostHelloFrame(version="0.1.0", frame_protocol_version=1, name=quiet),
            owner=ALICE,
        )
        _agent_in(db_uri, project_id, host_id=own)

        async def filed(title: str, **fields: Any) -> str:
            response = await client.post(
                f"/v1/projects/{project_id}/tickets",
                json={"title": title, **fields},
                headers=HEADERS,
            )
            assert response.status_code in (200, 201), response.text
            return response.json()["id"]

        await filed("Plan the offsite")
        await _settled(workers)
        lead = next(
            role
            for role in SqlAlchemyProjectIdentityStore(db_uri)
            .list_identities(project_id, limit=50)
            .items
            if role.name == "Lead"
        )
        assert lead.active_session_id is not None
        coordinator = conversations.get_conversation(lead.active_session_id)
        assert coordinator is not None and coordinator.host_id == own

        office_task = await filed(
            "Sort the backlog", labels=[{"key": "assignee", "value": BACK_OFFICE_NAME}]
        )
        await _settled(workers)
        back_office = open_ticket_worker(
            factory, factory.project(project_id), office_task, BACK_OFFICE_IDENTITY_UUID
        )
        assert back_office is not None and back_office.host_id == own

        role = await client.post(
            f"/v1/projects/{project_id}/identities",
            json={"name": "Engineer", "instructions": "Change code."},
            headers=HEADERS,
        )
        assert role.status_code in (200, 201), role.text
        work = await filed("Add a flag", labels=[{"key": "assignee", "value": "Engineer"}])
        await _settled(workers)
        engineer = (_assignee(db_uri, project_id, work) or "").removeprefix("identity:")
        worker = open_ticket_worker(factory, factory.project(project_id), work, engineer)
        assert worker is not None and worker.host_id == own
        assert quiet not in {coordinator.host_id, back_office.host_id, worker.host_id}
    finally:
        await _stop(stops)
