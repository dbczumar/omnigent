// Compact task detail surface shown inside AgentWorkspaceHost's companion panel
// (desktop right panel and mobile drawer) whenever a task is focused for inspection.

import { useQuery } from "@tanstack/react-query";
import { ArrowLeftIcon, MessageSquareIcon } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { factoryKeys, getTicket, type Ticket } from "@/lib/factoryApi";
import { useNavigate } from "@/lib/routing";
import type { FocusedTaskRef } from "@/lib/taskFocusHint";
import { openTaskChat } from "@/pages/globalTasks/openGlobalTask";

const PRIORITY_LABELS: Record<number, string> = {
  1: "Urgent",
  2: "High",
  3: "Medium",
  4: "Low",
};

function formatStageLabel(ticket: Ticket): string {
  if (ticket.ask) return "Needs you";
  const raw = ticket.stage_id.trim();
  if (!raw) return "Open";
  return raw.replace(/[_-]+/g, " ").replace(/\b\w/g, (ch) => ch.toUpperCase());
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
  const [openingChat, setOpeningChat] = useState(false);

  const ticketQuery = useQuery({
    queryKey: factoryKeys.ticket(task.projectId, task.ticketId),
    queryFn: () => getTicket(task.projectId, task.ticketId),
    staleTime: 5_000,
  });

  const ticket = ticketQuery.data ?? null;
  const title = ticket?.title ?? task.title;
  const number = ticket?.number ?? task.number ?? null;
  const statusLabel = ticket ? formatStageLabel(ticket) : null;
  const priorityLabel =
    ticket?.priority && PRIORITY_LABELS[ticket.priority] ? PRIORITY_LABELS[ticket.priority] : null;

  const handleOpenTaskChat = async () => {
    setOpeningChat(true);
    try {
      await openTaskChat({ id: agentId, name: agentName }, task, navigate, conversationId);
      onBackToChat?.();
    } finally {
      setOpeningChat(false);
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
              variant={ticket?.ask ? "default" : "secondary"}
              data-testid="focused-task-status"
            >
              {statusLabel}
            </Badge>
          ) : ticketQuery.isLoading ? (
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
              <Spinner className="size-3" />
              Loading status…
            </span>
          ) : null}
          {priorityLabel ? <Badge variant="outline">{priorityLabel}</Badge> : null}
        </div>

        <h3
          className="text-sm font-semibold leading-snug text-foreground wrap-anywhere"
          data-testid="focused-task-title"
        >
          {title}
        </h3>

        {ticket?.ask?.question ? (
          <div
            className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2.5 text-xs text-foreground"
            data-testid="focused-task-ask"
          >
            <div className="mb-1 font-medium text-amber-700 dark:text-amber-300">Needs you</div>
            <p className="m-0 whitespace-pre-wrap wrap-anywhere">{ticket.ask.question}</p>
          </div>
        ) : null}

        {ticket?.latest_update ? (
          <div className="flex flex-col gap-0.5 text-xs" data-testid="focused-task-latest-update">
            <span className="font-medium text-muted-foreground">Latest update</span>
            <p className="m-0 whitespace-pre-wrap text-foreground wrap-anywhere">
              {ticket.latest_update}
            </p>
          </div>
        ) : null}

        {ticket?.description ? (
          <div className="flex flex-col gap-0.5 text-xs" data-testid="focused-task-description">
            <span className="font-medium text-muted-foreground">Details</span>
            <p className="m-0 whitespace-pre-wrap text-muted-foreground wrap-anywhere">
              {ticket.description}
            </p>
          </div>
        ) : ticketQuery.isError ? (
          <p className="m-0 text-xs text-muted-foreground">
            Could not load full task details. You can still chat with {agentName} about this task.
          </p>
        ) : null}
      </div>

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
