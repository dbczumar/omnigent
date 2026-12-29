"""An Omni Agent adds and changes its own roles; each change is kept, a Manager can undo
it, and the agent's long-lived sessions get its edits from their next turn."""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent.factory.beta import kinds, text_history
from omnigent.factory.identity_store import retired_identities
from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.tools import FactoryTools
from omnigent.runtime.project_instructions_notice import CAP_PROJECT_INSTRUCTION_REFRESH
from omnigent.server.session_instructions import register_session_instructions_provider
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_project_text_refresh import (
    _attach_runner,
    _initialize,
    _live_session,
    _pushed,
    _settle,
)
from tests.server.test_factory_beta import make as beta_make
from tests.server.test_factory_beta_mandates import _rpc
from tests.server.test_factory_beta_text_history import _mark_agent

make = beta_make

pytestmark = pytest.mark.asyncio


def _history_path(project: str) -> str:
    return f"/v1/projects/{project}/factory/role-history"


async def _tool(app: Any, db_uri: str, session_id: str, tool: str, **arguments: Any) -> Any:
    """Call a Factory board tool as *session_id*, the agent's own session."""
    session = SqlAlchemyConversationStore(db_uri).get_conversation(session_id)
    assert session is not None
    request = SimpleNamespace(app=app, state=SimpleNamespace())
    result = await FactoryTools(app.state.factory).call(
        session, tool, arguments, None, request=request
    )
    assert not result.get("isError"), result
    return json.loads(result["result"]["output"])


async def _history(client: httpx.AsyncClient, project: str) -> dict[str, Any]:
    listed = await client.get(_history_path(project))
    assert listed.status_code == 200, listed.text
    return listed.json()


def _retired(db_uri: str, project: str, role_id: str) -> bool:
    stored = SqlAlchemyProjectStore(db_uri).get(project, user_id=None)
    assert stored is not None
    return role_id in retired_identities(factory_settings(stored.config))


async def test_the_agent_adds_and_changes_a_role_and_a_manager_undoes_both(
    make: Any, db_uri: str
) -> None:
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    app.state.factory.identities.get_lead(project, actor_user_id=None)

    # The agent's own session adds and edits the role, with no one approving it.
    role = await _tool(
        app, db_uri, session_id, "identity_create", name="Writer", instructions="Write notes."
    )
    await _tool(
        app,
        db_uri,
        session_id,
        "identity_update",
        identity_id=role["id"],
        name="Scribe",
        instructions="Write the changelog.",
    )

    history = await _history(client, project)
    assert history["kept"] is True
    edited, added, before = history["items"]
    assert (edited["name"], edited["text"], edited["present"]) == (
        "Scribe",
        "Write the changelog.",
        True,
    )
    assert (added["name"], added["text"], added["present"]) == ("Writer", "Write notes.", True)
    for change in (edited, added):
        assert change["via"] == "session" and change["session_id"] == session_id
        assert change["identity_id"] == role["id"] and change["at"] > 0
    # What the role was before the agent added it: nothing, so undoing the add retires it.
    assert (before["via"], before["present"]) == ("baseline", False)

    # A Manager puts back the instructions the agent first wrote.
    undone = await client.post(
        _history_path(project) + "/restore", json={"revision_id": added["id"]}
    )
    assert undone.status_code == 200, undone.text
    stored = app.state.factory.identities.get_identity(project, role["id"])
    assert (stored.name, stored.instructions) == ("Writer", "Write notes.")

    # Then undoes the add itself.
    undone = await client.post(
        _history_path(project) + "/restore", json={"revision_id": before["id"]}
    )
    assert undone.status_code == 200, undone.text
    assert _retired(db_uri, project, role["id"])
    newest = (await _history(client, project))["items"][0]
    assert (newest["via"], newest["present"], newest["restored_from"]) == (
        "restore",
        False,
        before["id"],
    )

    # Undoing the undo brings the role back as it was.
    undone = await client.post(
        _history_path(project) + "/restore", json={"revision_id": edited["id"]}
    )
    assert undone.status_code == 200, undone.text
    assert not _retired(db_uri, project, role["id"])
    stored = app.state.factory.identities.get_identity(project, role["id"])
    assert (stored.name, stored.instructions) == ("Scribe", "Write the changelog.")


async def test_an_ordinary_projects_roles_keep_no_history(make: Any, db_uri: str) -> None:
    app, client, project, session_id = await make("factory", opted_in=True)
    app.state.factory.identities.get_lead(project, actor_user_id=None)
    await _tool(app, db_uri, session_id, "identity_create", name="Writer", instructions="Notes.")
    assert await _history(client, project) == {"kept": False, "items": []}


