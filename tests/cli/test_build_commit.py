"""Tests for the running build commit hosts report and the server compares."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent import build_commit, update_check

_CLONE_HEAD = "a" * 40
_INSTALLED = "b" * 40
_BAKED = "c" * 40


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    build_commit.running_build_commit.cache_clear()
    yield
    build_commit.running_build_commit.cache_clear()


def test_a_dev_clone_reports_its_head(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(update_check, "_find_repo_root", lambda: tmp_path)
    monkeypatch.setattr(update_check, "_get_head_sha", lambda root: _CLONE_HEAD.upper() + "\n")
    assert build_commit.running_build_commit() == _CLONE_HEAD


def test_an_install_reports_its_recorded_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(update_check, "_find_repo_root", lambda: None)
    monkeypatch.setattr(
        update_check, "_read_installed_wheel_info", lambda: SimpleNamespace(commit_sha=_INSTALLED)
    )
    assert build_commit.running_build_commit() == _INSTALLED


def test_an_install_without_metadata_falls_back_to_the_baked_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(update_check, "_find_repo_root", lambda: None)
    monkeypatch.setattr(update_check, "_read_installed_wheel_info", lambda: None)
    monkeypatch.setattr(update_check, "_read_build_info", lambda: (0.0, _BAKED))
    assert build_commit.running_build_commit() == _BAKED


def test_the_commit_is_unknown_without_any_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(update_check, "_find_repo_root", lambda: None)
    monkeypatch.setattr(update_check, "_read_installed_wheel_info", lambda: None)
    monkeypatch.setattr(update_check, "_read_build_info", lambda: (0.0, ""))
    assert build_commit.running_build_commit() is None


def test_the_commit_is_read_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[Path] = []
    monkeypatch.setattr(update_check, "_find_repo_root", lambda: tmp_path)
    monkeypatch.setattr(
        update_check, "_get_head_sha", lambda root: calls.append(root) or _CLONE_HEAD
    )
    assert build_commit.running_build_commit() == build_commit.running_build_commit()
    assert len(calls) == 1
