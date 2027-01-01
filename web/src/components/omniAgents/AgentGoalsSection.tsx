// The agent's Goals, pinned above Tasks in the agent panel and the phone sheet.
// Clicking a goal filters the Tasks below to it.

import { useState } from "react";
import { MoreHorizontal, Target } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useAgentGoals, useCreateGoal, useDeleteGoal, useUpdateGoal } from "@/hooks/useGoals";
import { formatGoalCounts, type Goal } from "@/lib/goalsApi";
import { cn } from "@/lib/utils";
import { GoalFormDialog } from "./GoalFormDialog";

export interface AgentGoalsSectionProps {
  agentId: string;
  /** The goal whose tasks the Tasks list below is filtered to. */
  selectedGoalId: string | null;
  onSelectGoal: (goalId: string | null) => void;
}

export function AgentGoalsSection({
  agentId,
  selectedGoalId,
  onSelectGoal,
}: AgentGoalsSectionProps) {
  const goalsQuery = useAgentGoals(agentId);
  const createGoal = useCreateGoal();
  const updateGoal = useUpdateGoal();
  const deleteGoal = useDeleteGoal();
  const [formOpen, setFormOpen] = useState(false);
  const [formMode, setFormMode] = useState<"create" | "edit">("create");
  const [editingGoal, setEditingGoal] = useState<Goal | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const goals = goalsQuery.data ?? [];

  function openCreate() {
    setFormMode("create");
    setEditingGoal(null);
    setFormOpen(true);
  }

  function openEdit(goal: Goal) {
    setFormMode("edit");
    setEditingGoal(goal);
    setFormOpen(true);
  }

  async function runAction(action: () => Promise<unknown>) {
    setActionError(null);
    try {
      await action();
    } catch (err) {
      setActionError(
        err instanceof Error && err.message ? err.message : "Could not update the goal.",
      );
    }
  }

  return (
    <section aria-label="Goals" className="flex flex-col gap-2 px-3 pt-3">
      <header className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Target aria-hidden className="size-4 text-muted-foreground" />
          <h2 className="text-sm font-semibold text-foreground">Goals</h2>
          {goalsQuery.data ? (
            <Badge variant="secondary" className="px-1.5">
              {goals.length}
            </Badge>
          ) : null}
        </div>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="min-h-[44px] sm:min-h-0"
          onClick={openCreate}
        >
          + Add goal
        </Button>
      </header>

      {goalsQuery.isLoading ? (
        <p className="text-xs text-muted-foreground">Loading goals…</p>
      ) : goalsQuery.isError ? (
        <p className="text-xs text-muted-foreground">Goals are unavailable right now.</p>
      ) : goals.length === 0 ? (
        <p className="text-xs text-muted-foreground">No goals yet.</p>
      ) : (
        <ul className="flex flex-col gap-1.5">
          {goals.map((goal) => {
            const selected = goal.id === selectedGoalId;
            const paused = goal.status === "paused";
            const achieved = goal.status === "achieved";
            return (
              <li
                key={goal.id}
                className={cn(
                  "flex items-start rounded-lg border bg-background",
                  selected ? "border-primary bg-primary/5" : "border-border",
                )}
              >
                <button
                  type="button"
                  aria-pressed={selected}
                  onClick={() => onSelectGoal(selected ? null : goal.id)}
                  className="min-h-[44px] min-w-0 flex-1 px-3 py-2 text-left sm:min-h-0"
                >
                  <span className="block truncate text-sm font-semibold text-foreground">
                    {goal.title}
                  </span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {paused ? "Paused · " : achieved ? "Achieved · " : ""}
                    {formatGoalCounts(goal)}
                    {selected ? " · Filtering tasks" : ""}
                  </span>
                </button>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label={`Actions for ${goal.title}`}
                      className="mt-1 mr-1 size-11 sm:size-7"
                    >
                      <MoreHorizontal aria-hidden />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem onSelect={() => openEdit(goal)}>Edit</DropdownMenuItem>
                    {!achieved ? (
                      <DropdownMenuItem
                        onSelect={() =>
                          runAction(() =>
                            updateGoal.mutateAsync({
                              goalId: goal.id,
                              patch: { status: paused ? "active" : "paused" },
                            }),
                          )
                        }
                      >
                        {paused ? "Resume" : "Pause"}
                      </DropdownMenuItem>
                    ) : null}
                    {!achieved ? (
                      <DropdownMenuItem
                        onSelect={() =>
                          runAction(() =>
                            updateGoal.mutateAsync({
                              goalId: goal.id,
                              patch: { status: "achieved" },
                            }),
                          )
                        }
                      >
                        Mark achieved
                      </DropdownMenuItem>
                    ) : null}
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      variant="destructive"
                      onSelect={() => {
                        if (selected) onSelectGoal(null);
                        void runAction(() => deleteGoal.mutateAsync(goal.id));
                      }}
                    >
                      Delete
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </li>
            );
          })}
        </ul>
      )}

      {actionError ? (
        <p role="alert" className="text-xs text-destructive">
          {actionError}
        </p>
      ) : null}

      <GoalFormDialog
        open={formOpen}
        onOpenChange={setFormOpen}
        mode={formMode}
        goal={editingGoal}
        onCreate={(input) => createGoal.mutateAsync({ ...input, agent_id: agentId })}
        onUpdate={(patch) =>
          editingGoal
            ? updateGoal.mutateAsync({ goalId: editingGoal.id, patch })
            : Promise.resolve(undefined)
        }
      />
    </section>
  );
}
