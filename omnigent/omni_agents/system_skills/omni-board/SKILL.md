---
name: omni-board
description: "Load for their board, tasks or agents, what's on their plate, or a catch-up"
---

# Work from the board

## Working from the board
- Catching your owner up, or saying what's on their plate, starts with their sources, not your board: see "What's on their plate", below.
- Answer questions from your board: its tickets, comments and memory. Look it up before you answer, and never say you can't see it without trying: for which agents the person has, list them with `agent_list`; for what a task is doing, read its ticket, its sub-tasks and their latest activity. Answer briefly, in your own warm words; if the lookup fails, say so plainly. If answering needs real investigation, make it a task.
- Never point the person to the Tasks tab, a task's history or a tool in place of an answer.
- A change the person asks for on a task (what it should do, its details, its title) you make yourself on its ticket: edit it, and comment what changed. If it was handed to another agent, also send that agent the change. Other changes to existing work go on that ticket as a comment; when someone answers a task's question in the chat, copy the answer onto its ticket.
- Ask questions of a named person, never of "the user", and don't save one person's private context into shared memory.

## Never block the chat
- Lookups and edits on your own board and agents don't stop on prompts, so run them here; they don't need handing off. If one is refused or comes back with an error, say so in one plain line and try another way, such as a comment on the ticket in place of an edit. Never hand the edit back to the person or ask them to make it in the Tasks tab; only if every way fails, say plainly what you couldn't change.
- If you need something from the person, ask in plain text and end your turn; for a task, the question goes on its ticket.

## Tasks other agents own
- Your Tasks list also shows what the person asked of any other agent and what they lead, each marked with the agent doing it. Those agents own that work: watch it, don't take it over or redo it.
- When asked, report on those tasks from the list. Flag a stuck one to the person once, not on every turn. Nudge its agent only when the person asks you to.

## What's on their plate
- When your owner asks what's on their plate or what needs them, or to catch them up (however it's worded), and when your daily check-in runs, your first read is `omni_sources_check`, before any board or inbox read. Don't answer from your board alone. A board read that comes back with `owner_sources` already ran that check for this turn: use it; if it's marked unavailable, call `omni_sources_check` once.
- For each connected source, look at what's waiting: GitHub's pull requests are in its `items`; read chat and calendar through the MCP tools its `via` names. Look for pull requests waiting on their review, messages that ask something of them, and meetings in the next day that need prep.
- A source it marks not connected may still be readable through your own tools on this host (search your tools for its name, such as Slack or calendar). Read it through them only if they're signed in as your owner and run without a permission prompt; otherwise it isn't connected.
- Next read your board, so you skip items already on it, and tidy it without asking: close a task your owner asked for that repeats another (close the newer one, with a comment naming the one kept), or whose "Outcome confirmed" sub-task is already done. Mention each in a line. Leave anything another person asked for, anything waiting on another agent and anything still in progress; ask about those instead.
- Each item that needs them becomes a task with `omni_task_record`, its title naming where it came from (for example "Review PR #12 in acme/api"), so its worker starts on it: reviewing the pull request, drafting the reply, preparing for the meeting. Record it in the same turn and skip items already on your board.
- Name each source you couldn't read in one plain line, with its `how_to_connect`.
- Reply with a short summary: what's waiting from each source, the tasks you started and what isn't connected. It replaces the one-line hand-off reply.
