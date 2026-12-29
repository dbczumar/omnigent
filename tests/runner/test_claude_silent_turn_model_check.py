"""The runner's check of a silent Claude turn's model against the gateway's served list."""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable

import pytest

from omnigent.harnesses.claude_native.forwarder import ServedClaudeModels, UnservedModel
from omnigent.runner.native.orchestration import _silent_turn_model_check

pytestmark = pytest.mark.asyncio


@dataclasses.dataclass(frozen=True)
class _Served:
    """A synthetic provider config: just the fields that say what it serves."""

    env: dict[str, str]
    model: str | None
    routable_models: tuple[str, ...]
    catalog_stale: bool = False
    catalog_complete: bool = True


_GATEWAY_URL = "https://example.com/ai-gateway/anthropic"
_LAUNCH = _Served(
    env={
        "ANTHROPIC_BASE_URL": _GATEWAY_URL,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "databricks-claude-opus-5-6",
    },
    model="databricks-claude-opus-5-6",
    routable_models=(
        "databricks-claude-opus-5-6",
        "databricks-claude-opus-5-5",
        "databricks-claude-sonnet-5",
    ),
)
# The same workspace once the gateway stops serving Opus 5.6 to this login.
_DROPPED = _Served(
    env={
        "ANTHROPIC_BASE_URL": _GATEWAY_URL,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "databricks-claude-opus-5-5",
    },
    model="databricks-claude-opus-5-5",
    routable_models=("databricks-claude-sonnet-5", "databricks-claude-opus-5-5"),
)

_Fresh = ServedClaudeModels | None | Exception


def _rediscovering(
    *configs: _Fresh,
) -> tuple[Callable[[], Awaitable[ServedClaudeModels | None]], list[int]]:
    answers = list(configs)
    calls: list[int] = []

    async def rediscover() -> ServedClaudeModels | None:
        calls.append(1)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return rediscover, calls


@pytest.mark.parametrize(
    "observed",
    [
        pytest.param("databricks-claude-opus-5-6", id="transcript-id"),
        pytest.param("claude-opus-5-6[1m]", id="unprefixed-long-context"),
        # Before Claude Code reports a model, the launch model (an alias here) is checked.
        pytest.param(None, id="launch-alias"),
    ],
)
async def test_a_model_the_gateway_dropped_since_launch_is_named_with_a_served_one(
    observed: str | None,
) -> None:
    rediscover, calls = _rediscovering(_DROPPED)
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover)
    assert check is not None

    assert await check(observed) == UnservedModel(
        "Opus 5.6", "Opus 5.5", "databricks-claude-opus-5-6"
    )
    assert calls == [1]


@pytest.mark.parametrize(
    "fresh",
    [
        pytest.param(_LAUNCH, id="still-served"),
        pytest.param(None, id="no-provider"),
        pytest.param(RuntimeError("discovery down"), id="failed"),
        pytest.param(dataclasses.replace(_DROPPED, catalog_stale=True), id="stale-cache"),
        pytest.param(dataclasses.replace(_DROPPED, routable_models=()), id="not-enumerated"),
        # One listing failed, so a model only it named looks missing.
        pytest.param(dataclasses.replace(_DROPPED, catalog_complete=False), id="partial"),
        pytest.param(
            dataclasses.replace(_DROPPED, env={"ANTHROPIC_BASE_URL": "https://other.example.com"}),
            id="other-endpoint",
        ),
    ],
)
async def test_a_turn_is_left_alone_unless_the_gateway_clearly_dropped_its_model(
    fresh: _Fresh,
) -> None:
    rediscover, _ = _rediscovering(fresh)
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover)
    assert check is not None

    assert await check("databricks-claude-opus-5-6") is None


async def test_a_model_the_launch_never_listed_is_not_rediscovered() -> None:
    rediscover, calls = _rediscovering(_DROPPED)
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover)
    assert check is not None

    assert await check("some-other-gateway-model") is None
    assert calls == []


async def test_no_check_without_a_served_list_at_launch() -> None:
    rediscover, _ = _rediscovering()
    assert _silent_turn_model_check(None, "opus", rediscover) is None
    unlisted = dataclasses.replace(_LAUNCH, routable_models=())
    assert _silent_turn_model_check(unlisted, "opus", rediscover) is None
