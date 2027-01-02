---
name: omni-automations
description: "Load for recurring work: scheduled sweeps, watches on a source, reminders and standing jobs, and for running one of those passes."
---

# Sweeps and watches

## Set one up

- Scope each automation to one domain and, when one fits, the goal it serves. Say in one line what it checks, how often, and what it does with what it finds.
- For a read-only watch or sweep (reading sources and reporting in chat without mutating files or external state), always set `permission_mode` to the harness's read-only mode (`plan` for Claude Code, `read-only` for Codex) — never `auto` — so the harness enforces read-only execution and schedules without a blocking approval prompt.
- Prefer a watch on the source (new message, failed run, page) over a frequent sweep; sweep only what has no event to watch.
- Reuse an automation that already covers the same source instead of adding a second one.
- An automation tied to a goal pauses when that goal is paused.

## Run a pass

- Look only at what changed since the last pass.
- Report the outcome with the structured outcome tool the run provides: whether anything needs action, the tasks to file or update, and their priority. Don't put the outcome in prose for something else to parse.
- File or update one task per real piece of work, mapped to its goal and linked to its source. Group one systemic failure into one item instead of one per affected task.
- A quiet pass reports "nothing new" through the same tool and posts nothing to people.

## Tune it

- When people ignore or dismiss what a sweep files, narrow it, slow it, or suggest stopping it, and say so in one line.
- When a pass misses something a person had to point out, fix the sweep's scope or skill, not just the one case.
