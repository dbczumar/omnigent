"""Every agent response reports the caller's own access, whoever wrote it.

Runs through the real server app with the sharing setup: Alice owns the agent, Bob
is an Editor, Carol a Viewer, Erin a Manager and Dave a stranger.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sharing import BOB, CAROL, DAVE, ERIN, _as, _shared_agent

pytestmark = pytest.mark.asyncio


async def test_a_managers_delete_and_restore_answer_with_their_access(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    path = f"/v1/omni-agents/{agent['id']}"

    deleted = await client.delete(path, headers=_as(ERIN))
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted_at"] is not None
    assert deleted.json()["access"] == "manager"

    restored = await client.post(f"{path}/restore", headers=_as(ERIN))
    assert restored.status_code == 200, restored.text
    assert restored.json()["deleted_at"] is None
    assert restored.json()["access"] == "manager"

    # The owner's own delete still answers as the owner's.
    owners = await client.delete(path, headers=HEADERS)
    assert owners.status_code == 200, owners.text
    assert owners.json()["access"] == "owner"


async def test_only_the_owner_and_managers_delete_and_a_stranger_is_not_told_it_exists(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    path = f"/v1/omni-agents/{agent['id']}"

    for user in (BOB, CAROL):
        assert (await client.delete(path, headers=_as(user))).status_code == 403
    assert (await client.delete(path, headers=_as(DAVE))).status_code == 404
    assert (await client.get(path, headers=_as(DAVE))).status_code == 404
    assert (await client.get(path, headers=HEADERS)).json()["deleted_at"] is None
