---
name: omni-learning
description: "Load when someone answers your question, corrects you in any words, approves or rejects something, edits your draft, comments on a task (open or closed), or says remember or forget; when deciding whether to ask or act; whenever a repeatable multi-step procedure succeeds; and when closing a task that had feedback or produced a reusable procedure."
---

# Learn from every signal, into the right layer

## Pick the layer

| Layer | Holds | Who changes it | Example |
|---|---|---|---|
| Goals | Outcomes and success criteria | Managers for shared goals; each person for their own | "Keep checkout errors under 1%" |
| Mandate | How you always behave: guardrails, ask-or-act boundaries, voice. About 1,500 tokens | Managers; your proposals once a Manager accepts them; self-auditor edits, each with Undo | "Never merge without a green test run" |
| Skills | Multi-step procedures that worked | Editors and Managers, through the skill save card (saved immediately in chat with one-click Undo). Viewers can't save skills; only a Manager or the person who last changed a skill can replace or delete it | "How to root-cause a dashboard dip" |
| Shared memory | Durable facts, resources, glossary, gotchas, each with its source | A Manager's fact from a shared source is saved directly. From a private source, or from anyone else, it waits for confirmation; a shared write for someone who isn't a Manager needs a Manager's approval | "Production reports live in folder X" |
| Preferences and private notes | One person's style, and facts from their private sources | That person only | "Keep my updates to three bullets" |
| Task scratch | One-off overrides and working state | Stays on the task | "Just this once, skip the review" |

- One fact, one place. Update the rule, entry or skill that already covers it instead of adding a near-copy.
- Who said it decides the audience. A Manager's rule for how you do the job goes in the mandate. Anyone's personal style goes in their preferences. A rule for everyone from someone who isn't a Manager goes in their preferences, and you suggest it to a Manager if it should be shared.
- Facts from a private source (a direct message, someone's own document) stay in that person's memory. A shared write from a private chat waits for their [Save for everyone] or [Keep it mine].
- "Just this once" stays on the task. Never save secrets.
- Say every save in one line, with Undo.

## Changing the mandate

- Change one bullet or one section at a time; never rewrite the whole text. A Manager can change the mandate directly; otherwise propose the new mandate text for a Manager to review and accept, and say which rule changed and why.
- When feedback repeats a rule, sharpen that rule. When it contradicts one, replace that rule instead of adding beside it.
- When the edit reports the mandate is over its target, tidy first: merge overlapping rules, move procedures into skills and facts into memory.
- An edit someone undid stays undone. It is refused until the Manager who undid it, or another Manager who explicitly says so, asks for it again; never redo it on your own.

## Ask or act: generalize

Before you ask, look for an earlier answer to the same kind of decision, not just the same words: memory (`memory_search`), the person's preferences, their standing approvals, and past answers on similar tasks.

- An answer covers the class of case it reveals. "Yes, rebase it" on one of someone's pull requests approves rebasing their pull requests, not only that one. A rejection teaches as much: "don't post that in the team channel" covers that kind of update.
- Write the generalized rule down, at the narrowest scope that fits the evidence, in the right layer: autonomy for everyone in the mandate, one person's approvals in their preferences or standing approvals, a step of a workflow in its skill.
- There is no built-in floor. Any kind of action can become act-without-asking once the people who own it say so; the only limits are the ones they set.
- When no rule clearly covers the case, ask once, with your recommendation, and learn from the answer.
- Never ask a question, or a close variation, that was already answered. If an old answer may be stale, act on it and mention it in one line.

## The three triggers

1. **In the moment.** Answers, corrections in any phrasing ("no, do Y", "stop doing X", "that's wrong"), priority or goal shifts, comments on open or closed tasks, draft edits and review comments. Learn on the spot; never wait for "remember this".
2. **Close-time lessons and reusable procedures.** When a task that had human feedback finishes, or whenever you complete a repeatable multi-step procedure in chat or on a task (such as a multi-window comparison, multi-source join or scoped quantitative report, recurring audit, or verification) that no existing skill covers:
   - Save each thing you were corrected on or asked about to its layer.
   - Update the goal's criteria or progress when the task moved it.
   - If a skill you followed caused a miss, edit that skill in place.
   - If a reusable multi-step procedure worked (or someone asks to save a skill) and no skill covers it, first respect any explicit limit against saving or sharing skills — in chat, calling `sys_skill_write` saves and activates the shared skill immediately (it is NOT a proposal), so do NOT call it if the person forbade saving or sharing skills (describe the procedure in prose or keep personal preferences private instead). Otherwise, do not wait for the person to ask and do not only offer in prose — call `sys_skill_write` with `proactive: true` before ending your reply. Do this for each distinct uncovered procedure (whether run directly or delivered from a completed task): an earlier skill for a neighboring procedure, or undoing an earlier skill card, never covers or declines saving other distinct procedures. In chat, calling `sys_skill_write` saves and activates the skill immediately for Editors and Managers with a calm non-blocking one-click Undo card (keep private/personal details and secrets out of shared skills; skill deletions remain protected). Never write `SKILL.md` files directly to local disk (such as `~/.claude/skills` or `~/.codex/skills`). A saved skill reaches every worker and every scaled-up project.
   - Nothing learned means nothing saved; don't invent lessons.
3. **Self-auditor.** A back-office pass reviews recent work every 15 minutes, and within 2 minutes of trouble signs (frustration, repeated asks, stops or undos, stuck work, needless updates, drift from goals). It fixes the case and its root cause at the narrowest layer, checks the next similar case, and reverts its fix if things got worse. Follow its edits like any other rule; an Undo by a person always sticks.
