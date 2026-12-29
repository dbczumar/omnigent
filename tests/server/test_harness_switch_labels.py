"""The harness-switch divider names harnesses, never a custom bundle's id."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import omnigent.runtime
from omnigent.entities import Agent
from omnigent.server.routes.sessions.routes_harness_switch import _agent_harness_display_name


def _agent(name: str) -> Agent:
    return Agent(id=f"ag_{name}", created_at=0, name=name, bundle_location=f"ag_{name}/x")


def _spec_cache(harness_kind: str | None) -> SimpleNamespace:
    # Stands in for the agent cache, which would need a real uploaded bundle;
    # only the spec's harness matters here.
    def load(*_args: object, **_kwargs: object) -> SimpleNamespace:
        if harness_kind is None:
            raise FileNotFoundError("bundle gone")
        return SimpleNamespace(
            spec=SimpleNamespace(executor=SimpleNamespace(harness_kind=harness_kind))
        )

    return SimpleNamespace(load=load)


@pytest.mark.parametrize(
    ("harness_kind", "expected"),
    [
        ("claude_sdk", "Claude SDK"),
        ("codex", "Codex"),
        ("claude-native", "Claude Code"),
        ("codex-native", "Codex"),
        # Aliases resolve before the lookup.
        ("claude", "Claude SDK"),
        ("native-pi", "Pi"),
    ],
)
def test_a_custom_bundle_is_named_by_its_harness(
    monkeypatch: pytest.MonkeyPatch, harness_kind: str, expected: str
) -> None:
    monkeypatch.setattr(omnigent.runtime, "get_agent_cache", lambda: _spec_cache(harness_kind))
    assert _agent_harness_display_name(_agent("omni_thread")) == expected


def test_a_built_in_harness_keeps_its_product_name(monkeypatch: pytest.MonkeyPatch) -> None:
    # Built-ins are named without reading a bundle.
    monkeypatch.setattr(omnigent.runtime, "get_agent_cache", lambda: _spec_cache(None))
    assert _agent_harness_display_name(_agent("claude-native-ui")) == "Claude Code"
    assert _agent_harness_display_name(_agent("codex-native-ui")) == "Codex"


def test_an_unknown_or_unreadable_harness_falls_back_to_the_agent_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(omnigent.runtime, "get_agent_cache", lambda: _spec_cache("mystery"))
    assert _agent_harness_display_name(_agent("omni_thread")) == "omni_thread"
    monkeypatch.setattr(omnigent.runtime, "get_agent_cache", lambda: _spec_cache(None))
    assert _agent_harness_display_name(_agent("omni_thread")) == "omni_thread"
    assert _agent_harness_display_name(None) is None
