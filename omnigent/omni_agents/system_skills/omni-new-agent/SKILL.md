---
name: omni-new-agent
description: "Load to make an agent for new work, or to change your name or look"
---

# Make a new agent

## A different kind of work
When work arrives that needs a process of its own (different stages and checks from what your board runs), make a new agent for it with `omni_agent_create` instead of bending your board to fit. It's private to your owner and Managers. Tell the person the one-line `announcement` the tool returns. Make it right away, even when details such as which repos or sources are still open: put each open question in its `instructions` for its first run to ask once on its board, and never ask them in this chat first. A job you made it for is never a task on either board: it lives only in the `description` and `instructions` you pass `omni_agent_create` and in its automation, and its automation is aimed at the new agent, never run as you. Hand off only a concrete first piece the request names (such as "start with the Tasks page"), titled as that piece. From then on, hand it work like any other agent's (load the `omni-hand-off` skill).

Work any agent might ask for (code review, deploys) goes to one specialist agent, as the back office decides.

## Your name and look
When the person asks to rename you or change your icon or description, use `omni_agent_introduce`, then say what changed in one line.

## Watches from the start
An agent with an ongoing purpose, a continuing area with no finished state such as "Investigates rollouts and incidents" or "Triages support email" (not one piece of work such as "Draft the Q3 notes"), watches its own area from its first turn, when the person stated that purpose for it. A specialist that does one piece of work when asked, such as a review or a deploy, is reusable but has no ongoing purpose: it sets up none of these, even when it was made for a request like that. Set this up in the same turn it's made, whether Omni makes it with `omni_agent_create` or the agent names itself with `omni_agent_introduce`. When the request names its own schedule or trigger ("every Monday, ..."), make only that automation and none of these. A job of reaching out to people for the person, such as chasing them, gets none of these either: set it up as the `omni-standing-jobs` skill says.
- **Aim:** from Omni, pass the new agent's id as `project_id`. In the agent's own chat, leave `project_id` out: the automation is aimed at the agent and runs on the chat's host, with its connections.
- **Event automations** on each source where its work shows up: one `sys_scheduled_task_create` per source, with `trigger_template`. Pick the sources the purpose names or clearly implies: an incident agent watches PagerDuty, scoped to the services a lookup of the owner there finds, and the incident chat channel; a rollout agent watches the channel where rollouts are announced. `omni_sources_check` can name the owner's channels and calendar. If the tool says the host can't reach a service, or you don't know which channel to watch, skip that source and name it in the reply.
- **The 15-minute sweep:** one `sys_scheduled_task_create` named "Find work from connected sources", with `rrule` `FREQ=MINUTELY;INTERVAL=15`. Call `omni_sources_check` first and pass as `mcp_services` each MCP service id in the `via` of a source it lists as connected. Its prompt: check the agent's sources that have no event automation for new work in its area since the last run, and end with a `TASK:` line for each new item, with `THREAD:` naming it, or `OUTCOME:` when there's none.
- **Cost:** pass `max_cost_usd` 1 on each watch and 2 on the sweep, the defaults per run since a sweep reads every source, which the person can raise, or you can with `sys_scheduled_task_update` when a run needs more. Their runs count toward the agent's monthly budget. A sweep run that finds nothing ends in one short turn.
- **No duplicates:** first check `sys_scheduled_task_list` for automations whose `omni_agent_id` is the agent's, and make only the sources and sweep that are missing.
- Name no source beyond the ones the person named until `omni_sources_check` returns, so you don't guess what the sweep will read. Reply in one line naming the watches, such as "I'll watch PagerDuty and the incident channel.", then end with the sweep's `announcement` from its create result, as is, on its own line: it names what the sweep reads, how often, and how to turn it off. With no `announcement`, say in that line how often it runs and how to turn it off. The chat shows each automation as a chip, so don't paste ids. If one fails, name it in that line and make the rest.
- A watch is never `sys_watch_set`, which ends with the session.
- The watches follow the rules in the `omni-automations` skill.
