// One calm banner per systemic failure: a single cause paused many tasks, so the
// fix is a single action for all of them.

import { useState } from "react";
import { AlertTriangle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { withBasePath } from "@/lib/basePath";
import { cn } from "@/lib/utils";
import { bulkUnblockSystemicBlocker, type SystemicBlockerGroup } from "@/lib/needsYouApi";

export interface SystemicBlockersBannerProps {
  blockers: SystemicBlockerGroup[];
  /** Resumes the blocker's tasks. Defaults to the bulk unblock endpoint. */
  onUnblock?: (blocker: SystemicBlockerGroup) => Promise<{ resumed_count: number } | void>;
}

function taskCountLabel(count: number): string {
  return `${count} ${count === 1 ? "task" : "tasks"} paused`;
}

function SystemicBlockerItem({
  blocker,
  onUnblock,
}: {
  blocker: SystemicBlockerGroup;
  onUnblock: NonNullable<SystemicBlockersBannerProps["onUnblock"]>;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [resumed, setResumed] = useState<number | null>(null);
  const tone =
    blocker.kind === "model_budget" || blocker.kind === "spend_limit"
      ? "border-amber-500/30 bg-amber-500/5"
      : "border-destructive/30 bg-destructive/5";
  const bulkLabel = `Unblock & resume all (${blocker.affected_count})`;

  async function handleUnblock() {
    setPending(true);
    setError(null);
    try {
      const result = await onUnblock(blocker);
      setResumed(result?.resumed_count ?? blocker.affected_count);
    } catch {
      setError("Could not resume blocked tasks. Please try again.");
    } finally {
      setPending(false);
    }
  }

  return (
    <section
      aria-label={blocker.title}
      className={cn("rounded-lg border px-3 py-2.5 text-sm", tone)}
    >
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <AlertTriangle
          aria-hidden
          className="mt-0.5 size-4 shrink-0 text-amber-600 dark:text-amber-400"
        />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-medium text-foreground">{blocker.title}</h3>
            <span className="rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">
              {taskCountLabel(blocker.affected_count)}
            </span>
          </div>
          {blocker.detail ? <p className="mt-0.5 text-muted-foreground">{blocker.detail}</p> : null}
          {error ? (
            <p role="alert" className="mt-1 text-destructive">
              {error}
            </p>
          ) : null}
          {resumed !== null && !error ? (
            <p role="status" className="mt-1 text-muted-foreground">
              Resumed {resumed} {resumed === 1 ? "task" : "tasks"}.
            </p>
          ) : null}
        </div>
        <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
          {blocker.action_url ? (
            <a
              href={withBasePath(blocker.action_url)}
              className="inline-flex min-h-[44px] items-center rounded-md px-3 text-sm text-primary underline-offset-4 hover:underline sm:min-h-0 sm:py-1"
            >
              {blocker.action_label}
            </a>
          ) : null}
          {blocker.can_bulk_unblock ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="min-h-[44px] sm:min-h-0"
              disabled={pending || resumed !== null}
              onClick={handleUnblock}
            >
              {pending
                ? "Resuming…"
                : blocker.action_url
                  ? bulkLabel
                  : blocker.action_label || bulkLabel}
            </Button>
          ) : null}
        </div>
      </div>
    </section>
  );
}

export function SystemicBlockersBanner({ blockers, onUnblock }: SystemicBlockersBannerProps) {
  const visibleBlockers = blockers.filter(
    (blocker) => blocker.affected_count > 0 || blocker.affected_task_ids.length > 0,
  );
  if (visibleBlockers.length === 0) return null;
  const unblock =
    onUnblock ?? ((blocker) => bulkUnblockSystemicBlocker(blocker.group_key ?? blocker.id));
  return (
    <div className="flex flex-col gap-2" aria-label="Systemic problems">
      {visibleBlockers.map((blocker) => (
        <SystemicBlockerItem key={blocker.id} blocker={blocker} onUnblock={unblock} />
      ))}
    </div>
  );
}
