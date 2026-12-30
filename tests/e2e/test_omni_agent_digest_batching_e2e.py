"""E2E: an Omni Agent's coordinator gets routine ticket moves as one digest turn.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives it
over HTTP. No runner or host runs: the coordinator's session is seeded with a host id, so the
server saves each turn it sends there as a pending input, which the test reads back from the
conversation store. An agent moves four tickets into an end stage, with plain comments, inside
one ten-minute digest window. The test proves:

- a final update and a question that ``@``-mentions the coordinator reach it at once;
- before the window ends, the coordinator has no turn for the four moves (a turn per move
  is what the coordinator got before the fix);
- at the window's end it gets exactly one digest turn that covers all the moves.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

from omnigent.entities.conversation import ConversationItem
from omnigent.factory.assignees import ASSIGNEE_LABEL
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests._helpers.live_server import find_free_port
from tests._helpers.session import bundle_files
from tests.server.routes.test_factory_identity_sessions import (
    AGENT_SPECS,
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    _spec,
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

_REPO_ROOT = Path(__file__).resolve().parents[2]

# The digest window the server batches routine events into (BACKGROUND_DIGEST_SECONDS).
_WINDOW_S = 600
# The moves start in the first part of a window, so the window's end and the early checks both fit.
_EARLY_S = 240
_DIGEST_HEADING = "Ticket activity for you as the project's router"
# A stage move's line in a turn: "stage: <from> → <to>" (or "stage: <to>" with no prior stage).
_STAGE_LINE = "stage: "
_CANCEL_TITLES = ("Digest alpha", "Digest bravo", "Digest charlie", "Digest delta")
_DONE_TITLE = "Digest echo"
_ASK_TITLE = "Digest foxtrot"
_WORKER_ROLE = "Builder"
_FINAL_MARK = "Digest final update marker"
_FINAL_TEXT = (
    f"{_FINAL_MARK}. The cancelled work is settled: the revised plan replaces the old tasks, "
    "so nothing more is needed from the person on this board. The caveat is that the revised "
    "plan still needs a review next week before anything ships. The evidence is the revised "
    "plan document linked from the project."
)
_QUESTION_MARK = "Digest question marker"


@pytest_asyncio.fixture
async def factory_server() -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A live server with Factory and its digest writes on, in a scrubbed environment."""
    root = Path(tempfile.mkdtemp(prefix="omni-digest-e2e-"))
    for name in ("home", "config", "data", "tmp", "artifacts"):
        (root / name).mkdir()
    db_uri = f"sqlite:///{root / 'server.db'}"
    port = find_free_port()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONPATH": str(_REPO_ROOT),
        "HOME": str(root / "home"),
        "OMNIGENT_CONFIG_HOME": str(root / "config"),
        "OMNIGENT_DATA_DIR": str(root / "data"),
        "TMPDIR": str(root / "tmp"),
        "OMNIGENT_FEATURES": "factory,memory,factory_digest_writes",
        "OPENAI_API_KEY": "stub-not-used",
    }
    log = open(root / "server.log", "w")  # noqa: SIM115 - the subprocess holds the FD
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
        # The sessions run the role agent, stored as an upload would store it.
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


def _seed_lead(db_uri: str, project_id: str) -> str:
    """Make the board's Lead active in a session with a host, so its turns are saved here.

    Without a host the server drops a turn for the Lead rather than saving it, and without
    a runner nothing drains the saved turns, so they stay pending for the test to read.
    """
    conversations = SqlAlchemyConversationStore(db_uri)
    lead = conversations.create_conversation(
        title="Lead", agent_id=IDENTITY_AGENT_ID, project_id=project_id
    )
    # The owner's session: a session outside its owner's sessions gets no project turns.
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    permissions.grant(ALICE, lead.id, LEVEL_OWNER)
    conversations.set_labels(lead.id, {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID})
    conversations.set_host_id(lead.id, uuid.uuid4().hex, workspace="/work/lead")
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        project_id, LEAD_IDENTITY_UUID, lead.id
    ), "the Lead identity is missing"
    return lead.id


def _pending(db_uri: str, lead: str) -> list[ConversationItem]:
    return SqlAlchemyConversationStore(db_uri).list_pending_inputs(lead)


def _text(item: ConversationItem) -> str:
    content = getattr(item.data, "content", None) or []
    return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))


def _has(items: list[ConversationItem], marker: str) -> bool:
    return any(marker in _text(item) for item in items)


async def _until(
    read: Callable[[], Any], done: Callable[[Any], bool], *, timeout: float, what: str
) -> Any:
    deadline = asyncio.get_running_loop().time() + timeout
    value = read()
    while not done(value):
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(1.0)
        value = read()
    return value


async def _align_to_window_start() -> None:
    """Wait, if need be, until the window is young, so the moves all land in one window."""
    now = time.time()
    start = int(now) // _WINDOW_S * _WINDOW_S
    if now - start > _EARLY_S:
        await asyncio.sleep(start + _WINDOW_S + 1 - now)


