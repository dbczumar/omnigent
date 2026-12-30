"""A tier pin held only in the host env launches the model its picker row named."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from omnigent.harnesses.claude_native import main as claude_native

_TIERS = ("FABLE", "OPUS", "SONNET", "HAIKU")
_HOST_PIN = "gateway/opus-x"
_CANONICAL_OPUS = "claude-opus-canonical"

# Resolves a tier alias through its env pin the way the CLI does, and reports the
# id it runs as the init event's model.
_FAKE_CLAUDE = textwrap.dedent(
    """\
    import json, os, sys
    args = sys.argv[1:]
    model = None
    if "--model" in args:
        value = args[args.index("--model") + 1]
        if value in ("fable", "opus", "sonnet", "haiku"):
            model = os.environ.get("ANTHROPIC_DEFAULT_" + value.upper() + "_MODEL") or (
                "claude-" + value + "-canonical"
            )
        else:
            model = value
    print(json.dumps({"type": "system", "subtype": "init", "model": model or "claude-default"}))
    print(json.dumps({"type": "result", "result": ""}))
    """
)


@pytest.fixture
def fake_claude(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for tier in _TIERS:
        monkeypatch.delenv(f"ANTHROPIC_DEFAULT_{tier}_MODEL", raising=False)
    monkeypatch.chdir(tmp_path)
    binary = tmp_path / "claude"
    binary.write_text(f"#!{sys.executable}\n" + _FAKE_CLAUDE)
    binary.chmod(0o755)

    def _probe_launch(_config: object, extra_args: tuple[str, ...] = (), **_kwargs: object):
        return str(binary), ["-p", "--output-format", "stream-json", "--verbose", *extra_args]

    monkeypatch.setattr(claude_native, "_claude_model_probe_launch", _probe_launch)
    monkeypatch.setattr(
        "omnigent.claude_launcher.resolve_claude_launch", lambda command, args: (command, args)
    )
    bridge_root = tmp_path / "claude-native"
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._BRIDGE_ROOT", bridge_root)
    return binary


def _run_launched(spec: dict[str, object], home: Path) -> str:
    """Run the terminal command with the runner's allowlisted env, which carries no pins."""
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "TMPDIR": str(home)}
    completed = subprocess.run(
        [str(spec["command"]), *spec["args"]],  # type: ignore[index]
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    for line in completed.stdout.splitlines():
        event = json.loads(line)
        if event.get("type") == "system" and event.get("subtype") == "init":
            return str(event["model"])
    raise AssertionError(f"no init event in {completed.stdout!r}")


@pytest.mark.posix_only
@pytest.mark.parametrize("picker_store", ["stored-row", "no-store"])
async def test_host_pinned_tier_launches_the_model_its_row_named(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_claude: Path,
    picker_store: str,
) -> None:
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", _HOST_PIN)
    resolution = await claude_native._resolve_claude_model_alias(None, "opus")
    row = claude_native._claude_alias_row("opus", resolution)
    assert row["model"] == _HOST_PIN
    stored = [row] if picker_store == "stored-row" else None
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: stored)

    body = claude_native._claude_terminal_request(
        ("--model", "opus"),
        command=str(fake_claude),
        bridge_dir=tmp_path / "claude-native" / "session",
    )

    spec = body["spec"]
    assert spec["args"][spec["args"].index("--model") + 1] == _HOST_PIN
    assert _run_launched(spec, tmp_path) == row["model"]


@pytest.mark.posix_only
async def test_launch_keeps_alias_when_no_host_pin_exists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_claude: Path,
) -> None:
    """Without a host pin, managed settings must still resolve the alias."""
    monkeypatch.setattr(claude_native, "stored_claude_catalog_rows", lambda _config: None)

    body = claude_native._claude_terminal_request(
        ("--model", "opus"),
        command=str(fake_claude),
        bridge_dir=tmp_path / "claude-native" / "session",
    )

    spec = body["spec"]
    assert spec["args"][spec["args"].index("--model") + 1] == "opus"
