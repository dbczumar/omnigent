import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarIcon, ChevronDownIcon, FolderIcon } from "lucide-react";
import { useState } from "react";

import { AgentEntryLine } from "@/components/omniAgents/AgentEntry";
import { PrioritySelect } from "@/components/TicketPriority";
import { Button } from "@/components/ui/button";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Textarea } from "@/components/ui/textarea";
import { useProjects } from "@/hooks/useConversations";
import { setFactoryEnabled, type Ticket } from "@/lib/factoryApi";
import {
  createGlobalTask,
  type GlobalTaskAgent,
  type GlobalTaskProject,
  globalTaskKeys,
} from "@/lib/globalTasksApi";
import { activateOmniAgent, listOmniAgents, OMNI_AGENTS_QUERY_KEY } from "@/lib/omniAgentsApi";
import { isRetryableRequestError } from "@/lib/queryRetry";
import { cn } from "@/lib/utils";
import { AgentMark } from "@/pages/globalTasks/AgentMark";
import { assignOptions } from "@/pages/globalTasks/assignOptions";
import type { TicketPriority } from "@/lib/ticketPriority";
import { requestUrgentNoticePermission } from "@/lib/urgentNotices";

export interface NewTaskDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Boards the task can be filed on; only ones the caller may file on are offered. */
  projects: GlobalTaskProject[];
  /** Which of those boards are agents', Omni first; they're offered ahead of projects. */
  agents?: GlobalTaskAgent[];
  /** Called once the task is filed, before the dialog closes. */
  onCreated?: (created: CreatedTask) => void;
}

export interface CreatedTask {
  ticket: Ticket;
  /** The board it was filed on. */
  projectId: string;
  /** Who it went to, as "Assign to" named them. */
  assigneeName: string;
  /** The agent it went to, when it went to one. */
  agentId?: string;
}

const NO_AGENTS: GlobalTaskAgent[] = [];

function matches(name: string, search: string): boolean {
  return name.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase());
}

/**
 * "New task": a name, who it's assigned to, a priority, an optional target date and what
 * done looks like. An agent gets the task on its own board; a project gets it on the project's
 * board.
 * Mount it only while open, so each opening starts blank.
 */
