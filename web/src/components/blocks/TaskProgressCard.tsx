// A task's progress card in the chat that recorded it: how far it is, what just finished,
// the agent's take, and what's next, or the question it waits on the person for. The server
// fills in everything but the take.
import { QueryClient, QueryClientContext, useQuery } from "@tanstack/react-query";
import { CircleIcon, ListTodoIcon, MessageCircleQuestionMarkIcon } from "lucide-react";
import { useContext, useId, useState } from "react";
import { useScopedConversationId } from "@/components/chat/conversationScope";
import { Button } from "@/components/ui/button";
import { sessionQueryOptions } from "@/hooks/useSession";
import { useViewerId } from "@/hooks/useViewerId";
import { OMNI_AGENT_THREAD_LABEL } from "@/lib/omniAgentsApi";
import { useNavigate } from "@/lib/routing";
import type { TaskProgressCard as TaskProgressCardFields } from "@/lib/taskNotice";
import { cn } from "@/lib/utils";
import { AnswerOnTicket } from "@/pages/globalTasks/AnswerInPlace";
import { questionSentence } from "@/pages/globalTasks/TaskList";
import { TaskStateIcon } from "@/pages/globalTasks/TaskStateIcon";
import { formatWhen, formatWhenFull } from "@/pages/globalTasks/taskWhen";
import { questionForViewer, splitAskContext } from "@/projectHome/factoryTicketLabels";
import { openTasksTab } from "@/store/sessionTasksActions";
import { FilePathAwareMessageResponse } from "./ChatMarkdown";
import { TaskNoticeResult } from "./StatusBlocks";
import { AgentTaskLink, openAgentChatTask, useFactoryTicketLinks } from "./FactoryTicketLink";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

// Read by isolated renders with no QueryClientProvider; it never fetches.
const CARD_QUERY_CLIENT = new QueryClient();

// Phone controls meet the 44px touch floor; the desktop keeps the compact size.
const CARD_TAP_HEIGHT_CLASS = "max-md:h-11";
const CARD_BUTTON_CLASS = `${CARD_TAP_HEIGHT_CLASS} max-md:px-4`;
// A text link's own box is the 44px target, so a tap near its edge never reaches a neighbor.
const CARD_LINK_CLASS = `${CARD_TAP_HEIGHT_CLASS} max-md:min-w-11`;
// The title's phone target can reach a row under it; positioned links and buttons there (ticket
// links, pins, file pills) stay on top of it. Already-absolute controls keep their place.
const ROW_LINKS_ABOVE_TITLE_CLASS = "[&_:is(a,button):not(.absolute)]:relative";

// A long title ends at a word with "…": one line on a desktop, two on a phone. Clamping the text
// itself, not its wrapper, keeps the "…" when the title is a button.
const CARD_TITLE_CLASS = "line-clamp-2 break-words md:line-clamp-1";

/** The question alone, as the Tasks row shows it: no address, lead-up or "Waiting: …". */
export function cardQuestion(question: string, viewerId: string | null): string {
  return questionSentence(splitAskContext(questionForViewer(question, viewerId)).question);
}

/** The card's status after its title, e.g. "New · 0 of 4 done" or "2 of 4 done". */
export function taskProgressStatus(card: TaskProgressCardFields): string {
  if (card.state === "done") return "Done";
  if (card.state === "waiting") return "Waiting on you";
  if (card.state === "answered") return "Answered";
  if (card.state === "retired") return "No longer needed";
  const count = card.total > 0 ? `${card.done} of ${card.total} done` : "";
  if (card.waitingOnYou) return count ? `Waiting on you · ${count}` : "Waiting on you";
  // The task's own state: a planned task already being worked on isn't new.
  const head =
    card.taskState === "stuck" ? "Stuck" : card.taskState ? "" : card.state === "new" ? "New" : "";
  return [head, count].filter(Boolean).join(" · ");
}

interface CardChat {
  /** The chat and agent the card's task opens in, when the chat is an agent's. */
  chat: { conversationId: string; projectId: string } | null;
  /** The project whose files the task's result links, in any chat of it. */
  resultProjectId: string | null;
  queryClient: QueryClient;
}

function useCardChat(): CardChat {
  const scope = useFactoryTicketLinks();
  const conversationId = useScopedConversationId();
  const queryClient = useContext(QueryClientContext) ?? CARD_QUERY_CLIENT;
  const session = useQuery({ ...sessionQueryOptions(conversationId), enabled: false }, queryClient);
  const resultProjectId = session.data?.projectId ?? scope?.projectId ?? null;
  if (scope?.agentSessionId)
    return {
      chat: { conversationId: scope.agentSessionId, projectId: scope.projectId },
      resultProjectId,
      queryClient,
    };
  const projectId = session.data?.labels?.[OMNI_AGENT_THREAD_LABEL] ? session.data.projectId : null;
  const chat = conversationId && projectId ? { conversationId, projectId } : null;
  return { chat, resultProjectId, queryClient };
}

