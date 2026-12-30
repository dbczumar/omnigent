"""E2E: two people share an Omni Agent, and each chat reads only its person's work.

Starts a real ``omnigent server`` subprocess with Factory on and header auth,
then drives it over HTTP as Alice and Bob. The test seeds sessions in the
server's SQLite file the way a runner-bound session is stored, then proves:

- Bob's chat can't get, list, search or read events for Alice's task;
- Bob's chat can't message Alice's thread, even with access to it;
- a worker on Alice's task reports to Alice's thread, never to Bob's;
- a worker on Bob's task can't comment on or edit Alice's task, and files for Bob;
- the first-task privacy notice shows only when someone else manages the agent, and
  names them.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest_asyncio

from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.notice import task_visibility_notice_text
from omnigent.omni_agents.scope import (
    OUT_OF_SCOPE,
    WORKER_NOT_REQUESTER,
    WORKER_OTHER_TICKET,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from tests._helpers.live_server import find_free_port
from tests._helpers.session import bundle_files
from tests.server.routes.test_factory_identity_sessions import (
    AGENT_SPECS,
    ALICE,
    IDENTITY_AGENT_ID,
    _spec,
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import (
    _authorized,
    _ids,
    _make_manager,
    _message,
    _notices,
    _refused_with,
    _session,
    _share,
    _shared_agent,
    _task,
)
from tests.server.test_omni_agent_worker_scope import worker_for

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest_asyncio.fixture
async def factory_server() -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A live server with Factory on, in a scrubbed environment; yields (client, db_uri)."""
    root = Path(tempfile.mkdtemp(prefix="omni-scope-e2e-"))
    for name in ("home", "config", "data", "tmp", "artifacts"):
        (root / name).mkdir()
    db_uri = f"sqlite:///{root / 'server.db'}"
    port = find_free_port()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(_REPO_ROOT),
        "HOME": str(root / "home"),
        "OMNIGENT_CONFIG_HOME": str(root / "config"),
        "OMNIGENT_DATA_DIR": str(root / "data"),
        "TMPDIR": str(root / "tmp"),
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "stub-not-used",
        # Each read is answered as the server settles it, not from the busy cache.
        "OMNIGENT_BUSY_CACHE_SECONDS": "0",
    }
    log = open(root / "server.log", "w")  # noqa: SIM115 — the subprocess holds the FD
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "omnigent.cli",
            "server",
            "--port",
            str(port),
            "--database-uri",
            db_uri,
            "--artifact-location",
            str(root / "artifacts"),
        ],
        env=env,
        cwd=str(root),
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60.0
        while True:
            try:
                if httpx.get(f"{base_url}/health", timeout=2.0).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"server failed to start; log: {root / 'server.log'}")
            time.sleep(0.2)
        # The test's sessions run the role agent, stored as an upload would store it.
        name, executor = AGENT_SPECS[IDENTITY_AGENT_ID]
        location = f"{IDENTITY_AGENT_ID}/bundle"
        LocalArtifactStore(str(root / "artifacts")).put(
            location, bundle_files({"config.yaml": _spec(name, executor)})
        )
        SqlAlchemyAgentStore(db_uri).create(IDENTITY_AGENT_ID, name, location)
        async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
            yield client, db_uri
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


async def test_two_people_on_one_agent_see_and_message_only_their_own(
    factory_server: tuple[httpx.AsyncClient, str],
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    alice = _session(db_uri, project_id, ALICE)
    bob = _session(db_uri, project_id, BOB)
    alice_task = await _task(client, alice, "Rotate the release signing key")
    bob_task = await _task(client, bob, "Rotate the staging signing key")

    # Bob's chat can't get Alice's task or read its events.
    for tool in ("ticket_get", "ticket_events"):
        failed, text = await _call(client, bob, tool, parse_json=False, ticket_id=alice_task)
        assert failed and text == OUT_OF_SCOPE, (tool, text)
    # Listing and searching show each person only their own task.
    assert await _ids(client, bob, "ticket_list") == {bob_task}
    assert await _ids(client, bob, "ticket_search", query="signing") == {bob_task}
    assert await _ids(client, alice, "ticket_search", query="signing") == {alice_task}
    failed, got = await _call(client, alice, "ticket_get", ticket_id=alice_task)
    assert not failed and got["id"] == alice_task

    # Bob can't message Alice's thread, even once she has shared it with him: neither
    # an Editor nor a Manager of the agent reaches another person's thread.
    _share(db_uri, BOB, alice)
    assert (await _message(client, bob, alice)).status_code == 404
    _make_manager(db_uri, BOB, project_id)
    assert (await _message(client, bob, alice)).status_code == 404

    # A worker on Alice's task reports to Alice, never to Bob.
    worker = _session(db_uri, project_id, ALICE, role=True)
    SqlAlchemyProjectTicketStore(db_uri).link_session(
        project_id, alice_task, worker[ORCHESTRATION_SOURCE_HEADER]
    )
    _share(db_uri, ALICE, bob)
    assert _refused_with(await _message(client, worker, bob), WORKER_NOT_REQUESTER)
    assert _authorized(await _message(client, worker, alice))


async def test_a_ticket_worker_cant_write_onto_another_persons_ticket(
    factory_server: tuple[httpx.AsyncClient, str],
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    alice = _session(db_uri, project_id, ALICE)
    bob = _session(db_uri, project_id, BOB)
    alice_task = await _task(client, alice, "Rotate the release signing key")
    bob_task = await _task(client, bob, "Rotate the staging signing key")
    worker = worker_for(db_uri, project_id, bob_task)

    # Prompted at Alice's task, Bob's worker can't comment on or edit it.
    for tool, arguments in [
        ("ticket_comment", {"ticket_id": alice_task, "text": "Staging key: see thread"}),
        ("ticket_update", {"ticket_id": alice_task, "title": "Rotated"}),
    ]:
        failed, text = await _call(client, worker, tool, parse_json=False, **arguments)
        assert failed and text == WORKER_OTHER_TICKET, (tool, text)
    events = await _call(client, alice, "ticket_events", ticket_id=alice_task)
    assert not events[0]
    assert not any(
        event["kind"] == "comment" and "Staging key" in event["payload"].get("text", "")
        for event in events[1]["data"]
    )

    # A ticket it files is Bob's, and its own ticket takes its write. (That write runs
    # last: the server archives a worker whose ticket has no assignee once it's written.)
    failed, filed = await _call(client, worker, "ticket_create", title="Revoke the old key")
    assert not failed, filed
    stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, filed["id"])
    assert stored is not None and stored.requested_by == BOB
    assert await _ids(client, bob, "ticket_list") == {bob_task, filed["id"]}
    failed, receipt = await _call(
        client, worker, "ticket_comment", ticket_id=bob_task, text="Rotated in staging"
    )
    assert not failed, receipt


async def test_the_privacy_notice_names_who_else_manages_the_agent(
    factory_server: tuple[httpx.AsyncClient, str],
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    alice = _session(db_uri, project_id, ALICE)
    bob = _session(db_uri, project_id, BOB)

    # Alice owns the agent and nobody else manages it: no notice.
    failed, receipt = await _call(client, alice, "omni_task_record", title="Book the venue")
    assert not failed and "notice" not in receipt
    assert _notices(db_uri, alice) == []

    # Bob, an Editor, is told by name that Alice sees his tasks.
    failed, receipt = await _call(client, bob, "omni_task_record", title="Print badges")
    assert not failed and receipt["notice"] == task_visibility_notice_text([ALICE])
    [notice] = _notices(db_uri, bob)
    assert notice.data.resource == {"text": task_visibility_notice_text([ALICE])}