export function NewTaskDialog({
  open,
  onOpenChange,
  projects,
  agents = NO_AGENTS,
  onCreated,
}: NewTaskDialogProps) {
  const queryClient = useQueryClient();
  // The same lists the sidebar shows, so every agent and project there can take a task.
  const sidebarAgents = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    enabled: open,
    staleTime: 30_000,
    retry: (failureCount, error) => failureCount < 3 && isRetryableRequestError(error),
  }).data;
  const sidebarProjects = useProjects({ enabled: open }).data;
  const options = assignOptions({ agents, projects }, sidebarAgents, sidebarProjects);
  const fileableAgents = options.agents;
  const fileableProjects = options.projects;
  const [title, setTitle] = useState("");
  const [picked, setPicked] = useState<string | null>(null);
  // Omni until the person picks, once the lists it comes from have loaded.
  const assignee = picked ?? fileableAgents[0]?.id ?? fileableProjects[0]?.id ?? "";
  const [picking, setPicking] = useState(false);
  const [popoverContainer, setPopoverContainer] = useState<HTMLDivElement | null>(null);
  const [search, setSearch] = useState("");
  const [targetDate, setTargetDate] = useState("");
  const [targetDatePartial, setTargetDatePartial] = useState(false);
  const [description, setDescription] = useState("");
  const [priority, setPriority] = useState<TicketPriority>("none");
  const chosenAgent = fileableAgents.find((agent) => agent.id === assignee);
  const chosenProject = fileableProjects.find((project) => project.id === assignee);
  const chosen = chosenAgent ?? chosenProject;
  const shownAgents = fileableAgents.filter((agent) => matches(agent.name, search));
  const shownProjects = fileableProjects.filter((project) => matches(project.name, search));
  const choose = (id: string) => {
    setPicked(id);
    setPicking(false);
    setSearch("");
  };

  const create = useMutation({
    mutationFn: async () => {
      if (!chosen) throw new Error("Pick an agent or project");
      if (chosen.activateAgentId) await activateOmniAgent(chosen.activateAgentId);
      if (chosen.enableFactory) await setFactoryEnabled(chosen.id, true);
      const ticket = await createGlobalTask({
        projectId: chosen.id,
        ...(chosen.kind === "agent" ? { agentId: chosen.agent?.id ?? chosen.id } : {}),
        title: title.trim(),
        description: description.trim(),
        targetDate: targetDate || null,
        priority,
      });
      return {
        ticket,
        projectId: chosen.id,
        assigneeName: chosen.name,
        ...(chosen.kind === "agent" ? { agentId: chosen.agent?.id ?? chosen.id } : {}),
      };
    },
    onSuccess: async (created) => {
      if (chosen?.activateAgentId || chosen?.enableFactory) {
        void queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
        void queryClient.invalidateQueries({ queryKey: ["projects"] });
      }
      // Refetched before the dialog closes, so the new task is already in the list.
      await queryClient.invalidateQueries({ queryKey: globalTaskKeys.all });
      onCreated?.(created);
      onOpenChange(false);
    },
  });

  const canCreate = title.trim().length > 0 && chosen !== undefined && !create.isPending;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="sm:max-w-2xl"
        data-testid="new-task-dialog"
        onPointerDownOutside={(event) => {
          if (picking) event.preventDefault();
        }}
        onInteractOutside={(event) => {
          if (picking) event.preventDefault();
        }}
      >
        <DialogHeader className="pr-10">
          <DialogTitle className="sr-only">New task</DialogTitle>
          <Input
            value={title}
            placeholder="Name your task"
            aria-label="Task title"
            data-testid="new-task-title"
            className="mobile-touch-target h-9 px-3 font-heading text-[1.25em] font-[600] md:text-[1.25em]"
            onChange={(event) => setTitle(event.target.value)}
          />
          <DialogDescription className="sr-only">
            Files a task on the board of the agent or project you assign it to.
          </DialogDescription>
        </DialogHeader>
        {/* Priority is a compact chip at the row's end; a phone gives Assign to its own row so
            the name reads in full, and Target date shares the next with Priority. */}
        <div
          ref={setPopoverContainer}
          className="grid grid-cols-[minmax(0,1fr)_auto] gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]"
        >
          <Popover
            open={picking}
            onOpenChange={(next) => {
              setPicking(next);
              if (!next) setSearch("");
            }}
          >
            <PopoverTrigger asChild>
              <button
                type="button"
                aria-label="Assign to"
                data-testid="new-task-assign"
                className="col-span-2 flex h-9 min-w-0 items-center gap-2 rounded-md border border-input px-3 text-sm max-md:h-11 md:col-span-1"
              >
                <span className="text-muted-foreground">Assign to</span>
                {chosenAgent && <AgentMark icon={chosenAgent.icon} builtin={chosenAgent.builtin} />}
                {chosenProject && <FolderIcon className="size-4 shrink-0 text-muted-foreground" />}
                <span className="min-w-0 flex-1 truncate text-left">
                  {chosenAgent?.name ?? chosenProject?.name ?? "Pick an agent or project"}
                </span>
                <ChevronDownIcon className="size-4 shrink-0 opacity-60" />
              </button>
            </PopoverTrigger>
            <PopoverContent
              align="start"
              container={popoverContainer}
              className="w-80 max-w-[calc(100vw-2rem)] p-0 max-md:w-(--radix-popover-trigger-width)"
              data-testid="new-task-assign-options"
            >
              <Command label="Assign to" shouldFilter={false} defaultValue={assignee}>
                <CommandList aria-label="Agents and projects" className="max-h-72">
                  <CommandEmpty>No matching agents or projects.</CommandEmpty>
                  {shownAgents.length > 0 && (
                    <CommandGroup heading="Agents">
                      {shownAgents.map((agent) => (
                        <CommandItem
                          key={agent.id}
                          value={agent.id}
                          data-checked={agent.id === assignee}
                          onSelect={() => choose(agent.id)}
                        >
                          <AgentMark icon={agent.icon} builtin={agent.builtin} />
                          <span className="flex min-w-0 flex-col">
                            <span className="flex min-w-0 items-baseline gap-2">
                              <span className="shrink-0">{agent.name}</span>
                              {agent.description && (
                                <span className="truncate text-xs text-muted-foreground">
                                  {agent.description}
                                </span>
                              )}
                            </span>
                            <AgentEntryLine
                              agent={agent.agent}
                              testId={`new-task-agent-entry-${agent.id}`}
                            />
                          </span>
                        </CommandItem>
                      ))}
                    </CommandGroup>
                  )}
                  {shownProjects.length > 0 && (
                    <CommandGroup heading="Projects">
                      {shownProjects.map((project) => (
                        <CommandItem
                          key={project.id}
                          value={project.id}
                          data-checked={project.id === assignee}
                          onSelect={() => choose(project.id)}
                        >
                          <FolderIcon className="size-4 text-muted-foreground" />
                          <span className="truncate">{project.name}</span>
                        </CommandItem>
                      ))}
                    </CommandGroup>
                  )}
                </CommandList>
                <CommandInput
                  aria-label="Search agents and projects"
                  placeholder="Search agents and projects…"
                  value={search}
                  onValueChange={setSearch}
                  maxLength={200}
                />
              </Command>
            </PopoverContent>
          </Popover>
          <label className="relative flex h-9 items-center rounded-md border border-input px-3 text-sm max-md:h-11">
            {/* Desktop Firefox draws its own icon, which can't be restyled, so ours gives way. */}
            <CalendarIcon className="size-4 shrink-0 text-muted-foreground md:supports-[-moz-appearance:none]:hidden" />
            {/* An empty date field shows the browser's "mm/dd/yyyy"; it reads as the field's name
                instead until it's focused or filled. */}
            <input
              type="date"
              value={targetDate}
              aria-label="Target date"
              data-testid="new-task-target-date"
              className={cn(
                "peer absolute inset-0 size-full min-w-0 rounded-md bg-transparent pr-3 pl-9 outline-none focus-visible:ring-3 focus-visible:ring-ring/50 md:supports-[-moz-appearance:none]:pl-3",
                // The browser's picker button lies unseen over our icon, so one icon opens it.
                "[&::-webkit-calendar-picker-indicator]:absolute [&::-webkit-calendar-picker-indicator]:inset-y-0 [&::-webkit-calendar-picker-indicator]:left-0 [&::-webkit-calendar-picker-indicator]:m-0 [&::-webkit-calendar-picker-indicator]:h-full [&::-webkit-calendar-picker-indicator]:w-9 [&::-webkit-calendar-picker-indicator]:cursor-pointer [&::-webkit-calendar-picker-indicator]:rounded-md [&::-webkit-calendar-picker-indicator]:bg-none [&::-webkit-calendar-picker-indicator]:p-0",
                !targetDate && !targetDatePartial && "text-transparent focus:text-foreground",
              )}
              onChange={(event) => {
                setTargetDate(event.target.value);
                setTargetDatePartial(false);
              }}
              // A half-typed date still reads as "", so keep it visible rather than covered.
              onBlur={(event) => setTargetDatePartial(event.currentTarget.validity.badInput)}
            />
            {!targetDate && !targetDatePartial && (
              <span
                aria-hidden
                className="pointer-events-none absolute right-3 left-9 truncate whitespace-nowrap text-muted-foreground peer-focus:hidden md:supports-[-moz-appearance:none]:right-9 md:supports-[-moz-appearance:none]:left-3"
              >
                Target date
              </span>
            )}
          </label>
          <PrioritySelect
            value={priority}
            data-testid="new-task-priority"
            // As tall as the pickers it sits beside.
            className="mobile-touch-target data-[size=default]:h-9"
            onChange={(next) => {
              setPriority(next);
              // Ask while the person is choosing Urgent, so its first question can notify them.
              if (next === "urgent") requestUrgentNoticePermission();
            }}
          />
        </div>
        <Textarea
          value={description}
          // Grows with the brief, then scrolls, so Create task stays on screen.
          className="max-h-[40dvh] min-h-30"
          aria-label="What done looks like"
          data-testid="new-task-description"
          placeholder="What does done look like? Add any context the agent needs."
          onChange={(event) => setDescription(event.target.value)}
        />
        {/* Turning a board on starts its lead's sessions, so it's said before Create. */}
        {chosen?.enableFactory && (
          <p className="text-xs text-muted-foreground" data-testid="new-task-turns-on">
            Creating this turns on Factory for {chosen.name}, so its lead can take the task.
          </p>
        )}
        {chosen?.activateAgentId && (
          <p className="text-xs text-muted-foreground" data-testid="new-task-turns-on">
            Creating this turns on {chosen.name}, so it can take the task.
          </p>
        )}
        {create.error && (
          <p role="alert" className="text-sm text-destructive">
            {create.error instanceof Error ? create.error.message : "Couldn't create the task"}
          </p>
        )}
        <DialogFooter>
          <Button
            variant="outline"
            className="mobile-touch-target"
            componentId="global-tasks.new.cancel"
            onClick={() => onOpenChange(false)}
          >
            Cancel
          </Button>
          <Button
            className="mobile-touch-target"
            componentId="global-tasks.new.create"
            data-testid="new-task-create"
            disabled={!canCreate}
            onClick={() => create.mutate()}
          >
            Create task
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
