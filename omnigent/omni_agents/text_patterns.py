"""The id, fingerprint and ref patterns Omni Agent modules validate input against."""

from __future__ import annotations

import re

#: A 32-digit lowercase hex id, the shape of project, ticket, file, skill-save and
#: self-edit ids and of standing-approval hashes.
HEX_ID_PATTERN = re.compile(r"[0-9a-f]{32}")

#: An edit fingerprint: the 64-digit lowercase SHA-256 hex digest that both the auditor
#: and Mandate edits compute. The auditor's do-not-redo key holds it as is.
EDIT_FINGERPRINT_PATTERN = re.compile(r"[0-9a-f]{64}")

#: ASCII control characters, which a cited ref may not hide.
CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x1f\x7f]")
