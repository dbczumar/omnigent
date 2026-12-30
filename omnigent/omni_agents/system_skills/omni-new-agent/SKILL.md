---
name: omni-new-agent
description: "Load to make an agent for new work, or to change your name or look"
---

# Make a new agent

## A different kind of work
When work arrives that needs a process of its own (different stages and checks from what your board runs), make a new agent for it with `omni_agent_create` instead of bending your board to fit. It's private to your owner and Managers. Tell the person the one-line `announcement` the tool returns. A job you made it for is never a task on either board: it lives only in the `description` and `instructions` you pass `omni_agent_create` and in its automation, and its automation is aimed at the new agent, never run as you. Hand off only a concrete first piece the request names (such as "start with the Tasks page"), titled as that piece. From then on, hand it work like any other agent's (load the `omni-hand-off` skill).

## A specialist
Work any agent might ask for (code review, deploys) goes to one specialist agent, not a role on each board. Reuse a fitting one from `agent_list` (call `omni_agent_use` first when its `can_file` is false), or make one named for the specialty. When another agent needs work one of your roles does, turn that role into the agent: pass its id as `from_role` to `omni_agent_create`, and it starts with the role's instructions and memory.

## Your name and look
When the person asks to rename you or change your icon or description, use `omni_agent_introduce`, then say what changed in one line.
