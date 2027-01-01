// The Goals subtab of Global Tasks: every goal you can see, across agents and
// your personal goals. Clicking a goal opens its tasks.

import { useMemo, useState, type ReactNode } from "react";
import { MoreHorizontal, Search, Target } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useCreateGoal, useDeleteGoal, useGlobalGoals, useUpdateGoal } from "@/hooks/useGoals";
import { formatGoalCounts, type Goal, type GoalStatus } from "@/lib/goalsApi";
import { cn } from "@/lib/utils";
import { GoalFormDialog, type GoalOwnerOption } from "./GoalFormDialog";

export interface GlobalGoalsTabProps {
  /** Opens the Tasks list filtered to this goal. */
  onViewTasks: (goalId: string) => void;
  /** Agents the user can own a goal for, offered when creating one. */
  agents?: { id: string; name: string }[];
}

type OwnerFilter = "all" | "agents" | "personal";
type StatusFilter = GoalStatus | "all";
type SortKey = "needs_you" | "recent" | "title";

const OWNER_CHIPS: { value: OwnerFilter; label: string }[] = [
  { value: "all", label: "All (You + Agents)" },
  { value: "agents", label: "Agents" },
  { value: "personal", label: "Personal" },
];

const STATUS_CHIPS: { value: StatusFilter; label: string }[] = [
  { value: "active", label: "Active" },
  { value: "paused", label: "Paused" },
  { value: "achieved", label: "Achieved" },
  { value: "all", label: "All" },
];

const SELECT_CLASS =
  "h-11 rounded-md border border-input bg-background px-2 text-sm text-foreground sm:h-8 focus-visible:outline-none focus-visible:ring-3 focus-visible:ring-ring/50";

function chipClass(active: boolean) {
  return cn(
    "min-h-[44px] rounded-full border px-3 text-xs sm:min-h-0 sm:py-1",
    active
      ? "border-primary/40 bg-primary/10 text-primary"
      : "border-border bg-background text-muted-foreground hover:text-foreground",
  );
}

function sortGoals(goals: Goal[], key: SortKey): Goal[] {
  const sorted = [...goals];
  if (key === "needs_you") {
    sorted.sort((a, b) => b.needs_you_count - a.needs_you_count || b.updated_at - a.updated_at);
  } else if (key === "recent") {
    sorted.sort((a, b) => b.updated_at - a.updated_at);
  } else {
    sorted.sort((a, b) => a.title.localeCompare(b.title));
  }
  return sorted;
}

function matchesSearch(goal: Goal, query: string): boolean {
  if (!query) return true;
  const haystack = [goal.title, goal.description ?? "", goal.agent_name ?? ""]
    .join(" ")
    .toLowerCase();
  return haystack.includes(query);
}

