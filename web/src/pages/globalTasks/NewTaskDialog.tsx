import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CalendarIcon, FolderIcon } from "lucide-react";
import { useState } from "react";

import { PrioritySelect } from "@/components/TicketPriority";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { createGlobalTask, type GlobalTaskProject, globalTaskKeys } from "@/lib/globalTasksApi";
import type { TicketPriority } from "@/lib/ticketPriority";
import { requestUrgentNoticePermission } from "@/lib/urgentNotices";

export interface NewTaskDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Boards the task can be filed on; only ones the caller may file on are offered. */
  projects: GlobalTaskProject[];
}

/**
 * "New task": a name, who it's assigned to, a priority, an optional target date and what done
 * looks like.
 * Mount it only while open, so each opening starts blank.
 */
export function NewTaskDialog({ open, onOpenChange, projects }: NewTaskDialogProps) {
  const queryClient = useQueryClient();
  const fileable = projects.filter((project) => project.can_file);
  const [title, setTitle] = useState("");
  const [assignee, setAssignee] = useState<string>(fileable[0]?.id ?? "");
  const [targetDate, setTargetDate] = useState("");
  const [description, setDescription] = useState("");
  const [priority, setPriority] = useState<TicketPriority>("none");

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
            Files a task on the board of the project you assign it to.
          </DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-3">
          <Select value={assignee} onValueChange={setAssignee}>
            <SelectTrigger aria-label="Assign to" data-testid="new-task-assign">
              <span className="text-muted-foreground">Assign to</span>
              <SelectValue placeholder="Pick a project" />
            </SelectTrigger>
            <SelectContent>
              <SelectGroup>
                <SelectLabel>Agents</SelectLabel>
                <div className="px-2 py-1.5 text-xs text-muted-foreground">
                  Agents arrive soon. For now, file on a project.
                </div>
              </SelectGroup>
              <SelectGroup>
                <SelectLabel>Projects</SelectLabel>
                {fileable.map((project) => (
                  <SelectItem key={project.id} value={project.id}>
                    <FolderIcon className="size-4 text-muted-foreground" />
                    {project.name}
                  </SelectItem>
                ))}
              </SelectGroup>
            </SelectContent>
          </Select>
          <label className="flex h-9 items-center gap-2 rounded-md border border-input px-3 text-sm">
            <CalendarIcon className="size-4 text-muted-foreground" />
            <span className="sr-only">Target date (optional)</span>
            <input
              type="date"
              value={targetDate}
              aria-label="Target date (optional)"
              data-testid="new-task-target-date"
              className="min-w-0 flex-1 bg-transparent outline-none"
              onChange={(event) => setTargetDate(event.target.value)}
            />
          </label>
          <PrioritySelect
            value={priority}
            data-testid="new-task-priority"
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
