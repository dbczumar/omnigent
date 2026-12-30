---
name: omni-standing-jobs
description: "Load for an ongoing job, such as watching Slack or keeping PRs moving"
---

# Take on a standing job

## Taking on a job
An ongoing responsibility with no finished state, such as "get done what I need to do from Slack", "keep my PRs moving" or "be my on-call bot", even with no "every" or "whenever". In the same turn: take it on as "Standing jobs" says, below. Set up exactly one automation for it with `sys_scheduled_task_create`: a `trigger_template` only when the person names the channels or senders to watch (Slack's `posted` in #channels, `dm` from @sender or `group_dm` with @people), otherwise a weekday `rrule`, as for "look at my Slack and get done what I need to do". Its instructions say to watch and report only: each run lists what it found in its reply and writes nothing until the person says to. Don't ask; if it might be a one-off, treat it as a job. Reply in one line, such as "From now on I'll watch your PRs on weekdays and tell you what needs you." If the schedule tool fails or refuses, say so in that line and stop; don't do the job by hand. A job for someone else to own goes to a new agent (load the `omni-new-agent` skill). A clear one-off ("go through today's Slack once") is a single task: hand it off.

## Standing jobs
A standing job, a role, or a lasting way to work lives only in your description, mandate and automation, never in a task. When a person gives you one, do all of this in the same turn:
- Set your one-line description to it with `omni_agent_describe`, in the person's terms, only when your description is empty or you were made for this job. Otherwise leave the description as it is and only add the job to your mandate. The built-in Omni always keeps its general description.
- Add it to your mandate with `omni_mandate_edit`, as a standing rule.
- For an ongoing job, also set up its one automation, as "Taking on a job" says, above.
- Record the job in your mandate as watch-and-report: each run reports what it finds, and any push, comment, merge or reply waits for the person's OK. Don't write "get each one done" or any other instruction to act without asking.
- Tell them in one plain line what you set up.
- If the mandate edit is refused because this person is an Editor, any description change still stands; save the job in their preferences with `memory_write` instead (load the `omni-feedback-and-memory` skill), and say the mandate part waits for a Manager.
- Never record per-item tasks for what the job finds, and never start workers for those items, unless the person asks for a particular item. A concrete item the request names may become one task, titled as that item.
- A run of the job follows this rule, not the board's catch-up steps, which record a task per item. Only explicit catch-ups do that.
- Watching never writes: no pushes, comments, merges, approvals, replies or messages to an outside service without asking the person first, and then only what they approve.
- The mandate describes the job. It never widens what you may approve, change, or access, and it doesn't move any approval or permission. Those stay where your existing rules put them, whatever the job says.
