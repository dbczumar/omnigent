"""A person's chat message that lands on another replica is delivered once on resend.

Two server replicas share one database behind an ingress that routes by slice key, as a
host-sharded deployment does (see ``test_session_message_cross_replica_e2e``). The
session's host routes by its id, so its tunnel is on replica B. The person interrupts a
turn and sends right away, but the send reaches replica A, which doesn't hold the tunnel.
The web client answers such a refusal by resending with the host's key
(``web/src/lib/identity.ts``). This test pins the server side that the resend relies on:
- the refusal names the host's key;
- it writes nothing;
- the keyed resend is delivered and answered, exactly once.
The resend carries its own stable id, so dedup can't hide a copy the refusal wrote.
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
from tests.e2e.conftest import configure_mock_llm, set_fallback_mock_llm
from tests.e2e.test_session_message_cross_replica_e2e import (
    _REPO,
    _SHARDED_SERVER,
    SliceKeyIngress,
    _assert_reaped,
    _create_session,
    _host_answers,
    _runner_online,
    _transcript,
)

pytestmark = [pytest.mark.timeout(240), pytest.mark.min_runner_version("0.25.0")]


def _message(text: str, stable_id: str) -> dict[str, object]:
    return {
        "type": "message",
        "data": {
            "role": "user",
            "content": [{"type": "input_text", "text": text}],
            "stable_id": stable_id,
        },
    }


def test_a_send_after_interrupt_that_hits_another_replica_is_delivered_once_on_resend(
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
                name="person-host",
            )
        )
        host.wait_online(client, timeout=60)
        poll_until(lambda: _host_answers(client, host_id, keyed), timeout_s=60)
        session = _create_session(client, "Chat", host_id, tmp_path / "ws", mock, keyed)
        poll_until(lambda: _runner_online(client, session, keyed), timeout_s=60)
        set_fallback_mock_llm(mock, key="_policy_llm_", text='{"action":"allow","reason":""}')

        first, carry_on, reply = f"FIRST_{run}", f"CARRY_ON_{run}", f"REPLY_{run}"
        configure_mock_llm(mock, [{"text": "started", "delay": 30}], match=first)
        configure_mock_llm(mock, [{"text": reply}], match=carry_on)
        events = f"/v1/sessions/{session}/events"
        started = client.post(events, json=_message(first, f"s1-{run}"), headers=keyed)
        assert started.status_code == 202, started.text
        stopped = client.post(events, json={"type": "interrupt", "data": {}}, headers=keyed)
        assert stopped.status_code == 202, stopped.text

        # Sent right after the Interrupt, without the host's key: replica A refuses it.
        missed = client.post(events, json=_message(carry_on, f"s2-{run}"))
        transcript_after_refusal = _transcript(client, session, keyed)
        resent = client.post(events, json=_message(carry_on, f"s3-{run}"), headers=keyed)
        poll_until(lambda: reply in _transcript(client, session, keyed), timeout_s=90)
        transcript = _transcript(client, session, keyed)
        sends = [hop for hop in ingress.hops if hop["method"] == "POST" and hop["path"] == events]

    error = missed.json().get("error", {}) if missed.status_code == 400 else {}
    assert (missed.status_code, error.get("code"), error.get("slice_key")) == (
        400,
        "wrong_replica",
        host_id,
    ), f"The keyless send was not refused naming the host: {missed.text}"
    assert carry_on not in transcript_after_refusal, "The refused send was written anyway"
    assert resent.status_code == 202, resent.text
    assert [hop.get("replica") for hop in sends[-2:]] == ["a", "b"], json.dumps(sends)
    assert transcript.count(carry_on) == 1, "The resent message was delivered more than once"
