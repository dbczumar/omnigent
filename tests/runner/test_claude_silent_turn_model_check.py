"""The runner's check of a silent Claude turn's model: still listed, and still answering."""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable

import pytest

from omnigent.harnesses.claude_native.forwarder import (
    ClaudeModelAnswer,
    ServedClaudeModels,
    UnservedModel,
)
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


def _answering(
    *refused: str, unknown: tuple[str, ...] = ()
) -> tuple[Callable[[str], Awaitable[ClaudeModelAnswer]], list[str]]:
    """
    A probe where every model answers, except *refused* (not served) and *unknown*
    (rate limited, overloaded or timed out); records what it asked.
    """
    asked: list[str] = []

    async def answers(model: str) -> ClaudeModelAnswer:
        asked.append(model)
        if model in refused:
            return "unserved"
        return "unknown" if model in unknown else "answered"

    return answers, asked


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
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover, _answering()[0])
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
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover, _answering()[0])
    assert check is not None

    assert await check("databricks-claude-opus-5-6") is None


async def test_a_model_the_launch_never_listed_is_not_rediscovered_or_asked() -> None:
    rediscover, calls = _rediscovering(_DROPPED)
    answers, asked = _answering()
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover, answers)
    assert check is not None

    assert await check("some-other-gateway-model") is None
    assert calls == []
    assert asked == []


@pytest.mark.parametrize(
    "observed",
    [
        pytest.param("databricks-claude-opus-5-6", id="transcript-id"),
        pytest.param(None, id="launch-alias"),
    ],
)
async def test_a_listed_model_that_doesnt_answer_is_named_with_one_that_does(
    observed: str | None,
) -> None:
    # Still listed, but the gateway refuses it (an exhausted budget, say).
    rediscover, _ = _rediscovering(_LAUNCH)
    answers, asked = _answering("databricks-claude-opus-5-6")
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover, answers)
    assert check is not None

    assert await check(observed) == UnservedModel(
        "Opus 5.6", "Opus 5.5", "databricks-claude-opus-5-6"
    )
    # The listed spelling, and the same family's other model as the alternative.
    assert sorted(asked) == ["databricks-claude-opus-5-5", "databricks-claude-opus-5-6"]


@pytest.mark.parametrize(
    "refused",
    [
        pytest.param((), id="model-answers"),
        # Nothing answers: the provider or the network is down, not this one model.
        pytest.param(
            ("databricks-claude-opus-5-6", "databricks-claude-opus-5-5"), id="nothing-answers"
        ),
    ],
)
async def test_a_turn_is_left_alone_unless_only_its_model_fails_to_answer(
    refused: tuple[str, ...],
) -> None:
    rediscover, _ = _rediscovering(_LAUNCH)
    answers, asked = _answering(*refused)
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover, answers)
    assert check is not None

    assert await check("databricks-claude-opus-5-6") is None
    assert len(asked) == 2


async def test_a_launch_with_no_other_model_is_not_asked() -> None:
    only = dataclasses.replace(_LAUNCH, routable_models=("databricks-claude-opus-5-6",))
    rediscover, _ = _rediscovering(only)
    answers, asked = _answering("databricks-claude-opus-5-6")
    check = _silent_turn_model_check(only, "opus", rediscover, answers)
    assert check is not None

    assert await check("databricks-claude-opus-5-6") is None
    assert asked == []


_UNLISTED_LAUNCHES = [
    # Claude's own login, or a route Claude Code's managed settings own.
    pytest.param(None, id="no-provider-config"),
    pytest.param(dataclasses.replace(_LAUNCH, routable_models=()), id="no-served-list"),
]


@pytest.mark.parametrize("launch", _UNLISTED_LAUNCHES)
async def test_without_a_served_list_a_model_that_doesnt_answer_is_named_with_one_that_does(
    launch: ServedClaudeModels | None,
) -> None:
    # Nothing to rediscover, so only the answer probe can tell, against another family.
    rediscover, calls = _rediscovering()
    answers, asked = _answering("claude-opus-5-6")
    check = _silent_turn_model_check(launch, "opus", rediscover, answers)
    assert check is not None

    assert await check("claude-opus-5-6") == UnservedModel("Opus 5.6", "Sonnet", "claude-opus-5-6")
    assert sorted(asked) == ["claude-opus-5-6", "sonnet"]
    assert calls == []


