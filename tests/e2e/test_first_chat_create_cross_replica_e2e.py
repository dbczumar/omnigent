"""A new chat whose create lands on another replica is made once on resend, and answers.

Two server replicas share one database behind an ingress that routes by slice key, as a
host-sharded deployment does (see ``test_session_message_cross_replica_e2e``). The host
routes by its id, so its tunnel is on replica B. While that routing moves, a new chat's
create and its keyless re-address both reach replica A, which doesn't hold the tunnel.
The web client then resends the create keyed to the host only while each refusal
certifies it wrote nothing (``web/src/lib/identity.ts``), so this pins:
- each refusal is the one the client expects, marked replay-safe;
- neither writes a session;
- the keyed resend makes the chat, whose first message is stored and answered.
Both replicas, the host, its runner and the ``openai-agents`` harness are real processes;
only the model is scripted.
"""

from __future__ import annotations

import json
import os
import secrets
import uuid
from contextlib import ExitStack
from pathlib import Path

import httpx
import pytest

from dev.repro_env.runtime import write_model_config
from omnigent.cli_auth import OMNIGENT_SLICE_KEY_HEADER
from tests._helpers.host import isolated_host
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests.e2e.conftest import (
    configure_mock_llm,
    lookup_agent_id,
    register_inline_agent,
    set_fallback_mock_llm,
)
from tests.e2e.test_session_message_cross_replica_e2e import (
    _REPO,
    _SHARDED_SERVER,
    SliceKeyIngress,
    _assert_reaped,
    _host_answers,
    _runner_online,
    _transcript,
)

pytestmark = [pytest.mark.timeout(240), pytest.mark.min_runner_version("0.25.0")]


def _session_ids(client: httpx.Client) -> set[str]:
    listing = client.get("/v1/sessions", params={"visibility": "all", "limit": 100})
    listing.raise_for_status()
    return {row["id"] for row in listing.json()["data"]}


def test_a_new_chat_create_that_hits_another_replica_is_made_once_on_resend(
    tmp_path: Path, isolated_mock_llm_server_url: str
) -> None:
    mock = isolated_mock_llm_server_url
    config = tmp_path / "config"
    write_model_config(config, mock, "claude-sonnet-4-20250514", "gpt-4o")
    allowed = {"PATH", "LANG", "TMPDIR", "OMNIGENT_HARNESS_TMP_PARENT"}
    base_env = {k: v for k, v in os.environ.items() if k in allowed}
    env = {
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_AUTH_PROVIDER": "header",
        "OMNIGENT_LOCAL_SINGLE_USER": "1",
    }
    server_env = {**env, "OMNIGENT_CONFIG_HOME": str(config)}
    host_id = uuid.uuid4().hex
    keyed = {OMNIGENT_SLICE_KEY_HEADER: host_id}
    run = uuid.uuid4().hex[:12]
    with ExitStack() as resources:
        token = secrets.token_urlsafe(32)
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
                default="a",
                owners={host_id: "b"},
                log=tmp_path / "ingress.jsonl",
            )
        )
        client = resources.enter_context(
            httpx.Client(
                base_url=ingress.url,
                headers={"x-omnigent-background-session-titles": "off"},
                timeout=60,
                trust_env=False,
            )
        )
        root = tmp_path / "host"
        resources.callback(_assert_reaped, root / "home" / ".omnigent")
        host = resources.enter_context(
            isolated_host(
                root,
                ingress.url,
                env={**env, "OMNIGENT_HOST_SLICE_KEY_ENABLED": "1"},
                base_env=base_env,
                config={"runner": {"idle_timeout_s": 0}},
                host_id=host_id,
                name="first-chat-host",
            )
        )
        host.wait_online(client, timeout=60)
        poll_until(lambda: _host_answers(client, host_id, keyed), timeout_s=60)
        agent_id = lookup_agent_id(
            client,
            register_inline_agent(
                client,
                name=f"first-chat-{run}",
                harness="openai-agents",
                model="gpt-4o",
                profile="",
                prompt="Answer briefly.",
                mock_llm_base_url=f"{mock}/v1",
            ),
        )
        set_fallback_mock_llm(mock, key="_policy_llm_", text='{"action":"allow","reason":""}')
        workspace = tmp_path / "ws"
        workspace.mkdir()
        create = {"agent_id": agent_id, "host_id": host_id, "workspace": str(workspace)}
        before = _session_ids(client)

        # The web client's sequence while the host's routing moves (as when its tunnel
        # reconnects): the host's key briefly routes to A, which lacks the tunnel, so
        # the keyed create and its keyless re-address are both refused. Once the key
        # routes to B again, the keyed resend lands.
        ingress.owners[host_id] = "a"
        keyed_miss = client.post("/v1/sessions", json=create, headers=keyed)
        keyless_miss = client.post("/v1/sessions", json=create)
        written_by_refusals = _session_ids(client) - before
        ingress.owners[host_id] = "b"
        resent = client.post("/v1/sessions", json=create, headers=keyed)
        assert resent.status_code in (200, 201), resent.text
        session = resent.json()["id"]
        poll_until(lambda: _runner_online(client, session, keyed), timeout_s=60)

        first, reply = f"FIRST_{run}", f"REPLY_{run}"
        configure_mock_llm(mock, [{"text": reply}], match=first)
        sent = client.post(
            f"/v1/sessions/{session}/events",
            json={
                "type": "message",
                "data": {"role": "user", "content": [{"type": "input_text", "text": first}]},
            },
            headers=keyed,
        )
        assert sent.status_code == 202, sent.text
        poll_until(lambda: reply in _transcript(client, session, keyed), timeout_s=90)
        transcript = _transcript(client, session, keyed)
        creates = [
            hop
            for hop in ingress.hops
            if hop["method"] == "POST" and hop["path"] == "/v1/sessions"
        ]

    refusals = [
        response.json().get("error", {}) if response.status_code == 400 else {}
        for response in (keyed_miss, keyless_miss)
    ]
    assert [(e.get("code"), e.get("slice_key")) for e in refusals] == [
        ("wrong_replica", None),
        ("wrong_replica", host_id),
    ], f"The creates weren't refused as the client expects: {keyed_miss.text} {keyless_miss.text}"
    assert all(e.get("replay_safe") is True for e in refusals), (
        f"A refusal isn't marked replay-safe: {keyed_miss.text} {keyless_miss.text}"
    )
    assert not written_by_refusals, f"The refused creates wrote sessions: {written_by_refusals}"
    assert [hop.get("replica") for hop in creates[-3:]] == ["a", "a", "b"], json.dumps(creates)
    assert transcript.count(first) == 1, "The first message was not stored exactly once"
