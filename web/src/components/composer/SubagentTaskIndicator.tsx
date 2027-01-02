import { QueryClientContext } from "@tanstack/react-query";
import { useContext, useEffect, useRef, useState, type MouseEvent } from "react";
import { BotIcon, RotateCwIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useOmniChatStrictAllowlist } from "@/components/omniAgents/omniChatViewContext";
import { RunningDot } from "@/components/RunningDot";
import {
  childSessionsQueryKey,
  useChildSessions,
  type ChildSessionInfo,
} from "@/hooks/useChildSessions";
import { claudeNativeSubagentLabel, codexNativeSubagentLabel } from "@/lib/nativeCodingAgents";
import { Link, useLocation } from "@/lib/routing";
import { sessionNavigationSearch } from "@/lib/sessionNavigation";
import { retrySession } from "@/lib/sessionsApi";
import { cn } from "@/lib/utils";
import { useOpenSubagentInPanel } from "@/shell/subagentPanelOpener";
import { childStatus, isChildWorkerStalled } from "@/shell/subagentStatus";

/**
 * Direct-child attention tally for the ComposerWorkspaceBar, sitting beside
 * the background-task tally: a bot icon + count badge toggling a popover
 * listing each active, parked, disconnected, or errored child. Descendant
 * hierarchy remains in the Agents rail. Mirrors ``BackgroundTaskIndicator``
 * so the two counts read as one family (background shells + delegated agents).
 */

type IndicatorState = "active" | "parked" | "quiet" | "error";

interface IndicatorChild {
  child: ChildSessionInfo;
  state: IndicatorState;
  statusLabel: string;
  stalled: boolean;
}

const STALL_TICK_MS = 30_000;

