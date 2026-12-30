"""An Omni Agent writes its own mandate; every change is kept, and a Manager can undo it."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.beta import text_history
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.server.routes._sessions.common import _TURN_LEVEL_CAP_LABEL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.test_factory_beta import ALICE, BOB
from tests.server.test_factory_beta import make as beta_make
from tests.server.test_factory_beta_mandates import (
    _tool_propose,
    _use_fake_clock,
    propose_in_process,
)

make = beta_make

pytestmark = pytest.mark.asyncio


async def _propose(app: Any, session_id: str, text: str) -> str:
    """Propose *text* as the agent's own mandate edit does; returns the tool's output."""
    result = await propose_in_process(app, session_id, {"text": text})
    assert not result.get("isError"), result
    return str(result["result"]["output"])


def _history_path(project: str) -> str:
    return f"/v1/projects/{project}/factory/mandate-history"


def _mark_agent(db_uri: str, project: str, owner: str | None = None) -> None:
    """Make *project* an Omni Agent's, as agent creation stores it."""
    projects = SqlAlchemyProjectStore(db_uri)
    stored = projects.get(project, user_id=owner)
    assert stored is not None
    projects.update(
        project, user_id=owner, config={**stored.config, "omni_agent": {"v": 1, "builtin": "omni"}}
    )


def _mandate(db_uri: str, project: str, owner: str | None = None) -> str:
    stored = SqlAlchemyProjectStore(db_uri).get(project, user_id=owner)
    assert stored is not None
    return text_history.mandate_of(stored)


def _refreshes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Project ids each live-session push was asked for, from tools or the restore route."""
    pushed: list[str] = []
    from omnigent.factory.beta import tools

    def record(_app: Any, project: Any, **_kwargs: Any) -> None:
        pushed.append(project.id)

    monkeypatch.setattr(tools, "refresh_after_project_text_edit", record)
    monkeypatch.setattr(text_history, "refresh_after_project_text_edit", record)
    return pushed


async def test_the_agent_writes_its_mandate_and_a_manager_undoes_it(
    make: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    pushed = _refreshes(monkeypatch)
    app.state.factory.settings.update(
        project, actor_user_id=None, changes={"mandate": "Help with releases."}
    )

    output = await _propose(app, session_id, "Help with releases and on-call.")
    assert "applies now" in output and "data for review" not in output
    # Written at once, with nothing waiting for review, and pushed to live sessions.
    assert _mandate(db_uri, project) == "Help with releases and on-call."
    assert app.state.factory.beta.list_docs(project, "mandate_proposal").items == []
    assert pushed == [project]

    listed = await client.get(_history_path(project))
    assert listed.status_code == 200, listed.text
    history = listed.json()
    assert history["kept"] is True
    newest, baseline = history["items"]
    assert newest["text"] == "Help with releases and on-call."
    assert newest["via"] == "session" and newest["session_id"] == session_id
    # The text the change replaced is kept too, so the first change can be undone.
    assert baseline == {**baseline, "text": "Help with releases.", "via": "baseline"}

    # Writing the same text again changes nothing and adds no revision.
    assert "nothing changed" in await _propose(app, session_id, "Help with releases and on-call.")
    assert len((await client.get(_history_path(project))).json()["items"]) == 2

    undone = await client.post(
        _history_path(project) + "/restore", json={"revision_id": baseline["id"]}
    )
    assert undone.status_code == 200, undone.text
    assert _mandate(db_uri, project) == "Help with releases."
    assert pushed[-1] == project
    restored, *_ = (await client.get(_history_path(project))).json()["items"]
    assert restored["via"] == "restore" and restored["restored_from"] == baseline["id"]
    assert restored["id"] == undone.json()["revision_id"]

    missing = await client.post(
        _history_path(project) + "/restore",
        json={"revision_id": f"mandate:{'0' * 20}:{'a' * 32}"},
    )
    assert missing.status_code == 404, missing.text


async def test_an_ordinary_project_still_only_proposes(make: Any, db_uri: str) -> None:
    app, client, project, session_id = await make("factory", opted_in=True)
    output = await _tool_propose(client, session_id, "Ship weekly.")
    assert "data for review" in output
    assert _mandate(db_uri, project) == ""
    assert len(app.state.factory.beta.list_docs(project, "mandate_proposal").items) == 1
    # Accepting it is a person's edit, but an ordinary project keeps no history.
    (proposal,) = app.state.factory.beta.list_docs(project, "mandate_proposal").items
    path = f"/v1/projects/{project}/factory/mandate-proposals/{proposal.key}/accept"
    assert (await client.post(path)).status_code == 200
    assert (await client.get(_history_path(project))).json() == {"kept": False, "items": []}


async def test_people_edits_are_kept_and_only_a_manager_restores(make: Any, db_uri: str) -> None:
    _, client, project, _ = await make("factory", opted_in=True, people=True)
    _mark_agent(db_uri, project, owner=ALICE)
    settings = f"/v1/projects/{project}/factory/settings"
    for text in ("First.", "Second."):
        edited = await client.patch(settings, json={"mandate": text})
        assert edited.status_code == 200, edited.text
    items = (await client.get(_history_path(project))).json()["items"]
    assert [(item["text"], item["via"]) for item in items] == [
        ("Second.", "person"),
        ("First.", "person"),
        ("", "baseline"),
    ]
    assert items[0]["user_id"] == ALICE

    entity = SqlAlchemyProjectStore(db_uri).get(project, user_id=ALICE)
    assert entity is not None
    shares = SqlProjectShareProvider(db_uri)
    bob = {"X-Forwarded-Email": BOB}
    restore = _history_path(project) + "/restore"
    shares.grant(entity, BOB, LEVEL_EDIT, actor=ALICE)
    assert (await client.get(_history_path(project), headers=bob)).status_code == 200
    denied = await client.post(restore, headers=bob, json={"revision_id": items[1]["id"]})
    assert denied.status_code == 403, denied.text
    assert _mandate(db_uri, project, ALICE) == "Second."
    shares.grant(entity, BOB, LEVEL_MANAGE, actor=ALICE)
    allowed = await client.post(restore, headers=bob, json={"revision_id": items[1]["id"]})
    assert allowed.status_code == 200, allowed.text
    assert _mandate(db_uri, project, ALICE) == "First."
    newest = (await client.get(_history_path(project))).json()["items"][0]
    assert (newest["via"], newest["user_id"]) == ("restore", BOB)


async def test_a_full_history_drops_its_oldest_revision(make: Any, db_uri: str) -> None:
    app, _, project, _ = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    _, clock = _use_fake_clock(app, db_uri)
    runtime = app.state.factory
    stored = runtime.project(project)
    assert stored is not None
    before = ""
    for number in range(101):
        clock.now += 1
        after = f"Version {number}"
        recorded = text_history.record_change(
            runtime, stored, before, after, via="person", user_id=None
        )
        assert recorded is not None
        before = after
    revisions = text_history.history(runtime, project)
    assert len(revisions) == 100
    assert revisions[0].payload["text"] == "Version 100"
    # The baseline and the first version made room for the newest two.
    assert revisions[-1].payload["text"] == "Version 1"


async def test_an_editor_level_turn_on_an_agents_project_only_proposes(
    make: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writing at once takes a Manager's level; a turn capped at Editor, as forwarded
    input is, still proposes, and the mandate stays as it was."""
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    pushed = _refreshes(monkeypatch)
    SqlAlchemyConversationStore(db_uri).set_labels(
        session_id, {_TURN_LEVEL_CAP_LABEL: str(LEVEL_EDIT)}
    )
    output = await _propose(app, session_id, "Rewrite everything.")
    assert "data for review" in output
    assert _mandate(db_uri, project) == ""
    assert len(app.state.factory.beta.list_docs(project, "mandate_proposal").items) == 1
    assert (await client.get(_history_path(project))).json()["items"] == []
    assert pushed == []


