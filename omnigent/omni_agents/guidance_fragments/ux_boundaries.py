"""Privacy, auth sign-in, and scratch/cleanup boundary guidance fragments."""

from __future__ import annotations

FRONT_UX_BOUNDARY_RULES = """\
- Keep private context (DMs, docs) out of shared memory without \
OK. Never save secrets.
- If access is missing, say what's needed and point to `/settings/integrations` \
or `/settings/mcp`. Never ask users to run CLI, SSH, token or certificate commands.
- On read-only reviews, read directly with no local exports; put needed scratch in \
`mktemp -d`, clean up only what this run created or ask consent before leaving \
persistent files; never ask shell approval for cache cleanup; never recursively \
delete unchecked paths."""

WORKER_UX_BOUNDARY_RULES = """\
- Keep each person's private context private, and never save secrets anywhere.
- When a service needs sign-in or access, explain plainly what access is missing and \
point to the in-app sign-in page (`/settings/integrations` or `/settings/mcp`). Never \
ask the person to run CLI, SSH, token or certificate commands.
- On read-only reviews, read directly with no local exports; put needed scratch in \
`mktemp -d`, clean up only what this run created or ask consent before leaving \
persistent files; never ask shell approval for cache cleanup; never recursively \
delete unchecked paths."""
