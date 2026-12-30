import { useInfiniteQuery } from "@tanstack/react-query";
import { LinkIcon } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { copyText } from "@/lib/clipboard";
import {
  factoryKeys,
  listRelatedTickets,
  type FactoryStage,
  type RelatedTicket,
} from "@/lib/factoryApi";
import type { Subtask, SubtaskStatus } from "@/lib/globalTasksApi";
import {
  TICKET_ROW_CLASS,
  TICKET_ROW_LINE_CLASS,
  TicketRowDot,
  TicketRowStatusText,
  TicketRowTitle,
} from "@/shell/agentTasks/TaskSubtasks";
import { useFactoryTicketLink } from "./useFactoryTicketLink";
import { TICKET_SECTION_HEADING_CLASS } from "./factoryBoardStyles";

/** What a related row hands the panel to open, as a sub-task row does. */
export type RelatedTicketRef = Pick<Subtask, "project_id" | "ticket_id" | "number" | "title">;

/** The tickets a ticket lists as related, in the Sub-tasks list's rows. */
export function FactoryRelatedTickets({
  projectId,
  ticketId,
  relatedIds,
  stages,
  onOpen,
  canOpen,
}: {
  projectId: string;
  ticketId: string;
  /** The ids the ticket lists as related; some may since have been deleted. */
  relatedIds: readonly string[];
  stages: readonly FactoryStage[];
  /** Opens a related ticket the way the panel opens a sub-task, with Back. */
  onOpen: (ticket: RelatedTicketRef) => void;
  /** Whether *onOpen* has somewhere to take this ticket. */
  canOpen: (ticket: RelatedTicketRef) => boolean;
}) {
  const related = useInfiniteQuery({
    // Keyed by the ids, so linking or unlinking one reads the list again.
    queryKey: [...factoryKeys.ticket(projectId, ticketId), "related", ...relatedIds],
    queryFn: ({ pageParam }) => listRelatedTickets(projectId, ticketId, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    enabled: relatedIds.length > 0,
  });
  if (relatedIds.length === 0) return null;
  const tickets = related.data?.pages.flatMap((page) => page.data) ?? [];
  if (related.isSuccess && tickets.length === 0 && !related.hasNextPage) return null;
  return (
    <section
      aria-label="Related tickets"
      className="flex flex-col gap-1.5 group-data-[columns=2]/ticket:gap-3"
    >
      <h3 className={TICKET_SECTION_HEADING_CLASS}>Related tickets</h3>
      <ul className="flex flex-col empty:hidden">
        {tickets.map((ticket) => {
          const ref: RelatedTicketRef = {
            project_id: ticket.project_id ?? projectId,
            ticket_id: ticket.id,
            number: ticket.number ?? null,
            title: ticket.title,
          };
          const status = relatedStatus(ticket, projectId, stages);
          return (
            <li
              key={`${ref.project_id}:${ticket.id}`}
              data-testid={`related-ticket-${ticket.id}`}
              className={TICKET_ROW_CLASS}
            >
              <div className={TICKET_ROW_LINE_CLASS}>
                <TicketRowDot status={status} />
                <TicketRowTitle
                  reference={ticket.number ? `T-${ticket.number}` : null}
                  title={ticket.title}
                  onOpen={canOpen(ref) ? () => onOpen(ref) : null}
                  struck={status === "dropped"}
                  unavailable="This ticket is on another board and has no number to open it by."
                />
                <span aria-hidden="true" className="hidden max-md:block max-md:basis-full" />
                <TicketRowStatusText testId={`related-ticket-status-${ticket.id}`}>
                  {relatedStageName(ticket, stages)}
                </TicketRowStatusText>
              </div>
            </li>
          );
        })}
      </ul>
      {related.isError && (
        <div role="alert" className="text-sm text-muted-foreground">
          Couldn’t load related tickets.
          <Button
            variant="ghost"
            size="xs"
            onClick={() =>
              void (related.isFetchNextPageError ? related.fetchNextPage() : related.refetch())
            }
          >
            Try again
          </Button>
        </div>
      )}
      {related.hasNextPage && (
        <Button
          variant="ghost"
          size="xs"
          className="self-start"
          disabled={related.isFetchingNextPage}
          onClick={() => void related.fetchNextPage()}
        >
          {related.isFetchingNextPage ? "Loading…" : "Load more related tickets"}
        </Button>
      )}
    </section>
  );
}

function relatedStageName(ticket: RelatedTicket, stages: readonly FactoryStage[]): string {
  return (
    ticket.stage_name ??
    stages.find((stage) => stage.id === ticket.stage_id)?.name ??
    ticket.stage_id
  );
}

/** The dot a sub-task in the same state would show. */
function relatedStatus(
  ticket: RelatedTicket,
  projectId: string,
  stages: readonly FactoryStage[],
): SubtaskStatus {
  const here = !ticket.project_id || ticket.project_id === projectId;
  const stage = here ? stages.find((it) => it.id === ticket.stage_id) : undefined;
  const complete = ticket.is_complete ?? stage?.is_complete ?? false;
  if (complete) return (ticket.outcome ?? stage?.outcome) === "cancelled" ? "dropped" : "done";
  if (ticket.ask) return "waiting";
  return here && stages[0]?.id === ticket.stage_id ? "not_started" : "in_progress";
}

/** Copies the absolute link that opens this ticket on its project's board. */
export function CopyTicketLinkButton({
  ticketId,
  projectId,
  number,
}: {
  ticketId: string;
  projectId: string;
  number?: number | null;
}) {
  const url = useFactoryTicketLink(ticketId, projectId, number);
  function copy() {
    void copyText(url).then(
      () => toast.success("Link copied"),
      () => toast.error("Couldn’t copy the link", { description: url }),
    );
  }
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label="Copy link to ticket"
      title="Copy link to ticket"
      className="shrink-0 text-muted-foreground"
      onClick={copy}
    >
      <LinkIcon />
    </Button>
  );
}
