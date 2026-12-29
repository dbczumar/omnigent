// The line a message carries while its chat is focused on a task. It rides in the message
// text because native TUI harnesses never see framework prompt text. Keep in sync with
// `_TASK_FOCUS_HINT_PREFIX` in omnigent/entities/conversation.py.

/** The task a chat is focused on. */
export interface FocusedTaskRef {
  projectId: string;
  ticketId: string;
  /** Display number, e.g. 17 for T-17; older servers may not have one. */
  number?: number | null;
  title: string;
}

export const TASK_FOCUS_HINT_PREFIX = "[Focused task:";

// Characters that would break the bracketed, quoted hint shape, or expand if the text ever
// reaches a shell. Titles are written by other people and agents.
const TASK_TITLE_UNSAFE_RE = /["[\]\r\n`$\\]+/g;
// Ids come from the server; anything else would let a value end the hint early.
const TASK_ID_RE = /^[A-Za-z0-9_:-]+$/;

function cleanTaskTitle(title: string): string {
  return title.replace(TASK_TITLE_UNSAFE_RE, " ").replace(/\s+/g, " ").trim();
}

/** The hint for *task*, e.g. `[Focused task: T-17 "Fix CI" project=p1 ticket=t1; …]`. */
export function taskFocusHint(task: FocusedTaskRef): string | null {
  if (!TASK_ID_RE.test(task.projectId) || !TASK_ID_RE.test(task.ticketId)) return null;
  const reference = task.number ? `T-${task.number} ` : "";
  return (
    `${TASK_FOCUS_HINT_PREFIX} ${reference}"${cleanTaskTitle(task.title)}" ` +
    `project=${task.projectId} ticket=${task.ticketId}; ` +
    "this message is about this task, read it with the factory ticket tools]"
  );
}

/**
 * ``text`` without its trailing task hint. The hint is only ever appended last, after any
 * session hint; elsewhere it is the user's text.
 */
export function stripTaskFocusHint(text: string): string {
  const end = text.trimEnd();
  const start = end.lastIndexOf(TASK_FOCUS_HINT_PREFIX);
  if (start < 0 || end.indexOf("]", start) !== end.length - 1) return text;
  return end.slice(0, start).trimEnd();
}

/**
 * ``text`` ending with one hint for *task*. Slash commands, `!` shell input and empty text go
 * out as typed: a shell would run the hint as more commands.
 */
export function withTaskFocusHint(text: string, task: FocusedTaskRef | null | undefined): string {
  if (!task) return text;
  const body = stripTaskFocusHint(text);
  const trimmed = body.trimStart();
  if (!trimmed || trimmed.startsWith("/") || trimmed.startsWith("!")) return text;
  const hint = taskFocusHint(task);
  return hint ? `${body.trimEnd()}\n\n${hint}` : text;
}
