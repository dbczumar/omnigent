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
import {
  createGlobalTask,
  type GlobalTaskAgent,
  type GlobalTaskProject,
  globalTaskKeys,
} from "@/lib/globalTasksApi";
import { listOmniAgents, OMNI_AGENTS_QUERY_KEY, type OmniAgent } from "@/lib/omniAgentsApi";
import { retryTransientErrors } from "@/lib/queryRetry";
import { cn } from "@/lib/utils";
import { AgentMark } from "@/pages/globalTasks/AgentMark";
import type { TicketPriority } from "@/lib/ticketPriority";
import { requestUrgentNoticePermission } from "@/lib/urgentNotices";

export interface NewTaskDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Boards the task can be filed on; only ones the caller may file on are offered. */
  projects: GlobalTaskProject[];
  /** Which of those boards are agents', Omni first; they're offered ahead of projects. */
  agents?: GlobalTaskAgent[];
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
}: NewTaskDialogProps) {
  const queryClient = useQueryClient();
  const fileableAgents = agents.filter((agent) => agent.can_file);
  const agentIds = new Set(agents.map((agent) => agent.id));
  const fileableProjects = projects.filter(
    (project) => project.can_file && !agentIds.has(project.id),
  );
  const [title, setTitle] = useState("");
  const [assignee, setAssignee] = useState<string>(
    fileableAgents[0]?.id ?? fileableProjects[0]?.id ?? "",
  );
  const [picking, setPicking] = useState(false);
  const [search, setSearch] = useState("");
  const [targetDate, setTargetDate] = useState("");
  const [targetDatePartial, setTargetDatePartial] = useState(false);
  const [description, setDescription] = useState("");
  const [priority, setPriority] = useState<TicketPriority>("none");
  const chosenAgent = fileableAgents.find((agent) => agent.id === assignee);
  const chosenProject = fileableProjects.find((project) => project.id === assignee);
  const shownAgents = fileableAgents.filter((agent) => matches(agent.name, search));
  // The nav's agent list carries each agent's owner, Managers and activity; a task board
  // row is the agent's project, so match on that.
  const entries = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    select: (list) => new Map(list.map((agent): [string, OmniAgent] => [agent.project_id, agent])),
    enabled: open && fileableAgents.length > 0,
    staleTime: 30_000,
    retry: retryTransientErrors,
  }).data;
  const shownProjects = fileableProjects.filter((project) => matches(project.name, search));
  const choose = (id: string) => {
    setAssignee(id);
    setPicking(false);
    setSearch("");
  };

  const create = useMutation({
    mutationFn: () =>
      createGlobalTask({
        projectId: assignee,
        title: title.trim(),
        description: description.trim(),
        targetDate: targetDate || null,
        priority,
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: globalTaskKeys.all });
      onOpenChange(false);
    },
  });

  const canCreate = title.trim().length > 0 && assignee !== "" && !create.isPending;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl" data-testid="new-task-dialog">
        <DialogHeader className="pr-10">
          <DialogTitle className="sr-only">New task</DialogTitle>
          <Input
            value={title}
            placeholder="Name your task"
            aria-label="Task title"
            data-testid="new-task-title"
            className="h-9 px-3 font-heading text-[1.25em] font-[600] md:text-[1.25em]"
            onChange={(event) => setTitle(event.target.value)}
          />
          <DialogDescription className="sr-only">
            Files a task on the board of the agent or project you assign it to.
          </DialogDescription>
        </DialogHeader>
        {/* A phone stacks the pickers so each reads in full. */}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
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
                className="flex h-9 min-w-0 items-center gap-2 rounded-md border border-input px-3 text-sm max-md:h-11"
              >
                <span className="text-muted-foreground">Assign to</span>
                {chosenAgent && <AgentMark builtin={chosenAgent.builtin} />}
                {chosenProject && <FolderIcon className="size-4 shrink-0 text-muted-foreground" />}
                <span className="min-w-0 flex-1 truncate text-left">
                  {chosenAgent?.name ?? chosenProject?.name ?? "Pick an agent or project"}
                </span>
                <ChevronDownIcon className="size-4 shrink-0 opacity-60" />
              </button>
            </PopoverTrigger>
            <PopoverContent
              align="start"
              opaque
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
                          <AgentMark builtin={agent.builtin} />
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
                              agent={entries?.get(agent.id)}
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
          <label className="relative flex h-9 items-center gap-2 rounded-md border border-input px-3 text-sm max-md:h-11">
            <CalendarIcon className="size-4 text-muted-foreground" />
            {/* An empty date field shows the browser's "mm/dd/yyyy"; it reads as the field's name
                instead until it's focused or filled. */}
            <input
              type="date"
              value={targetDate}
              aria-label="Target date (optional)"
              data-testid="new-task-target-date"
              className={cn(
                "peer min-w-0 flex-1 bg-transparent outline-none",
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
                className="pointer-events-none absolute right-3 left-9 truncate whitespace-nowrap text-muted-foreground peer-focus:hidden"
              >
                Target date (optional)
              </span>
            )}
          </label>
          <PrioritySelect
            value={priority}
            data-testid="new-task-priority"
            className="mobile-touch-target max-md:w-full max-md:*:data-[slot=select-value]:flex-1"
            opaqueMenu
            onChange={(next) => {
              setPriority(next);
              // Ask while the person is choosing Urgent, so its first question can notify them.
              if (next === "urgent") requestUrgentNoticePermission();
            }}
          />
        </div>
        <Textarea
          value={description}
          rows={5}
          aria-label="What done looks like"
          data-testid="new-task-description"
          placeholder="What does done look like? Add any context the agent needs."
          onChange={(event) => setDescription(event.target.value)}
        />
        {create.error && (
          <p role="alert" className="text-sm text-destructive">
            {create.error instanceof Error ? create.error.message : "Couldn't create the task"}
          </p>
        )}
        <DialogFooter>
          <Button
            variant="outline"
            componentId="global-tasks.new.cancel"
            onClick={() => onOpenChange(false)}
          >
            Cancel
          </Button>
          <Button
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
