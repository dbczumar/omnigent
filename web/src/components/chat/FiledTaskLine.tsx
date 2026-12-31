import { InboxIcon } from "lucide-react";
import { openAgentChatTask } from "@/components/blocks/FactoryTicketLink";
import { ACTIVITY_LINK_CLASS } from "@/components/blocks/TaskActivityMessage";
import { useScopedConversationId } from "@/components/chat/conversationScope";
import { useNavigate } from "@/lib/routing";
import { formatMessageTimestamp } from "@/lib/relativeTime";
import { cn } from "@/lib/utils";

/**
 * A task a watch filed, as a line in the agent's chat: the title opens the task in the chat's
 * Tasks panel, and the line names the source the watch read and when it filed the task.
 */
export function FiledTaskLine({
  ticketId,
  projectId,
  title,
  source,
  filedAt,
}: {
  ticketId: string;
  projectId: string;
  title: string;
  source: string;
  /** Epoch seconds. */
  filedAt: number;
}) {
  const navigate = useNavigate();
  const conversationId = useScopedConversationId();
  return (
    <div
      className="not-prose flex w-full min-w-0 items-start gap-2 py-2 text-sm text-muted-foreground"
      data-testid="filed-task-line"
    >
      <InboxIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
      {/* The title keeps the room it needs to read, up to two lines. The source and time sit
          after it, and drop to their own line when the row is too narrow for both. */}
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2">
        <span className="flex min-w-0 flex-1 basis-48 items-baseline gap-1">
          <span className="shrink-0">Filed</span>{" "}
          {conversationId ? (
            <button
              type="button"
              className={cn(ACTIVITY_LINK_CLASS, "min-w-0 text-left")}
              title={title}
              // A task that can't be read leaves the chat as it was.
              onClick={() =>
                void openAgentChatTask(conversationId, projectId, ticketId, navigate).catch(
                  () => undefined,
                )
              }
            >
              <span className="line-clamp-2 break-words" data-testid="filed-task-line-title">
                {title}
              </span>
            </button>
          ) : (
            <span
              className="line-clamp-2 min-w-0 break-words text-foreground"
              title={title}
              data-testid="filed-task-line-title"
            >
              {title}
            </span>
          )}
        </span>{" "}
        <span className="flex min-w-0 max-w-full items-baseline gap-2">
          <span className="min-w-0 truncate" data-testid="filed-task-line-source">
            from {source}
          </span>{" "}
          <time className="shrink-0 tabular-nums" dateTime={new Date(filedAt * 1000).toISOString()}>
            {formatMessageTimestamp(filedAt)}
          </time>
        </span>
      </span>
    </div>
  );
}
