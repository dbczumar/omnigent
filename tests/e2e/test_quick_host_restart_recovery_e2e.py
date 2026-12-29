"""E2E: a host restarted at once still resumes the turn its restart cut.

A host that opts into ``recover_interrupted_sessions`` continues a turn its
runner lost when the host went away. A supervisor usually restarts a stopped
host within seconds, so the host says hello again while the dead runner's
liveness stamp is still fresh. That must take the same path as a later return:
the cut turn resumes with the recovery notice instead of staying failed. A turn
the user stopped stays stopped.

The server, host, runner and model client are real; the model endpoint is the
e2e mock, whose first reply is held so the turn is mid-flight when the host is
stopped. The host and every runner it started are stopped together, as a
service manager stops the host's process group, then the host starts again.

Run:
    uv run --no-sync pytest tests/e2e/test_quick_host_restart_recovery_e2e.py -v -s
"""

from __future__ import annotations

import contextlib
import json
import time
import uuid
from pathlib import Path

import httpx
import psutil
import pytest
import yaml

from omnigent.session_recovery import RECOVERY_NOTICE
from tests._helpers.server_runner import ServerRunner, server_runner
from tests._helpers.session import bundle_files, post_session_bundle
from tests.e2e.conftest import (
    configure_mock_llm,
    poll_session_until_terminal,
    release_mock_gate,
    send_user_message_to_session,
    set_fallback_mock_llm,
)

pytestmark = [pytest.mark.posix_only, pytest.mark.min_server_version("0.26.0")]

_REPO = Path(__file__).resolve().parents[2]
_HTTP_TIMEOUT_S = 30.0
# The dead runner's liveness stamp must lapse (90 s) before recovery may relaunch it.
_RESUME_TIMEOUT_S = 240.0


def _restart_host_at_once(stack: ServerRunner, env: dict[str, str]) -> None:
    """Stop the host and its runners together, then start the host again right away."""
    assert stack.host is not None
    host = psutil.Process(stack.host.pid)
    children = host.children(recursive=True)
    stack.host.terminate()
    stack.host.wait(timeout=30)
    for child in children:
        with contextlib.suppress(psutil.NoSuchProcess):
            child.kill()
    psutil.wait_procs(children, timeout=10)
    stack.host = None
    stack.start_host(env=env, cwd=_REPO)


def _wait_for_held_reply(mock_url: str, timeout: float = 60) -> None:
    """Wait until the turn's model call is held by the mock, so the turn is mid-flight."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pending = httpx.get(f"{mock_url}/gate/pending", timeout=2.0, trust_env=False)
        pending.raise_for_status()
        if pending.json().get("pending"):
            return
        time.sleep(0.2)
    raise AssertionError(f"the turn's model call was not held within {timeout}s")


def _resumed(mock_url: str, model: str) -> bool:
    """Whether the agent's model was asked to continue with the recovery notice."""
    response = httpx.get(
        f"{mock_url}/mock/requests", params={"key": model}, timeout=5.0, trust_env=False
    )
    response.raise_for_status()
    return any(RECOVERY_NOTICE in json.dumps(body) for body in response.json()["requests"])


@pytest.mark.timeout(600)
@pytest.mark.parametrize("stopped", [False, True], ids=["cut", "stopped"])
def test_quick_host_restart_resumes_the_cut_turn(
    tmp_path: Path, isolated_mock_llm_server_url: str, stopped: bool
) -> None:
    mock_url = isolated_mock_llm_server_url
    set_fallback_mock_llm(mock_url, key="default", text="Done.")
    set_fallback_mock_llm(mock_url, key="_policy_llm_", text='{"action":"allow","reason":""}')
    model = f"mock-quick-restart-{uuid.uuid4().hex[:6]}"
    # The first reply is held until the host is gone; the resumed turn gets the next one.
    configure_mock_llm(
        mock_url,
        [{"text": "Warmed up."}, {"text": "Too late.", "block": True}, {"text": "Resumed."}],
        key=model,
    )
    config_home = tmp_path / "host-config"
    config_home.mkdir()
    (config_home / "config.yaml").write_text(
        yaml.safe_dump({"host": {"recover_interrupted_sessions": True}})
    )
    host_env = {"OMNIGENT_CONFIG_HOME": str(config_home)}
    with server_runner(tmp_path / "stack", server_cwd=_REPO) as stack:
        stack.start_host(env=host_env, cwd=_REPO)
        spec = {
            "name": f"quick-restart-{uuid.uuid4().hex[:8]}",
            "prompt": "Answer the user.",
            "executor": {
                "harness": "openai-agents",
                "model": model,
                "auth": {"type": "api_key", "api_key": "mock-key", "base_url": f"{mock_url}/v1"},
            },
            "skills_filter": "none",
        }
        with httpx.Client(
            base_url=stack.base_url, timeout=_HTTP_TIMEOUT_S, trust_env=False
        ) as client:
            created = post_session_bundle(
                client.post,
                "/v1/sessions",
                bundle_files({"agent.yaml": yaml.safe_dump(spec).encode()}),
                metadata={"host_id": stack.host_id, "workspace": str(stack.workspace)},
            )
            created.raise_for_status()
            session_id = created.json()["session_id"]
            # An earlier finished turn, as a session in use has.
            warm_up = send_user_message_to_session(client, session_id=session_id, content="Hi.")
            poll_session_until_terminal(
                client, session_id=session_id, response_id=warm_up, timeout=120
            )
            send_user_message_to_session(client, session_id=session_id, content="Write an essay.")
            _wait_for_held_reply(mock_url)
            if stopped:
                client.post(
                    f"/v1/sessions/{session_id}/events", json={"type": "interrupt"}
                ).raise_for_status()
                deadline = time.monotonic() + 60
                while client.get(f"/v1/sessions/{session_id}").json().get("status") == "running":
                    assert time.monotonic() < deadline, "Stop never settled the turn"
                    time.sleep(0.5)
            _restart_host_at_once(stack, host_env)
            release_mock_gate(mock_url)
            deadline = time.monotonic() + _RESUME_TIMEOUT_S
            resumed = False
            while time.monotonic() < deadline and not resumed:
                resumed = _resumed(mock_url, model)
                time.sleep(2.0)
            snapshot = client.get(f"/v1/sessions/{session_id}").json()

    summary = {
        "status": snapshot.get("status"),
        "last_task_error": snapshot.get("last_task_error"),
    }
    if stopped:
        assert not resumed, f"a stopped turn was resumed after a quick host restart: {summary}"
    else:
        assert resumed, f"the cut turn never resumed after a quick host restart: {summary}"
