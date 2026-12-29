import { ListChecksIcon } from "lucide-react";
import { Button } from "@/components/ui/button";

/** The phone header's Tasks entry for an agent's chat, with its waiting count. */
export function MobileAgentTasksButton({
  waiting,
  onClick,
}: {
  waiting: number;
  onClick: () => void;
}) {
  return (
    <Button
      type="button"
      variant="ghost"
      aria-label={waiting > 0 ? `Tasks, ${waiting} waiting on you` : "Tasks"}
      onClick={onClick}
      componentId="chat.header.mobile_agent_tasks"
      data-testid="mobile-agent-tasks-button"
      className="h-11 shrink-0 gap-1.5 rounded-full border-none bg-transparent px-2 text-ui font-medium shadow-none hover:bg-transparent"
    >
      <ListChecksIcon className="size-5" />
      {/* A count leaves the agent's name no room beside the word; the label carries it. */}
      {waiting === 0 && "Tasks"}
      {waiting > 0 && (
        <span
          data-testid="mobile-agent-tasks-waiting"
          className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-pink-600 px-1 text-[9px] font-semibold leading-none text-white tabular-nums"
        >
          {waiting}
        </span>
      )}
    </Button>
  );
}
