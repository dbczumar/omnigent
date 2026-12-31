"""E2E: a task worker's prompt shows on the task row, and is answered there, from any replica.

Two host-sharded server replicas share one database behind a slice-keyed ingress. Alice's
agent is shared with Bob as an Editor; Bob files a task and its worker, which runs as the
agent, stops on a gated Bash call. The worker's permission hook is keyed to its host, so
replica A parks the prompt. Bob's Tasks list and his answer carry no key, so they reach
replica B, which never saw the prompt.

Expected: the row shows the prompt on every read, and Bob's answer from it releases the
parked call with his decision.
"""

from __future__ import annotations

import os
import secrets
import threading
import time
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.cli_auth import OMNIGENT_SLICE_KEY_HEADER
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files
from tests.e2e.test_omni_requester_steps_e2e import AS_ALICE, AS_BOB, _row, _shared_authoring_prs
from tests.e2e.test_session_message_cross_replica_e2e import _SHARDED_SERVER, SliceKeyIngress
from tests.server.routes.test_factory_identity_sessions import (
    AGENT_SPECS,
    ALICE,
    IDENTITY_AGENT_ID,
    _spec,
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session

pytestmark = [pytest.mark.timeout(300)]

_REPO = Path(__file__).resolve().parents[2]
_READS = 10


def _park(url: str, session_id: str, key: str) -> tuple[threading.Thread, dict[str, Any]]:
    """Park the worker's gated Bash call on its host's replica; the thread ends once answered."""
    outcome: dict[str, Any] = {}

    def post() -> None:
        try:
            response = httpx.post(
                f"{url}/v1/sessions/{session_id}/hooks/permission-request",
                json={"tool_name": "Bash", "tool_input": {"command": "git push origin fix"}},
                headers={**AS_ALICE, OMNIGENT_SLICE_KEY_HEADER: key},
                timeout=120.0,
            )
            response.raise_for_status()
            outcome["response"] = response.json()
        except Exception as exc:  # reported by the test once its assertions are done
            outcome["error"] = exc

    thread = threading.Thread(target=post, daemon=True)
    thread.start()
    return thread, outcome


async def _bobs_row(client: httpx.AsyncClient, ticket_id: str) -> dict[str, Any] | None:
    listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_BOB)
    assert listed.status_code == 200, listed.text
    return _row(listed.json()["data"], ticket_id)


def _pending_on(url: str, session_id: str) -> list[dict[str, Any]]:
    response = httpx.get(f"{url}/v1/sessions/{session_id}", headers=AS_ALICE, timeout=30.0)
    response.raise_for_status()
    return list(response.json().get("pending_elicitations") or [])


async def test_the_task_row_shows_and_answers_a_prompt_parked_on_another_replica(
    tmp_path: Path,
) -> None:
    host_key = uuid.uuid4().hex
    allowed = {"PATH", "LANG", "TMPDIR", "OMNIGENT_HARNESS_TMP_PARENT"}
    base_env = {k: v for k, v in os.environ.items() if k in allowed}
    server_env = {
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_AUTH_PROVIDER": "header",
        "OMNIGENT_CONFIG_HOME": str(tmp_path / "config"),
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "stub-not-used",
        "OMNIGENT_BUSY_CACHE_SECONDS": "0",
    }
    token = secrets.token_urlsafe(32)
    with ExitStack() as resources:
        replica_a = resources.enter_context(
            server_runner(
                tmp_path / "a",
                server_cwd=_REPO,
                server_bootstrap=_SHARDED_SERVER,
                server_env=server_env,
                base_env=base_env,
                binding_token=token,
            )
        )
        replica_b = resources.enter_context(
            server_runner(
                tmp_path / "b",
                server_cwd=_REPO,
                server_bootstrap=_SHARDED_SERVER,
                server_env=server_env,
                base_env=base_env,
                binding_token=token,
                database_uri=replica_a.database_uri,
                artifact_location=replica_a.artifact_location,
            )
        )
        ingress = resources.enter_context(
            SliceKeyIngress(
                {"a": replica_a.base_url, "b": replica_b.base_url},
                default="b",
                owners={host_key: "a"},
                log=tmp_path / "ingress.jsonl",
            )
        )
        db_uri = replica_a.database_uri
        # The test's sessions run the role agent, stored as an upload would store it.
        name, executor = AGENT_SPECS[IDENTITY_AGENT_ID]
        location = f"{IDENTITY_AGENT_ID}/bundle"
        LocalArtifactStore(str(replica_a.artifact_location)).put(
            location, bundle_files({"config.yaml": _spec(name, executor)})
        )
        SqlAlchemyAgentStore(db_uri).create(IDENTITY_AGENT_ID, name, location)
        async with httpx.AsyncClient(
            base_url=ingress.url, timeout=60.0, trust_env=False
        ) as client:
            authoring = await _shared_authoring_prs(client, db_uri)
            failed, filed = await _call(
                client,
                _session(db_uri, authoring, BOB),
                "omni_task_record",
                title="Fix the flaky test",
            )
            assert not failed, filed
            ticket_id = filed["id"]
            worker = _session(db_uri, authoring, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
            # The label the server puts on the session it starts for a ticket.
            SqlAlchemyConversationStore(db_uri).set_labels(
                worker, {TICKET_WORKER_LABEL_KEY: ticket_id}
            )
            linked = await client.put(
                f"/v1/projects/{authoring}/tickets/{ticket_id}/sessions/{worker}",
                json={},
                headers=AS_ALICE,
            )
            assert linked.status_code == 200, linked.text

            parked, outcome = _park(ingress.url, worker, host_key)
            try:
                poll_until(lambda: bool(_pending_on(replica_a.base_url, worker)), timeout_s=30)
                assert not _pending_on(replica_b.base_url, worker), "B should not hold it"

                reads = [await _bobs_row(client, ticket_id) for _ in range(_READS)]
                seen = [
                    (row or {}).get("prompted") and (row or {}).get("approval") is not None
                    for row in reads
                ]
                assert all(seen), (
                    "Bob's task row, read on the replica that didn't park the prompt, "
                    f"didn't show it: {[(r or {}).get('prompted') for r in reads]} prompted, "
                    f"{[(r or {}).get('approval') for r in reads]} approval"
                )
                approval = reads[-1]["approval"]
                answered = await client.post(
                    f"/v1/omni-agents/{authoring}/tasks/{ticket_id}/prompt",
                    json={
                        "elicitation_id": approval["elicitation_id"],
                        "action": "accept",
                        "native_delivery_attempt": approval["native_delivery_attempt"],
                    },
                    headers=AS_BOB,
                )
                assert answered.status_code == 200, answered.text
                parked.join(30)
                assert not parked.is_alive(), "the parked call never got Bob's answer"
                assert "error" not in outcome, outcome.get("error")
                decision = outcome["response"]["hookSpecificOutput"]["decision"]["behavior"]
                assert decision == "allow"
            finally:
                if parked.is_alive():
                    for eid in [
                        e["elicitation_id"] for e in _pending_on(replica_a.base_url, worker)
                    ]:
                        httpx.post(
                            f"{replica_a.base_url}/v1/sessions/{worker}/elicitations/{eid}/resolve",
                            json={"action": "decline"},
                            headers=AS_ALICE,
                            timeout=30.0,
                        )
                    parked.join(30)

            deadline = time.monotonic() + 30.0
            while (after := await _bobs_row(client, ticket_id)) and after["approval"]:
                assert time.monotonic() < deadline, "the answered prompt stayed on Bob's row"
                time.sleep(0.25)