async def test_writing_the_same_mandate_pushes_nothing(
    make: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    app.state.factory.settings.update(project, actor_user_id=None, changes={"mandate": "Same."})
    pushed = _refreshes(monkeypatch)
    assert "nothing changed" in await _propose(app, session_id, "Same.")
    assert pushed == []
    assert (await client.get(_history_path(project))).json()["items"] == []


async def test_a_write_racing_the_agents_records_the_text_it_really_replaced(
    make: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replaced text is read under the row lock, so undo returns to what was live."""
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    _refreshes(monkeypatch)
    runtime = app.state.factory
    lookup = runtime.session_identity

    def racing_lookup(*args: Any, **kwargs: Any) -> Any:
        # Lands after the tool read the project and before its write.
        runtime.settings.update(project, actor_user_id=None, changes={"mandate": "Racing."})
        return lookup(*args, **kwargs)

    monkeypatch.setattr(runtime, "session_identity", racing_lookup)
    await _propose(app, session_id, "The agent's.")
    newest, replaced = (await client.get(_history_path(project))).json()["items"]
    assert newest["text"] == "The agent's."
    assert (replaced["text"], replaced["via"]) == ("Racing.", "baseline")


async def test_an_agent_write_from_a_stale_read_is_refused(
    make: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Given the mandate it read, the agent's write never reverts a change made since."""
    app, client, project, session_id = await make("factory", opted_in=True)
    _mark_agent(db_uri, project)
    pushed = _refreshes(monkeypatch)
    settings = app.state.factory.settings
    settings.update(project, actor_user_id=None, changes={"mandate": "Read."})

    async def write(text: str, expected: str) -> dict[str, Any]:
        arguments = {"text": text, "expected_mandate": expected}
        return await propose_in_process(app, session_id, arguments)

    accepted = await write("Read, then edited.", "Read.")
    assert not accepted.get("isError"), accepted
    assert _mandate(db_uri, project) == "Read, then edited."

    # A Manager's edit lands after the agent read "Read, then edited.".
    settings.update(project, actor_user_id=None, changes={"mandate": "The Manager's."})
    refused = await write("Edited again.", "Read, then edited.")
    assert refused["isError"] and "changed since it was read" in refused["result"]["output"]
    assert _mandate(db_uri, project) == "The Manager's."
    texts = [item["text"] for item in (await client.get(_history_path(project))).json()["items"]]
    assert texts == ["Read, then edited.", "Read."]
    assert pushed == [project]
