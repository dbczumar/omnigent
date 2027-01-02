// Compact task detail surface shown inside AgentWorkspaceHost's companion panel
// (desktop right panel and mobile drawer) whenever a task is focused for inspection.

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeftIcon, MessageSquareIcon, RotateCwIcon } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { ApiError } from "@/lib/apiError";
import { getTicket, type Ticket } from "@/lib/factoryApi";
import {
  getGlobalTask,
  globalTaskKeys,
  retryGlobalTask,
  type GlobalTaskDetail,
} from "@/lib/globalTasksApi";
import { useNavigate } from "@/lib/routing";
import type { FocusedTaskRef } from "@/lib/taskFocusHint";
import { openTaskChat } from "@/pages/globalTasks/openGlobalTask";

const TASK_DETAIL_REFETCH_MS = 2_000;

const PRIORITY_LABELS: Record<string, string> = {
  "1": "Urgent",
  "2": "High",
  "3": "Medium",
  "4": "Low",
  urgent: "Urgent",
  high: "High",
  medium: "Medium",
  low: "Low",
};

const LIFECYCLE_LABELS: Record<string, string> = {
  queued: "Queued",
  running: "In progress",
  in_progress: "In progress",
  waiting_on_user: "Needs you",
  needs_you: "Needs you",
  waiting_on_dependency: "Waiting",
  paused_budget: "Paused (budget)",
  stuck: "Needs attention",
  done: "Done",
  canceled: "Canceled",
};

interface NormalizedTaskDetail {
  title: string;
  number: number | null;
  statusLabel: string;
  isNeedsYou: boolean;
  isStuck: boolean;
  priorityLabel: string | null;
  goalTitle: string | null;
  askQuestion: string | null;
  latestUpdate: string | null;
  resultSummary: string | null;
  description: string | null;
}

function formatPriorityLabel(priority: unknown): string | null {
  if (priority == null) return null;
  const key = String(priority).trim().toLowerCase();
  return PRIORITY_LABELS[key] ?? null;
}

