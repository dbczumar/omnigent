"""A task's detail lists its pull request's changed files and the files its agent made.

Real server, built web app: an agent's board holds a task with a linked GitHub pull
request and an attached file, and the agent has a chat thread. The server reads the
pull request's files from a local stand-in for the GitHub API, which a
``sitecustomize`` shim points it at. Opening the task from the Tasks page, into its
agent's chat, shows the file under "Files it made", right after Pull requests;
expanding the pull request lists its changed files. The chat has no Changes tab.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Locator, Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
_AGENT_THREAD_LABEL = "omni_agent_thread"
_PULL_REQUEST = "https://github.com/example/payments/pull/41"
_CHANGED_FILES = [
    {"filename": "pay/retry.py", "status": "modified", "additions": 12, "deletions": 3},
    {"filename": "tests/test_retry.py", "status": "added", "additions": 40, "deletions": 0},
]
# Imported at the server's startup: its GitHub reads go to the stand-in instead.
_SITECUSTOMIZE = """
import os
from omnigent.server import github_pr_status
github_pr_status.API_BASE = os.environ["FAKE_GITHUB_API"]
"""


class _FakeGitHub(BaseHTTPRequestHandler):
    """Answers the pull request's files; every other read is a 404."""

    reads: list[str] = []

    def do_GET(self) -> None:
        type(self).reads.append(self.path)
        if self.path.startswith("/repos/example/payments/pulls/41/files"):
            body = json.dumps(_CHANGED_FILES).encode()
            self.send_response(200)
        else:
            body = b'{"message": "Not Found"}'
            self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture(scope="module")
def fake_github() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeGitHub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, fake_github: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[str]:
    """A server with project boards on, reading GitHub from *fake_github*; yields its URL."""
    worktree = server_pythonpath(_REPO_ROOT)
    if worktree is None:
        pytest.skip("The compat server predates the pull request files read")
    root: Path = tmp_path_factory.mktemp("task_pr_files_server")
    shim = root / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    with isolated_local_server(
        root,
        env={
            "OMNIGENT_FEATURES": "factory,project_kanban",
            "OMNIGENT_WEB_UI_DIST": str(_BUILD_OUTPUT),
            "PYTHONPATH": os.pathsep.join([str(shim), worktree]),
            "FAKE_GITHUB_API": fake_github,
        },
        executable=server_executable(),
        cwd=compat_server_cwd(),
        health_timeout=180.0,
    ) as base_url:
        yield base_url


def _post(base_url: str, path: str, body: dict[str, object]) -> dict[str, object]:
    resp = httpx.post(f"{base_url}{path}", json=body, timeout=20.0)
    resp.raise_for_status()
    return resp.json()


def _agent_task(base_url: str) -> tuple[str, str]:
    """An agent with a thread whose task has a linked PR and a file.

    Returns the task's id and title.
    """
    suffix = uuid.uuid4().hex[:6]
    agent = _post(base_url, "/v1/omni-agents", {"name": f"Payments {suffix}", "description": "x"})
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}/thread", timeout=20.0).raise_for_status()
    board = str(agent["project_id"])
    title = f"Retry failed payments {suffix}"
    task = str(_post(base_url, f"/v1/projects/{board}/tickets", {"title": title})["id"])
    _post(
        base_url,
        f"/v1/projects/{board}/tickets/{task}/comments",
        {
            "text": "Opened the retry pull request.",
            "outputs": [{"type": "pull_request", "url": _PULL_REQUEST}],
        },
    )
    httpx.post(
        f"{base_url}/v1/projects/{board}/tickets/{task}/attachments",
        files={"file": ("retry-report.md", b"# Retry report\n", "text/markdown")},
        data={"title": "Retry report"},
        timeout=20.0,
    ).raise_for_status()

    created = post_session_bundle(
        httpx.post, f"{base_url}/v1/sessions", _build_hello_world_bundle(), timeout=30.0
    )
    created.raise_for_status()
    thread_id = str(created.json()["session_id"])
    httpx.patch(
        f"{base_url}/v1/sessions/{thread_id}",
        json={"project_id": board, "labels": {_AGENT_THREAD_LABEL: agent["id"]}},
        timeout=20.0,
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()
    return task, title


def _check_task_files(detail: Locator, page: Page, shots_name: str) -> None:
    pull_requests = detail.get_by_role("region", name="Pull requests")
    expect(pull_requests.get_by_role("link")).to_have_count(1, timeout=30_000)
    made = detail.get_by_role("region", name="Files it made")
    expect(made.get_by_text("Retry report")).to_be_visible(timeout=30_000)
    expect(detail.get_by_role("region", name="Attachments")).to_have_count(0)
    # "Files it made" follows Pull requests.
    assert pull_requests.evaluate(
        "(prs, made) => !!(prs.compareDocumentPosition(made) & Node.DOCUMENT_POSITION_FOLLOWING)",
        made.element_handle(),
    )

    toggle = pull_requests.get_by_role("button", name="Changed files in example/payments #41")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    files = pull_requests.get_by_role("list", name="Changed files")
    expect(files.get_by_role("listitem")).to_have_count(2, timeout=30_000)
    expect(files.get_by_text("pay/retry.py", exact=True)).to_be_visible()
    expect(files.get_by_text("tests/test_retry.py", exact=True)).to_be_visible()
    assert any(
        read.startswith("/repos/example/payments/pulls/41/files") for read in _FakeGitHub.reads
    )
    if shots := os.environ.get("TASK_FILES_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / shots_name))


def _open_from_tasks_page(page: Page, base_url: str, phone: bool) -> Locator:
    task, title = _agent_task(base_url)
    page.goto(f"{base_url}/inbox")
    row = page.get_by_test_id(f"global-task-{task}")
    expect(row).to_be_visible(timeout=60_000)
    if phone:
        row.tap()
    else:
        row.click()
    # On a phone the task opens on the Tasks sheet, over the chat.
    scope = page.get_by_test_id("tasks-panel-drawer") if phone else page
    detail = scope.get_by_test_id("agent-task-detail-panel")
    expect(detail.get_by_text(title).first).to_be_visible(timeout=30_000)
    # An agent's task lists its changes itself, so its chat has no Changes tab.
    expect(page.get_by_role("tab", name="Changes", exact=True)).to_have_count(0)
    return detail


@_DESKTOP
@pytest.mark.timeout(300)
def test_task_detail_lists_pull_request_files_and_files_it_made(
    page: Page, board_server: str
) -> None:
    detail = _open_from_tasks_page(page, board_server, phone=False)
    _check_task_files(detail, page, "task-files-desktop.png")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_task_detail_lists_pull_request_files_and_files_it_made(
    page: Page, board_server: str
) -> None:
    detail = _open_from_tasks_page(page, board_server, phone=True)
    _check_task_files(detail, page, "task-files-phone.png")
