// The New automation dialog's Agent picker: a menu of the agents an automation can be aimed
// at, searchable once the list is long, as the composer's Models list is.

import {
  type KeyboardEvent,
  type ReactElement,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { AgentEntryLine } from "@/components/omniAgents/AgentEntry";
import { PickerSectionHeader } from "@/components/composer/HarnessMenuRow";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { isTouchClient } from "@/hooks/useTouchClient";
import { useOmnigentAnalytics } from "@/lib/analytics";
import { isImeCompositionKeyEvent } from "@/lib/ime";
import { AutomationAgentIcon, type AutomationAgent } from "./automationAgents";

/** Past this many agents the list gets a search field; up to it, every row fits at a glance. */
export const AGENT_PICKER_SEARCH_AFTER = 8;

const enabledMenuItems = (root: HTMLElement | null) =>
  Array.from(root?.querySelectorAll<HTMLElement>('[role^="menuitem"]:not([data-disabled])') ?? []);

/** Whether every word of `query` appears in the agent's name, ignoring case. */
export function matchesAgentSearch(agent: Pick<AutomationAgent, "name">, query: string): boolean {
  const name = agent.name.toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((term) => name.includes(term));
}

export function AutomationAgentPicker({
  agents,
  selectedId,
  onSelect,
  open,
  onOpenChange,
  disabled,
  triggerClassName = "inline-flex w-full sm:w-1/2",
  children,
}: {
  agents: readonly AutomationAgent[];
  selectedId: string;
  onSelect: (agentId: string) => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  disabled?: boolean;
  /** The trigger's wrapper; the New automation form sizes it to half its row. */
  triggerClassName?: string;
  /** The trigger button. */
  children: ReactElement;
}) {
  const { trackValueChange } = useOmnigentAnalytics();
  const pick = (agentId: string) => {
    trackValueChange("tasks.scheduled.omni_agent", "select", agentId);
    onSelect(agentId);
  };
  const [query, setQuery] = useState("");
  const listRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const searchable = agents.length > AGENT_PICKER_SEARCH_AFTER;
  const term = query.trim();
  const shown = term ? agents.filter((agent) => matchesAgentSearch(agent, term)) : agents;
  const changeOpen = (next: boolean) => onOpenChange(next);
  useEffect(() => {
    // The dialog can close the list itself (its Escape handler), so clear on any close.
    if (!open) setQuery("");
  }, [open]);
  useEffect(() => {
    // Typing searches at once; a phone keeps its keyboard down until the field is tapped.
    // A frame later, since the menu focuses itself as it opens.
    if (!open || !searchable || isTouchClient()) return;
    const frame = requestAnimationFrame(() => searchRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [open, searchable]);
  useLayoutEffect(() => {
    // A list scrolled while browsing could otherwise hide the first matches.
    if (term) enabledMenuItems(listRef.current)[0]?.scrollIntoView?.({ block: "nearest" });
  }, [term]);
  const onSearchKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    // Typed characters must not reach the menu's typeahead; Tab stays trapped.
    if (event.key !== "Tab") event.stopPropagation();
    if (event.key === "ArrowDown") {
      event.preventDefault();
      enabledMenuItems(listRef.current)[0]?.focus();
    }
    if (event.key === "Enter" && !isImeCompositionKeyEvent(event)) {
      event.preventDefault();
      const first = shown[0];
      if (first) {
        pick(first.id);
        changeOpen(false);
      }
    }
  };
  return (
    <DropdownMenu open={open} onOpenChange={changeOpen}>
      <span className={triggerClassName}>
        <DropdownMenuTrigger asChild disabled={disabled}>
          {children}
        </DropdownMenuTrigger>
      </span>
      <DropdownMenuContent
        align="start"
        collisionPadding={8}
        // Bounded, so the open list leaves most of the form in view, and as wide as its trigger.
        className="max-h-[min(20rem,var(--radix-dropdown-menu-content-available-height))] w-(--radix-dropdown-menu-trigger-width) min-w-64 whitespace-normal"
        data-testid="task-omni-agent-menu"
      >
        {searchable ? (
          // Pinned over the menu's top padding; rows keep a matching scroll margin.
          <div className="sticky -top-2 z-10 bg-popover py-1">
            <Input
              ref={searchRef}
              className="mobile-touch-target"
              aria-label="Search agents"
              placeholder="Search agents…"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={onSearchKeyDown}
              data-testid="task-omni-agent-search"
            />
          </div>
        ) : (
          <PickerSectionHeader>Agent</PickerSectionHeader>
        )}
        <div
          ref={listRef}
          className="[&_*]:scroll-mt-12"
          onKeyDownCapture={(event) => {
            if (
              !searchable ||
              event.key !== "ArrowUp" ||
              event.target !== enabledMenuItems(listRef.current)[0]
            )
              return;
            event.preventDefault();
            event.stopPropagation();
            searchRef.current?.focus();
          }}
        >
          <DropdownMenuRadioGroup value={selectedId} onValueChange={pick}>
            {shown.map((agent) => (
              <DropdownMenuRadioItem
                key={agent.id}
                value={agent.id}
                textValue={agent.name}
                className="mobile-touch-target"
                data-testid={`task-omni-agent-option-${agent.id}`}
              >
                <span className="flex min-w-0 items-start gap-2">
                  <AutomationAgentIcon agent={agent} className="mt-0.5 size-4" size={16} />
                  <span className="flex min-w-0 flex-col">
                    <span className="truncate">{agent.name}</span>
                    <AgentEntryLine
                      agent={agent}
                      hideViewerOwner
                      testId={`task-omni-agent-entry-${agent.id}`}
                    />
                  </span>
                </span>
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
          {term && shown.length === 0 && (
            <div className="px-2 py-1 text-xs text-muted-foreground" role="status">
              No matching agents
            </div>
          )}
        </div>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