@pytest.mark.parametrize("launch", _UNLISTED_LAUNCHES)
@pytest.mark.parametrize(
    "refused",
    [
        # A long turn on a model that still answers keeps going.
        pytest.param((), id="model-answers"),
        pytest.param(("claude-sonnet-5-6", "opus"), id="nothing-answers"),
    ],
)
async def test_without_a_served_list_a_turn_is_left_alone_unless_only_its_model_fails(
    launch: ServedClaudeModels | None, refused: tuple[str, ...]
) -> None:
    rediscover, _ = _rediscovering()
    answers, asked = _answering(*refused)
    check = _silent_turn_model_check(launch, None, rediscover, answers)
    assert check is not None

    assert await check("claude-sonnet-5-6") is None
    assert sorted(asked) == ["claude-sonnet-5-6", "opus"]


@pytest.mark.parametrize("launch", _UNLISTED_LAUNCHES)
@pytest.mark.parametrize(
    ("refused", "unknown"),
    [
        # The alternative may not resolve on this route: nothing to offer, so no verdict.
        pytest.param(("claude-opus-5-6", "sonnet"), (), id="alternative-refused"),
        # A 429, a 529 overload or a timeout says nothing about whether it is served.
        pytest.param((), ("claude-opus-5-6",), id="model-rate-limited"),
        pytest.param(("claude-opus-5-6",), ("sonnet",), id="alternative-overloaded"),
    ],
)
async def test_without_a_served_list_only_a_clear_refusal_beside_an_answer_fails_a_turn(
    launch: ServedClaudeModels | None, refused: tuple[str, ...], unknown: tuple[str, ...]
) -> None:
    rediscover, _ = _rediscovering()
    answers, asked = _answering(*refused, unknown=unknown)
    check = _silent_turn_model_check(launch, None, rediscover, answers)

    assert await check("claude-opus-5-6") is None
    assert sorted(asked) == ["claude-opus-5-6", "sonnet"]


async def test_a_listed_model_that_is_rate_limited_is_left_to_the_listed_check() -> None:
    rediscover, _ = _rediscovering(_LAUNCH)
    answers, _ = _answering(unknown=("databricks-claude-opus-5-6",))
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover, answers)

    assert await check("databricks-claude-opus-5-6") is None


@pytest.mark.parametrize("launch", _UNLISTED_LAUNCHES)
async def test_without_a_served_list_a_probe_that_cannot_run_leaves_the_turn_alone(
    launch: ServedClaudeModels | None,
) -> None:
    rediscover, _ = _rediscovering()

    async def broken(model: str) -> ClaudeModelAnswer:
        raise RuntimeError("config unreadable")

    check = _silent_turn_model_check(launch, "claude-opus-5-6", rediscover, broken)

    assert await check(None) is None


async def test_without_a_served_list_or_a_known_model_nothing_is_asked() -> None:
    rediscover, _ = _rediscovering()
    answers, asked = _answering()
    check = _silent_turn_model_check(None, None, rediscover, answers)
    assert check is not None

    assert await check(None) is None
    assert asked == []


async def test_a_probe_that_cannot_run_keeps_the_listed_verdict() -> None:
    rediscover, _ = _rediscovering(_DROPPED)

    async def broken(model: str) -> ClaudeModelAnswer:
        raise RuntimeError("config unreadable")

    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover, broken)
    assert check is not None

    assert await check("databricks-claude-opus-5-6") == UnservedModel(
        "Opus 5.6", "Opus 5.5", "databricks-claude-opus-5-6"
    )


async def test_each_reason_the_check_stands_aside_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A host log must say why a silent turn wasn't failed, since each gate is quiet.
    rediscover, _ = _rediscovering()
    answers, _ = _answering()
    caplog.set_level("INFO", logger="omnigent.runner.app")

    assert _silent_turn_model_check(None, "opus", rediscover, answers) is not None
    unlisted = dataclasses.replace(_LAUNCH, routable_models=())
    assert _silent_turn_model_check(unlisted, "opus", rediscover, answers) is not None
    check = _silent_turn_model_check(_LAUNCH, "opus", rediscover, answers)
    assert check is not None
    assert await check("some-other-gateway-model") is None
    unknown = _silent_turn_model_check(None, None, rediscover, answers)
    assert unknown is not None
    assert await unknown(None) is None

    logged = [record.getMessage() for record in caplog.records]
    assert "Claude silent-turn model check: answer probe only, no provider config" in logged
    assert "Claude silent-turn model check: answer probe only, no served model list" in logged
    assert "Claude silent-turn model check skipped: no model reported yet" in logged
    assert (
        "Claude silent-turn model check skipped: some-other-gateway-model is not a served model"
        in logged
    )
