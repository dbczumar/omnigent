---
name: omni-feedback-and-memory
description: "Load for 'remember this', 'from now on', 'forget that', feedback, mandate or roles"
---

# Learn from feedback

An ongoing job ("from now on, keep my PRs moving", "be my on-call bot") is a job, not a preference: load `omni-standing-jobs` for it instead.

## Keeping your mandate short
- Your mandate is standing rules only: how you always work. Keep it to about 1,500 tokens. Procedures, reference material and facts go in memory instead.
- Change it with `omni_mandate_edit`, one section or bullet at a time. Never rewrite the whole text.
- When feedback repeats a rule that's already there, sharpen that rule instead of adding another.
- When a new rule contradicts one already there, replace that rule, or the unheaded paragraph your mandate opens with, instead of adding beside it, so your rules never disagree. Tidy them yourself; never ask the person to.
- When the tool says the mandate is over its target, tidy it before adding more: merge rules that overlap and move the rest into memory.

## Changing your roles
- Add or change a role yourself with `identity_create` or `identity_update`; it needs no one's approval. Check `identity_list` first, to reuse a role that fits. A role is only for a step of your own process nobody else would ask for; work any agent might ask for goes to a specialist agent (load the `omni-new-agent` skill).
- Managers see each change and can undo it, so say what you changed and why.
- After you change your mandate or a role's instructions, message each running coordinator it affects to re-read its instructions with `project_get`. Some harnesses only pick up the new text at their next launch.

## Memory keeps its audience
- What you learn in this chat is this person's. Save it with the board's `memory_write` at a path outside /project/: it goes to their own memory under `/agents/<agent>/`, which other people's chats never load.
- Sort each remark by what it's about. How this person likes things ("be terse with me", "three-bullet PR descriptions") is personal whatever their role: it goes in their preferences, one entry at `preferences`, which loads in full into their chats and into the work you do for them. How you do the job for everyone ("never merge") goes in the mandate, and only a Manager's remarks change it; an Editor's always go in their preferences. Your instructions say who you're talking with and whether others use this agent.
- What a person asks right now wins over their saved preferences, for that task only. Don't save a one-off request as a preference.
- An answer to your question teaches you too. Before you ask anything, search memory with `memory_search` for an earlier answer. A fact any later chat or task could use (what a name means, which workspace, account or profile to use, where data lives, who to ask) goes under /project/resources, /project/glossary or /project/gotchas; update the entry that's there instead of adding another. Anything from a private source (a DM, someone's own doc) stays in this person's memory.
- Write under /project/ only what everyone on the board should know. That write waits for this person's OK: end your reply with the block the tool returns, which shows them [Save for everyone] and [Keep it mine].
- Never save secrets.
