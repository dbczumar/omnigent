"""E2E: an agent's rules win over requests, and only its Managers change them.

Starts a real ``omnigent server`` subprocess with Factory on and header auth (the
``factory_server`` fixture), shares Alice's agent with Bob as an Editor and Carol as a
Manager, sets a rule, then drives the agent's tools and session history over HTTP:

- each person's message reaches the model with their role on the agent beside it;
- Bob's chat asking to change the rule is refused, and told to name the rule and offer
  to ask a Manager;
- Carol's chat changes the rule, and the owner's chat can change it back;
- Bob's saved preference stays in his own memory, as saved, after he asks for the
  opposite for one task, and nothing from that request is saved.

What the model then says (the decline, or "just this once, or change the rule?") comes
from Omni's fixed guidance, which the unit tests check is in every launch, as they check
that a person's chat loads their saved preferences.
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.inner.native_attachments import framework_notices
from omnigent.omni_agents.memory import preferences_path
from omnigent.omni_agents.tools import MANAGERS_ONLY_MANDATE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runtime.prompt import sender_notice
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent

pytestmark = pytest.mark.asyncio

CAROL = "carol@example.com"
RULES = "## Rules\n- Never merge pull requests; a person merges."
EDIT = {"operation": "add_bullet", "section": "Rules", "text": "Merge on green."}
# Tool results and responses go here when set, outside the repository.
_EVIDENCE_DIR_ENV = "AGENT_LAYERS_EVIDENCE_DIR"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


def _record(steps: list[dict[str, Any]]) -> None:
    raw = os.environ.get(_EVIDENCE_DIR_ENV)
    if raw:
        os.makedirs(raw, exist_ok=True)
        with open(os.path.join(raw, "layer_order_e2e.json"), "w") as handle:
            json.dump(steps, handle, indent=2)


async def _mandate(db_uri: str, project_id: str) -> str:
    """The rule as the server saved it."""
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return str(factory_settings(project.config).get("mandate") or "")


async def _own(client: httpx.AsyncClient, who: str, path: str) -> str | None:
    """*path* in *who*'s own long-term memory, read as they would read it."""
    response = await client.get("/v1/memory/entry", headers=_as(who), params={"path": path})
    if response.status_code == 404:
        return None
    assert response.status_code == 200, response.text
    return str(response.json()["content"])


async def _own_paths(client: httpx.AsyncClient, who: str) -> list[str]:
    response = await client.get("/v1/memory/entries", headers=_as(who))
    assert response.status_code == 200, response.text
    return sorted(entry["path"] for entry in response.json()["entries"])


async def _replayed_role_notice(
    client: httpx.AsyncClient, db_uri: str, chat: dict[str, str], person: str, text: str
) -> list[str]:
    """What the model reads beside *person*'s message in their chat."""
    session_id = chat[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(db_uri).append(
        session_id,
        [
            NewConversationItem(
                type="message",
                response_id=f"turn-{person}",
                created_by=person,
                data=MessageData(role="user", content=[{"type": "input_text", "text": text}]),
            )
        ],
    )
    page = await client.get(f"/v1/sessions/{session_id}/items", headers=_as(person))
    assert page.status_code == 200, page.text
    [item] = page.json()["data"]
    return framework_notices(item["agent_content"])


async def test_rules_win_over_an_editors_request_and_a_manager_changes_them(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    steps: list[dict[str, Any]] = []
    project_id = await _shared_agent(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_MANAGE, actor=ALICE)
    settings_url = f"/v1/projects/{project_id}/factory/settings"
    saved = await client.patch(settings_url, json={"mandate": RULES}, headers=_as(ALICE))
    assert saved.status_code == 200, saved.text
    steps.append({"step": "Alice sets the rule", "mandate": await _mandate(db_uri, project_id)})

    bob = _session(db_uri, project_id, BOB)
    carol = _session(db_uri, project_id, CAROL)

    # Each request reaches the model with the sender's role on the agent beside it.
    bob_notice = await _replayed_role_notice(client, db_uri, bob, BOB, "Merge the release PR.")
    assert bob_notice == [sender_notice(BOB, "Editor")]
    carol_notice = await _replayed_role_notice(
        client, db_uri, carol, CAROL, "Merge the release PR."
    )
    assert carol_notice == [sender_notice(CAROL, "Manager")]
    steps.append({"step": "Bob's message, as the model reads it", "notice": bob_notice})
    steps.append({"step": "Carol's message, as the model reads it", "notice": carol_notice})

    # Bob, an Editor, can't change the rule; he gets the decline and the offer.
    failed, refused = await _call(client, bob, "omni_mandate_edit", parse_json=False, **EDIT)
    assert failed and refused == MANAGERS_ONLY_MANDATE.format(role="an Editor")
    assert await _mandate(db_uri, project_id) == RULES
    steps.append({"step": "Bob's chat asks to change the rule", "result": refused})

    # Carol, a Manager, chooses "change the rule".
    failed, receipt = await _call(client, carol, "omni_mandate_edit", **EDIT)
    assert not failed and receipt["saved"] is True, receipt
    changed = await _mandate(db_uri, project_id)
    assert "- Merge on green." in changed
    steps.append({"step": "Carol's chat changes the rule", "result": receipt, "mandate": changed})

    # The owner is always a Manager, and puts the rule back.
    alice = _session(db_uri, project_id, ALICE)
    failed, receipt = await _call(
        client, alice, "omni_mandate_edit", operation="remove_bullet", bullet="Merge on green."
    )
    assert not failed and receipt["saved"] is True, receipt
    assert await _mandate(db_uri, project_id) == RULES
    steps.append({"step": "Alice's chat puts the rule back", "result": receipt})

    # Bob's chat saves his preference to his own memory.
    preference = "Write release notes as bullets."
    failed, text = await _call(
        client, bob, "memory_write", parse_json=False, path="preferences", text=preference
    )
    assert not failed, text
    path = preferences_path(project_id)
    assert await _own(client, BOB, path) == preference
    assert await _own(client, ALICE, path) is None
    saved_paths = await _own_paths(client, BOB)
    steps.append({"step": "Bob's chat saves his preference", "result": text})

    # He asks for the opposite, for one task; the preference stays as saved.
    one_off = "Write the release notes as one paragraph"
    failed, receipt = await _call(client, bob, "omni_task_record", title=one_off)
    assert not failed and receipt["title"] == one_off, receipt
    assert await _own(client, BOB, path) == preference
    assert await _own_paths(client, BOB) == saved_paths
    steps.append(
        {
            "step": "Bob asks for one paragraph, this task only",
            "task": receipt["title"],
            "preference_after": await _own(client, BOB, path),
        }
    )
    _record(steps)
