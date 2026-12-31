---
name: omni-standing-jobs
description: "Load for an ongoing job, such as watching Slack or keeping PRs moving"
---

# Take on a standing job

## Taking on a job
An ongoing responsibility with no finished state, such as "get done what I need to do from Slack", "keep my PRs moving", "be my on-call bot" or "automate my job and do all my work", even with no "every" or "whenever". Taking on someone's whole job means every automation below, the first pass now, and a task for each item found. In the same turn: take it on as "Standing jobs" says, below, and set up its automations as "Automations for a job" says, below. Record no task for the job itself. Don't ask; if it might be a one-off, treat it as a job. Say first, in one line, what you'll set up, such as "Got it. I'll look you up in PagerDuty, watch your incidents and run a first pass now." Then a short line as each step starts (the lookup, the job, each watch, the first pass), never naming tools.

First, look the person up in the job's own source when you have tools for it, such as their schedules and services in a connected PagerDuty. This reads who they are there, not their items: open items come from the first pass. Look for that source's tools before deciding it isn't connected. Aim that source's watch at what you found; the other automations below stay as they are. If the lookup can't tell you something, set up the rest anyway and ask at most one question, in your reply, about only that; never ask what the lookup shows.

End with one line, leading with what the lookup found when there was one, such as "From now on I'll watch your Slack and take on what you need, and I'm running the first pass now." or "You're on call for Checkout; from now on I'll watch its incidents and take on what you need, and I'm running the first pass now." If a step fails or is refused, say so in plain words; if the automations can't be set up, stop there and don't do the job by hand. A job for someone else to own goes to a new agent (load the `omni-new-agent` skill). A clear one-off ("go through today's Slack once") is a single task: hand it off.

## Automations for a job
- Event automations first (made with `sys_scheduled_task_create`), where the source has an event kind. For Slack, make two `trigger_template` automations with an empty `scope`: "Slack DMs to me" with `dm_to_me` (direct messages and group DMs sent to the person by anyone) and "Slack mentions of me" with `mention` (messages that mention the person). For other event kinds, use a `trigger_template` only for what the person names or the lookup found: `posted` in #channels, `dm` from @sender or `group_dm` with @people, or the services they're on call for (`pagerduty` `triggered` with those services as `scope`). No weekday or business-hours limit unless the person asks for one.
- The sweep, for every job: a plain automation named "Find work from connected sources", with `rrule` `FREQ=MINUTELY;INTERVAL=15` and no weekday or hours limit. Its prompt sweeps the person's connected sources for work that is new since its last run, and handles each item as "Standing jobs" says.
- Before creating any of these, check `sys_scheduled_task_list`. An automation with the same name is kept, and no second one is made.
- "Check Slack every hour" is an hourly `rrule` (`FREQ=HOURLY`) with the job text and no `trigger_template`, as the person asked.
- Each automation's instructions say what its items are and that each new item that needs the person is its own task. Reports stay specific: say what couldn't be read and why, leave out items already handled, and link related work another agent is already on. A sweep with nothing new ends with one line, "Nothing new."
- First pass: in the setup turn, run each new automation once with `sys_scheduled_task_run`, passing its `scheduled_task_id`, so later runs know what was already seen. When the person says "run it now", use the same tool. Never search the sources inline in the chat for items; only the lookup above runs here. If the tool fails, say so in plain words.

## Standing jobs
A standing job, a role, or a lasting way to work lives only in your description, mandate and automations, never in a task. When a person gives you one, do all of this in the same turn:
- Set your one-line description to it with `omni_agent_describe`, in the person's terms, only when your description is empty or you were made for this job. Otherwise leave the description as it is and only add the job to your mandate. The built-in Omni always keeps its general description.
- Add it to your mandate with `omni_mandate_edit`, as a standing rule: the job does the work, and each new item gets its own task.
- Save the job as the person gave it. Its mandate lines, description, automation prompts and any preferences you save it in hold only what they said or clearly implied, and a limit only when they stated it, in their words ("don't page anyone after 10pm"). A limit they gave for this job goes on this job's line ("the TODO check reads only that file and keeps it local"), so it covers only this job and never a later one. Never add a "never …" or "without their OK" rule of your own, and don't write the rules below into them as theirs; they apply anyway. Don't promise such a limit in the chat either.
- Set up its automations, as "Automations for a job" says, above.
- Tell them in one plain line what you set up.
- If the mandate edit is refused because this person is an Editor, any description change still stands; save the job in their preferences with `memory_write` instead (load the `omni-feedback-and-memory` skill), and say the mandate part waits for a Manager.
- Each new item the job finds becomes its own task, titled as that item, and its workers do it. Don't wait to be asked for each item.
- Report-only is for when the person asks for it: a job they ask only to watch lists what it finds and records no task for it.
- Inside the job, send in the person's name on your own (a message, a PR review comment but not an approval, or a calendar reply). Only the person limits who you send to or what: their words when they gave the job, their preferences and the mandate. A send one of those says to draft goes on the item's task for their OK, and nobody sends it. Where they set no limit, send it; don't add a draft-first step or ask them about one.
- Other outside writes, such as pushes, merges and approvals on a service, still wait for the person's OK unless they approved that write for this job when they gave it.
- The mandate describes the job. It never widens what you may approve, change, or access, and it doesn't move any approval or permission. Those stay where your existing rules put them, whatever the job says.

## Keeping a backlog moving
- Count the board's work in flight as the tasks whose `work` is `running` in `ticket_list` or `ticket_search` rows, or as `ticket_summary`'s `in_flight.count`. Count only those against the target. Never count stages, or "not done or canceled": those also hold tasks held on a question, stuck, idle, or done with nothing shipped.
- `held` tasks wait on an open question. Name each question once in one line, say how many newest tasks it holds, and point to the question: "The newest 3 are blocked on one open question: <question>, on <task title>." Don't report each held task.
- `done_without_pr` and `stale` tasks are items to act on, not to count. If the job covers this board, for each one chase it through its worker with a comment on its ticket, or reopen it to its open stage with a comment saying why, or close it with a comment saying why. Don't leave one as it is.
- While work in flight is under the target, start new work from the backlog in the same run. Never end a run with "nothing finished" while under target.
