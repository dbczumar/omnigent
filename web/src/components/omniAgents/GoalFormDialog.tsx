// Create or edit a goal. Only the fields a person needs: a title, optional
// success criteria, priority, and for creation an owner and for editing a status.

import { useState, type FormEvent } from "react";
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
import { Textarea } from "@/components/ui/textarea";
import type {
  Goal,
  GoalCreateInput,
  GoalPriority,
  GoalStatus,
  GoalUpdateInput,
} from "@/lib/goalsApi";

export interface GoalOwnerOption {
  /** Null for a personal goal. */
  agentId: string | null;
  label: string;
}

export interface GoalFormDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode: "create" | "edit";
  /** The goal being edited. Required in edit mode. */
  goal?: Goal | null;
  /** When given on create, shows an Owner selector (Personal or an agent). */
  ownerOptions?: GoalOwnerOption[];
  onCreate?: (input: GoalCreateInput) => Promise<unknown>;
  onUpdate?: (patch: GoalUpdateInput) => Promise<unknown>;
}

const PRIORITY_OPTIONS: { value: GoalPriority; label: string }[] = [
  { value: "urgent", label: "Urgent" },
  { value: "high", label: "High" },
  { value: "normal", label: "Normal" },
  { value: "low", label: "Low" },
];

const STATUS_OPTIONS: { value: Exclude<GoalStatus, "archived">; label: string }[] = [
  { value: "active", label: "Active" },
  { value: "paused", label: "Paused" },
  { value: "achieved", label: "Achieved" },
];

const SELECT_CLASS =
  "h-11 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground sm:h-8 focus-visible:outline-none focus-visible:ring-3 focus-visible:ring-ring/50";

const OWNER_NONE = "__personal__";

export function GoalFormDialog(props: GoalFormDialogProps) {
  const { open, onOpenChange, mode } = props;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        {/* Radix unmounts the content on close, so each open starts from a fresh form. */}
        <GoalForm {...props} key={mode === "edit" ? (props.goal?.id ?? "edit") : "create"} />
      </DialogContent>
    </Dialog>
  );
}

function GoalForm({
  onOpenChange,
  mode,
  goal,
  ownerOptions,
  onCreate,
  onUpdate,
}: GoalFormDialogProps) {
  const [title, setTitle] = useState(mode === "edit" ? (goal?.title ?? "") : "");
  const [description, setDescription] = useState(mode === "edit" ? (goal?.description ?? "") : "");
  const [priority, setPriority] = useState<GoalPriority>(
    mode === "edit" ? (goal?.priority ?? "normal") : "normal",
  );
  const [status, setStatus] = useState<Exclude<GoalStatus, "archived">>(
    mode === "edit" && goal?.status && goal.status !== "archived" ? goal.status : "active",
  );
  const [owner, setOwner] = useState<string>(
    mode === "create" && ownerOptions?.[0]?.agentId ? ownerOptions[0].agentId : OWNER_NONE,
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const trimmedTitle = title.trim();
  const canSubmit = trimmedTitle.length > 0 && !submitting;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      if (mode === "edit") {
        await onUpdate?.({
          title: trimmedTitle,
          description: description.trim() || null,
          priority,
          status,
        });
      } else {
        const agentId = owner === OWNER_NONE ? null : owner;
        await onCreate?.({
          title: trimmedTitle,
          description: description.trim() || null,
          priority,
          ...(ownerOptions ? { agent_id: agentId } : {}),
        });
      }
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error && err.message ? err.message : "Could not save the goal.");
    } finally {
      setSubmitting(false);
    }
  }

  const isEdit = mode === "edit";
  return (
    <>
      <DialogHeader>
        <DialogTitle>{isEdit ? "Edit goal" : "New goal"}</DialogTitle>
        <DialogDescription>A goal is the outcome this work is pointed at.</DialogDescription>
      </DialogHeader>
      <form onSubmit={handleSubmit} className="flex flex-col gap-4">
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium text-foreground">Title</span>
          <Input
            autoFocus
            required
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="e.g. Keep inbox under 10 items"
            className="min-h-[44px] sm:min-h-0"
          />
        </label>
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium text-foreground">
            Success criteria <span className="font-normal text-muted-foreground">(optional)</span>
          </span>
          <Textarea
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            rows={3}
            placeholder="How will you know it is done?"
          />
        </label>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <label className="flex flex-col gap-1.5 text-sm">
            <span className="font-medium text-foreground">Priority</span>
            <select
              value={priority}
              onChange={(event) => setPriority(event.target.value as GoalPriority)}
              className={SELECT_CLASS}
            >
              {PRIORITY_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          {isEdit ? (
            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-foreground">Status</span>
              <select
                value={status}
                onChange={(event) =>
                  setStatus(event.target.value as Exclude<GoalStatus, "archived">)
                }
                className={SELECT_CLASS}
              >
                {STATUS_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          ) : ownerOptions && ownerOptions.length > 0 ? (
            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-foreground">Owner</span>
              <select
                value={owner}
                onChange={(event) => setOwner(event.target.value)}
                className={SELECT_CLASS}
              >
                {ownerOptions.map((option) => (
                  <option key={option.agentId ?? OWNER_NONE} value={option.agentId ?? OWNER_NONE}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
        </div>
        {error ? (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        ) : null}
        <DialogFooter>
          <Button
            type="button"
            variant="ghost"
            className="min-h-[44px] sm:min-h-0"
            onClick={() => onOpenChange(false)}
          >
            Cancel
          </Button>
          <Button type="submit" disabled={!canSubmit} className="min-h-[44px] sm:min-h-0">
            {submitting ? "Saving…" : isEdit ? "Save changes" : "Create goal"}
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
