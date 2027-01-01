"""Fixtures for the self-serve real-server, real-harness, and real-browser E2E runner.

``--llm-api-key``, ``--model``, ``--harness``, and ``--profile`` are declared by the
root ``tests/conftest.py``; this file reads them and adds only the runner's own flags.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.omni_v2._key_relay import ModelKey, read_key_from_fd, read_key_from_stdin
from tests.e2e.omni_v2._stack import REPO_ROOT, LiveGateway, OmniV2Stack

LIVE_PIPELINE_ENV = "OMNIGENT_CI_PIPELINE"
LIVE_PIPELINE_NAME = "real-agent-e2e"
UPSTREAM_URL_ENV = "OMNIGENT_E2E_LLM_BASE_URL"
SKIP_WEB_UI_ENV = "OMNIGENT_SKIP_WEB_UI"
_SHARED_HARNESS_DEFAULT = "databricks"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("omni-v2-e2e")
    group.addoption(
        "--llm-api-key-stdin",
        action="store_true",
        default=False,
        help="Read the model key from piped stdin (preferred: keeps it out of argv).",
    )
    group.addoption(
        "--llm-api-key-fd",
        action="store",
        type=int,
        default=None,
        help=(
            "Read the model key from this inherited file descriptor. The run script passes 3, "
            "so pytest's fd capture (which redirects fd 0) never consumes the key."
        ),
    )
    group.addoption(
        "--omni-v2-skip-build",
        action="store_true",
        default=False,
        help="Never build the web SPA; serve the existing bundle or the API-only landing page.",
    )


@pytest.fixture(scope="session")
def _web_ui_ready(request: pytest.FixtureRequest) -> None:
    """Build the SPA when a pnpm toolchain exists and building was not switched off."""
    if (
        request.config.getoption("--omni-v2-skip-build")
        or os.environ.get(SKIP_WEB_UI_ENV) == "true"
    ):
        return
    if shutil.which("pnpm") is None:
        return
    subprocess.run(["pnpm", "--filter", "web", "run", "build"], cwd=REPO_ROOT, check=True)


@pytest.fixture(scope="session")
def _live_key(request: pytest.FixtureRequest) -> ModelKey | None:
    """Read the key once per session; a descriptor or stdin is preferred over argv."""
    fd = request.config.getoption("--llm-api-key-fd")
    if fd is not None:
        return read_key_from_fd(fd)
    if request.config.getoption("--llm-api-key-stdin"):
        return read_key_from_stdin()
    value = request.config.getoption("--llm-api-key")
    return ModelKey(value) if value else None


def _harness(config: pytest.Config) -> str:
    value = str(config.getoption("--harness"))
    if value == _SHARED_HARNESS_DEFAULT:
        return "claude"
    if value not in ("claude", "codex"):
        raise pytest.UsageError("omni_v2 E2E supports --harness claude or codex")
    return value


@pytest.fixture
def omni_v2_stack(tmp_path: Path, _web_ui_ready: None) -> Iterator[OmniV2Stack]:
    """A deterministic stack: real server and browser, mock LLM, no credentials."""
    with OmniV2Stack(tmp_path / "stack", scan_roots=(tmp_path,)) as stack:
        yield stack


@pytest.fixture
def omni_v2_live_stack(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    _web_ui_ready: None,
    _live_key: ModelKey | None,
) -> Iterator[OmniV2Stack]:
    """A real-harness stack: the key goes only to the relay, never to env or disk."""
    if _live_key is None:
        message = "live E2E needs --llm-api-key-fd, --llm-api-key-stdin, or --llm-api-key"
        if os.environ.get(LIVE_PIPELINE_ENV) == LIVE_PIPELINE_NAME:
            pytest.fail(message)
        pytest.skip(message)
    upstream = os.environ.get(UPSTREAM_URL_ENV)
    if not upstream:
        pytest.fail(f"live E2E needs {UPSTREAM_URL_ENV} set to the model gateway root")
    gateway = LiveGateway(
        upstream_url=upstream,
        key=_live_key,
        harness=_harness(request.config),  # type: ignore[arg-type]
        profile=request.config.getoption("--profile") or None,
        model=request.config.getoption("--model") or None,
    )
    with OmniV2Stack(tmp_path / "stack", gateway=gateway, scan_roots=(tmp_path,)) as stack:
        yield stack
