"""One isolated Omnigent stack per test: real server, optional real host, real browser.

Default mode points providers at the repo's mock LLM so pre-merge CI needs no
credentials. Live mode routes a real harness through the key relay, so the key
is never written to the environment, argv, or the run's files.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

from tests._helpers.live_server import local_server_env, terminate_process
from tests._helpers.mock_llm import mock_llm_answers, mock_llm_url
from tests._helpers.server_runner import ServerRunner, server_runner
from tests.e2e.omni_v2._browser import BrowserSession, Viewport, open_browser_session
from tests.e2e.omni_v2._cleanup import CleanupReport, ThrowawayRegistry, new_run_prefix
from tests.e2e.omni_v2._key_relay import (
    KeyRelay,
    ModelKey,
    files_holding_key,
    key_relay,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
MOCK_LLM_SERVER = REPO_ROOT / "tests" / "server" / "integration" / "mock_llm_server.py"
DEFAULT_PERSON_EMAIL = "e2e-owner@example.com"
AUTH_HEADER = "X-Forwarded-Email"
HARNESS_AGENT_NAMES: Mapping[str, str] = {
    "claude": "claude-native-ui",
    "codex": "codex-native-ui",
}
_MOCK_START_TIMEOUT_S = 60.0
_FEATURES = "factory"
# Set by CI or a developer to make the host's harness scan a second temp tree for the key.
HARNESS_TMP_PARENT_ENV = "OMNIGENT_HARNESS_TMP_PARENT"


@dataclass(frozen=True)
class LiveGateway:
    """Real-model settings for live mode; the key is held only by the relay."""

    upstream_url: str
    key: ModelKey
    harness: Literal["claude", "codex"]
    profile: str | None = None
    model: str | None = None


class OmniV2Stack:
    """Context manager: start the stack, yield it, then always clean up and scan for leaks."""

    def __init__(
        self,
        root: Path,
        *,
        gateway: LiveGateway | None = None,
        person_email: str = DEFAULT_PERSON_EMAIL,
        scan_roots: Iterable[Path] = (),
    ) -> None:
        self.root = root
        self.gateway = gateway
        self.person_email = person_email
        self.scan_roots = self._leak_scan_roots(root, scan_roots)
        self.relay: KeyRelay | None = None
        self.runner: ServerRunner | None = None
        self.registry: ThrowawayRegistry | None = None
        self.last_cleanup_report: CleanupReport | None = None
        self._resources = ExitStack()
        self._mock_url: str | None = None

    @property
    def base_url(self) -> str:
        assert self.runner is not None, "stack is not started"
        return self.runner.base_url

    @property
    def host_id(self) -> str:
        assert self.runner is not None and self.runner.host is not None, "no host in this stack"
        return self.runner.host_id

    @property
    def live(self) -> bool:
        return self.gateway is not None

    def __enter__(self) -> OmniV2Stack:
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            server_env: dict[str, str | None] = {"OMNIGENT_FEATURES": _FEATURES}
            if self.gateway is not None:
                self.relay = self._resources.enter_context(
                    key_relay(self.gateway.upstream_url, self.gateway.key)
                )
            else:
                self._mock_url = self._start_mock_llm()
                server_env.update(
                    ANTHROPIC_BASE_URL=self._mock_url,
                    OPENAI_BASE_URL=f"{self._mock_url}/v1",
                )
            self.runner = self._resources.enter_context(
                server_runner(self.root, server_env=server_env)
            )
            if self.gateway is not None and self.relay is not None:
                self.runner.start_host(env=self._host_env(self.relay))
            self.registry = ThrowawayRegistry(
                base_url=self.runner.base_url,
                headers=self.identity_headers(self.person_email),
                run_prefix=new_run_prefix(),
            )
        except BaseException:
            self._resources.close()
            raise
        return self

    def __exit__(self, *exc_info: object) -> None:
        report: CleanupReport | None = None
        try:
            if self.registry is not None:
                report = self.registry.cleanup()
                self.last_cleanup_report = report
        finally:
            self._resources.close()
        leaks = self._scan_for_key()
        if leaks:
            raise AssertionError(f"real model key found in run files: {leaks}")
        if report is not None and not report.ok and exc_info[0] is None:
            raise AssertionError(f"throwaway cleanup left resources behind: {report.failed}")

    @staticmethod
    def _leak_scan_roots(root: Path, extra: Iterable[Path]) -> tuple[Path, ...]:
        roots = [root, *extra]
        harness_tmp = os.environ.get(HARNESS_TMP_PARENT_ENV)
        if harness_tmp:
            roots.append(Path(harness_tmp))
        return tuple(dict.fromkeys(roots))

    def _scan_for_key(self) -> list[Path]:
        if self.relay is None:
            return []
        leaks: list[Path] = []
        for scan_root in self.scan_roots:
            if scan_root.is_dir():
                leaks.extend(files_holding_key(self.relay, scan_root))
        return sorted(dict.fromkeys(leaks))

    def identity_headers(self, email: str) -> dict[str, str]:
        """Headers that sign a request in as *email* through the header-auth proxy."""
        return {AUTH_HEADER: email}

    @contextmanager
    def open_browser(
        self, *, person_email: str | None = None, viewport: Viewport = "desktop"
    ) -> Iterator[BrowserSession]:
        """Open a real browser signed in as *person_email* (default: the stack owner)."""
        email = person_email or self.person_email
        with open_browser_session(
            self.base_url,
            viewport=viewport,
            headers=self.identity_headers(email),
            artifact_dir=self.root / "ui-artifacts",
        ) as session:
            yield session

    def http(self) -> httpx.Client:
        """A client signed in as the stack owner, with ambient proxies ignored."""
        return httpx.Client(
            base_url=self.base_url,
            headers=self.identity_headers(self.person_email),
            trust_env=False,
            timeout=60.0,
        )

    def create_project(self, name_suffix: str) -> str:
        """Create a project named with this run's prefix and track it for cleanup."""
        registry = self._require_registry()
        with self.http() as client:
            response = client.post(
                "/v1/projects", json={"name": f"{registry.run_prefix}-{name_suffix}"}
            )
            response.raise_for_status()
            project_id = str(response.json()["id"])
        registry.track_project(project_id)
        return project_id

    @property
    def prefix(self) -> str:
        """This run's resource-name prefix; teardown sweeps anything carrying it."""
        return self._require_registry().run_prefix

    def create_omni_agent(self, name_suffix: str, *, description: str = "") -> str:
        """Create an Omni Agent named with this run's prefix and track it for cleanup."""
        registry = self._require_registry()
        with self.http() as client:
            response = client.post(
                "/v1/omni-agents",
                json={"name": f"{registry.run_prefix}-{name_suffix}", "description": description},
            )
            response.raise_for_status()
            agent_id = str(response.json()["id"])
        registry.track_omni_agent(agent_id)
        return agent_id

    def create_session(self, agent_name: str, *, title_suffix: str = "session") -> str:
        """Create a session for the named builtin agent and track it for cleanup."""
        registry = self._require_registry()
        with self.http() as client:
            agent_id = _agent_id_by_name(client, agent_name)
            response = client.post(
                "/v1/sessions",
                json={"agent_id": agent_id, "title": f"{registry.run_prefix}-{title_suffix}"},
            )
            response.raise_for_status()
            session_id = str(response.json()["id"])
        registry.track_session(session_id)
        return session_id

    def attach_runner(self, session_id: str, workspace: Path, *, timeout_s: float = 60.0) -> str:
        """Bind the session to a runner on this stack's host and wait until it is online."""
        assert self.runner is not None and self.runner.host is not None
        with self.http() as client:
            launch = client.post(
                f"/v1/hosts/{self.host_id}/runners",
                json={"session_id": session_id, "workspace": str(workspace)},
                timeout=120.0,
            )
            launch.raise_for_status()
            runner_id = str(launch.json()["runner_id"])
            client.patch(
                f"/v1/sessions/{session_id}", json={"runner_id": runner_id}
            ).raise_for_status()
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                status = client.get(f"/v1/runners/{runner_id}/status")
                if status.status_code == 200 and status.json().get("online") is True:
                    return runner_id
                time.sleep(0.5)
        raise AssertionError(f"runner {runner_id} never came online")

    def _require_registry(self) -> ThrowawayRegistry:
        assert self.registry is not None, "stack is not started"
        return self.registry

    def _host_env(self, relay: KeyRelay) -> dict[str, str | None]:
        env: dict[str, str | None] = {
            "ANTHROPIC_BASE_URL": relay.url,
            "ANTHROPIC_API_KEY": relay.placeholder,
            "OPENAI_BASE_URL": f"{relay.url}/v1",
            "OPENAI_API_KEY": relay.placeholder,
        }
        if self.gateway is not None:
            # Session creation has no model field; the host's harness reads OMNIGENT_MODEL.
            if self.gateway.profile:
                env["DATABRICKS_CONFIG_PROFILE"] = self.gateway.profile
            if self.gateway.model:
                env["OMNIGENT_MODEL"] = self.gateway.model
        return env

    def _start_mock_llm(self) -> str:
        log_path = self.root / "mock-llm.log"
        log = self._resources.enter_context(log_path.open("w"))
        proc = subprocess.Popen(
            [sys.executable, str(MOCK_LLM_SERVER), "0"],
            cwd=REPO_ROOT,
            env=local_server_env({}),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        self._resources.callback(terminate_process, proc)
        deadline = time.monotonic() + _MOCK_START_TIMEOUT_S
        while time.monotonic() < deadline:
            assert proc.poll() is None, f"mock LLM exited early; see {log_path}"
            url = mock_llm_url(log_path)
            if url is not None and mock_llm_answers(url):
                return url
            time.sleep(0.2)
        raise AssertionError(f"mock LLM never answered; see {log_path}")


def _agent_id_by_name(client: httpx.Client, name: str) -> str:
    response = client.get("/v1/agents", params={"limit": 1000})
    response.raise_for_status()
    payload: Any = response.json()
    for agent in payload.get("data", []):
        if agent.get("name") == name:
            return str(agent["id"])
    raise AssertionError(f"agent {name!r} is not registered on the server")
