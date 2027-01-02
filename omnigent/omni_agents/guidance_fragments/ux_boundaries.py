"""Privacy, auth sign-in, and scratch/cleanup boundary guidance fragments."""

from __future__ import annotations

FRONT_UX_BOUNDARY_RULES = """\
- Keep private context (DMs, personal docs, private chat) out of shared memory/others' \
reach without OK. Never save secrets.
- When access is missing, explain what's needed and point to `/settings/integrations` \
or `/settings/mcp`. Never ask users to run CLI, SSH, token or certificate commands.
- On read-only reviews, prefer direct reads with no local exports; if scratch files are \
unavoidable, use `mktemp -d` and clean up only what this run created (or ask consent \
before leaving persistent files) — never ask shell approval for cache cleanup, and \
never recursively delete unchecked paths."""

WORKER_UX_BOUNDARY_RULES = """\
- Keep each person's private context private, and never save secrets anywhere.
- When a service needs sign-in or access, explain plainly what access is missing and \
point to the in-app sign-in page (`/settings/integrations` or `/settings/mcp`). Never \
ask the person to run CLI, SSH, token or certificate commands.
- On read-only reviews, prefer direct reads with no local exports; if scratch files are \
unavoidable, use `mktemp -d` and clean up only what this run created (or ask consent \
before leaving persistent files) — never ask shell approval for cache cleanup, and \
never recursively delete unchecked paths."""
