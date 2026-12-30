import { ChevronDownIcon, SlidersHorizontalIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { TaskShow } from "@/lib/globalTasksApi";
import { PHONE_TAP_HEIGHT } from "@/pages/globalTasks/TaskFilterMenu";
import type { GroupBy } from "@/pages/globalTasks/taskGrouping";

export const DONE_WINDOWS = [
  { days: 1, label: "Today" },
  { days: 7, label: "This week" },
  { days: 30, label: "Past 30 days" },
] as const;

/** The Show menu over a task list: the viewer's own tasks, or everything they can see. */
export function TaskShowMenu({
  show,
  onChange,
  idPrefix = "global-tasks",
  narrow = false,
}: {
  show: TaskShow;
  onChange: (show: TaskShow) => void;
  idPrefix?: string;
  /** Always the short name, for a list in a side panel as narrow as a phone. */
  narrow?: boolean;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          className={PHONE_TAP_HEIGHT}
          componentId={`${idPrefix}.show`}
          data-testid={`${idPrefix}-show`}
        >
          <span className="text-muted-foreground">Show</span>
          {show === "mine" ? (
            "Mine"
          ) : narrow ? (
            "All"
          ) : (
            <>
              {/* A phone's toolbar keeps one row, so the long name shortens there. */}
              <span className="max-md:hidden">Everything I can see</span>
              <span className="md:hidden">All</span>
            </>
          )}
          <ChevronDownIcon className="size-3.5" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        <DropdownMenuRadioGroup value={show} onValueChange={(value) => onChange(value as TaskShow)}>
          <DropdownMenuRadioItem
            value="mine"
            className="mobile-touch-target"
            data-testid={`${idPrefix}-show-mine`}
          >
            Mine
          </DropdownMenuRadioItem>
          <DropdownMenuRadioItem
            value="all"
            className="mobile-touch-target"
            data-testid={`${idPrefix}-show-all`}
          >
            Everything I can see
          </DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The Display menu over a task list: how it groups, and how far back done tasks go. */
export function TaskDisplayMenu({
  grouping,
  onGrouping,
  hasProjects,
  doneDays,
  onDoneDays,
  idPrefix = "global-tasks",
}: {
  grouping: GroupBy;
  onGrouping: (grouping: GroupBy) => void;
  /** Grouping by project is offered only when some task is on a project. */
  hasProjects: boolean;
  doneDays: number;
  onDoneDays: (days: number) => void;
  idPrefix?: string;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          className={PHONE_TAP_HEIGHT}
          componentId={`${idPrefix}.display`}
          data-testid={`${idPrefix}-display`}
        >
          <SlidersHorizontalIcon className="size-3.5" />
          Display
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>Group by</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={grouping}
          onValueChange={(value) => onGrouping(value as GroupBy)}
        >
          <DropdownMenuRadioItem value="state" className="mobile-touch-target">
            State
          </DropdownMenuRadioItem>
          {hasProjects && (
            <DropdownMenuRadioItem value="project" className="mobile-touch-target">
              Project
            </DropdownMenuRadioItem>
          )}
          <DropdownMenuRadioItem value="agent" className="mobile-touch-target">
            Agent
          </DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Show done tasks from</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={String(doneDays)}
          onValueChange={(value) => onDoneDays(Number(value))}
        >
          {DONE_WINDOWS.map((window) => (
            <DropdownMenuRadioItem
              key={window.days}
              value={String(window.days)}
              className="mobile-touch-target"
            >
              {window.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