function GlobalGoalRow({
  goal,
  onViewTasks,
  onEdit,
  onUpdateStatus,
  onDelete,
}: {
  goal: Goal;
  onViewTasks: (goalId: string) => void;
  onEdit: (goal: Goal) => void;
  onUpdateStatus: (goal: Goal, status: GoalStatus) => void;
  onDelete: (goal: Goal) => void;
}) {
  const paused = goal.status === "paused";
  const achieved = goal.status === "achieved";
  return (
    <li className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2 last:border-b-0 sm:flex-nowrap">
      <button
        type="button"
        onClick={() => onViewTasks(goal.id)}
        className="flex min-h-[44px] min-w-0 flex-1 items-start gap-3 py-1 text-left sm:min-h-0"
      >
        <Target aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-2">
            <span className="truncate text-sm font-semibold text-foreground">{goal.title}</span>
            {goal.needs_you_count > 0 ? (
              <span className="rounded-full bg-tag-pink px-2 py-0.5 text-xs text-brand-accent">
                {goal.needs_you_count} needs you
              </span>
            ) : null}
            {paused ? <span className="text-xs text-muted-foreground">Paused</span> : null}
            {achieved ? <span className="text-xs text-muted-foreground">Achieved</span> : null}
          </span>
          {goal.description ? (
            <span className="line-clamp-1 block text-xs text-muted-foreground">
              {goal.description}
            </span>
          ) : null}
        </span>
        <span className="hidden shrink-0 flex-col items-end gap-1 text-right text-xs text-muted-foreground sm:flex">
          <span>{formatGoalCounts(goal)}</span>
          <Badge variant="outline" className="px-1.5">
            {goal.agent_id ? (goal.agent_name ?? "Agent") : "Personal"}
          </Badge>
        </span>
      </button>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="min-h-[44px] sm:min-h-0"
        onClick={() => onViewTasks(goal.id)}
      >
        View tasks →
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={`Actions for ${goal.title}`}
            className="size-11 sm:size-7"
          >
            <MoreHorizontal aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => onEdit(goal)}>Edit</DropdownMenuItem>
          {!achieved ? (
            <DropdownMenuItem onSelect={() => onUpdateStatus(goal, paused ? "active" : "paused")}>
              {paused ? "Resume" : "Pause"}
            </DropdownMenuItem>
          ) : null}
          {!achieved ? (
            <DropdownMenuItem onSelect={() => onUpdateStatus(goal, "achieved")}>
              Mark achieved
            </DropdownMenuItem>
          ) : null}
          <DropdownMenuSeparator />
          <DropdownMenuItem variant="destructive" onSelect={() => onDelete(goal)}>
            Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </li>
  );
}

function GoalGroup({
  title,
  goals,
  render,
}: {
  title: string;
  goals: Goal[];
  render: (goal: Goal) => ReactNode;
}) {
  if (goals.length === 0) return null;
  return (
    <section aria-label={title} className="flex flex-col">
      <h3 className="flex items-center gap-2 px-3 pb-1 pt-3 text-xs font-medium uppercase tracking-wide text-muted-foreground">
        {title}
        <span>({goals.length})</span>
      </h3>
      <ul className="rounded-lg border border-border bg-background">{goals.map(render)}</ul>
    </section>
  );
}

const NO_AGENTS: NonNullable<GlobalGoalsTabProps["agents"]> = [];

