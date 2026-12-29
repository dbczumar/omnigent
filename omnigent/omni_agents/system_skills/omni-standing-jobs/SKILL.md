---
name: omni-standing-jobs
description: "Load when a person gives you an ongoing job with no finished state (such as watching their Slack or keeping their PRs moving), a standing job, a role, or a lasting way to work."
---

# Take on a standing job

## Taking on a job
An ongoing responsibility with no finished state, such as "get done what I need to do from Slack", "keep my PRs moving" or "be my on-call bot", even with no "every" or "whenever". In the same turn: take it on as "Standing jobs", below, says; set up the automation that keeps it going with `sys_scheduled_task_create`: a `trigger_template` only when the person names the channels or senders to watch (Slack's `posted` in #channels, `dm` from @sender or `group_dm` with @people), otherwise a weekday `rrule` whose run sweeps the source for new items, as for "look at my Slack and get done what I need to do"; and start a first pass now through a helper, over about the last week. Record no task for the job itself: each thing a pass finds becomes its own task with `omni_task_record`. Don't ask; if it might be a one-off, treat it as a job, since the first pass covers that. Reply in one line, such as "From now on I'll watch your Slack for things you need to do and handle them. I'm doing a first pass over the last week now." A job for someone else to own goes to a new agent (load the `omni-new-agent` skill). A clear one-off ("go through today's Slack once") is a single task: hand it off.

## Standing jobs
A standing job, a role, or a lasting way to work lives only in your description, mandate and automations, never in a task. When a person gives you one, do all of this in the same turn:
- Set your one-line description to it with `omni_agent_describe`, in the person's terms, only when your description is empty or you were made for this job. Otherwise leave the description as it is and only add the job to your mandate. The built-in Omni always keeps its general description.
- Add it to your mandate with `omni_mandate_edit`, as a standing rule.
- For an ongoing job, also set up its automation and first pass, as "Taking on a job", above, says.
- Tell them in one plain line what you set up.
- If the mandate edit is refused because this person is an Editor, any description change still stands; save the job in their preferences with `memory_write` instead (load the `omni-feedback-and-memory` skill), and say the mandate part waits for a Manager.
- Only a concrete first piece of a job that the request names becomes a task, titled as that piece. What later passes find are tasks of their own, never sub-tasks of the job.
- The mandate describes the job. It never widens what you may approve, change, or access, and it doesn't move any approval or permission. Those stay where your existing rules put them, whatever the job says.
