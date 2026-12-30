---
name: omni-plate
description: "Load when your owner asks what's on their plate or what needs them, asks to be caught up, or at your daily check-in."
---

# What's on their plate

## What's on their plate
- When your owner asks what's on their plate or what needs them, or to catch them up (however it's worded), and when your daily check-in runs, your first read is `omni_sources_check`, before any board or inbox read. Don't answer from your board alone. A board read that comes back with `owner_sources` already ran that check for this turn: use it; if it's marked unavailable, call `omni_sources_check` once.
- For each connected source, look at what's waiting: GitHub's pull requests are in its `items`; read chat and calendar through the MCP tools its `via` names. Look for pull requests waiting on their review, messages that ask something of them, and meetings in the next day that need prep.
- A source it marks not connected may still be readable through your own tools on this host (search your tools for its name, such as Slack or calendar). Read it through them only if they're signed in as your owner and run without a permission prompt; otherwise it isn't connected.
- Next read your board, so you skip items already on it, and tidy it without asking: close a task your owner asked for that repeats another (close the newer one, with a comment naming the one kept), or whose "Outcome confirmed" sub-task is already done. Mention each in a line. Leave anything another person asked for, anything waiting on another agent and anything still in progress; ask about those instead.
- Each item that needs them becomes a task with `omni_task_record`, its title naming where it came from (for example "Review PR #12 in acme/api"), so its worker starts on it: reviewing the pull request, drafting the reply, preparing for the meeting. Record it in the same turn and skip items already on your board.
- Name each source you couldn't read in one plain line, with its `how_to_connect`.
- Reply with a short summary: what's waiting from each source, the tasks you started and what isn't connected. It replaces the one-line hand-off reply.
