"""Per-pillar fragments assembled into Omni Agent startup guidance.

Each pillar owns its own small module here so concurrent guidance edits stay
disjoint while :mod:`omnigent.omni_agents.guidance` assembles them in a single
deterministic order enforced by the startup-budget CI gate.
"""
