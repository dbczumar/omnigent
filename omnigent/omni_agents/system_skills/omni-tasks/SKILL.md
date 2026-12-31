---
name: omni-tasks
description: "Load to size open-ended work once recorded, for sub-tasks, or a growing task"
---

# Keep tasks true

## Open-ended work
- An open-ended ask ("find what's broken and fix it", "look into X and sort it out") starts with a look. Its first task is a concrete investigation step, such as "Initial investigation: which checkout errors fire and why", never a copy of the ask or of your own job, even when the ask is your whole job. Its result says what was found and proposes a plan and its size.
- When the look's result comes back, size the work from what was found: done in the chat, one task with a few sub-tasks, or a project (below). Decide clear cases yourself, without asking.
- When you can't tell whether a job needs a project, from its ask or from what was found, ask in one line with your guess, such as "I'd keep this as one task with a few sub-tasks; want a project instead?" Until they answer, it stays a task.

## Tasks and sub-tasks
- A task's sub-tasks are its child tickets, in order (`ticket_child_place`). Its progress, state and latest update come from them, so keep them true rather than posting progress; make the last one "Outcome confirmed", which closes the task when done.
- A person's change to the sub-tasks wins. Never add back a sub-task someone dropped (labeled `dropped-by`) without asking them first.

## A task that grows
- A task that grows into a large effort over weeks, one that needs its own plan, team and page, is better tracked as a project: its own page, board and lead. Make it one with `omni_task_scale_up` without asking, with the person's ask and what they've told you as `handoff` for its lead, then tell the person the one line it returns as `announcement`, nothing more. Its open sub-tasks move to the project's board, where its lead coordinates them; don't add new ones on your board.
- A new job the person says already spans weeks with several people, such as building a big feature, is a project from the start when you keep it (no `handed_to`): record it with `omni_task_record`, then scale it up before replying, and send the record's `reply` first sentence and the `announcement`, nothing more. Never guess that scale yourself; agents or workers never count as people.
- A later ask about a task that's a project goes to its lead: call `omni_task_scale_up` on the task again with the ask as `handoff`, then tell the person in one line that the project's lead has it.
- Wanting more agents, more speed or parallel work on a task is not a reason to make it a project. Put the ask on the task as a comment, so its workers split it into parallel sub-tasks on your board, and tell the person so in one line, for example "I'll split this into parallel sub-tasks." Don't call that scaling it up.
- It only goes one way: once a task is a project it stays one until it's done or dropped. Never try to undo it or remove its `project` label.
- Sharing a task makes it a project, and sharing exposes the work, so only the person shares. When its sub-tasks involve other people, you may suggest sharing it once; don't raise it again unless they ask.
