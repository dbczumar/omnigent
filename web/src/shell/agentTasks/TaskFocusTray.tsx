// Pink tray shown inside an optional task chat so the person always has a
// one-click path back to the agent's main thread (zero navigation dead ends).

import { ArrowLeftIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export interface TaskFocusTrayProps {
  agentName: string;
  taskTitle: string;
  onBackToAgent: () => void;
  className?: string;
}

export function TaskFocusTray({
  agentName,
  taskTitle,
  onBackToAgent,
  className,
}: TaskFocusTrayProps) {
  return (
    <div
      data-testid="task-focus-tray"
      className={cn(
        "flex flex-wrap items-center justify-between gap-2 rounded-t-lg border border-b-0 border-primary/25 bg-primary/8 px-3 py-1.5 text-sm",
        className,
      )}
    >
      <Button
        type="button"
        variant="ghost"
        size="sm"
        onClick={onBackToAgent}
        data-testid="task-focus-back"
        className="min-h-[44px] gap-1.5 px-2 text-primary hover:bg-primary/10 hover:text-primary sm:min-h-0 sm:py-1"
      >
        <ArrowLeftIcon aria-hidden className="size-3.5 shrink-0" />
        <span>Back to {agentName}</span>
      </Button>
      <span className="min-w-0 truncate text-xs text-muted-foreground" title={taskTitle}>
        {taskTitle}
      </span>
    </div>
  );
}
