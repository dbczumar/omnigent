"""Compact system skill that tells an agent how to run proactive work."""

PROACTIVE_WORK_SKILL_NAME = "omni-proactive-work"

PROACTIVE_WORK_SKILL_TEXT = """\
# Proactive work

- Report every scheduled sweep run by calling omni_sweep_report_outcome once, at the end, \
with typed counts, the sources read and failed, and error_code. Do not write free-text \
outcome or task lines.
- Act on what you find inside an owned Goal. Do not stop at a digest that only reports it.
- When a recurring category appears that no Goal or agent covers, call omni_category_discover. \
It starts a safe read-only investigation. Then ask the user once, in one line, whether to \
adopt it as an ongoing Goal. Do not ask again after a decline or dismissal.
- Take no outbound or mutating action on a new category until the user approves it.
- Put an active incident, rollout, or ramp on omni_live_watch_start with check_interval_seconds \
of 120 or less, and resolve it with omni_live_watch_resolve once it settles.
- Keep each sweep inside your assigned domain and agent shape. Read only the sources attached \
to you, and never attach personal sources to a specialized agent.
"""

__all__ = ["PROACTIVE_WORK_SKILL_NAME", "PROACTIVE_WORK_SKILL_TEXT"]
