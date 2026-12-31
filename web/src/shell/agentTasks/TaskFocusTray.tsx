// The pink tray above the composer while a chat is focused on a task, and the same tray on an
// agent's new-chat page before its thread exists. The title opens the task's detail where
// there is a thread to open it in; × ends the focus, except in a chat about the task itself.
import { ListTodoIcon, XIcon } from "lucide-react";
import type { ReactNode } from "react";
import { ComposerTray } from "@/components/composer/ComposerTrayFrame";
import type { FocusedTaskRef } from "@/lib/taskFocusHint";
import { clearNextAgentThreadFocus, useNextAgentThreadFocus } from "@/store/taskFocus";

export function TaskFocusTray({
  task,
  onEnd,
  onOpen,
  backTo,
}: {
  task: FocusedTaskRef;
  /** Ends the focus; without it the tray stays, as in a chat about the task itself. */
  onEnd?: () => void;
  /** Opens the task's detail; without it the title only names the task. */
  onOpen?: () => void;
  /** The way back to the agent's main thread from a chat about the task, in place of ×. */
  backTo?: ReactNode;
}) {
  return (
    <ComposerTray
      data-testid="composer-task-tray"
      icon={<ListTodoIcon className="size-3.5 shrink-0" aria-hidden="true" />}
      action={
        onEnd ? (
          <button
            type="button"
            aria-label="Stop chatting about this task"
            className="-mr-1 shrink-0 rounded p-0.5 hover:bg-brand-accent/15"
            onClick={onEnd}
          >
            <XIcon className="size-3.5" aria-hidden="true" />
          </button>
        ) : (
          backTo
        )
      }
    >
      {/* The label stays whole; only the title gives way to the tray's width. */}
      <span className="flex min-w-0 items-baseline gap-1">
        <span className="shrink-0 whitespace-nowrap">Chatting about</span>
        {onOpen ? (
          <button
            type="button"
            data-testid="composer-task-tray-open"
            title={task.title}
            className="min-w-0 truncate text-left font-semibold hover:underline"
            onClick={onOpen}
          >
            {task.title}
          </button>
        ) : (
          <span title={task.title} className="min-w-0 truncate font-semibold">
            {task.title}
          </span>
        )}
      </span>
    </ComposerTray>
  );
}

/** The new-chat page's tray for the task the agent's first thread will open focused on. */
export function PendingAgentTaskTray({ agentId }: { agentId: string }) {
  const task = useNextAgentThreadFocus(agentId);
  if (!task) return null;
  return <TaskFocusTray task={task} onEnd={() => clearNextAgentThreadFocus(agentId)} />;
}
