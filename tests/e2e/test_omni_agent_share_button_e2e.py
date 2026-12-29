"""E2E: an agent's owner shares it from the chat header's Share button, and the person
they share it with finds it under "Shared with me" as an Editor.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, serves
a built web UI from it, and drives that UI in Chrome as each person.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Browser, expect, sync_playwright

from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests._helpers.live_server import find_free_port
from tests._helpers.session import bundle_files
from tests.server.routes.test_factory_identity_sessions import (
    AGENT_SPECS,
    ALICE,
    IDENTITY_AGENT_ID,
    _spec,
)
from tests.server.routes.test_factory_routes import BOB

_REPO_ROOT = Path(__file__).resolve().parents[2]
#: A built web UI (``vite build --outDir``); the packaged one is used when unset.
WEB_DIST_ENV = "OMNIGENT_E2E_WEB_DIST"
_WEB_DIST = Path(
    os.environ.get(WEB_DIST_ENV) or _REPO_ROOT / "omnigent" / "server" / "static" / "web-ui"
)
_CHROME = shutil.which("google-chrome")

pytestmark = [
    pytest.mark.skipif(
        not (_WEB_DIST / "index.html").exists(), reason=f"set {WEB_DIST_ENV} to a built web UI"
    ),
    pytest.mark.skipif(_CHROME is None, reason="Chrome required"),
]


@pytest.fixture
def ui_server() -> Iterator[tuple[str, str]]:
    """A live server with Factory on and the web UI, in a scrubbed environment."""
    root = Path(tempfile.mkdtemp(prefix="omni-share-e2e-"))
    for name in ("home", "config", "data", "tmp", "artifacts"):
        (root / name).mkdir()
    db_uri = f"sqlite:///{root / 'server.db'}"
    port = find_free_port()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(_REPO_ROOT),
        "HOME": str(root / "home"),
        "OMNIGENT_CONFIG_HOME": str(root / "config"),
        "OMNIGENT_DATA_DIR": str(root / "data"),
        "TMPDIR": str(root / "tmp"),
        "OMNIGENT_FEATURES": "factory,memory",
        "OMNIGENT_WEB_UI_DIST": str(_WEB_DIST),
        "OPENAI_API_KEY": "stub-not-used",
    }
    log = open(root / "server.log", "w")  # noqa: SIM115 — the subprocess holds the FD
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "omnigent.cli",
            "server",
            "--port",
            str(port),
            "--database-uri",
            db_uri,
            "--artifact-location",
            str(root / "artifacts"),
        ],
        env=env,
        cwd=str(root),
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60.0
        while True:
            try:
                if httpx.get(f"{base_url}/health", timeout=2.0).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"server failed to start; log: {root / 'server.log'}")
            time.sleep(0.2)
        # The thread chat runs the role agent, stored as an upload would store it.
        name, executor = AGENT_SPECS[IDENTITY_AGENT_ID]
        location = f"{IDENTITY_AGENT_ID}/bundle"
        LocalArtifactStore(str(root / "artifacts")).put(
            location, bundle_files({"config.yaml": _spec(name, executor)})
        )
        SqlAlchemyAgentStore(db_uri).create(IDENTITY_AGENT_ID, name, location)
        yield base_url, db_uri
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(root, ignore_errors=True)


def _thread_chat(db_uri: str, agent: dict[str, str], owner: str) -> str:
    """A chat of *owner*'s with *agent*, as the agent's first chat would be."""
    chat = SqlAlchemyConversationStore(db_uri).create_conversation(
        title=agent["name"], agent_id=IDENTITY_AGENT_ID, project_id=agent["project_id"]
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(owner)
    permissions.grant(owner, chat.id, LEVEL_OWNER)
    return chat.id


def _page_as(browser: Browser, base_url: str, user: str):
    context = browser.new_context(
        base_url=base_url,
        extra_http_headers={"X-Forwarded-Email": user},
        viewport={"width": 1440, "height": 900},
    )
    return context.new_page()


def test_the_owner_shares_an_agent_from_the_header_and_it_is_shared_with_me_as_editor(
    ui_server: tuple[str, str],
) -> None:
    base_url, db_uri = ui_server
    owner = httpx.Client(base_url=base_url, headers={"X-Forwarded-Email": ALICE}, timeout=30.0)
    created = owner.post(
        "/v1/omni-agents", json={"name": "Release desk", "instructions": "Keep releases moving."}
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    chat = _thread_chat(db_uri, agent, ALICE)
    claimed = owner.put(f"/v1/omni-agents/{agent['id']}/thread", json={"conversation_id": chat})
    assert claimed.status_code == 200, claimed.text

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome", executable_path=_CHROME, args=["--no-sandbox"]
        )
        try:
            alice = _page_as(browser, base_url, ALICE)
            alice.goto(f"/c/{chat}", wait_until="domcontentloaded")
            share = alice.get_by_role("button", name="Share Release desk")
            expect(share).to_be_visible(timeout=30_000)
            share.click()

            form = alice.get_by_role("dialog", name="Share Release desk")
            expect(form.get_by_test_id("factory-share-warning")).to_have_text(
                "They'll be able to act as you."
            )
            form.get_by_role("combobox", name="User ID").fill(BOB)
            form.get_by_role("combobox", name="Level for the new share").click()
            editor = alice.get_by_role("option", name="Editor")
            expect(editor).to_have_attribute("aria-selected", "true")
            # Choosing it closes the menu; Escape could close the whole form instead.
            editor.click()
            expect(editor).to_be_hidden()
            form.get_by_role("button", name="Share", exact=True).click()
            expect(form.get_by_role("list", name="People with access")).to_contain_text(
                BOB, timeout=30_000
            )

            bob = _page_as(browser, base_url, BOB)
            bob.goto("/", wait_until="domcontentloaded")
            expect(bob.get_by_test_id("sidebar-agents-shared")).to_contain_text(
                "Release desk", timeout=30_000
            )
        finally:
            browser.close()

    seen = httpx.get(
        f"{base_url}/v1/omni-agents/{agent['id']}", headers={"X-Forwarded-Email": BOB}
    )
    assert seen.status_code == 200, seen.text
    assert (seen.json()["access"], seen.json()["owner"]) == ("editor", ALICE)
    owner.close()