const OPAQUE_WORKER_ID_PATTERN =
  /^(?:[0-9a-f]{12,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|(?:conv|sess|task|subagent)_[0-9a-z_-]{8,})$/i;

const LEADING_OPAQUE_WORKER_ID_PATTERN =
  /^(?:[0-9a-f]{12,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|(?:conv|sess|task|subagent)_[0-9a-z_-]{8,})(?:\s*[:\-—·/|]\s*|\s+)/i;

const NATIVE_WRAPPER_SENTINEL_PATTERN = /^[a-z0-9-]+-native-ui-subagent$/i;

function isOpaqueWorkerId(value: string): boolean {
  return OPAQUE_WORKER_ID_PATTERN.test(value) || NATIVE_WRAPPER_SENTINEL_PATTERN.test(value);
}

function sanitizeWorkerText(raw: string | null | undefined): string | null {
  const trimmed = raw?.trim();
  if (!trimmed) return null;
  if (isOpaqueWorkerId(trimmed)) return null;
  const withoutLeadingId = trimmed.replace(LEADING_OPAQUE_WORKER_ID_PATTERN, "").trim();
  if (!withoutLeadingId || isOpaqueWorkerId(withoutLeadingId)) return null;
  return withoutLeadingId;
}

function sanitizeWorkerTitle(raw: string | null | undefined): string | null {
  let trimmed = raw?.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("ui:")) trimmed = trimmed.slice(3).trim();
  if (trimmed.includes(":")) {
    const colonIndex = trimmed.indexOf(":");
    const prefix = trimmed.slice(0, colonIndex).trim();
    const suffix = trimmed.slice(colonIndex + 1).trim();
    const cleanSuffix = sanitizeWorkerText(suffix);
    if (cleanSuffix) return cleanSuffix;
    const cleanPrefix = sanitizeWorkerText(prefix);
    if (cleanPrefix) return cleanPrefix;
    return null;
  }
  return sanitizeWorkerText(trimmed);
}

function sanitizeWorkerTool(raw: string | null | undefined): string | null {
  return sanitizeWorkerText(raw);
}

export function subagentLabel(child: ChildSessionInfo, fallbackLabel = "Sub-agent"): string {
  const summary = sanitizeWorkerText(child.task_summary);
  if (summary) return summary;
  const claudeLabel = sanitizeWorkerText(claudeNativeSubagentLabel(child.labels, child.tool));
  if (claudeLabel) return claudeLabel;
  const codexLabel = sanitizeWorkerText(codexNativeSubagentLabel(child.labels));
  if (codexLabel) return codexLabel;
  const name = sanitizeWorkerText(child.session_name);
  if (name) return name;
  const title = sanitizeWorkerTitle(child.title);
  if (title) return title;
  const tool = sanitizeWorkerTool(child.tool);
  if (tool) return tool;
  return fallbackLabel;
}

function latestRecoveryCreatedAt(children: readonly ChildSessionInfo[]): number | null {
  let latest: number | null = null;
  for (const child of children) {
    if (child.created_at == null) continue;
    const { activity } = childStatus(child);
    if (
      activity === "launching" ||
      activity === "working" ||
      activity === "awaiting" ||
      activity === "done"
    ) {
      latest = latest === null ? child.created_at : Math.max(latest, child.created_at);
    }
  }
  return latest;
}

/**
 * A disconnected sub-agent is superseded once a newer active or completed
 * replacement sub-agent has been spawned at or after the disconnect.
 * Peer sub-agents from the same wave (created before the disconnect) do not
 * supersede it.
 */
function isSupersededDisconnect(
  child: ChildSessionInfo,
  recoveryCreatedAt: number | null,
): boolean {
  if (recoveryCreatedAt === null) return false;
  const disconnectedAt = child.updated_at ?? child.created_at;
  if (disconnectedAt == null) return false;
  return recoveryCreatedAt >= disconnectedAt && recoveryCreatedAt > (child.created_at ?? 0);
}

function indicatorChild(
  child: ChildSessionInfo,
  recoveryCreatedAt: number | null,
  nowSeconds: number,
): IndicatorChild | null {
  const stalled = isChildWorkerStalled(child, nowSeconds);
  const status = childStatus(child, nowSeconds);
  if (status.activity === "launching" || status.activity === "working") {
    return { child, state: "active", statusLabel: status.label, stalled: false };
  }
  if (status.activity === "awaiting") {
    return { child, state: "parked", statusLabel: status.label, stalled: false };
  }
  if (status.activity === "disconnected") {
    if (isSupersededDisconnect(child, recoveryCreatedAt)) return null;
    return { child, state: "quiet", statusLabel: status.label, stalled: false };
  }
  if (status.activity === "failed") {
    return { child, state: "error", statusLabel: status.label, stalled };
  }
  return null;
}

function statusSummary(items: IndicatorChild[]): string {
  const active = items.filter((item) => item.state === "active").length;
  const parked = items.filter((item) => item.state === "parked").length;
  const quiet = items.filter((item) => item.state === "quiet").length;
  const stalled = items.filter((item) => item.stalled).length;
  const errors = items.filter((item) => item.state === "error" && !item.stalled).length;
  const total = items.length;
  const parts = [
    active > 0 ? `${active} active` : null,
    parked > 0 ? `${parked} awaiting input` : null,
    quiet > 0 ? `${quiet} disconnected` : null,
    stalled > 0 ? `${stalled} stuck` : null,
    errors > 0 ? `${errors} need${errors === 1 ? "s" : ""} attention` : null,
  ].filter(Boolean);
  return `${total} sub-agent${total === 1 ? "" : "s"}: ${parts.join(", ")}`;
}

function SubagentStateIndicator({ state, label }: { state: IndicatorState; label: string }) {
  if (state === "active") {
    return (
      <span
        role="status"
        className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground"
      >
        <RunningDot />
        {label}
      </span>
    );
  }

  return (
    <span
      role="status"
      className={cn(
        "flex shrink-0 items-center gap-1.5 text-xs",
        state === "parked"
          ? "text-warning"
          : state === "error"
            ? "text-destructive"
            : "text-muted-foreground",
      )}
    >
      <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />
      {label}
    </span>
  );
}

function SubagentNavigationRow({
  item: { child, state, statusLabel, stalled },
  onNavigate,
  onRetry,
  retrying = false,
  retryError = null,
  mobile = false,
}: {
  item: IndicatorChild;
  onNavigate: (event: MouseEvent<HTMLAnchorElement>) => void;
  onRetry?: (childId: string) => void;
  retrying?: boolean;
  retryError?: string | null;
  mobile?: boolean;
}) {
  const search = sessionNavigationSearch(useLocation().search);
  const openInPanel = useOpenSubagentInPanel();
  const strictOmniAllowlist = useOmniChatStrictAllowlist();
  const label = subagentLabel(child, strictOmniAllowlist ? "Background worker" : "Sub-agent");
  const tool = sanitizeWorkerTool(child.tool);
  const showTool = !!tool && tool !== label;

  return (
    <li className="flex flex-col gap-1">
      <Link
        to={{ pathname: `/c/${child.id}`, search }}
        componentId="composer-subagent-indicator-row"
        onClick={(event) => {
          openInPanel(child.id, event);
          onNavigate(event);
        }}
        className={cn(
          "flex gap-2 rounded-lg px-2 py-2 hover:bg-accent/60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
          mobile ? "min-h-[44px] items-center" : "items-start px-1",
        )}
      >
        <span className="flex h-5 w-5 shrink-0 items-center justify-center text-muted-foreground">
          <BotIcon className="size-4" aria-hidden="true" />
        </span>
        <span className="flex min-w-0 flex-1 flex-col gap-1">
          <span className="flex min-w-0 items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-sm text-foreground" title={label}>
              {label}
            </span>
            <SubagentStateIndicator state={state} label={statusLabel} />
          </span>
          {stalled ? (
            <span className="text-xs text-muted-foreground">No progress for over 10 minutes.</span>
          ) : null}
          {showTool ? (
            <span className="truncate font-mono text-xs text-muted-foreground" title={tool}>
              {tool}
            </span>
          ) : null}
        </span>
      </Link>
      {stalled && onRetry ? (
        <div className="flex items-center justify-between gap-2 px-2 pb-1">
          {retryError ? (
            <span role="alert" className="min-w-0 flex-1 text-xs text-destructive">
              {retryError}
            </span>
          ) : (
            <span className="sr-only">Worker is stuck</span>
          )}
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={retrying}
            data-testid={`subagent-retry-${child.id}`}
            aria-label={`Retry ${label}`}
            className={cn(
              "ml-auto shrink-0 gap-1.5 text-xs",
              mobile ? "min-h-[44px]" : "h-7 px-2.5",
            )}
            onClick={() => onRetry(child.id)}
          >
            <RotateCwIcon
              className={cn("size-3.5", retrying && "animate-spin")}
              aria-hidden="true"
            />
            {retrying ? "Retrying…" : "Retry"}
          </Button>
        </div>
      ) : null}
    </li>
  );
}

export function SubagentTaskIndicator({
  conversationId,
  variant = "composer",
  triggerTestId = "subagent-task-pill",
}: {
  conversationId: string | null;
  variant?: "composer" | "mobile";
  triggerTestId?: string;
}) {
  const isMobileVariant = variant === "mobile";
  const queryClient = useContext(QueryClientContext);
  const { children } = useChildSessions(conversationId);
  const [nowSeconds, setNowSeconds] = useState(() => Math.floor(Date.now() / 1000));
  const [retryingIds, setRetryingIds] = useState<Record<string, boolean>>({});
  const [retryErrors, setRetryErrors] = useState<Record<string, string>>({});

  const hasLiveChild = children.some(
    (child) => child.busy || child.current_task_status === "launching",
  );
  useEffect(() => {
    if (!hasLiveChild) return;
    setNowSeconds(Math.floor(Date.now() / 1000));
    const timer = window.setInterval(() => {
      setNowSeconds(Math.floor(Date.now() / 1000));
    }, STALL_TICK_MS);
    return () => window.clearInterval(timer);
  }, [hasLiveChild]);

  const recoveryCreatedAt = latestRecoveryCreatedAt(children);
  const items = children
    .map((child) => indicatorChild(child, recoveryCreatedAt, nowSeconds))
    .filter((item): item is IndicatorChild => item !== null);
  const count = items.length;
  const hasStalled = items.some((item) => item.stalled);

  const handleRetry = (childId: string) => {
    setRetryingIds((prev) => ({ ...prev, [childId]: true }));
    setRetryErrors((prev) =>
      Object.fromEntries(Object.entries(prev).filter(([key]) => key !== childId)),
    );
    void retrySession(childId)
      .then(() => {
        if (conversationId && queryClient) {
          void queryClient.invalidateQueries({
            queryKey: childSessionsQueryKey(conversationId),
          });
        }
      })
      .catch((error: unknown) => {
        const message =
          error instanceof Error && error.message.trim()
            ? error.message
            : "Could not retry worker. Try again.";
        setRetryErrors((prev) => ({ ...prev, [childId]: message }));
      })
      .finally(() => {
        setRetryingIds((prev) =>
          Object.fromEntries(Object.entries(prev).filter(([key]) => key !== childId)),
        );
      });
  };

  const [open, setOpen] = useState(false);
  // Why the popover closed last; only a session switch suppresses Radix's
  // close-autofocus, so ordinary Escape/outside closes keep restoring the
  // trigger. Mirrors BackgroundTaskIndicator so the switch effect can stay
  // free of an `open` dependency.
  const closeReasonRef = useRef<"session-change" | null>(null);
  const openRef = useRef(false);
  useEffect(() => {
    openRef.current = open;
  }, [open]);

  // An empty active list closes the popover; closing here (not only via the
  // null render below) keeps it from re-opening if a sub-agent later goes
  // busy again, and never moves focus itself.
  useEffect(() => {
    if (count <= 0) setOpen(false);
  }, [count]);
  // The tally is session-local: a conversation switch starts closed. Flag the
  // reason so the close never yanks focus to the new session's trigger.
  useEffect(() => {
    if (openRef.current) closeReasonRef.current = "session-change";
    setOpen(false);
  }, [conversationId]);

  const handleOpenChange = (next: boolean) => {
    if (next) closeReasonRef.current = null;
    setOpen(next);
  };

  if (count <= 0) return null;

  const countLabel = statusSummary(items);
  const triggerState: IndicatorState = items.some((item) => item.state === "error")
    ? "error"
    : items.some((item) => item.state === "parked")
      ? "parked"
      : items.some((item) => item.state === "active")
        ? "active"
        : "quiet";

  const handleNavigate = (event: MouseEvent<HTMLAnchorElement>) => {
    if (!event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) setOpen(false);
  };

  return (
    <>
      {/* Polite tally so count changes are announced with the popover closed. */}
      <span role="status" className="sr-only">
        {countLabel}
      </span>
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger asChild>
          <Button
            type="button"
            variant={isMobileVariant ? "outline" : "ghost"}
            size={isMobileVariant ? "sm" : "xs"}
            data-testid={triggerTestId}
            data-state={triggerState}
            aria-label={countLabel}
            className={cn(
              isMobileVariant
                ? "mobile-touch-target min-h-[44px] min-w-[44px] shrink-0 gap-1.5 font-normal tabular-nums"
                : "shrink-0 gap-1 px-1 font-normal tabular-nums md:px-2",
              triggerState === "error" && "text-destructive hover:text-destructive",
              triggerState === "parked" && "text-warning hover:text-warning",
            )}
          >
            <BotIcon
              className={isMobileVariant ? "size-4" : "size-3.5"}
              strokeWidth={1.5}
              aria-hidden="true"
            />
            {count}
            {hasStalled ? <span className="text-xs font-medium">Stuck</span> : null}
          </Button>
        </PopoverTrigger>
        <PopoverContent
          side={isMobileVariant ? "bottom" : "top"}
          align={isMobileVariant ? "start" : "end"}
          collisionPadding={8}
          aria-label={countLabel}
          onCloseAutoFocus={(event) => {
            if (closeReasonRef.current === "session-change") {
              // Closed by a conversation switch, not a user gesture: never
              // move focus to the new session's trigger.
              event.preventDefault();
              closeReasonRef.current = null;
            }
          }}
          className="max-h-[min(24rem,var(--radix-popover-content-available-height))] w-[min(25rem,calc(100vw-2rem))] overflow-y-auto p-2"
        >
          <ul className="flex flex-col">
            {items.map((item) => (
              <SubagentNavigationRow
                key={item.child.id}
                item={item}
                onNavigate={handleNavigate}
                onRetry={handleRetry}
                retrying={Boolean(retryingIds[item.child.id])}
                retryError={retryErrors[item.child.id] ?? null}
                mobile={isMobileVariant}
              />
            ))}
          </ul>
        </PopoverContent>
      </Popover>
    </>
  );
}
