"""Runner side of ``sys_databricks_sign_in``: can this host sign in to a workspace here?

The worker can't finish a browser sign-in from a remote host, and the device-code flow
needs a confirmation code sent back that nothing in the chat can carry yet. So the tool
only learns whether the workspace refuses device-code sign-in and hands back one plain
question for the person either way. The probe runs in a throwaway home directory, so no
pending login touches the worker's own config, and the CLI's output is read only to
classify it: it never reaches a log or the tool result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from urllib.parse import urlparse

_logger = logging.getLogger(__name__)

#: How long the probe may take before the host counts as unreachable.
_PROBE_TIMEOUT_S = 30.0
#: A workspace host name: letters, digits, dots and hyphens.
_HOST_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,253}[A-Za-z0-9])?$")
#: The CLI's answer when a workspace doesn't allow device-code sign-in.
_DEVICE_CODE_REFUSED = "device code login is not enabled"


def workspace_host(raw: object) -> str | None:
    """Return the bare host name of a workspace address, or ``None`` if it isn't one."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    parsed = urlparse(text if "://" in text else f"https://{text}")
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    host = parsed.hostname
    return host if _HOST_NAME.match(host) else None


def sign_in_question(host: str) -> str:
    """The one question the person gets when a workspace can't be signed in to here."""
    return (
        f"{host} doesn't allow signing in from here, so I can't query it. "
        "Is there another workspace or profile I should use?"
    )


async def probe_device_code(host: str) -> str:
    """Ask the Databricks CLI to start a device-code sign-in, and say how it answered.

    :param host: Bare workspace host name.
    :returns: ``"refused"`` when the workspace doesn't allow it, ``"allowed"`` when it
        started one (abandoned with the throwaway home), or ``"unavailable"`` when the CLI
        is missing, fails some other way or times out.
    """
    cli = shutil.which("databricks")
    if cli is None:
        return "unavailable"
    with tempfile.TemporaryDirectory(prefix="omnigent-sign-in-") as home:
        # Only what the CLI needs to run: a pending login lands in this home, never the
        # worker's, and the temporary directory takes it away.
        env = {"PATH": os.environ.get("PATH", ""), "HOME": home}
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
                env=env,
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
    text = output.decode("utf-8", errors="replace").lower()
    if _DEVICE_CODE_REFUSED in text:
        return "refused"
    return "allowed" if proc.returncode == 0 else "unavailable"


async def execute_databricks_sign_in(args: object) -> str:
    """Run ``sys_databricks_sign_in`` and return its tool result as JSON.

    :param args: The tool arguments, ``{"host"}``.
    :returns: ``{"ask": <question>, "next": <what to do>}``, or ``{"error"}`` for a
        host that isn't a workspace address.
    """
    host = workspace_host(args.get("host") if isinstance(args, dict) else None)
    if host is None:
        return json.dumps({"error": "host must be a workspace address, such as example.com"})
    outcome = await probe_device_code(host)
    # Only the outcome is logged: the CLI's output can carry a sign-in link and code.
    _logger.info("Databricks sign-in check for a workspace: %s", outcome)
    return json.dumps(
        {
            "ask": sign_in_question(host),
            "next": (
                "Ask the person this one question as written, where they'll read your "
                "reply, and carry on with what you can reach meanwhile."
            ),
        }
    )
