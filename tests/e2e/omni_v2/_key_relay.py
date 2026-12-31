"""Memory-only loopback relay that holds the real model key for live E2E runs.

The server, host, and harness only ever see ``PLACEHOLDER_KEY`` and a loopback
base URL. The relay swaps the placeholder for the real key on the way upstream,
so the key never reaches argv, the environment, or a file the run writes.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO

import httpx

from omnigent.databricks_ai_gateway import with_ci_request_tags

PLACEHOLDER_KEY = "relay-held-key"
_AUTH_HEADERS = frozenset({"authorization", "x-api-key"})
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "host",
    }
)
_CHUNK_BYTES = 16384
_LOOPBACK_PREFIXES = ("http://127.0.0.1", "http://localhost")


class ModelKey:
    """A provider key whose value is only reachable through ``reveal()``."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        stripped = value.strip()
        if not stripped:
            raise ValueError("model key is empty")
        self._value = stripped

    def reveal(self) -> str:
        """Return the raw key. Only the relay and the leak scanner call this."""
        return self._value

    def __repr__(self) -> str:
        return "ModelKey(<redacted>)"

    __str__ = __repr__

    def __reduce__(self) -> object:
        raise TypeError("ModelKey must not be serialized")


def read_key_from_stdin(stream: IO[str] | None = None) -> ModelKey:
    """Read one key line from stdin, refusing an interactive terminal.

    :param stream: Text stream to read; defaults to the process's real stdin,
        which pytest's capture does not replace.
    :returns: The key, never echoed.
    :raises ValueError: If stdin is a terminal or carries no key.
    """
    source = stream if stream is not None else sys.__stdin__
    if source is None or source.isatty():
        raise ValueError("expected the model key on piped stdin, not a terminal")
    return ModelKey(source.readline())


@dataclass(frozen=True)
class KeyRelay:
    """A running relay: the loopback base URL plus the key it swaps in."""

    url: str
    _key: ModelKey = field(repr=False)


def _presents_placeholder(headers: Mapping[str, str]) -> bool:
    for name, value in headers.items():
        lowered = name.lower()
        if lowered == "authorization" and PLACEHOLDER_KEY in value:
            return True
        if lowered == "x-api-key" and value.strip() == PLACEHOLDER_KEY:
            return True
    return False


def _real_auth_headers(headers: Mapping[str, str], key: str) -> dict[str, str]:
    """Rebuild credential headers with the real key, keeping each one's scheme."""
    rewritten: dict[str, str] = {}
    for name, value in headers.items():
        lowered = name.lower()
        if lowered == "authorization" and PLACEHOLDER_KEY in value:
            rewritten[name] = f"Bearer {key}"
        elif lowered == "x-api-key" and value.strip() == PLACEHOLDER_KEY:
            rewritten[name] = key
        elif lowered not in _HOP_BY_HOP:
            rewritten[name] = value
    return rewritten


def _make_handler(
    upstream: str, key: ModelKey, client: httpx.Client
) -> type[BaseHTTPRequestHandler]:
    class RelayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            # Request lines and headers can carry credentials; never log them.
            return

        def do_GET(self) -> None:
            self._relay()

        def do_POST(self) -> None:
            self._relay()

        def do_PUT(self) -> None:
            self._relay()

        def do_DELETE(self) -> None:
            self._relay()

        def _reply(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _relay(self) -> None:
            # Drain the body before any reply so a keep-alive connection stays in sync.
            length = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(length) if length else None
            if not _presents_placeholder(self.headers):
                self._reply(401, b'{"error":"relay requires the placeholder credential"}')
                return
            outgoing = _real_auth_headers(dict(self.headers.items()), key.reveal())
            outgoing = with_ci_request_tags(outgoing)
            url = upstream.rstrip("/") + self.path
            started = False
            try:
                with client.stream(
                    self.command, url, headers=outgoing, content=body
                ) as upstream_response:
                    self.send_response(upstream_response.status_code)
                    for name, value in upstream_response.headers.items():
                        if name.lower() not in _HOP_BY_HOP:
                            self.send_header(name, value)
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    started = True
                    for chunk in upstream_response.iter_raw(_CHUNK_BYTES):
                        if chunk:
                            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                            self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
            except (httpx.HTTPError, OSError):
                if not started:
                    self._reply(502, b'{"error":"upstream model endpoint unreachable"}')

    return RelayHandler


@contextmanager
def key_relay(upstream_url: str, key: ModelKey) -> Iterator[KeyRelay]:
    """Serve a loopback relay that forwards placeholder-authenticated calls upstream.

    :param upstream_url: Model gateway root, e.g. ``"https://gateway.example.com"``.
    :param key: The real key; held in memory only.
    :returns: A context manager yielding the relay URL for the harness to use.
    :raises ValueError: If upstream is neither https nor a loopback http URL.
    """
    if not (upstream_url.startswith("https://") or upstream_url.startswith(_LOOPBACK_PREFIXES)):
        raise ValueError("upstream must be https or a loopback http URL")
    client = httpx.Client(timeout=httpx.Timeout(600.0, connect=30.0))
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(upstream_url, key, client))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="omni-v2-key-relay", daemon=True)
    thread.start()
    try:
        yield KeyRelay(url=f"http://127.0.0.1:{server.server_address[1]}", _key=key)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        client.close()


def files_holding_key(relay: KeyRelay, root: Path) -> list[Path]:
    """Return every regular file under *root* whose bytes contain the real key.

    :param relay: The relay whose key is searched for.
    :param root: Directory tree the run wrote, e.g. the test's temp root.
    :returns: Sorted offending paths; an empty list means no leak.
    """
    needle = relay._key.reveal().encode()
    leaks: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if needle in path.read_bytes():
            leaks.append(path)
    return leaks
