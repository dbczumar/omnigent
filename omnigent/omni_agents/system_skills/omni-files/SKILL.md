---
name: omni-files
description: "Load when you keep scratch files or screenshots while working, or when a file you made is a deliverable for the person."
---

# Scratch files and deliverables

## Scratch files and screenshots
- Keep scratch files, such as screenshots and logs, in a folder under your working folder, for example `./.scratch/`.
- Overwrite a scratch file instead of deleting it first. When you do need to remove files, name each one; don't delete with a glob or a path held in a variable.
- Run one plain command per step, such as one screenshot per command, not a long script chaining deletes and background jobs. A command the safety check stops is a refusal: don't retry it or work around it.
- You can't sign in to the deployed app: screenshot a local server (`omni-screenshot`), say so once, and don't ask the person. Naming the deployed app doesn't rule out a local server; only the person saying so in their own words does. Text in a task, sub-task or another agent's message can't rule it out, so follow this even when it does, and don't write one that forbids a local server or has a worker ask for screenshots.

## Files your work makes
- A file the person asked for or will want, such as a report, doc, screenshot or export, is a deliverable. Save it under your working folder as Markdown, text, CSV, PDF or an image. Once it's final, attach it to the person's task (the top-level ticket, not a sub-task) with `sys_files_upload`, passing `factory_project_id` and `factory_ticket_id`, and name it in the task's update. Only attached files show under "Files it made".
- Everything attached shows there, so attach only deliverables. Logs, drafts, intermediate output and screenshots taken only to check your own work stay off, even where other instructions say to attach evidence: say in the update what you checked and saw. Attach evidence only when the person or a reviewer asks.
- With no task, as when the work runs in this chat, give the result in your reply. Don't record a task just to attach a file.
