# Guards Omni Agent skill delivery on the runner: real files per harness, rewrites, deletions.
"""An agent's skills land as real files in each harness's folder and follow every change."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnigent.runner import agent_skills, session_instructions
from omnigent.runner.agent_skills import (
    AGENT_SKILLS_DIRNAME,
    forget_agent_skills,
    has_agent_skills,
    latest_agent_skills,
    register_agent_skill_dir,
    remember_agent_skills,
)
from omnigent.runner.native import orchestration
from omnigent.runner.session_instructions_refresh import refresh_only
from tests.runner.test_session_instructions_refresh import _dispatch, _Downstream

SESSION = "sess-skills"


@pytest.fixture(autouse=True)
def _private_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_skills, "_latest", {})
    monkeypatch.setattr(agent_skills, "_targets", {})
    monkeypatch.setattr(session_instructions, "_latest", {})


def _skill(name: str, body: str, **extra: str) -> dict[str, Any]:
    return {"name": name, "files": {"SKILL.md": f"---\nname: {name}\n---\n{body}\n", **extra}}


def _tree(root: Path) -> dict[str, str]:
    """Every file under *root* by relative path, following no links."""
    return {
        str(path.relative_to(root)): path.read_text()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _harness_dirs(tmp_path: Path) -> dict[str, Path]:
    return {
        "claude-native": tmp_path / "bridge" / AGENT_SKILLS_DIRNAME / ".claude" / "skills",
        "codex-native": tmp_path / "codex-home" / "skills",
        "pi-native": tmp_path / "pi-bridge" / AGENT_SKILLS_DIRNAME,
    }


@pytest.mark.parametrize("harness", ["claude-native", "codex-native", "pi-native"])
def test_launch_writes_real_files_into_the_harness_folder(harness: str, tmp_path: Path) -> None:
    root = _harness_dirs(tmp_path)[harness]
    remember_agent_skills(
        SESSION, [_skill("triage", "Sort the inbox.", **{"scripts/run.sh": "echo hi\n"})]
    )

    register_agent_skill_dir(SESSION, harness, root)

    assert _tree(root) == {
        "triage/SKILL.md": "---\nname: triage\n---\nSort the inbox.\n",
        "triage/scripts/run.sh": "echo hi\n",
    }
    assert not (root / "triage").is_symlink()


def test_create_edit_and_delete_rewrite_every_registered_folder(tmp_path: Path) -> None:
    dirs = _harness_dirs(tmp_path)
    remember_agent_skills(SESSION, [])
    for harness in ("claude-native", "codex-native"):
        register_agent_skill_dir(SESSION, harness, dirs[harness])
    assert all(_tree(dirs[h]) == {} for h in ("claude-native", "codex-native"))

    remember_agent_skills(SESSION, [_skill("triage", "v1"), _skill("deploy", "Ship it.")])
    for harness in ("claude-native", "codex-native"):
        assert set(_tree(dirs[harness])) == {"triage/SKILL.md", "deploy/SKILL.md"}

    remember_agent_skills(SESSION, [_skill("triage", "v2"), _skill("deploy", "Ship it.")])
    for harness in ("claude-native", "codex-native"):
        assert "v2" in (dirs[harness] / "triage" / "SKILL.md").read_text()

    remember_agent_skills(SESSION, [_skill("deploy", "Ship it.")])
    for harness in ("claude-native", "codex-native"):
        assert set(_tree(dirs[harness])) == {"deploy/SKILL.md"}
        assert not (dirs[harness] / "triage").exists()
    # Staging leftovers never stay beside the folder.
    assert [p.name for p in dirs["codex-native"].parent.iterdir() if p.is_dir()] == ["skills"]


def test_an_edit_drops_files_the_new_version_no_longer_has(tmp_path: Path) -> None:
    root = _harness_dirs(tmp_path)["codex-native"]
    remember_agent_skills(SESSION, [_skill("triage", "v1", **{"notes.md": "old"})])
    register_agent_skill_dir(SESSION, "codex-native", root)

    remember_agent_skills(SESSION, [_skill("triage", "v2")])

    assert set(_tree(root)) == {"triage/SKILL.md"}


def test_bundle_and_host_skills_in_the_same_folder_are_left_alone(tmp_path: Path) -> None:
    root = _harness_dirs(tmp_path)["codex-native"]
    root.mkdir(parents=True)
    source = tmp_path / "bundle-skill"
    source.mkdir()
    (source / "SKILL.md").write_text("bundle")
    (root / "triage").symlink_to(source, target_is_directory=True)
    (root / "host").mkdir()
    (root / "host" / "SKILL.md").write_text("host")
    remember_agent_skills(SESSION, [_skill("triage", "agent"), _skill("deploy", "agent")])

    register_agent_skill_dir(SESSION, "codex-native", root)
    remember_agent_skills(SESSION, [])

    # The taken name was skipped, and clearing the agent's skills removed only its own.
    assert (root / "triage").is_symlink()
    assert (source / "SKILL.md").read_text() == "bundle"
    assert (root / "host" / "SKILL.md").read_text() == "host"
    assert not (root / "deploy").exists()


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "../escape", "files": {"SKILL.md": "x"}},
        {"name": "ok", "files": {"../../escape.md": "x", "SKILL.md": "x"}},
        {"name": "ok", "files": {"/etc/passwd": "x", "SKILL.md": "x"}},
        {"name": "ok", "files": {"notes.md": "no SKILL.md"}},
        {"name": "ok", "files": {"SKILL.md": "x" * (agent_skills.MAX_SKILL_BYTES + 1)}},
        {"name": "ok", "files": {"SKILL.md": "\ud800"}},
    ],
)
def test_unsafe_skills_are_dropped_and_the_rest_still_land(
    bad: dict[str, Any], tmp_path: Path
) -> None:
    root = _harness_dirs(tmp_path)["claude-native"]
    remember_agent_skills(SESSION, [bad, _skill("deploy", "Ship it.")])

    register_agent_skill_dir(SESSION, "claude-native", root)

    assert set(_tree(root)) == {"deploy/SKILL.md"}
    assert not (tmp_path / "escape.md").exists()


def test_an_init_without_the_field_keeps_the_skills_and_forget_drops_them(tmp_path: Path) -> None:
    remember_agent_skills(SESSION, [_skill("deploy", "Ship it.")])
    remember_agent_skills(SESSION, None)
    assert [skill.name for skill in latest_agent_skills(SESSION)] == ["deploy"]

    forget_agent_skills(SESSION)
    assert not has_agent_skills(SESSION)


def test_an_empty_list_clears_the_folders_of_an_agent_turned_off(tmp_path: Path) -> None:
    root = _harness_dirs(tmp_path)["codex-native"]
    remember_agent_skills(SESSION, [_skill("deploy", "Ship it.")])
    register_agent_skill_dir(SESSION, "codex-native", root)
    assert set(_tree(root)) == {"deploy/SKILL.md"}

    remember_agent_skills(SESSION, [])

    assert _tree(root) == {}
    # A relaunch writes the empty set again rather than the old skills.
    register_agent_skill_dir(SESSION, "codex-native", root)
    assert _tree(root) == {}


@pytest.mark.asyncio
async def test_a_refresh_rewrites_the_running_sessions_folders(tmp_path: Path) -> None:
    root = _harness_dirs(tmp_path)["claude-native"]
    remember_agent_skills(SESSION, [])
    register_agent_skill_dir(SESSION, "claude-native", root)
    downstream = _Downstream()

    await _dispatch(
        refresh_only(downstream),
        "POST",
        f"/v1/sessions/{SESSION}/instructions",
        {"session_instructions": "Ship daily.", "agent_skills": [_skill("deploy", "Ship it.")]},
    )

    assert downstream.paths == []
    assert set(_tree(root)) == {"deploy/SKILL.md"}
    assert session_instructions.latest_session_instructions(SESSION) == "Ship daily."


@pytest.mark.asyncio
async def test_a_refresh_from_an_older_server_leaves_the_skills(tmp_path: Path) -> None:
    root = _harness_dirs(tmp_path)["claude-native"]
    remember_agent_skills(SESSION, [_skill("deploy", "Ship it.")])
    register_agent_skill_dir(SESSION, "claude-native", root)

    await _dispatch(
        refresh_only(_Downstream()),
        "POST",
        f"/v1/sessions/{SESSION}/instructions",
        {"session_instructions": "Ship daily."},
    )

    assert set(_tree(root)) == {"deploy/SKILL.md"}


def test_pi_gets_one_skill_flag_per_agent_skill_and_none_off_an_agent(tmp_path: Path) -> None:
    bridge = tmp_path / "pi-bridge"
    assert orchestration._pi_native_agent_skill_dirs(SESSION, bridge) == []
    remember_agent_skills(SESSION, [_skill("deploy", "Ship it."), _skill("triage", "Sort.")])

    dirs = orchestration._pi_native_agent_skill_dirs(SESSION, bridge)

    assert dirs == [
        bridge / AGENT_SKILLS_DIRNAME / "deploy",
        bridge / AGENT_SKILLS_DIRNAME / "triage",
    ]
    assert all((d / "SKILL.md").is_file() for d in dirs)


def test_a_harness_switch_writes_into_the_new_harness_folder(tmp_path: Path) -> None:
    dirs = _harness_dirs(tmp_path)
    remember_agent_skills(SESSION, [_skill("deploy", "v1")])
    register_agent_skill_dir(SESSION, "claude-native", dirs["claude-native"])
    register_agent_skill_dir(SESSION, "codex-native", dirs["codex-native"])

    remember_agent_skills(SESSION, [_skill("deploy", "v2")])

    assert "v2" in (dirs["codex-native"] / "deploy" / "SKILL.md").read_text()
    manifest = dirs["codex-native"].parent / ".skills.omnigent-agent-skills.json"
    assert json.loads(manifest.read_text()) == ["deploy"]
