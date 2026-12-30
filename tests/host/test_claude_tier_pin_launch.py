"""A tier pin held only in the host env launches the model its picker row named."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from omnigent.harnesses.claude_native import main as claude_native
from omnigent.runner.native.orchestration import _build_claude_native_base_args

_HOST_PIN = "gateway/opus-x"
_ROW_MODEL = "gateway/opus-row"
_TIER_ENV_VARS = (
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
)

# Resolves a tier alias through its env pin the way the CLI does, and reports the
# id it runs as the init event's model. A concrete id runs as given.
_FAKE_CLAUDE = textwrap.dedent(
    """\
    import json, os, sys
    args = sys.argv[1:]
    model = None
    if "--model" in args:
        value = args[args.index("--model") + 1]
        tier = value.removesuffix("[1m]")
        if tier in ("fable", "opus", "sonnet", "haiku"):
            pin = os.environ.get("ANTHROPIC_DEFAULT_" + tier.upper() + "_MODEL")
            model = (pin + value[len(tier):]) if pin else "claude-" + tier + "-canonical"
        else:
            model = value
    print(json.dumps({"type": "system", "subtype": "init", "model": model or "claude-default"}))
    print(json.dumps({"type": "result", "result": ""}))
    """
)


@pytest.fixture
def claude_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Isolate the env, every settings file, and the launch helpers; return the fake CLI."""
    for name in _TIER_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setattr(
        claude_native,
        "_CLAUDE_CODE_MANAGED_SETTINGS_PATHS",
        (tmp_path / "managed-settings.json",),
    )
    monkeypatch.chdir(tmp_path)
    binary = tmp_path / "claude"
    binary.write_text(f"#!{sys.executable}\n" + _FAKE_CLAUDE)
    binary.chmod(0o755)
    monkeypatch.setattr(
        claude_native,
        "_claude_model_probe_launch",
        lambda _config, extra_args=(), **_kwargs: (
            str(binary),
            ["-p", "--output-format", "stream-json", "--verbose", *extra_args],
        ),
    )
    monkeypatch.setattr(
        claude_native, "resolve_claude_launch", lambda command, args: (command, args)
    )
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(
        "omnigent.harnesses.claude_native.bridge._BRIDGE_ROOT", tmp_path / "claude-native"
    )
    return binary


def _run_launched(command: str, args: list[str] | tuple[str, ...], home: Path) -> str:
    """Run a launched CLI with the runner's allowlisted env, which carries no pins."""
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "TMPDIR": str(home)}
    completed = subprocess.run(
        [command, *args], env=env, capture_output=True, text=True, timeout=30, check=True
    )
    for line in completed.stdout.splitlines():
        event = json.loads(line)
        if event.get("type") == "system" and event.get("subtype") == "init":
            return str(event["model"])
    raise AssertionError(f"no init event in {completed.stdout!r}")


def _launch_model_arg(args: list[str] | tuple[str, ...]) -> str:
    for index, arg in enumerate(args):
        if arg == "--model":
            return args[index + 1]
        if arg.startswith("--model="):
            return arg.partition("=")[2]
    raise AssertionError(f"no --model in {args!r}")


def _terminal_spec(tmp_path: Path, claude_args: tuple[str, ...], binary: Path) -> dict[str, Any]:
    body = claude_native._claude_terminal_request(
        claude_args,
        command=str(binary),
        bridge_dir=tmp_path / "claude-native" / "session",
    )
    return body["spec"]


@pytest.mark.posix_only
@pytest.mark.parametrize("picker_store", ["stored-row", "no-store"])
async def test_host_pinned_tier_launches_the_model_its_row_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_env: Path, picker_store: str
) -> None:
    """A row the probe resolved under the host pin is what the terminal runs."""
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", _HOST_PIN)
    row = claude_native._claude_alias_row(
        "opus", await claude_native._resolve_claude_model_alias(None, "opus")
    )
    assert row["model"] == _HOST_PIN
    stored = [row] if picker_store == "stored-row" else None
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: stored)

    spec = _terminal_spec(tmp_path, ("--model", "opus"), claude_env)

    assert _launch_model_arg(spec["args"]) == row["model"]
    assert _run_launched(spec["command"], spec["args"], tmp_path) == row["model"]


