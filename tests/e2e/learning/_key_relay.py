"""A loopback relay that holds the real model key in this test process's memory only.

The real-agent stack starts processes that persist what they're given: the host writes
its providers to ``config.yaml`` and Claude Code's settings. Handing them the workspace
bearer would leave copies on disk. Instead every process gets :data:`PLACEHOLDER_KEY`
and a base URL on this relay, and the relay swaps the placeholder for the real key on
the way to the workspace. The key never reaches another process's argv, environment or
files.

Read the key from stdin with ``--llm-api-key-stdin`` so it's not in pytest's argv
either (see ``tests/e2e/learning/README.md``).
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import httpx

from omnigent.databricks_ai_gateway import with_ci_request_tags

#: What the stack's processes see in place of the key; the relay rejects anything else.
PLACEHOLDER_KEY = "relay-held-key"

#: Hop-by-hop headers the relay must not copy between connections.
_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)
_AUTH_HEADERS = ("authorization", "x-api-key")


class ModelKey:
    """The real key, with a repr that hides it from tracebacks and ``--showlocals``."""

    __slots__ = ("value",)

    def __init__(self, value: str) -> None:
        self.value = value

    def __repr__(self) -> str:
        return "ModelKey(<hidden>)"

    __str__ = __repr__


def read_key_from_stdin() -> ModelKey:
    """Read one key line from file descriptor 0.

    Needs ``-s`` (``--capture=no``): pytest's default capture points fd 0 at /dev/null.
    """
    with os.fdopen(os.dup(0), "r", encoding="utf-8") as stdin:
        key = stdin.readline().strip()
    if not key:
        sys.exit("--llm-api-key-stdin: no key on stdin")
    return ModelKey(key)


def _relay_handler(upstream: str, key: ModelKey) -> type[BaseHTTPRequestHandler]:
    client = httpx.Client(base_url=upstream, timeout=httpx.Timeout(600.0), trust_env=False)
    # The harness adds these only for an https gateway URL, which the relay's isn't.
    ci_tags = {str(k): str(v) for k, v in with_ci_request_tags({}).items()}

    class Relay(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _forward(self) -> None:
            headers = {
                name: value
                for name, value in self.headers.items()
                if name.lower() not in _HOP_HEADERS
            }
            sent = [name for name in headers if name.lower() in _AUTH_HEADERS]
            if not sent or any(PLACEHOLDER_KEY not in headers[name] for name in sent):
                # Only the stack's own processes hold the placeholder; anything else on
                # this machine that finds the port gets nothing signed.
                self.send_error(401, "relay: unknown key")
                return
            if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                # Unread chunked bytes would corrupt the next request on this connection.
                self.send_error(411, "relay: send a Content-Length")
                return
            for name in sent:
                headers[name] = headers[name].replace(PLACEHOLDER_KEY, key.value)
            for name, value in ci_tags.items():
                headers.setdefault(name, value)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            request = client.build_request(self.command, self.path, headers=headers, content=body)
            response = client.send(request, stream=True)
            try:
                self.send_response(response.status_code)
                for name, value in response.headers.multi_items():
                    if name.lower() not in _HOP_HEADERS:
                        self.send_header(name, value)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                # Chunk by chunk, so streamed replies reach Claude Code as they arrive.
                for chunk in response.iter_raw():
                    if chunk:
                        self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                        self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            finally:
                response.close()

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _forward

        def log_message(self, format: str, *args: object) -> None:
            # Request lines carry no key, but the default stderr log is noise in test output.
            return

    return Relay


#: Each running relay's base URL and key, so a stack can check its files for copies.
_KEYS: dict[str, ModelKey] = {}


def files_holding_key(relay: str, root: Path) -> list[Path]:
    """Every file under *root* that contains the key *relay* holds."""
    key = _KEYS.get(relay)
    if not key:
        return []
    needle = key.value.encode()
    found: list[Path] = []
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            with contextlib.suppress(OSError):
                if needle in path.read_bytes():
                    found.append(path)
    return found


@contextmanager
def key_relay(workspace_host: str, key: ModelKey) -> Iterator[str]:
    """Run the relay to *workspace_host* and yield its ``http://127.0.0.1:port`` base.

    A bare host or ``https://`` URL is reached over HTTPS; an ``http://`` URL (a local
    stand-in in tests) is reached as given.
    """
    parsed = urlparse(workspace_host)
    scheme = "http" if parsed.scheme == "http" else "https"
    upstream = f"{scheme}://{parsed.netloc or parsed.path}".rstrip("/")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _relay_handler(upstream, key))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="key-relay", daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    _KEYS[base] = key
    try:
        yield base
    finally:
        _KEYS.pop(base, None)
        server.shutdown()
        server.server_close()