export function GlobalGoalsTab({ onViewTasks, agents = NO_AGENTS }: GlobalGoalsTabProps) {
  const [search, setSearch] = useState("");
  const [owner, setOwner] = useState<OwnerFilter>("all");
  const [status, setStatus] = useState<StatusFilter>("active");
  const [sort, setSort] = useState<SortKey>("needs_you");
  const [formOpen, setFormOpen] = useState(false);
  const [editingGoal, setEditingGoal] = useState<Goal | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const goalsQuery = useGlobalGoals({ status });
  const createGoal = useCreateGoal();
  const updateGoal = useUpdateGoal();
  const deleteGoal = useDeleteGoal();

  const ownerOptions: GoalOwnerOption[] = [
    { agentId: null, label: "Personal" },
    ...agents.map((agent) => ({ agentId: agent.id, label: agent.name })),
  ];

  const visible = useMemo(() => {
    const query = search.trim().toLowerCase();
    const matching = (goalsQuery.data ?? []).filter(
      (goal) =>
        matchesSearch(goal, query) &&
        (owner === "all" ||
          (owner === "agents" && goal.agent_id !== null) ||
          (owner === "personal" && goal.agent_id === null)),
    );
    return sortGoals(matching, sort);
  }, [goalsQuery.data, search, owner, sort]);

  const agentGoals = visible.filter((goal) => goal.agent_id !== null);
  const personalGoals = visible.filter((goal) => goal.agent_id === null);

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
    <div className="flex flex-col gap-3 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[12rem] flex-1">
          <Search
            aria-hidden
            className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            type="search"
            aria-label="Search goals"
            placeholder="Search goals…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            className="min-h-[44px] pl-8 sm:min-h-0"
          />
        </div>
        <Button
          type="button"
          className="min-h-[44px] sm:min-h-0"
          onClick={() => {
            setEditingGoal(null);
            setFormOpen(true);
          }}
        >
          + New goal
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div role="group" aria-label="Owner" className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-muted-foreground">Owner:</span>
          {OWNER_CHIPS.map((chip) => (
            <button
              key={chip.value}
              type="button"
              aria-pressed={owner === chip.value}
              className={chipClass(owner === chip.value)}
              onClick={() => setOwner(chip.value)}
            >
              {chip.label}
            </button>
          ))}
        </div>
        <div role="group" aria-label="Status" className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-muted-foreground">Status:</span>
          {STATUS_CHIPS.map((chip) => (
            <button
              key={chip.value}
              type="button"
              aria-pressed={status === chip.value}
              className={chipClass(status === chip.value)}
              onClick={() => setStatus(chip.value)}
            >
              {chip.label}
            </button>
          ))}
        </div>
        <label className="ml-auto flex items-center gap-1.5 text-xs text-muted-foreground">
          Sort
          <select
            value={sort}
            onChange={(event) => setSort(event.target.value as SortKey)}
            className={SELECT_CLASS}
          >
            <option value="needs_you">Needs you first</option>
            <option value="recent">Recently updated</option>
            <option value="title">Title</option>
          </select>
        </label>
      </div>

      <p className="text-xs text-muted-foreground">Click any goal to filter its tasks.</p>

      {actionError ? (
        <p role="alert" className="text-xs text-destructive">
          {actionError}
        </p>
      ) : null}

      {goalsQuery.isLoading ? (
        <p className="text-sm text-muted-foreground">Loading goals…</p>
      ) : goalsQuery.isError ? (
        <p className="text-sm text-muted-foreground">Goals are unavailable right now.</p>
      ) : visible.length === 0 ? (
        <p className="text-sm text-muted-foreground">No goals match these filters.</p>
      ) : null}

      {owner !== "personal" ? (
        <GoalGroup
          title="Agent goals"
          goals={agentGoals}
          render={(goal) => (
            <GlobalGoalRow
              key={goal.id}
              goal={goal}
              onViewTasks={onViewTasks}
              onEdit={(g) => {
                setEditingGoal(g);
                setFormOpen(true);
              }}
              onUpdateStatus={(g, next) =>
                void runAction(() =>
                  updateGoal.mutateAsync({ goalId: g.id, patch: { status: next } }),
                )
              }
              onDelete={(g) => void runAction(() => deleteGoal.mutateAsync(g.id))}
            />
          )}
        />
      ) : null}
      {owner !== "agents" ? (
        <GoalGroup
          title="Your personal goals"
          goals={personalGoals}
          render={(goal) => (
            <GlobalGoalRow
              key={goal.id}
              goal={goal}
              onViewTasks={onViewTasks}
              onEdit={(g) => {
                setEditingGoal(g);
                setFormOpen(true);
              }}
              onUpdateStatus={(g, next) =>
                void runAction(() =>
                  updateGoal.mutateAsync({ goalId: g.id, patch: { status: next } }),
                )
              }
              onDelete={(g) => void runAction(() => deleteGoal.mutateAsync(g.id))}
            />
          )}
        />
      ) : null}

      <GoalFormDialog
        open={formOpen}
        onOpenChange={setFormOpen}
        mode={editingGoal ? "edit" : "create"}
        goal={editingGoal}
        ownerOptions={editingGoal ? undefined : ownerOptions}
        onCreate={(input) => createGoal.mutateAsync(input)}
        onUpdate={(patch) =>
          editingGoal
            ? updateGoal.mutateAsync({ goalId: editingGoal.id, patch })
            : Promise.resolve(undefined)
        }
      />
    </div>
  );
}
