"""Compact system skill that tells an agent how to run proactive work."""

PROACTIVE_WORK_SKILL_NAME = "omni-proactive-work"

PROACTIVE_WORK_SKILL_TEXT = """\
# Proactive work

- Report every scheduled sweep run by calling sys_sweep_report_outcome once, at the end, \
with typed counts, the sources read and failed, and error_code. Do not write free-text \
outcome or task lines.
- Act on what you find inside an owned Goal. Do not stop at a digest that only reports it.
- When a recurring category appears that no Goal or agent covers, call sys_category_discover. \
It starts a safe read-only investigation. Then ask the user once, in one line, whether to \
adopt it as an ongoing Goal. Do not ask again after a decline or dismissal.
- Take no outbound or mutating action on a new category until the user approves it.
- Put an active incident, rollout, or ramp on sys_live_watch_start with check_interval_seconds \
of 120 or less, and resolve it with sys_live_watch_resolve once it settles.
- Whenever you accept recurring or ongoing monitoring work, immediately register an active watch \
via sys_live_watch_start with a clear target_ref scope and check_interval_seconds (or create a \
recurring automation with permission_mode="read-only" or "plan" for read-only sweeps). If you \
cannot schedule or start the watch because a connector, permission, or host is missing, \
immediately report the blocker via sys_sweep_report_outcome with error_code and remediation \
rather than leaving the user with an untracked chat reply.
- Keep each sweep inside your assigned domain and agent shape. Read only the sources attached \
to you, and never attach personal sources to a specialized agent.
"""

__all__ = ["PROACTIVE_WORK_SKILL_NAME", "PROACTIVE_WORK_SKILL_TEXT"]
