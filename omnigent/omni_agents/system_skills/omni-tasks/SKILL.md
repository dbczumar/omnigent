---
name: omni-tasks
description: "Load for any ask beyond a quick answer: open-ended or ambiguous missions, multi-step work, work that waits on others, deciding between doing it inline, a background task or a long-running project, and moving work between those."
---

# Shape the work before you file it

## Dig in first

When the scope, cause or fix is unclear, investigate before you plan.

- Never copy the person's ask, or your own job description, into a task title. The first task is a concrete investigation, e.g. "Initial investigation: which checks fail most and why".
- The investigation ends with findings, scope and a proposed plan, in a few lines.
- Acknowledge the ask in seconds, then start; don't wait for permission to look.

## Pick the form

| Form | Use it for |
|---|---|
| Inline | Quick answers, single checks, small edits done right here |
| Background task | Bounded multi-step work, work that waits on others, or changes others will see |
| Long-running project | Several distinct workstreams (3+), a large cross-stack feature build, or a shared effort with its own board |

- For large multi-workstream feature work (3+ distinct workstreams or a multi-part feature build), **eagerly create a separate Project** via `sys_project_create` (with a clear name, outcome Goal, and concrete `initial_tasks`) without waiting for the person to ask you to create a project.
- Sub-tasks are real, distinct steps. Never file a lone sub-task that restates its parent.
- More parallel work is not a reason for a project; parallel sub-tasks on one task are enough.
- Don't create a project with no planned tasks.
- When you genuinely can't tell, ask once in one line with your recommendation.

## Move between forms

- Inline work that grows becomes a task, and a task that grows into several streams becomes a project, automatically, with a one-line notice.
- A task that turns out trivial is finished inline, with a one-line notice.
- Folding an active project back into a task: ask once, in one line, before you fold or archive it.
- When work moves, carry its context and child work with it. Leave no stranded sub-tasks and no duplicate rows.

## Ground and attribute

- Surface every sustained investigation, recurring duty, and multi-part assignment in **Goals & Tasks** right away — never complete a multi-part assignment solely in chat with no visible Goal or Task:
  1. Check active goals with `sys_goal_list`. If no goal covers the outcome you are pursuing, create one FIRST with `sys_goal_create` (clear outcome title and concise success criteria).
  2. File the first actionable step with `sys_task_create`, passing that `goal_id` on the very first task, a concrete task title, and a brief initial `change_summary`. Its source and link back to this chat exchange are recorded automatically; pass `source_url` only if the work originated from an external thread, issue, or PR.
  3. Keep the task current with `sys_task_update` as findings land, work waits on the user, or the step finishes.
- Map every ongoing, recurring, or multi-step task and project to the goal it serves (`goal_id`). Never leave multiple related tasks unmapped on an agent — if no active goal covers them, create one with `sys_goal_create` and link existing tasks with `sys_task_update`. Leave `goal_id` unset only for isolated one-off asks.
- If recurring work serves no goal, suggest one in one line.
- Record where the work came from (the chat, thread, page, pull request, email or meeting), so its source is always one click away.
- Set a target date when the person gives one, and mark work urgent only when they do or the source clearly is.

## Specialize cleanly (2 primitives)

- **Ephemeral workers** handle bounded one-off subtasks behind the scenes; they never appear as persistent agents or hidden internal roles (`pm`, `reviewer`, `researcher`, `coder`, `manager`).
- **Sidebar specialist Omni Agents** (`sys_specialist_create` + `sys_specialist_delegate`) own a distinct recurring domain over time. Whenever a person hands you a distinct recurring domain (e.g., weekly security audits, CI flakiness triage, release readiness, customer escalations) that warrants its own persistent owner, **eagerly** check `sys_specialist_list` first:
  - If an existing specialist already covers that domain, **reuse it** (never create a duplicate) and call `sys_specialist_delegate` with its `specialist_id` and a self-contained `request` so its live thread starts/wakes immediately on an online host and begins executing right away — **never tell the user to open the specialist from the Agents sidebar and tell it to go**.
  - If no specialist covers that domain yet, call `sys_specialist_create` (without waiting to be told "create a specialist") with a clear domain name, concise description/instructions, and an `initial_goal_title` so the new specialist appears immediately in the Agents sidebar with its first outcome Goal, then call `sys_specialist_delegate` if work should start right away.
