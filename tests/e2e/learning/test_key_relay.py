"""The key relay signs the stack's requests and streams replies, with no model needed."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from tests.e2e.learning._key_relay import PLACEHOLDER_KEY, ModelKey, files_holding_key, key_relay

REAL_KEY = "relay-test-real-key"


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        seen = {
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "x-api-key": self.headers.get("x-api-key"),
            "body": body.decode(),
        }
        payload = [b"data: one\n\n", b"data: " + json.dumps(seen).encode() + b"\n\n"]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for part in payload:
            self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def relay() -> Iterator[str]:
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    try:
        address = f"http://127.0.0.1:{upstream.server_address[1]}"
        with key_relay(address, ModelKey(REAL_KEY)) as base:
            yield base
    finally:
        upstream.shutdown()
        upstream.server_close()


def _seen(response: httpx.Response) -> dict[str, str]:
    events = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[0] == "one"
    return json.loads(events[1])


def test_the_placeholder_is_swapped_for_the_real_key(relay: str) -> None:
    response = httpx.post(
        f"{relay}/ai-gateway/anthropic/v1/messages",
        headers={"Authorization": f"Bearer {PLACEHOLDER_KEY}", "x-api-key": PLACEHOLDER_KEY},
        content=b'{"stream": true}',
        trust_env=False,
    )
    assert response.status_code == 200
    assert _seen(response) == {
        "path": "/ai-gateway/anthropic/v1/messages",
        "authorization": f"Bearer {REAL_KEY}",
        "x-api-key": REAL_KEY,
        "body": '{"stream": true}',
    }


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer someone-elses"}])
def test_a_request_without_the_placeholder_is_refused(relay: str, headers: dict[str, str]) -> None:
    response = httpx.post(f"{relay}/v1/messages", headers=headers, content=b"{}", trust_env=False)
    assert response.status_code == 401
    assert REAL_KEY not in response.text


def test_the_key_scan_finds_a_written_copy(relay: str, tmp_path: Path) -> None:
    (tmp_path / "clean.yaml").write_text(f"api_key: {PLACEHOLDER_KEY}\n")
    (tmp_path / "nested").mkdir()
    leaked = tmp_path / "nested" / "settings.json"
    leaked.write_text(json.dumps({"apiKey": REAL_KEY}))
    assert files_holding_key(relay, tmp_path) == [leaked]


def test_the_key_never_shows_in_a_repr() -> None:

    key = ModelKey(REAL_KEY)
    assert REAL_KEY not in repr(key) and REAL_KEY not in str(key)


def test_a_chunked_request_body_is_refused(relay: str) -> None:
    response = httpx.post(
        f"{relay}/v1/messages",
        headers={"Authorization": f"Bearer {PLACEHOLDER_KEY}"},
        content=iter([b"{}"]),
        trust_env=False,
    )
    assert response.status_code == 411
