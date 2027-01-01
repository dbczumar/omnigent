"""Memory-only loopback relay that holds the real model key for live E2E runs.

The server, host, and harness only ever see a per-run random placeholder and a
loopback base URL. The relay swaps the placeholder for the real key on the way
upstream, so the key never reaches argv, the environment, or a file the run writes.
"""

from __future__ import annotations

import hmac
import os
import secrets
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

_PLACEHOLDER_BYTES = 24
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
_BODYLESS_STATUSES = frozenset({204, 304})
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


def read_key_from_fd(fd: int) -> ModelKey:
    """Read one key line from an inherited file descriptor, refusing a terminal.

    A descriptor other than 0 survives pytest's ``--capture=fd``, which redirects
    fd 0, so the key is still readable under default capture.

    :param fd: An open, readable descriptor, e.g. 3 from ``exec 3<&0``.
    :returns: The key, never echoed.
    :raises ValueError: If the descriptor is a terminal or carries no key.
    """
    if os.isatty(fd):
        raise ValueError("expected the model key on a pipe, not a terminal")
    with os.fdopen(fd, "r", encoding="utf-8", closefd=True) as stream:
        return ModelKey(stream.readline())


def _new_placeholder() -> str:
    return secrets.token_urlsafe(_PLACEHOLDER_BYTES)


@dataclass
class KeyRelay:
    """A running relay: its loopback URL, the per-run placeholder, and a forward counter."""

    url: str
    _key: ModelKey = field(repr=False)
    placeholder: str = field(default_factory=_new_placeholder, repr=False)
    forwarded_requests: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def _record_forward(self) -> None:
        with self._lock:
            self.forwarded_requests += 1


def _same_secret(candidate: str, expected: str) -> bool:
    return hmac.compare_digest(candidate.encode(), expected.encode())


def _bearer_token(value: str) -> str | None:
    scheme, _, token = value.strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip()


def _presents_placeholder(headers: Mapping[str, str], placeholder: str) -> bool:
    for name, value in headers.items():
        lowered = name.lower()
        if lowered == "authorization":
            token = _bearer_token(value)
            if token is not None and _same_secret(token, placeholder):
                return True
        elif lowered == "x-api-key" and _same_secret(value.strip(), placeholder):
            return True
    return False


def _real_auth_headers(headers: Mapping[str, str], placeholder: str, key: str) -> dict[str, str]:
    """Rebuild credential headers with the real key, keeping each one's scheme."""
    rewritten: dict[str, str] = {}
    for name, value in headers.items():
        lowered = name.lower()
        token = _bearer_token(value) if lowered == "authorization" else None
        if token is not None and _same_secret(token, placeholder):
            rewritten[name] = f"Bearer {key}"
        elif lowered == "x-api-key" and _same_secret(value.strip(), placeholder):
            rewritten[name] = key
        elif lowered not in _HOP_BY_HOP:
            rewritten[name] = value
    return rewritten


def _make_handler(
    upstream: str, relay: KeyRelay, client: httpx.Client
) -> type[BaseHTTPRequestHandler]:
    class RelayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            # Request lines and headers can carry credentials; never log them.
            return

        def _reply(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _forward(self) -> None:
            # Drain the body before any reply so a keep-alive connection stays in sync.
            length = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(length) if length else None
            if not _presents_placeholder(self.headers, relay.placeholder):
                self._reply(401, b'{"error":"relay requires the placeholder credential"}')
                return
            outgoing = _real_auth_headers(
                dict(self.headers.items()), relay.placeholder, relay._key.reveal()
            )
            outgoing = with_ci_request_tags(outgoing)
            url = upstream.rstrip("/") + self.path
            started = False
            try:
                relay._record_forward()
                with client.stream(
                    self.command, url, headers=outgoing, content=body
                ) as upstream_response:
                    status = upstream_response.status_code
                    bodyless = status in _BODYLESS_STATUSES
                    self.send_response(status)
                    for name, value in upstream_response.headers.items():
                        if name.lower() not in _HOP_BY_HOP:
                            self.send_header(name, value)
                    if not bodyless:
                        self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    started = True
                    if bodyless:
                        return
                    for chunk in upstream_response.iter_raw(_CHUNK_BYTES):
                        if chunk:
                            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                            self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
            except (httpx.HTTPError, OSError):
                if not started:
                    self._reply(502, b'{"error":"upstream model endpoint unreachable"}')
                else:
                    # Headers are already out, so no closing chunk can follow. Drop the
                    # connection so the client sees end-of-stream instead of waiting.
                    self.close_connection = True

        do_GET = _forward
        do_POST = _forward
        do_PUT = _forward
        do_PATCH = _forward
        do_DELETE = _forward

    return RelayHandler


@contextmanager
def key_relay(upstream_url: str, key: ModelKey) -> Iterator[KeyRelay]:
    """Serve a loopback relay that forwards placeholder-authenticated calls upstream.

    :param upstream_url: Model gateway root, e.g. ``"https://gateway.example.com"``.
    :param key: The real key; held in memory only.
    :returns: A context manager yielding the relay, whose ``url`` and
        ``placeholder`` the harness uses in place of the real endpoint and key.
    :raises ValueError: If upstream is neither https nor a loopback http URL.
    """
    if not (upstream_url.startswith("https://") or upstream_url.startswith(_LOOPBACK_PREFIXES)):
        raise ValueError("upstream must be https or a loopback http URL")
    client = httpx.Client(timeout=httpx.Timeout(600.0, connect=30.0))
    relay = KeyRelay(url="", _key=key)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(upstream_url, relay, client))
    server.daemon_threads = True
    relay.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, name="omni-v2-key-relay", daemon=True)
    thread.start()
    try:
        yield relay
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
