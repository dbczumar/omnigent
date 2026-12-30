// Related tickets on another board open there, named by that board's stage.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type * as FactoryApi from "@/lib/factoryApi";
import type { FactoryStage, RelatedTicket } from "@/lib/factoryApi";
import { FactoryRelatedTickets } from "./FactoryRelatedTickets";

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

it("links a ticket on another board to that board and shows its own stage", async () => {
  listRelatedTickets.mockResolvedValue({
    data: [
      related({ id: "here", project_id: "board", number: 4, title: "Same board" }),
      related({
        id: "away",
        project_id: "other board",
        number: 9,
        title: "Elsewhere",
        stage_id: "s-other",
        stage_name: "Shipping",
      }),
    ],
    next_cursor: null,
  });
  const stages = [{ id: "build", name: "Build" }] as FactoryStage[];
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <FactoryRelatedTickets
          projectId="board"
          ticketId="ticket-a"
          relatedIds={["here", "away"]}
          stages={stages}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  const away = await screen.findByRole("link", { name: /Elsewhere/ });
  expect(away).toHaveAttribute("href", "/projects/other%20board/T-9");
  expect(away).toHaveTextContent("Shipping");
  const here = screen.getByRole("link", { name: /Same board/ });
  expect(here.getAttribute("href")).toContain("ticket=here");
  expect(here).toHaveTextContent("Build");
});
