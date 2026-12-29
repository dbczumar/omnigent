"""Each created agent's own folder: its name, where its threads run, and older agents'."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from omnigent.omni_agents.folders import agent_folder, chat_folder, is_agent_folder
from omnigent.omni_agents.tools import _thread_workspace
from omnigent.server.omni_agents import OMNI_AGENT_CONFIG_KEY
from omnigent.server.routes._session_create_validation import _with_agent_folder
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

ALICE = "alice@example.com"


@pytest.mark.parametrize(
    ("name", "agent_id", "folder"),
    [
        ("On-call triage", "1A2B3C4D5E6F", "~/omni-agents/on-call-triage-1a2b3c4d"),
        ("  Café ☕ notes!! ", "abcdef1234", "~/omni-agents/caf-notes-abcdef12"),
        ("☕☕", "abcdef1234", "~/omni-agents/abcdef12"),
        ("x" * 200, "abcdef1234", f"~/omni-agents/{'x' * 40}-abcdef12"),
    ],
)
def test_an_agents_folder_is_named_for_it(name: str, agent_id: str, folder: str) -> None:
    assert agent_folder(name, agent_id) == folder
    assert is_agent_folder(folder)


@pytest.mark.parametrize(
    "workspace",
    ["/home/me/omni-agents/a", "~/omni-agents/../etc", "~/omni-agents/a/b", "~/other/a", None],
)
def test_only_an_agent_folder_is_made_on_the_host(workspace: object) -> None:
    assert not is_agent_folder(workspace)


def test_a_started_thread_runs_in_the_agents_own_folder() -> None:
    folder = "~/omni-agents/notes-1a2b3c4d"
    # Next to the calling agent's folder on the same host, as that host's absolute path.
    assert (
        _thread_workspace(
            folder, "/home/me/omni-agents/triage-99999999", placed=False, same_host=True
        )
        == "/home/me/omni-agents/notes-1a2b3c4d"
    )
    # Where it can't be resolved, the thread is placed as before, never home-relative.
    assert (
        _thread_workspace(folder, "/home/me/repo", placed=False, same_host=True) == "/home/me/repo"
    )
    assert (
        _thread_workspace(folder, "/home/me/omni-agents/triage-9", placed=True, same_host=False)
        is None
    )
    # Without a folder of its own, a thread is placed as before.
    assert (
        _thread_workspace(None, "/home/me/repo", placed=False, same_host=True) == "/home/me/repo"
    )
    assert _thread_workspace("/srv/x", "/home/me/repo", placed=True, same_host=False) == "/srv/x"


def test_an_agent_made_before_folders_gets_one_on_its_next_chat(db_uri: str) -> None:
    store = SqlAlchemyProjectStore(db_uri)
    older = store.create(
        "1a2b3c4d000000000000000000000000", "Triage", ALICE, {OMNI_AGENT_CONFIG_KEY: {}}
    )
    placed = store.create(
        "2a2b3c4d000000000000000000000000",
        "Placed",
        ALICE,
        {OMNI_AGENT_CONFIG_KEY: {}, "workspace": "/srv/p"},
    )
    omni = store.create(
        "3a2b3c4d000000000000000000000000",
        "Omni",
        ALICE,
        {OMNI_AGENT_CONFIG_KEY: {"builtin": "omni"}},
    )
    plain = store.create("4a2b3c4d000000000000000000000000", "Plain", ALICE, {})

    given = _with_agent_folder(store, older, ALICE)
    assert given.config["workspace"] == "~/omni-agents/triage-1a2b3c4d"
    assert store.get(older.id, user_id=ALICE).config["workspace"] == given.config["workspace"]
    for project in (placed, omni, plain):
        assert _with_agent_folder(store, project, ALICE).config == project.config


@pytest.mark.asyncio
async def test_a_sandbox_chat_on_an_agent_doesnt_take_its_host_folder(db_uri: str) -> None:
    from omnigent.server.routes._session_create_validation import (
        resolve_project_session_create,
    )
    from omnigent.server.schemas import ProjectSessionCreateRequest

    store = SqlAlchemyProjectStore(db_uri)
    agent = store.create(
        "6a7b7cb7ac30abf4debfaa578d052ec6",
        "Triage",
        "alice@example.com",
        {"omni_agent": {}, "workspace": "~/omni-agents/triage-6a7b7cb7"},
    )
    resolved = await resolve_project_session_create(
        body=ProjectSessionCreateRequest(
            project_id=agent.id, agent_id="187b7cb7ac30abf4debfaa578d052ec6", host_type="managed"
        ),
        user_id="alice@example.com",
        project_store=store,
    )
    assert resolved.body.workspace is None


@pytest.mark.parametrize(
    ("config", "folder"),
    [
        # A created agent keeps the folder it saved.
        (
            {OMNI_AGENT_CONFIG_KEY: {}, "workspace": "~/omni-agents/reader-0a0a0a0a"},
            "~/omni-agents/reader-0a0a0a0a",
        ),
        # Omni, and an agent that saved a folder of the person's, get one named for them.
        ({OMNI_AGENT_CONFIG_KEY: {"builtin": "omni"}}, "~/omni-agents/omni-1a2b3c4d"),
        ({OMNI_AGENT_CONFIG_KEY: {}, "workspace": "/home/alice"}, "~/omni-agents/omni-1a2b3c4d"),
        # Other projects aren't agents and keep their chats' folders.
        ({"workspace": "/home/alice"}, None),
        (None, None),
    ],
)
def test_the_folder_an_agents_chats_run_in(config: dict | None, folder: str | None) -> None:
    project = SimpleNamespace(id="1A2B3C4D99", name="Omni", config=config)
    assert chat_folder(project) == folder