function formatStageLabel(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "Open";
  const known = LIFECYCLE_LABELS[trimmed.toLowerCase()];
  if (known) return known;
  return trimmed.replace(/[_-]+/g, " ").replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function normalizeGlobalTaskDetail(detail: GlobalTaskDetail): NormalizedTaskDetail {
  const { task, needs_you: needsYouItems } = detail;
  const openNeed = needsYouItems.find((item) => item.status === "open") ?? needsYouItems[0] ?? null;
  const askQuestion =
    openNeed?.body?.trim() || openNeed?.title?.trim() || task.ask?.question?.trim() || null;
  const isNeedsYou = Boolean(task.needs_you || openNeed || task.ask);
  const statusLabel = isNeedsYou
    ? "Needs you"
    : task.stage?.name?.trim() || formatStageLabel(task.lifecycle_state ?? task.state ?? "");
  const latestUpdate = task.latest_update?.trim() || task.change_summary?.trim() || null;
  const rawResult = task.result_summary?.trim() || null;
  const resultSummary = rawResult && rawResult !== latestUpdate ? rawResult : null;

  return {
    title: task.title,
    number: task.number ?? null,
    statusLabel,
    isNeedsYou,
    isStuck: task.lifecycle_state === "stuck",
    priorityLabel: formatPriorityLabel(task.priority),
    goalTitle: task.goal?.title?.trim() || null,
    askQuestion,
    latestUpdate,
    resultSummary,
    description: task.description?.trim() || null,
  };
}

function normalizeFactoryTicketDetail(ticket: Ticket): NormalizedTaskDetail {
  const isNeedsYou = Boolean(ticket.ask);
  return {
    title: ticket.title,
    number: ticket.number ?? null,
    statusLabel: isNeedsYou ? "Needs you" : formatStageLabel(ticket.stage_id),
    isNeedsYou,
    isStuck: false,
    priorityLabel: formatPriorityLabel(ticket.priority),
    goalTitle: null,
    askQuestion: ticket.ask?.question?.trim() || null,
    latestUpdate: ticket.latest_update?.trim() || null,
    resultSummary: null,
    description: ticket.description?.trim() || null,
  };
}

export interface FocusedTaskDetailViewProps {
  task: FocusedTaskRef;
  agentId: string;
  agentName: string;
  conversationId?: string;
  onBackToList: () => void;
  onBackToChat?: () => void;
}

export function FocusedTaskDetailView({
  task,
  agentId,
  agentName,
  conversationId,
  onBackToList,
  onBackToChat,
}: FocusedTaskDetailViewProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [openingChat, setOpeningChat] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);

  const detailQuery = useQuery({
    queryKey: globalTaskKeys.detail(task.ticketId),
    queryFn: async ({ signal }) => {
      try {
        const detail = await getGlobalTask(task.ticketId, signal);
        return normalizeGlobalTaskDetail(detail);
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) {
          const ticket = await getTicket(task.projectId, task.ticketId);
          return normalizeFactoryTicketDetail(ticket);
        }
        throw error;
      }
    },
    staleTime: 2_000,
    refetchInterval: TASK_DETAIL_REFETCH_MS,
  });

  const detail = detailQuery.data ?? null;
  const title = detail?.title ?? task.title;
  const number = detail?.number ?? task.number ?? null;
  const statusLabel = detail?.statusLabel ?? null;
  const priorityLabel = detail?.priorityLabel ?? null;

  const handleOpenTaskChat = async () => {
    setOpeningChat(true);
    try {
      await openTaskChat({ id: agentId, name: agentName }, task, navigate, conversationId);
      onBackToChat?.();
    } finally {
      setOpeningChat(false);
    }
  };

  const handleRetryTask = async () => {
    setRetrying(true);
    setRetryError(null);
    try {
      await retryGlobalTask(task.ticketId);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: globalTaskKeys.detail(task.ticketId) }),
        queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
      ]);
    } catch (error) {
      setRetryError(error instanceof Error ? error.message : "Could not retry this task.");
    } finally {
      setRetrying(false);
    }
  };

  return (
    <div className="flex flex-col gap-3 p-3" data-testid="focused-task-detail">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={onBackToList}
          data-testid="focused-task-back-to-list"
          className="min-h-[44px] gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground sm:min-h-0"
        >
          <ArrowLeftIcon aria-hidden="true" className="size-3.5" />
          <span>Goals &amp; Tasks</span>
        </Button>
        {onBackToChat ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={onBackToChat}
            data-testid="focused-task-back-to-chat"
            className="min-h-[44px] text-xs sm:min-h-0"
          >
            Back to chat
          </Button>
        ) : null}
      </div>

      <div className="flex flex-col gap-2 rounded-lg border border-border/70 bg-card p-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {number != null ? (
            <span className="font-mono text-xs text-muted-foreground">T-{number}</span>
          ) : null}
          {statusLabel ? (
            <Badge
              variant={detail?.isNeedsYou ? "default" : "secondary"}
              data-testid="focused-task-status"
            >
              {statusLabel}
            </Badge>
          ) : detailQuery.isLoading ? (
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
              <Spinner className="size-3" />
              Loading status…
            </span>
          ) : null}
          {priorityLabel ? <Badge variant="outline">{priorityLabel}</Badge> : null}
          {detail?.goalTitle ? (
            <Badge
              variant="outline"
              className="max-w-full truncate font-normal text-muted-foreground"
              data-testid="focused-task-goal"
            >
              {detail.goalTitle}
            </Badge>
          ) : detail && !detailQuery.isLoading ? (
            <button
              type="button"
              onClick={onBackToList}
              data-testid="focused-task-unmapped-goal"
              className="inline-flex items-center rounded-md border border-dashed border-border px-2 py-0.5 text-[11px] font-normal text-muted-foreground hover:border-foreground/40 hover:text-foreground"
              title="Link this task to a Goal in Goals & Tasks"
            >
              No goal linked · Link in Goals &amp; Tasks
            </button>
          ) : null}
        </div>

        <h3
          className="text-sm font-semibold leading-snug text-foreground wrap-anywhere"
          data-testid="focused-task-title"
        >
          {title}
        </h3>

        {detail?.askQuestion ? (
          <div
            className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2.5 text-xs text-foreground"
            data-testid="focused-task-ask"
          >
            <div className="mb-1 font-medium text-amber-700 dark:text-amber-300">Needs you</div>
            <p className="m-0 whitespace-pre-wrap wrap-anywhere">{detail.askQuestion}</p>
          </div>
        ) : null}

        {detail?.latestUpdate ? (
          <div className="flex flex-col gap-0.5 text-xs" data-testid="focused-task-latest-update">
            <span className="font-medium text-muted-foreground">Latest update</span>
            <p className="m-0 whitespace-pre-wrap text-foreground wrap-anywhere">
              {detail.latestUpdate}
            </p>
          </div>
        ) : null}

        {detail?.resultSummary ? (
          <div className="flex flex-col gap-0.5 text-xs" data-testid="focused-task-result">
            <span className="font-medium text-muted-foreground">Result</span>
            <p className="m-0 whitespace-pre-wrap text-foreground wrap-anywhere">
              {detail.resultSummary}
            </p>
          </div>
        ) : null}

        {detail?.description ? (
          <div className="flex flex-col gap-0.5 text-xs" data-testid="focused-task-description">
            <span className="font-medium text-muted-foreground">Details</span>
            <p className="m-0 whitespace-pre-wrap text-muted-foreground wrap-anywhere">
              {detail.description}
            </p>
          </div>
        ) : detailQuery.isError ? (
          <p className="m-0 text-xs text-muted-foreground">
            Could not load full task details. You can still chat with {agentName} about this task.
          </p>
        ) : null}
      </div>

      {detail?.isStuck ? (
        <div className="flex flex-col gap-1.5">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={retrying}
            onClick={() => void handleRetryTask()}
            data-testid="focused-task-retry-button"
            className="min-h-[44px] w-full gap-1.5 sm:min-h-0"
          >
            <RotateCwIcon
              aria-hidden="true"
              className={`size-3.5${retrying ? " animate-spin" : ""}`}
            />
            <span>{retrying ? "Retrying…" : "Retry"}</span>
          </Button>
          {retryError ? (
            <p className="m-0 text-xs text-destructive" role="alert">
              {retryError}
            </p>
          ) : null}
        </div>
      ) : null}

      <Button
        type="button"
        size="sm"
        disabled={openingChat}
        onClick={() => void handleOpenTaskChat()}
        data-testid="focused-task-chat-button"
        className="min-h-[44px] w-full gap-1.5 sm:min-h-0"
      >
        <MessageSquareIcon aria-hidden="true" className="size-3.5" />
        <span>{openingChat ? "Opening task chat…" : "Chat about this task"}</span>
      </Button>
    </div>
  );
}
