import { useInfiniteQuery } from "@tanstack/react-query";
import { LinkIcon } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { copyText } from "@/lib/clipboard";
import { factoryTicketPath } from "@/lib/factoryTicketReferences";
import {
  factoryKeys,
  listRelatedTickets,
  type FactoryStage,
  type RelatedTicket,
} from "@/lib/factoryApi";
import { Link, useSearchParams } from "@/lib/routing";
import { projectTicketPanelSearch } from "./projectHomeNavigation";
import { FactoryTicketNumberLabel, factoryTicketNumberWithFallback } from "./FactoryTicketNumber";
import { useFactoryTicketLink } from "./useFactoryTicketLink";
import { TICKET_SECTION_HEADING_CLASS } from "./factoryBoardStyles";

export function FactoryRelatedTickets({
  projectId,
  ticketId,
  relatedIds,
  stages,
}: {
  projectId: string;
  ticketId: string;
  /** The ids the ticket lists as related; some may since have been deleted. */
  relatedIds: readonly string[];
  stages: readonly FactoryStage[];
}) {
  const [search] = useSearchParams();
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
  const stageName = (stageId: string) =>
    stages.find((stage) => stage.id === stageId)?.name ?? stageId;
  return (
    <section
      aria-label="Related tickets"
      className="flex flex-col gap-1.5 group-data-[columns=2]/ticket:gap-3"
    >
      <h3 className={TICKET_SECTION_HEADING_CLASS}>Related tickets</h3>
      <ul className="flex flex-col gap-1 text-sm group-data-[columns=2]/ticket:divide-y group-data-[columns=2]/ticket:gap-0 group-data-[columns=2]/ticket:rounded-lg group-data-[columns=2]/ticket:border">
        {tickets.map((ticket) => (
          <li key={ticket.id}>
            <Link
              to={relatedTicketTarget(ticket, projectId, search)}
              className="flex min-w-0 items-center gap-2 rounded-md py-0.5 underline-offset-2 hover:underline group-data-[columns=2]/ticket:p-3"
            >
              <FactoryTicketNumberLabel number={ticket.number} className="shrink-0" />
              <span
                className="min-w-0 flex-1 truncate group-data-[columns=2]/ticket:whitespace-normal"
                title={factoryTicketNumberWithFallback(ticket.number, ticket.title)}
              >
                {ticket.title}
              </span>
              <Badge variant="outline" className="shrink-0">
                {ticket.stage_name ?? stageName(ticket.stage_id)}
              </Badge>
            </Link>
          </li>
        ))}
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

/** Opens a related ticket over this board, or on its own board when it lives elsewhere. */
function relatedTicketTarget(
  ticket: RelatedTicket,
  projectId: string,
  search: URLSearchParams,
): string {
  const board = ticket.project_id;
  if (!board || board === projectId) return projectTicketPanelSearch(ticket.id, search);
  if (ticket.number) return factoryTicketPath(board, `T-${ticket.number}`);
  return `/projects/${encodeURIComponent(board)}${projectTicketPanelSearch(ticket.id)}`;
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
