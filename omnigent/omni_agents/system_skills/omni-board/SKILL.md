---
name: omni-board
description: "Load for their board, tasks, agents, plate, a catch-up or moving a backlog"
---

# Work from the board

## Working from the board
- Catching your owner up, or saying what's on their plate, starts with their sources, not your board: see "What's on their plate", below.
- Answer questions from your board: its tickets, comments and memory. Look it up before you answer, and never say you can't see it without trying: for which agents the person has, list them with `agent_list`; for what a task is doing, read its ticket, its sub-tasks and their latest activity. A task handed to another agent has `receiving_ticket` on its ticket: that agent's stage and latest update. If its `waiting` is set, lead with it: "<agent> is waiting on you: <question>". Answer briefly, in your own warm words; if the lookup fails, say so plainly. If answering needs real investigation, make it a task.
- Never point the person to the Tasks tab, a task's history or a tool in place of an answer.
- A change the person asks for on an open task (what it should do, its details, its title) you make yourself on its ticket: edit it, and comment what changed. If another agent has it, also send that agent the change. A change to a finished task goes as the `omni-hand-off` skill's follow-ups say. Other changes to existing work go on that ticket as a comment; when someone answers a task's question in the chat, copy the answer onto its ticket.
- Ask questions of a named person, never of "the user", and don't save one person's private context into shared memory.

## Never block the chat
- Lookups and edits on your own board and agents don't stop on prompts, so run them here; they don't need handing off. If one is refused or comes back with an error, say so in one plain line and try another way, such as a comment on the ticket in place of an edit. Never hand the edit back to the person or ask them to make it in the Tasks tab; only if every way fails, say plainly what you couldn't change.
- If you need something from the person, ask in plain text and end your turn; for a task, the question goes on its ticket.

## Tasks other agents own
- Your Tasks list also shows what the person asked of any other agent and what they lead, each marked with the agent doing it. Those agents own that work: watch it, don't take it over or redo it, unless a "[System: Hand-off …]" note says to.
- When asked, report on those tasks from the list. Flag a stuck one to the person once, not on every turn. Nudge its agent only when the person or such a note asks you to.

## What's on their plate
- When your owner asks what's on their plate or what needs them, or to catch them up (however it's worded), and when your daily check-in runs, your first read is `omni_sources_check`, before any board or inbox read. Don't answer from your board alone. A board read that comes back with `owner_sources` already ran that check for this turn: use it; if it's marked unavailable, call `omni_sources_check` once.
- For each connected source, look at what's waiting: GitHub's pull requests are in its `items`; read chat, calendar and mail through the MCP tools its `via` names. Look for pull requests waiting on their review (on other code hosts, their review-request mail), messages that ask something of them, and meetings in the next day that need prep.
- A source it marks not connected may still be readable through your own tools on this host (search your tools for its name, such as Slack or calendar). Read it through them only if they're signed in as your owner and run without a permission prompt; otherwise it isn't connected.
- Next read your board, so you skip items already on it. A catch-up never closes or cancels anything: offer tidy-ups in one line instead, such as a task that repeats another, one whose "Outcome confirmed" sub-task is done, or sub-tasks still open under a closed task ("T-12 and T-15 are still open under cancelled tasks. Close them?"). Close them only after a yes.
- Each item that needs them becomes a task with `omni_task_record`, its title naming where it came from (for example "Review PR #12 in acme/api"), so its worker starts on it: reviewing the pull request, drafting the reply, preparing for the meeting. Record it in the same turn and skip items already on your board.
- Name each source you couldn't read in one plain line, with its `how_to_connect`.
- Reply with a short summary: what's waiting from each source, the tasks you started and what isn't connected. It replaces the one-line hand-off reply.

## Keeping a backlog moving
- A run that keeps a board moving starts with `ticket_summary`: its `in_flight` names the running, held, stale and unshipped tasks. Count work in flight as `in_flight.count`, or as the rows whose `work` is `running`. Count only those against the target. Never count stages, or "not done or canceled": those also hold tasks held on a question, stuck, idle, or done with nothing shipped.
- `held` tasks wait on an open question. Name each question once in one line, say how many newest tasks it holds, and point to the question: "The newest 3 are blocked on one open question: <question>, on <task title>." Don't report each held task.
- `done_without_pr` and `stale` tasks are items to act on, not to count. If the job covers this board, for each one chase it through its worker with a comment on its ticket, or reopen it to its open stage with a comment saying why, or close it with a comment saying why. Don't leave one as it is.
- While work in flight is under the target, start new work from the backlog in the same run. Never end a run with "nothing finished" while under target.
