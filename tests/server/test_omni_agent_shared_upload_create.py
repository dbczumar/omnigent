"""An uploaded-bundle chat on a shared agent: an Editor can start one, a Viewer can't.

Native chats (Claude Code and the other terminal harnesses) are created with the
multipart ``POST /v1/sessions`` form, not the JSON one. Runs through the real server
app; Alice owns the agent, Bob is an Editor and Carol a Viewer.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.helpers import build_agent_bundle
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)

pytestmark = pytest.mark.asyncio

BOB = "bob@example.com"
CAROL = "carol@example.com"
DAVE = "dave@example.com"


async def _upload_chat(client: Any, user: str, project_id: str) -> Any:
    return await client.post(
        "/v1/sessions",
        data={"metadata": json.dumps({"project_id": project_id})},
        files={"bundle": ("agent.tar.gz", build_agent_bundle("chat"), "application/gzip")},
        headers={"X-Forwarded-Email": user},
    )


async def test_an_editor_uploads_a_chat_into_a_shared_agent_and_a_viewer_cannot(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    for user, level in ((BOB, "editor"), (CAROL, "viewer")):
        granted = await client.put(
            f"/v1/projects/{agent['project_id']}/factory/shares/{user}",
            headers=HEADERS,
            json={"level": level},
        )
        assert granted.status_code == 200, granted.text
    # The owner's saved launch defaults are hers, not the Editor's.
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get(agent["project_id"], user_id=ALICE)
    assert project is not None
    projects.update(
        project.id, user_id=ALICE, config={**project.config, "workspace": "/alice/private"}
    )

    started = await _upload_chat(client, BOB, agent["project_id"])
    assert started.status_code == 201, started.text
    session = await client.get(
        f"/v1/sessions/{started.json()['session_id']}", headers={"X-Forwarded-Email": BOB}
    )
    assert session.status_code == 200, session.text
    assert session.json()["project_id"] == agent["project_id"]
    stored = SqlAlchemyConversationStore(db_uri).get_conversation(
        started.json()["session_id"], label_keys=()
    )
    assert stored is not None and stored.workspace != "/alice/private"

    for user in (CAROL, DAVE):
        refused = await _upload_chat(client, user, agent["project_id"])
        assert refused.status_code == 404, refused.text