@pytest.mark.posix_only
async def test_stored_row_wins_over_a_different_host_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_env: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", _HOST_PIN)
    row = {"id": "opus", "model": _ROW_MODEL}
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: [row])

    spec = _terminal_spec(tmp_path, ("--model", "opus"), claude_env)

    assert _launch_model_arg(spec["args"]) == _ROW_MODEL
    assert _run_launched(spec["command"], spec["args"], tmp_path) == _ROW_MODEL


@pytest.mark.posix_only
async def test_bare_row_from_a_failed_probe_falls_through_to_the_host_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_env: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", _HOST_PIN)
    bare = {"id": "opus", "model": "opus"}
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: [bare])

    spec = _terminal_spec(tmp_path, ("--model", "opus"), claude_env)

    assert _launch_model_arg(spec["args"]) == _HOST_PIN


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("alias", "expected"),
    [("sonnet[1m]", "gateway/sonnet-x[1m]"), ("sonnet", "gateway/sonnet-x")],
)
async def test_long_context_alias_keeps_its_suffix(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    claude_env: Path,
    alias: str,
    expected: str,
) -> None:
    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "gateway/sonnet-x")
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: None)

    spec = _terminal_spec(tmp_path, ("--model", alias), claude_env)

    assert _launch_model_arg(spec["args"]) == expected
    assert _run_launched(spec["command"], spec["args"], tmp_path) == expected


@pytest.mark.posix_only
async def test_equals_form_is_resolved_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_env: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", _HOST_PIN)
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: None)

    spec = _terminal_spec(tmp_path, ("--model=opus",), claude_env)

    assert _launch_model_arg(spec["args"]) == _HOST_PIN


@pytest.mark.posix_only
@pytest.mark.parametrize("settings_source", ["managed", "user"])
async def test_settings_pin_blocks_the_host_env_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_env: Path, settings_source: str
) -> None:
    """With no row, a tier that settings pin keeps the alias so the CLI applies its own pin."""
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", _HOST_PIN)
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: None)
    settings = json.dumps({"env": {"ANTHROPIC_DEFAULT_OPUS_MODEL": "gateway/opus-settings"}})
    if settings_source == "managed":
        (tmp_path / "managed-settings.json").write_text(settings)
    else:
        (tmp_path / "claude-config").mkdir()
        (tmp_path / "claude-config" / "settings.json").write_text(settings)

    spec = _terminal_spec(tmp_path, ("--model", "opus"), claude_env)

    assert _launch_model_arg(spec["args"]) == "opus"


@pytest.mark.posix_only
async def test_no_pin_anywhere_keeps_the_alias(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_env: Path
) -> None:
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: None)

    spec = _terminal_spec(tmp_path, ("--model", "opus"), claude_env)

    assert _launch_model_arg(spec["args"]) == "opus"


@pytest.mark.posix_only
async def test_web_session_launch_resolves_the_row_without_host_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_env: Path
) -> None:
    """Runner path: the row probed under the host pin is launched; the runner never reads the pin.

    The runner builds its args from the picked alias and the stored row, not from
    the host env, so the row is the only record of the pin.
    """
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", _HOST_PIN)
    row = claude_native._claude_alias_row(
        "opus", await claude_native._resolve_claude_model_alias(None, "opus")
    )
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: [row])
    monkeypatch.delenv("ANTHROPIC_DEFAULT_OPUS_MODEL")

    model = claude_native.runner_claude_tier_launch_model("opus", None)
    args = _build_claude_native_base_args(
        reasoning_effort=None,
        model_override=model,
        terminal_launch_args=None,
    )

    assert _launch_model_arg(args) == row["model"]
    assert _run_launched(str(claude_env), args, tmp_path) == row["model"]


@pytest.mark.posix_only
async def test_runner_does_not_read_the_host_env_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_env: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", _HOST_PIN)
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: None)

    assert claude_native.runner_claude_tier_launch_model("opus", None) == "opus"