@pytest.mark.timeout(1500)
async def test_routine_moves_reach_the_coordinator_as_one_digest_turn(
    factory_server: tuple[httpx.AsyncClient, str],
) -> None:
    client, db_uri = factory_server
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    lead = _seed_lead(db_uri, project_id)
    agent = _session(db_uri, project_id, ALICE, role=True)

    tickets: dict[str, str] = {}
    # The tickets belong to a worker role with no session, as the incident's did. Were the
    # Lead the assignee, each comment would wake it at once, which is not what is under test.
    SqlAlchemyProjectIdentityStore(db_uri).create_identity(
        project_id,
        actor_user_id=ALICE,
        name=_WORKER_ROLE,
        agent_id=IDENTITY_AGENT_ID,
        session_overrides={"workspace": "/work/builder"},
    )
    for title in (*_CANCEL_TITLES, _DONE_TITLE, _ASK_TITLE):
        failed, filed = await _call(
            client,
            agent,
            "ticket_create",
            title=title,
            labels=[{"key": ASSIGNEE_LABEL, "value": _WORKER_ROLE}],
        )
        assert not failed, filed
        tickets[title] = str(filed["id"])
    cancelled = [tickets[title] for title in _CANCEL_TITLES]
    # A new ticket wakes the coordinator at once, so its turns show the observation works.
    await _until(
        lambda: all(
            any(ticket_id in _text(item) for item in _pending(db_uri, lead))
            for ticket_id in tickets.values()
        ),
        bool,
        timeout=60,
        what="the coordinator's turns for the new tickets",
    )
    # Turns already queued before the moves do not count as the moves' turns.
    queued = {item.id for item in _pending(db_uri, lead)}

    def fresh() -> list[ConversationItem]:
        return [item for item in _pending(db_uri, lead) if item.id not in queued]

    await _align_to_window_start()
    window_end = (int(time.time()) // _WINDOW_S + 1) * _WINDOW_S
    for ticket_id in cancelled:
        failed, comment = await _call(
            client,
            agent,
            "ticket_comment",
            ticket_id=ticket_id,
            text="Superseded by the new plan; dropping it.",
        )
        assert not failed, comment
        failed, moved = await _call(
            client, agent, "ticket_update", ticket_id=ticket_id, stage_id="canceled"
        )
        assert not failed, moved
    # A final update on a ticket in an end stage is urgent; the move before it is routine.
    failed, moved = await _call(
        client, agent, "ticket_update", ticket_id=tickets[_DONE_TITLE], stage_id="done"
    )
    assert not failed, moved
    failed, final = await _call(
        client,
        agent,
        "ticket_comment",
        ticket_id=tickets[_DONE_TITLE],
        text=_FINAL_TEXT,
        final=True,
    )
    assert not failed, final
    failed, question = await _call(
        client,
        agent,
        "ticket_comment",
        ticket_id=tickets[_ASK_TITLE],
        text=f"@Lead {_QUESTION_MARK}, should the cancelled work wait?",
    )
    assert not failed, question
    moved_at = time.time()
    assert moved_at < window_end - 60, "the moves ran too close to the window's end"

    # The final update and the question reach the coordinator at once.
    await _until(
        lambda: _has(fresh(), _FINAL_MARK) and _has(fresh(), _QUESTION_MARK),
        bool,
        timeout=120,
        what="the coordinator's turns for the final update and the question",
    )

    # Before the window ends, no turn for the four moves has reached the coordinator.
    await asyncio.sleep(max(0.0, moved_at + 30 - time.time()))
    assert time.time() < window_end, "the window ended before the early check"
    # Only stage moves are checked here: the tickets' setup writes also reach the coordinator.
    early = [
        item
        for item in fresh()
        if _STAGE_LINE in _text(item) and any(ticket_id in _text(item) for ticket_id in cancelled)
    ]
    assert not early, (
        f"{len(early)} turn(s) for the moves reached the coordinator before the window ended: "
        + " | ".join(_text(item).splitlines()[0] for item in early)
    )

    # At the window's end, the digest arrives once, covering every move.
    def digests() -> list[ConversationItem]:
        return [
            item
            for item in fresh()
            if _DIGEST_HEADING in _text(item) and _STAGE_LINE in _text(item)
        ]

    await _until(
        digests,
        bool,
        timeout=(window_end - time.time()) + 180,
        what="the digest turn at the end of the window",
    )
    await asyncio.sleep(20)  # custom-lint: disable=sleep-then-assert -- no second digest
    found = digests()
    assert len(found) == 1, f"expected one digest turn with the moves, got {len(found)}"
    text = _text(found[0])
    missing = [
        ticket_id for ticket_id in (*cancelled, tickets[_DONE_TITLE]) if ticket_id not in text
    ]
    assert not missing, f"the digest left out {missing}: {text}"