// A list, heading, quote, table or code block must start its own line to render as one.
const MARKDOWN_BLOCK_START_RE = /^\s{0,3}(?:[-*+]\s|\d+[.)]\s|#{1,6}\s|>|```|~~~|\||<)/;

/** A Done card's first line, led by its result. */
function doneLine(take: string): string {
  return MARKDOWN_BLOCK_START_RE.test(take) ? `Done:\n\n${take}` : `Done: ${take}`;
}

/** A Done card's first line when it has no result to lead with; never just "Finished". */
function doneFallbackLine(total: number): string | undefined {
  if (total === 0) return undefined;
  return `Done: ${total === 1 ? "its step is" : `all ${total} steps are`} finished`;
}

export function TaskProgressCard({
  card,
  detail,
}: {
  card: TaskProgressCardFields;
  /** A Done card's full result, in markdown, from its outcome line. */
  detail?: string;
}) {
  const { chat, resultProjectId, queryClient } = useCardChat();
  const [showDetail, setShowDetail] = useState(false);
  const detailId = useId();
  const navigate = useNavigate();
  const [replying, setReplying] = useState(false);
  const viewerId = useViewerId();
  const status = taskProgressStatus(card);
  const rows = card.state === "new" ? card.planned : card.finished;
  const ask = card.ask;
  const waiting = card.state === "waiting" && ask !== undefined;
  const accent = waiting || (card.waitingOnYou === true && card.state !== "done");
  // A Done card leads with its result, so the result isn't said again below it.
  const doneTake = card.state === "done" ? card.take.trim() : "";
  const change = card.state === "done" ? doneFallbackLine(card.total) : card.change;
  const open = () => {
    if (!chat) return;
    void openAgentChatTask(
      chat.conversationId,
      chat.projectId,
      card.ticketId,
      navigate,
      card.number,
    ).catch(() => {
      // Not readable by this person: the chat stays as it was.
    });
  };
  return (
    <section
      aria-label="Task progress"
      data-testid="task-progress-card"
      data-state={card.state}
      className={cn(
        "not-prose flex flex-col gap-1 rounded-md border border-border bg-muted/30 px-3 py-2 text-left text-sm",
        TOOL_SURFACE_WIDTH_CLASS,
      )}
    >
      <div className="flex min-w-0 items-start gap-1.5">
        {card.state === "done" ? (
          // The status after the title says Done, so the icon isn't read twice.
          <TaskStateIcon state="done" className="mt-0.5 size-3.5" decorative />
        ) : (
          <ListTodoIcon className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden />
        )}
        <span className="min-w-0">
          {chat ? (
            <AgentTaskLink
              conversationId={chat.conversationId}
              projectId={chat.projectId}
              ticket={{ ticketId: card.ticketId }}
              // Its 44px target overlays the rows around it, so the header keeps its layout.
              className="relative mobile-hit-area max-w-full text-left"
            >
              <span className={CARD_TITLE_CLASS}>{card.title}</span>
            </AgentTaskLink>
          ) : (
            <span className={cn("font-medium", CARD_TITLE_CLASS)}>{card.title}</span>
          )}
        </span>
        {status && (
          <span
            className={cn("shrink-0", accent ? "text-brand-accent" : "text-muted-foreground")}
            data-testid="task-progress-status"
          >
            · {status}
          </span>
        )}
        {card.postedAt !== null && (
          <time
            className="ml-auto shrink-0 pl-2 text-xs whitespace-nowrap text-muted-foreground tabular-nums"
            dateTime={new Date(card.postedAt * 1000).toISOString()}
            title={formatWhenFull(card.postedAt)}
            data-testid="task-progress-time"
          >
            {formatWhen(card.postedAt)}
          </time>
        )}
      </div>
      {doneTake ? (
        <div
          className={cn("min-w-0 pl-5 wrap-anywhere", ROW_LINKS_ABOVE_TITLE_CLASS)}
          data-testid="task-progress-change"
        >
          <TaskNoticeResult
            text={card.title}
            detail={doneLine(doneTake)}
            projectId={resultProjectId}
            ticketId={card.ticketId}
            queryClient={queryClient}
          />
        </div>
      ) : (
        change && (
          <p className="m-0 min-w-0 pl-5 break-words" data-testid="task-progress-change">
            {change}
          </p>
        )
      )}
      {card.state === "done" && card.doer && (
        <div className="min-w-0 pl-5 text-muted-foreground" data-testid="task-progress-doer">
          Done by {card.doer}
        </div>
      )}
      {rows.length > 0 && (
        <ul className="m-0 flex list-none flex-col gap-0.5 p-0 pl-5">
          {rows.map((title, index) => (
            // Two parts may share a title, and the list never reorders in place.
            // oxlint-disable-next-line no-array-index-key
            <li key={`${index}:${title}`} className="flex min-w-0 items-start gap-1.5">
              {card.state === "new" ? (
                <CircleIcon
                  className="mt-0.5 size-3.5 shrink-0 text-muted-foreground"
                  aria-label="Planned"
                />
              ) : (
                <TaskStateIcon state="done" className="mt-0.5 size-3.5" label="Finished" />
              )}
              <span className="min-w-0 break-words">{title}</span>
            </li>
          ))}
        </ul>
      )}
      {ask && (
        <>
          {/* The header names the task; a sub-task's question says which part asks. */}
          {ask.title !== card.title && (
            <div className="flex min-w-0 items-start gap-1.5" data-testid="task-progress-asker">
              <MessageCircleQuestionMarkIcon
                className={cn(
                  "mt-0.5 size-3.5 shrink-0",
                  waiting ? "text-brand-accent" : "text-muted-foreground",
                )}
                aria-hidden
              />
              <span className="min-w-0 text-muted-foreground">{ask.title} needs you</span>
            </div>
          )}
          {ask.question && (
            <div
              className={cn("min-w-0 wrap-anywhere text-foreground", ROW_LINKS_ABOVE_TITLE_CLASS)}
              data-testid="task-progress-question"
            >
              <FilePathAwareMessageResponse mode="static">
                {cardQuestion(ask.question, viewerId)}
              </FilePathAwareMessageResponse>
            </div>
          )}
          {card.state === "retired" && (
            <div className="min-w-0 text-muted-foreground" data-testid="task-progress-answer">
              No longer needed
            </div>
          )}
          {card.state === "answered" && (
            <div
              className="flex min-w-0 items-center gap-1.5 text-muted-foreground"
              data-testid="task-progress-answer"
            >
              <TaskStateIcon state="done" className="size-3.5" decorative />
              <span className="min-w-0 truncate">
                {ask.answer
                  ? `${ask.answeredByYou ? "You answered" : "Answered"}: “${ask.answer}”`
                  : "Answered"}
              </span>
            </div>
          )}
        </>
      )}
      {card.take.trim() && card.state !== "done" && (
        <div
          className={cn("min-w-0 pl-5 wrap-anywhere", ROW_LINKS_ABOVE_TITLE_CLASS)}
          data-testid="task-progress-take"
        >
          <TaskNoticeResult
            text={card.title}
            detail={card.take}
            projectId={resultProjectId}
            ticketId={card.ticketId}
            queryClient={queryClient}
          />
        </div>
      )}
      {card.next && <p className="m-0 min-w-0 pl-5 text-muted-foreground">Next: {card.next}</p>}
      {card.state === "done" && detail && (
        <div className="min-w-0 pl-5">
          <Button
            variant="link"
            size="sm"
            className={cn("h-auto p-0 text-link", CARD_LINK_CLASS)}
            aria-expanded={showDetail}
            aria-controls={showDetail ? detailId : undefined}
            data-testid="task-progress-detail-toggle"
            onClick={() => setShowDetail((value) => !value)}
          >
            {showDetail ? "Hide result" : "Show result"}
          </Button>
          {showDetail && (
            <div
              id={detailId}
              className="mt-1 min-w-0 wrap-anywhere"
              data-testid="task-progress-detail"
            >
              <TaskNoticeResult
                text={card.title}
                detail={detail}
                projectId={resultProjectId}
                ticketId={card.ticketId}
                queryClient={queryClient}
              />
            </div>
          )}
        </div>
      )}
      {(chat || waiting) && (
        <div className={cn("flex flex-wrap items-center gap-2", !ask && "pl-5")}>
          {waiting && (
            <Button
              size="sm"
              // The theme's link pink, as the Tasks row's Reply: white on primary is under 4.5:1.
              className={cn(
                CARD_BUTTON_CLASS,
                "bg-link text-primary-foreground hover:bg-link/90",
                replying && "ring-2 ring-link/30",
              )}
              aria-expanded={replying}
              componentId="task-progress.reply-open"
              onClick={() => setReplying(!replying)}
            >
              Reply
            </Button>
          )}
          {chat && (
            <Button variant="outline" size="sm" className={CARD_BUTTON_CLASS} onClick={open}>
              Open task
            </Button>
          )}
          {chat && !ask && card.questions > 0 && (
            <Button
              variant="link"
              size="sm"
              className={cn("h-auto p-0", CARD_LINK_CLASS)}
              onClick={() => openTasksTab(chat.conversationId)}
            >
              {card.questions === 1
                ? "1 question is waiting for you"
                : `${card.questions} questions are waiting for you`}
            </Button>
          )}
        </div>
      )}
      {waiting && replying && (
        <AnswerOnTicket
          task={{
            id: ask.ticketId,
            project_id: ask.projectId,
            title: ask.title,
            needs_human: ask.needsHuman,
            ask: { reason: ask.reason, question: ask.question, options: ask.options },
          }}
          onAnswered={() => setReplying(false)}
        />
      )}
    </section>
  );
}
