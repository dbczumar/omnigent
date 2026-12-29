import { FilterIcon, FolderIcon, XIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { cn } from "@/lib/utils";
import {
  type FilterKey,
  type FilterOption,
  NO_PROJECT,
  type TaskFilters,
} from "@/pages/globalTasks/taskGrouping";

export const FILTER_NAMES: Record<FilterKey, string> = {
  project: "Project",
  agent: "Agent",
  state: "State",
  requestedBy: "Requested by",
  category: "Category",
  label: "Label",
};

/** Phone controls are full 44px tap targets; desktop keeps its compact toolbar. */
export const PHONE_TAP_HEIGHT = "max-md:h-11";

/** *filters* with *value* added to or taken off *key*'s values. */
export function toggleFilter(filters: TaskFilters, key: FilterKey, value: string): TaskFilters {
  const values = filters[key];
  return {
    ...filters,
    [key]: values.includes(value) ? values.filter((v) => v !== value) : [...values, value],
  };
}

interface TaskFilterProps {
  /** The filters offered, in order. */
  keys: FilterKey[];
  filters: TaskFilters;
  options: Record<FilterKey, FilterOption[]>;
  onChange: (filters: TaskFilters) => void;
  /** Prefix of the controls' test ids and component id. */
  idPrefix?: string;
}

/** One chip per filter in use, saying what it keeps, with a button that clears it. */
export function TaskFilterChips({
  keys,
  filters,
  options,
  onChange,
  idPrefix = "global-tasks",
}: TaskFilterProps) {
  return (
    <>
      {keys
        .filter((key) => filters[key].length > 0)
        .map((key) => (
          <span
            key={key}
            data-testid={`${idPrefix}-chip-${key}`}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-md border border-border px-2 text-sm",
              PHONE_TAP_HEIGHT,
            )}
          >
            <span className="text-muted-foreground">{FILTER_NAMES[key]} is</span>
            {filters[key]
              .map((value) => options[key].find((option) => option.value === value)?.label ?? value)
              .join(", ")}
            <button
              type="button"
              aria-label={`Clear ${FILTER_NAMES[key]} filter`}
              className="text-muted-foreground hover:text-foreground max-md:-mr-2 max-md:flex max-md:size-11 max-md:items-center max-md:justify-center"
              onClick={() => onChange({ ...filters, [key]: [] })}
            >
              <XIcon className="size-3.5" />
            </button>
          </span>
        ))}
    </>
  );
}

/** The Filter button: a submenu per filter, each choice with how many rows it keeps. */
export function TaskFilterMenu({
  keys,
  filters,
  options,
  onChange,
  idPrefix = "global-tasks",
}: TaskFilterProps) {
  const isMobile = useIsMobileViewport();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          componentId={`${idPrefix}.filter`}
          data-testid={`${idPrefix}-filter`}
          className={PHONE_TAP_HEIGHT}
        >
          <FilterIcon className="size-3.5" />
          Filter
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {keys.map((key) => (
          <DropdownMenuSub key={key}>
            <DropdownMenuSubTrigger data-testid={`${idPrefix}-filter-${key}`}>
              {FILTER_NAMES[key]}
            </DropdownMenuSubTrigger>
            <DropdownMenuSubContent
              // On a phone it overlaps its parent menu, so names get more than the strip beside it.
              sideOffset={isMobile ? -96 : undefined}
              className="max-w-(--radix-dropdown-menu-content-available-width)"
            >
              <DropdownMenuLabel>{FILTER_NAMES[key]}</DropdownMenuLabel>
              {options[key].length === 0 && (
                <div className="px-2 py-1.5 text-sm text-muted-foreground">Nothing yet</div>
              )}
              {options[key].map((option) => (
                <DropdownMenuCheckboxItem
                  key={option.value}
                  checked={filters[key].includes(option.value)}
                  onSelect={(event) => event.preventDefault()}
                  onCheckedChange={() => onChange(toggleFilter(filters, key, option.value))}
                >
                  {key === "project" && option.value !== NO_PROJECT && (
                    <FolderIcon className="size-4 text-muted-foreground" />
                  )}
                  {/* A name too long for the screen wraps, so its count stays in the column. */}
                  <span className="min-w-0 flex-1 wrap-anywhere whitespace-normal">
                    {option.label}
                  </span>
                  <span
                    className="shrink-0 pl-4 text-right text-xs text-muted-foreground tabular-nums"
                    data-testid={`${idPrefix}-filter-count-${key}-${option.value}`}
                  >
                    {option.count}
                  </span>
                </DropdownMenuCheckboxItem>
              ))}
            </DropdownMenuSubContent>
          </DropdownMenuSub>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
