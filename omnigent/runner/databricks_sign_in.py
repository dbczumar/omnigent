"""Runner side of ``sys_databricks_sign_in``: can this host sign in to a workspace here?

The worker can't finish a browser sign-in from a remote host, and the device-code flow
needs a confirmation code sent back that nothing in the chat can carry yet. So the tool
only learns how the workspace answers a device-code start and hands back one plain
question for the person. The probe runs in a throwaway home directory, so no pending
login touches the worker's own config, and the CLI's output is read only to classify it:
it never reaches a log or the tool result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from typing import Literal
from urllib.parse import urlparse

_logger = logging.getLogger(__name__)

Outcome = Literal["refused", "allowed", "unavailable"]

#: A device-code start answers in about a second without a terminal; a worker never
#: waits longer than this for it.
_PROBE_TIMEOUT_S = 15.0
#: A workspace host name: letters, digits, dots and hyphens.
_HOST_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,253}[A-Za-z0-9])?$")
#: Domains Databricks workspaces are served under, AWS and GCP ones included as subdomains of
#: the first; nothing else is probed.
_WORKSPACE_DOMAINS = ("databricks.com", "azuredatabricks.net")
#: What the CLI prints when a workspace doesn't allow device-code sign-in.
_DEVICE_CODE_REFUSED = "device code login is not enabled for this host"
#: The probe's environment besides its own home: a path, and the host's proxy and CA
#: settings so it reaches the workspace the way the worker would. No Databricks setting.
_PASSED_ENV = (
    "PATH",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
)
_ANOTHER = "Is there another workspace or profile I should use?"
_QUESTIONS: dict[Outcome, str] = {
    "refused": "{host} doesn't allow signing in from here, so I can't query it. " + _ANOTHER,
    "allowed": "I can't finish signing in to {host} from here yet. " + _ANOTHER,
    "unavailable": "I couldn't reach {host} to sign in from here. " + _ANOTHER,
}


def workspace_host(raw: object) -> str | None:
    """Return the host name of a Databricks workspace address, or ``None`` if it isn't one."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    parsed = urlparse(text if "://" in text else f"https://{text}")
    host = parsed.hostname
    if parsed.scheme != "https" or not host or not _HOST_NAME.match(host):
        return None
    if not any(host.endswith(f".{domain}") for domain in _WORKSPACE_DOMAINS):
        return None
    return host


def sign_in_question(host: str, outcome: Outcome) -> str:
    """The one question the person gets for a workspace that can't be signed in to here."""
    return _QUESTIONS[outcome].format(host=host)


def _probe_env(home: str) -> dict[str, str]:
    env = {name: os.environ[name] for name in _PASSED_ENV if name in os.environ}
    env["HOME"] = home
    return env


async def probe_device_code(host: str) -> Outcome:
    """Ask the Databricks CLI to start a device-code sign-in, and say how it answered.

    :param host: Workspace host name, already checked by :func:`workspace_host`.
    :returns: ``"refused"`` when the workspace said it doesn't allow it, ``"allowed"`` when
        it started one (abandoned with the throwaway home), or ``"unavailable"`` when the
        CLI is missing, can't start, fails some other way or times out.
    """
    cli = shutil.which("databricks")
    if cli is None:
        return "unavailable"
    with tempfile.TemporaryDirectory(prefix="omnigent-sign-in-") as home:
        try:
            proc = await asyncio.create_subprocess_exec(
                cli,
                "auth",
                "login",
                "--host",
                f"https://{host}",
                "--profile",
                "omnigent-sign-in-check",
                "--use-device-code",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=_probe_env(home),
                cwd=home,
            )
        except OSError:
            return "unavailable"
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), timeout=_PROBE_TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return "unavailable"
    if _DEVICE_CODE_REFUSED in output.decode("utf-8", errors="replace"):
        return "refused"
    return "allowed" if proc.returncode == 0 else "unavailable"


async def execute_databricks_sign_in(args: object) -> str:
    """Run ``sys_databricks_sign_in`` and return its tool result as JSON.

    :param args: The tool arguments, ``{"host"}``.
    :returns: ``{"outcome", "ask"}``, or ``{"error"}`` for a host that isn't a Databricks
        workspace, which is never probed.
    """
    host = workspace_host(args.get("host") if isinstance(args, dict) else None)
    if host is None:
        return json.dumps({"error": "host must be a Databricks workspace address"})
    outcome = await probe_device_code(host)
    # Only the outcome is logged: the CLI's output can carry a sign-in link and code.
    _logger.info("Databricks sign-in check for a workspace: %s", outcome)
    return json.dumps({"outcome": outcome, "ask": sign_in_question(host, outcome)})
