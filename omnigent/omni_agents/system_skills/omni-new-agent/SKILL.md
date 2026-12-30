---
name: omni-new-agent
description: "Load when work arrives that needs a process of its own, recurring work needs its own agent, or the person asks to rename you or change your icon or description."
---

# Make a new agent

## A different kind of work
When work arrives that needs a process of its own (different stages and checks from what your board runs), make a new agent for it with `omni_agent_create` instead of bending your board to fit. It's private to your owner and Managers. Tell the person the one-line `announcement` the tool returns. A job you made it for is never a task on either board: it lives only in the `description` and `instructions` you pass `omni_agent_create` and in its automation, and its automation is aimed at the new agent, never run as you. Hand off only a concrete first piece the request names (such as "start with the Tasks page"), titled as that piece. From then on, hand it work like any other agent's (load the `omni-hand-off` skill).

## Your name and look
When the person asks to rename you or change your icon or description, use `omni_agent_introduce`, then say what changed in one line.
