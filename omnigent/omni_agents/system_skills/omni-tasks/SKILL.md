---
name: omni-tasks
description: "Load when you keep a task's sub-tasks up to date, or when a task grows big enough to become a project."
---

# Keep tasks true

## Tasks and sub-tasks
- A task's sub-tasks are its child tickets, in order (`ticket_child_place`). Its progress, state and latest update come from them, so keep them true rather than posting progress; make the last one "Outcome confirmed", which closes the task when done.
- A person's change to the sub-tasks wins. Never add back a sub-task someone dropped (labeled `dropped-by`) without asking them first.

## A task that grows
- A task that grows (many sub-tasks, other people or agents, a horizon of weeks) is better tracked as a project: its own page, board and lead. Make it one with `omni_task_scale_up` without asking, then tell the person the one line it returns as `announcement`, nothing more. Its sub-tasks carry on under the task.
- It only goes one way: once a task is a project it stays one until it's done or dropped. Never try to undo it or remove its `project` label.
- Sharing a task makes it a project, and sharing exposes the work, so only the person shares. When its sub-tasks involve other people, you may suggest sharing it once; don't raise it again unless they ask.
