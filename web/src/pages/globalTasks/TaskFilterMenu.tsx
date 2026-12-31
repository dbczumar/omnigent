import { ChevronLeftIcon, ChevronRightIcon, FilterIcon, FolderIcon, XIcon } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { cn } from "@/lib/utils";
import { TaskSourceKindIcon } from "@/pages/globalTasks/TaskSourceMark";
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
  source: "Source",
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

/**
 * The chips for the filters in use, each with a button that clears it, then the Filter button:
 * a submenu per filter on a wide screen, or one filter's choices at a time on a phone.
 */
export function TaskFilterControls({
  keys,
  filters,
  options,
  onChange,
  idPrefix = "global-tasks",
}: TaskFilterProps) {
  const isMobile = useIsMobileViewport();
  // On a phone, the Filter menu shows one filter's choices in its place, as the ⋯ menu's Move does.
  const [filterPage, setFilterPage] = useState<FilterKey | null>(null);
  // Choices toggled while the Filter menu is open stay listed until it closes, so a mis-tap
  // can be undone in place.
  const [toggledChoices, setToggledChoices] = useState<ReadonlySet<string>>(new Set());
  // A picked value's name, for when no task in the list carries it any more.
  const pickedLabels = useRef(new Map<string, string>());

  const choiceLabel = (key: FilterKey, value: string) =>
    options[key].find((option) => option.value === value)?.label ??
    pickedLabels.current.get(`${key}:${value}`) ??
    value;

  // A value with no tasks in this view would only empty the list, so it's offered once picked.
  const filterChoices = (key: FilterKey) => {
    const listed = new Set(options[key].map((option) => option.value));
    const choices = [
      ...options[key].filter(
        (option) =>
          option.count > 0 ||
          filters[key].includes(option.value) ||
          toggledChoices.has(`${key}:${option.value}`),
      ),
      ...filters[key]
        .filter((value) => !listed.has(value))
        .map((value) => ({ value, label: choiceLabel(key, value), count: 0 })),
    ];
    return (
      <>
        <DropdownMenuLabel>{FILTER_NAMES[key]}</DropdownMenuLabel>
        {choices.length === 0 && (
          <div className="px-2 py-1.5 text-sm text-muted-foreground">Nothing yet</div>
        )}
        {choices.map((option) => (
          <DropdownMenuCheckboxItem
            key={option.value}
            checked={filters[key].includes(option.value)}
            onSelect={(event) => event.preventDefault()}
            onCheckedChange={() => {
              pickedLabels.current.set(`${key}:${option.value}`, option.label);
              setToggledChoices((current) => new Set(current).add(`${key}:${option.value}`));
              onChange(toggleFilter(filters, key, option.value));
            }}
            className="mobile-touch-target items-start"
          >
            {key === "project" && option.value !== NO_PROJECT && (
              <FolderIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
            )}
            {key === "source" && (
              <TaskSourceKindIcon kind={option.value} className="mt-0.5 size-4" />
            )}
            {/* A long name takes two lines at most, so its count stays in the column. */}
            <span className="line-clamp-2 min-w-0 flex-1 wrap-anywhere whitespace-normal">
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
      </>
    );
  };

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
            {filters[key].map((value) => choiceLabel(key, value)).join(", ")}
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

      <DropdownMenu
        onOpenChange={(menuOpen) => {
          if (menuOpen) return;
          setFilterPage(null);
          setToggledChoices(new Set());
        }}
      >
        <DropdownMenuTrigger asChild>
          <Button
            variant="outline"
            size="sm"
            componentId={`${idPrefix}.filter`}
            data-testid={`${idPrefix}-filter`}
            className={cn(PHONE_TAP_HEIGHT, "mobile-touch-target")}
          >
            <FilterIcon className="size-3.5" />
            {/* The phone row keeps one line: icon only there, name kept for screen readers. */}
            <span className="max-md:sr-only">Filter</span>
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className={cn(isMobile && "max-w-[calc(100vw-2rem)]")}>
          {isMobile && filterPage !== null ? (
            <>
              <DropdownMenuItem
                data-testid={`${idPrefix}-filter-back`}
                className="mobile-touch-target"
                onSelect={(event) => {
                  event.preventDefault();
                  setFilterPage(null);
                }}
              >
                <ChevronLeftIcon className="size-3.5" />
                Back
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              {filterChoices(filterPage)}
            </>
          ) : isMobile ? (
            keys.map((key) => (
              <DropdownMenuItem
                key={key}
                data-testid={`${idPrefix}-filter-${key}`}
                className="mobile-touch-target"
                onSelect={(event) => {
                  event.preventDefault();
                  setFilterPage(key);
                }}
              >
                <span className="flex-1">{FILTER_NAMES[key]}</span>
                <ChevronRightIcon className="size-3.5 text-muted-foreground" />
              </DropdownMenuItem>
            ))
          ) : (
            keys.map((key) => (
              <DropdownMenuSub key={key}>
                <DropdownMenuSubTrigger data-testid={`${idPrefix}-filter-${key}`}>
                  {FILTER_NAMES[key]}
                </DropdownMenuSubTrigger>
                <DropdownMenuSubContent className="max-w-(--radix-dropdown-menu-content-available-width)">
                  {filterChoices(key)}
                </DropdownMenuSubContent>
              </DropdownMenuSub>
            ))
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </>
  );
}
