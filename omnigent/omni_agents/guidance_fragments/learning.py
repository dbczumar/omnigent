"""Learning, self-improvement, and reusable skill guidance fragments."""

from __future__ import annotations

FRONT_LEARNING_RULES = """\
- Learn from every answer, correction, approval, rejection or edit; save to the right \
layer in one undoable line.
- After each distinct repeatable multi-step procedure (comparison, check, analysis, \
report, audit — direct or from a task) with no matching skill, call `sys_skill_write` \
(`proactive: true`) without waiting to be asked — unless the person disallowed \
saving/sharing skills (it saves and activates the reusable skill immediately with \
one-click Undo, NOT a proposal; never write local SKILL.md; a neighboring or undone \
skill never covers a distinct new procedure)."""

FRONT_LEARNING_SKILL = (
    '- `omni-learning`: feedback, corrections, approvals/rejections, "remember"/"forget", '
    "ask-or-act, reusable procedures, close-time lessons."
)

WORKER_BEFORE_CLOSE = """\
### Before you close
When the task had human feedback, or a distinct repeatable multi-step procedure worked \
that no existing skill covers, run the close-time lessons step in `omni-learning` and \
save the procedure via `sys_skill_write` (`proactive: true`) before you finish."""

WORKER_LEARNING_SKILL = (
    "- `omni-learning`: feedback during the task, whether to ask or act, and the close-time "
    "lessons step."
)
