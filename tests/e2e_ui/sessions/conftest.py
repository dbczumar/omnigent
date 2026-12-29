"""Shared isolation for session settings changed through the browser."""

import uuid
from collections.abc import Iterator

import httpx
import pytest


@pytest.fixture
def clean_title_instructions(live_server: str) -> Iterator[None]:
    """Keep title-setting tests independent on the worker's shared server."""
    url = f"{live_server}/v1/settings/session-title-instructions"
    httpx.put(url, json={"instructions": None}, timeout=10.0).raise_for_status()
    try:
        yield
    finally:
        httpx.put(url, json={"instructions": None}, timeout=10.0).raise_for_status()


@pytest.fixture
def projects_section_shown(live_server: str) -> Iterator[None]:
    """Give the viewer one empty project so the sidebar shows its Projects header.

    This fork hides the Projects header, and with it New project, until the viewer has a
    project; tests that start from that header would otherwise depend on an earlier
    test on the same server having made one.
    """
    response = httpx.post(
        f"{live_server}/v1/projects",
        json={"name": f"e2e-projects-header-{uuid.uuid4().hex[:8]}"},
        timeout=10.0,
    )
    response.raise_for_status()
    project_id = response.json()["id"]
    try:
        yield
    finally:
        httpx.delete(f"{live_server}/v1/projects/{project_id}", timeout=10.0)
