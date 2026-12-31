import { ArrowDownWideNarrowIcon } from "lucide-react";
import { useCallback, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import {
  DEFAULT_TASK_SORT,
  isTaskSort,
  TASK_SORT_OPTIONS,
  type TaskSort,
} from "@/pages/globalTasks/taskGrouping";

/** One choice for every task list, so the Tasks page and an agent's panel agree. */
const TASK_SORT_STORAGE_KEY = "omnigent:tasks-sort";

function readTaskSort(): TaskSort {
  try {
    const stored = window.localStorage.getItem(TASK_SORT_STORAGE_KEY);
    return isTaskSort(stored) ? stored : DEFAULT_TASK_SORT;
  } catch {
    return DEFAULT_TASK_SORT;
  }
}

/** The task lists' sort order, kept across reloads. */
export function useTaskSort(): [TaskSort, (sort: TaskSort) => void] {
  const [sort, setSort] = useState<TaskSort>(readTaskSort);
  const choose = useCallback((next: TaskSort) => {
    setSort(next);
    try {
      window.localStorage.setItem(TASK_SORT_STORAGE_KEY, next);
    } catch {
      // Storage off or full: the choice holds until the page reloads.
    }
  }, []);
  return [sort, choose];
}

/** The Sort button beside Filter, and its menu of orders. */
export function TaskSortMenu({
  sort,
  onSortChange,
  className,
}: {
  sort: TaskSort;
  onSortChange: (sort: TaskSort) => void;
  className?: string;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          componentId="global-tasks.sort"
          data-testid="global-tasks-sort"
          className={cn(className, "mobile-touch-target")}
        >
          <ArrowDownWideNarrowIcon className="size-3.5" />
          {/* The phone row keeps one line: icon only there, name kept for screen readers. */}
          <span className="max-md:sr-only">Sort</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-64">
        <DropdownMenuLabel>Sort by</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={sort}
          onValueChange={(value) => {
            if (isTaskSort(value)) onSortChange(value);
          }}
        >
          {TASK_SORT_OPTIONS.map((option) => (
            <DropdownMenuRadioItem
              key={option.value}
              value={option.value}
              className="mobile-touch-target"
              data-testid={`global-tasks-sort-${option.value}`}
            >
              {option.detail ? (
                <span className="flex min-w-0 flex-col">
                  <span>{option.label}</span>
                  <span className="text-xs whitespace-normal text-muted-foreground">
                    {option.detail}
                  </span>
                </span>
              ) : (
                option.label
              )}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
