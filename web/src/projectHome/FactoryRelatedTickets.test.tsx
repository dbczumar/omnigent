// Related tickets show in the Sub-tasks list's rows and open in the panel the same way.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type * as FactoryApi from "@/lib/factoryApi";
import type { FactoryStage, RelatedTicket } from "@/lib/factoryApi";
import { FactoryRelatedTickets, type RelatedTicketRef } from "./FactoryRelatedTickets";

const listRelatedTickets = vi.hoisted(() => vi.fn());
vi.mock("@/lib/factoryApi", async (importOriginal) => ({
  ...(await importOriginal<typeof FactoryApi>()),
  listRelatedTickets,
}));

function related(overrides: Partial<RelatedTicket>): RelatedTicket {
  return {
    id: "t",
    number: 1,
    title: "Ticket",
    description: "",
    stage_id: "build",
    labels: [],
    latest_update: null,
    requested_by: null,
    comment_count: 0,
    last_position: 0,
    updated_at: 0,
    ...overrides,
  };
}

const STAGES = [
  { id: "todo", name: "To do" },
  { id: "build", name: "Build" },
  { id: "done", name: "Done", is_complete: true, outcome: "done" },
] as FactoryStage[];

function renderRelated(
  tickets: RelatedTicket[],
  canOpen: (ticket: RelatedTicketRef) => boolean = () => true,
) {
  listRelatedTickets.mockResolvedValue({ data: tickets, next_cursor: null });
  const onOpen = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <FactoryRelatedTickets
          projectId="board"
          ticketId="ticket-a"
          relatedIds={tickets.map((ticket) => ticket.id)}
          stages={STAGES}
          onOpen={onOpen}
          canOpen={canOpen}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return onOpen;
}

it("shows each related ticket as a sub-task row: dot, id and title, plain status, no pill", async () => {
  renderRelated([
    related({ id: "here", project_id: "board", number: 4, title: "Same board" }),
    related({
      id: "away",
      project_id: "other board",
      number: 9,
      title: "Elsewhere",
      stage_id: "s-other",
      stage_name: "Shipping",
    }),
  ]);

  const here = await screen.findByRole("button", { name: /Same board/ });
  expect(here).toHaveTextContent("T-4");
  const row = screen.getByTestId("related-ticket-here");
  expect(row).toContainElement(here);
  expect(row.querySelector("[data-slot=badge]")).toBeNull();
  expect(screen.getByTestId("related-ticket-status-here")).toHaveTextContent("Build");
  expect(screen.getByTestId("related-ticket-status-away")).toHaveTextContent("Shipping");
  expect(screen.queryByRole("link")).toBeNull();
});

it("opens a related ticket in the panel, on this board or another, as a sub-task opens", async () => {
  const onOpen = renderRelated([
    related({ id: "here", project_id: "board", number: 4, title: "Same board" }),
    related({ id: "away", project_id: "other board", number: 9, title: "Elsewhere" }),
  ]);

  fireEvent.click(await screen.findByRole("button", { name: /Same board/ }));
  fireEvent.click(screen.getByRole("button", { name: /Elsewhere/ }));

  expect(onOpen.mock.calls).toEqual([
    [{ project_id: "board", ticket_id: "here", number: 4, title: "Same board" }],
    [{ project_id: "other board", ticket_id: "away", number: 9, title: "Elsewhere" }],
  ]);
});

it("says on hover why a related ticket can't be opened, and doesn't open it", async () => {
  const onOpen = renderRelated(
    [related({ id: "away", project_id: "other board", number: null, title: "Unnumbered" })],
    () => false,
  );

  const row = await screen.findByRole("button", { name: "Unnumbered" });
  expect(row).toBeDisabled();
  expect(row).toHaveAttribute("title", expect.stringMatching(/another board/));
  fireEvent.click(row);
  expect(onOpen).not.toHaveBeenCalled();
});

it("strikes out a canceled related ticket like a dropped sub-task", async () => {
  renderRelated([
    related({
      id: "gone",
      project_id: "other board",
      title: "Canceled one",
      stage_name: "Dropped",
      is_complete: true,
      outcome: "cancelled",
    }),
  ]);

  expect(await screen.findByRole("button", { name: /Canceled one/ })).toHaveClass("line-through");
});
