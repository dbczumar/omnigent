"""A task's worker starts on an owned host that reports the worker's harness ready."""

from types import SimpleNamespace

import pytest

import omnigent.stores.host_store as host_store_module
from omnigent.factory import ticket_workers
from omnigent.harness_plugins import CODEX_NATIVE_CODING_AGENT


def _host(host_id: str, harnesses: dict | None, name: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        host_id=host_id,
        name=name or host_id,
        sandbox_provider=None,
        configured_harnesses=harnesses,
    )


class _Hosts:
    def __init__(self, hosts: list[SimpleNamespace]) -> None:
        self._hosts = hosts

    def list_hosts(self, user_id: str) -> list[SimpleNamespace]:
        return list(self._hosts)

    def get_host(self, host_id: str) -> SimpleNamespace | None:
        return next((host for host in self._hosts if host.host_id == host_id), None)

    def is_online(self, host_id: str) -> bool:
        return self.get_host(host_id) is not None


def _app(hosts: list[SimpleNamespace]) -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(host_store=_Hosts(hosts)))


def _factory() -> SimpleNamespace:
    return SimpleNamespace(
        identities=SimpleNamespace(
            list_identities=lambda project_id, limit=None: SimpleNamespace(items=[])
        )
    )


def _project() -> SimpleNamespace:
    return SimpleNamespace(
        id="project-1",
        user_id="owner-1",
        name="Agent",
        config={"omni_agent": {"worker_harness": CODEX_NATIVE_CODING_AGENT.harness}},
    )


@pytest.fixture
def every_host_live(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_store_module, "host_is_live", lambda host, *args, **kwargs: True)


def test_a_task_skips_a_host_whose_harness_needs_auth(every_host_live: None) -> None:
    """The first live host reports Codex needs auth, so the task goes to the host that's ready."""
    hosts = [
        _host("stale", {"codex-native": "needs-auth", "claude-native": True}),
        _host("ready", {"codex-native": True, "claude-native": True}),
    ]

    placement = ticket_workers._task_placement(
        _app(hosts), _factory(), _project(), None, CODEX_NATIVE_CODING_AGENT.harness
    )

    assert placement is not None
    assert placement[0] == "ready"


def test_with_no_harness_known_the_first_live_host_still_takes_the_task(
    every_host_live: None,
) -> None:
    hosts = [_host("first", {"codex-native": "needs-auth"}), _host("second", None)]

    placement = ticket_workers._task_placement(_app(hosts), _factory(), _project(), None)

    assert placement is not None
    assert placement[0] == "first"


def test_no_owned_host_that_can_run_the_harness_leaves_the_task_unplaced(
    every_host_live: None,
) -> None:
    hosts = [
        _host("stale", {"codex-native": False}),
        _host("auth", {"codex-native": "needs-auth"}),
    ]

    placement = ticket_workers._task_placement(
        _app(hosts), _factory(), _project(), None, CODEX_NATIVE_CODING_AGENT.harness
    )

    assert placement is None


def test_a_host_counts_for_a_harness_only_when_it_reports_it_ready() -> None:
    harness = CODEX_NATIVE_CODING_AGENT.harness
    assert ticket_workers._host_runs_harness(_host("h", {"codex-native": True}), harness)
    assert not ticket_workers._host_runs_harness(
        _host("h", {"codex-native": "needs-auth"}), harness
    )
    assert not ticket_workers._host_runs_harness(_host("h", {"codex-native": False}), harness)
    assert not ticket_workers._host_runs_harness(_host("h", {"claude-native": True}), harness)
    assert ticket_workers._host_runs_harness(_host("h", None), harness)
    assert ticket_workers._host_runs_harness(_host("h", None), None)


def test_no_usable_host_reason_names_the_harness_only_when_no_host_can_run_it(
    every_host_live: None,
) -> None:
    project = _project()
    stale_only = _app([_host("stale", {"codex-native": "needs-auth"})])
    reason = ticket_workers._no_usable_host_reason(
        stale_only, project, CODEX_NATIVE_CODING_AGENT.harness
    )
    assert reason is not None
    assert "Codex" in reason
    assert "restart the task" in reason

    one_ready = _app(
        [_host("stale", {"codex-native": "needs-auth"}), _host("ready", {"codex-native": True})]
    )
    assert (
        ticket_workers._no_usable_host_reason(
            one_ready, project, CODEX_NATIVE_CODING_AGENT.harness
        )
        is None
    )
    assert ticket_workers._no_usable_host_reason(stale_only, project, None) is None
