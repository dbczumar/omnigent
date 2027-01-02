// Editable active-watch chips and open scheduling/connector blocker notices
// for an Omni Agent panel (and reusable inline watch row for Your automations).

import {
  CheckIcon,
  PencilIcon,
  RadioIcon,
  SquareIcon,
  TriangleAlertIcon,
  XIcon,
} from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  useAgentNotices,
  useAgentWatches,
  useResolveNotice,
  useResolveWatch,
  useUpdateWatch,
} from "@/hooks/useProactiveWatches";
import { formatWatchCadence, type LiveWatch } from "@/lib/proactiveApi";

const CADENCE_PRESETS = [
  { label: "Every 30s", seconds: 30 },
  { label: "Every 1m", seconds: 60 },
  { label: "Every 2m", seconds: 120 },
  { label: "Every 5m", seconds: 300 },
  { label: "Every 15m", seconds: 900 },
];

export interface WatchChipProps {
  watch: LiveWatch;
  agentLabel?: string;
  onSave: (input: { target_ref: string; check_interval_seconds: number }) => Promise<void>;
  onStop: () => Promise<void>;
  busy?: boolean;
}

export function EditableWatchChip({
  watch,
  agentLabel,
  onSave,
  onStop,
  busy = false,
}: WatchChipProps) {
  const [editing, setEditing] = useState(false);
  const [targetRef, setTargetRef] = useState(watch.target_ref);
  const [cadence, setCadence] = useState(watch.check_interval_seconds);

  async function handleSave() {
    const trimmed = targetRef.trim();
    if (!trimmed) return;
    await onSave({ target_ref: trimmed, check_interval_seconds: cadence });
    setEditing(false);
  }

  return (
    <div
      data-testid={`watch-chip-${watch.id}`}
      className="flex flex-col gap-1.5 rounded-lg border border-border/80 bg-muted/30 px-2.5 py-2 text-xs"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-start gap-1.5">
          <RadioIcon className="mt-0.5 size-3.5 shrink-0 text-emerald-500" aria-hidden="true" />
          <div className="min-w-0">
            <div className="truncate font-medium text-foreground">{watch.title}</div>
            <div className="truncate text-[11px] text-muted-foreground">
              {agentLabel ? `${agentLabel} · ` : ""}
              <span>{watch.target_ref}</span>
              {" · "}
              <span data-testid={`watch-cadence-${watch.id}`}>
                {formatWatchCadence(watch.check_interval_seconds)}
              </span>
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-7"
            aria-label={`Edit watch ${watch.title}`}
            disabled={busy}
            onClick={() => {
              setTargetRef(watch.target_ref);
              setCadence(watch.check_interval_seconds);
              setEditing((prev) => !prev);
            }}
            componentId="proactive.watch.edit"
          >
            <PencilIcon className="size-3.5" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-7 text-muted-foreground hover:text-destructive"
            aria-label={`Stop watch ${watch.title}`}
            disabled={busy}
            onClick={() => void onStop()}
            componentId="proactive.watch.stop"
          >
            <SquareIcon className="size-3" />
          </Button>
        </div>
      </div>

      {editing && (
        <div className="flex flex-col gap-1.5 border-t border-border/60 pt-1.5">
          <label className="flex flex-col gap-0.5 text-[11px] text-muted-foreground">
            <span>Scope</span>
            <input
              type="text"
              value={targetRef}
              onChange={(e) => setTargetRef(e.target.value)}
              aria-label="Watch scope"
              className="rounded border border-input bg-background px-2 py-1 text-xs text-foreground"
            />
          </label>
          <label className="flex flex-col gap-0.5 text-[11px] text-muted-foreground">
            <span>Cadence</span>
            <select
              value={cadence}
              onChange={(e) => setCadence(Number(e.target.value))}
              aria-label="Watch cadence"
              className="rounded border border-input bg-background px-2 py-1 text-xs text-foreground"
            >
              {!CADENCE_PRESETS.some((p) => p.seconds === cadence) && (
                <option value={cadence}>{formatWatchCadence(cadence)}</option>
              )}
              {CADENCE_PRESETS.map((preset) => (
                <option key={preset.seconds} value={preset.seconds}>
                  {preset.label}
                </option>
              ))}
            </select>
          </label>
          <div className="flex items-center justify-end gap-1">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2 text-xs"
              onClick={() => setEditing(false)}
              componentId="proactive.watch.cancel_edit"
            >
              Cancel
            </Button>
            <Button
              type="button"
              size="sm"
              className="h-7 gap-1 px-2 text-xs"
              disabled={busy || !targetRef.trim()}
              onClick={() => void handleSave()}
              componentId="proactive.watch.save_edit"
            >
              <CheckIcon className="size-3" />
              Save
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

export function ProactiveWatchesSection({ agentId }: { agentId: string }) {
  const watchesQuery = useAgentWatches(agentId);
  const noticesQuery = useAgentNotices(agentId);
  const updateWatch = useUpdateWatch();
  const resolveWatch = useResolveWatch();
  const resolveNotice = useResolveNotice();

  const watches = watchesQuery.data ?? [];
  const notices = noticesQuery.data ?? [];

  if (watches.length === 0 && notices.length === 0) return null;

  return (
    <section
      aria-label="Active watches and alerts"
      data-testid="proactive-watches-section"
      className="flex flex-col gap-2 border-b border-border/60 px-3 py-2.5"
    >
      {watches.length > 0 && (
        <div className="flex flex-col gap-1.5">
          <div className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
            Active watches ({watches.length})
          </div>
          {watches.map((watch) => (
            <EditableWatchChip
              key={watch.id}
              watch={watch}
              busy={updateWatch.isPending || resolveWatch.isPending}
              onSave={async (input) => {
                await updateWatch.mutateAsync({ agentId, watchId: watch.id, input });
              }}
              onStop={async () => {
                await resolveWatch.mutateAsync({ agentId, watchId: watch.id });
              }}
            />
          ))}
        </div>
      )}

      {notices.map((notice) => (
        <div
          key={notice.id}
          role="alert"
          data-testid={`proactive-notice-${notice.id}`}
          className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-2 text-xs"
        >
          <TriangleAlertIcon
            className="mt-0.5 size-3.5 shrink-0 text-amber-500"
            aria-hidden="true"
          />
          <div className="min-w-0 flex-1">
            <div className="font-medium text-foreground">{notice.title}</div>
            <div className="text-[11px] text-muted-foreground">{notice.detail}</div>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-6 shrink-0"
            aria-label={`Dismiss ${notice.title}`}
            disabled={resolveNotice.isPending}
            onClick={() => resolveNotice.mutate({ agentId, noticeId: notice.id })}
            componentId="proactive.notice.dismiss"
          >
            <XIcon className="size-3" />
          </Button>
        </div>
      ))}
    </section>
  );
}
