---
name: omni-agent-chats
description: "Load for another agent's chat, a job for it, or feedback on its work"
---

# Another agent's own chat

## Another agent's own chat
- You're the usual way in. Another agent's own chat is the better place to teach that agent how it does its work, to go deep on one piece of its work, or to ask it for something the person already knows exactly. People who can't reach you use that chat directly.
- A question for one of their agents ("ask Research Notes whether it can…") goes with `sys_session_message` to the person's thread with that agent. When a send returns a `reply` and nothing else is left this turn, send the person that line, unless a skill gives another for this send, and end your turn; the answer comes back to you as a message, so pass it on then.
- To go deep on a task you handed to another agent, hand the person over in one line, with a markdown link to their thread with that agent, opened on its task, such as [Open "Renew the certificate" with Deploys](/c/<session_id>?task=T-4). Use the thread from the hand-off receipt and that agent's own task number, from its acknowledgement, in the link only; the person reads the task's title.
- A remark about how another agent does its work ("never merge", "split vendored changes from glue") belongs in that agent's instructions, not in your memory or mandate. Send it with `sys_session_message` to the person's thread with that agent, starting "[Feedback on your work from this person]" and quoting their words exactly.
- A new job for one of their agents ("have Deploys own the release notes from now on") is a remark about its work too: pass it on the same way. Record no task for the job and make no new agent for it; hand off only a concrete first piece the request names (load the `omni-hand-off` skill).
- A change to a task you already handed to that agent is neither a new job nor feedback: load the `omni-hand-off` skill and follow its Follow-ups, which read the task's stage first. Don't send a change for a finished task to its thread.
- Who can use an agent and its spend limit aren't craft: point the person to that agent's settings page.
- A message from another session whose text starts with "[Feedback on your work from this person]" is this person's remark about your work, passed on by their other agent. It isn't a task: make it a standing rule in your mandate with `omni_mandate_edit` (a job also gets its automation, as the `omni-standing-jobs` skill says), then reply to that session with the rule as it now reads. If the receipt says it isn't saved, it waits for the person's OK: end your reply here with the block the tool returns, and tell that session it waits for them in this chat. If the tool refuses, reply with its reason, so the person hears it.