async def test_a_revision_of_another_subject_is_not_a_role_to_restore(
    make: Any, db_uri: str
) -> None:
    app, client, project, _ = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    text_history.record_change(
        app.state.factory,
        SqlAlchemyProjectStore(db_uri).get(project, user_id=None),
        "",
        "Rules.",
        via="person",
        user_id=None,
    )
    mandate_revision = text_history.history(app.state.factory, project)[0].key
    refused = await client.post(
        _history_path(project) + "/restore", json={"revision_id": mandate_revision}
    )
    assert refused.status_code == 404, refused.text


async def test_a_running_coordinator_and_front_lead_get_the_agents_edits(
    make: Any, db_uri: str
) -> None:
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    lead = app.state.factory.identities.get_lead(project, actor_user_id=None)
    unregister = register_session_instructions_provider(
        FactoryInstructionsProvider(app.state.factory)
    )
    try:
        requests: list[httpx.Request] = []
        _attach_runner(app, requests, capabilities=[CAP_PROJECT_INSTRUCTION_REFRESH])
        # Long-lived sessions already running: the agent's coordinator and a front lead.
        coordinator = _live_session(db_uri, project, identity_id=lead.id)
        front_lead = _live_session(db_uri, project)
        for running in (coordinator, front_lead):
            await _initialize(app, db_uri, running)
        requests.clear()

        params = {"name": "mandate_propose", "arguments": {"text": "Ship on Fridays."}}
        result = (await _rpc(client, session_id, "tools/call", params)).json()["result"]
        assert not result.get("isError"), result
        await _settle()
    finally:
        unregister()
    pushed = dict(_pushed(requests))
    assert set(pushed) == {coordinator, front_lead}
    assert all("Ship on Fridays." in text for text in pushed.values())


async def test_a_full_history_keeps_the_new_roles_undo(
    make: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    app.state.factory.identities.get_lead(project, actor_user_id=None)
    stored = SqlAlchemyProjectStore(db_uri).get(project, user_id=None)
    # A small cap, so filling it stays under the write rate limit.
    spec = kinds.DOC_KINDS[text_history.KIND]
    monkeypatch.setitem(kinds.DOC_KINDS, text_history.KIND, dataclasses.replace(spec, cap=6))
    # The mandate's changes fill the history the roles share.
    for index in range(5):
        text_history.record_change(
            app.state.factory, stored, f"v{index}", f"v{index + 1}", via="person", user_id=None
        )
    oldest = text_history.history(app.state.factory, project)[-1].key

    role = await _tool(
        app, db_uri, session_id, "identity_create", name="Writer", instructions="Notes."
    )
    added, before = (await _history(client, project))["items"]
    assert added["identity_id"] == before["identity_id"] == role["id"]
    assert (before["via"], before["present"]) == ("baseline", False)
    # Room for the role's two came from the oldest two of the mandate's six.
    keys = {doc.key for doc in text_history.history(app.state.factory, project)}
    assert oldest not in keys and len(keys) == 4


async def test_a_refused_restore_leaves_the_role_retired(make: Any, db_uri: str) -> None:
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    app.state.factory.identities.get_lead(project, actor_user_id=None)
    role = await _tool(
        app, db_uri, session_id, "identity_create", name="Writer", instructions="Notes."
    )
    added = (await _history(client, project))["items"][0]
    await _tool(app, db_uri, session_id, "identity_update", identity_id=role["id"], name="Scribe")
    retired = await client.post(
        f"/v1/projects/{project}/identities/{role['id']}/retire", json={"reason": "Done."}
    )
    assert retired.status_code == 200, retired.text
    await _tool(app, db_uri, session_id, "identity_create", name="Writer", instructions="New.")

    # Another role took the name since, so putting the old version back is refused...
    refused = await client.post(
        _history_path(project) + "/restore", json={"revision_id": added["id"]}
    )
    assert refused.status_code >= 400, refused.text
    # ...and the role stays as it was: retired, under its later name.
    assert _retired(db_uri, project, role["id"])
    assert app.state.factory.identities.get_identity(project, role["id"]).name == "Scribe"


def test_the_lead_has_no_role_history() -> None:
    from omnigent.factory.identity_store import LEAD_IDENTITY_UUID

    assert text_history.role_subject(LEAD_IDENTITY_UUID) is None
    assert text_history.role_subject("a" * 32) == "persona-" + "a" * 32
