import { render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";
import type { Ticket } from "@/lib/factoryApi";
import { CardStatusProvider } from "./FactoryTicketCardStatus";
import { escalationText, TicketCard } from "./FactoryTicketCards";

const LEAD = "00000000000000000000000000000001";
const ticket: Ticket = {
  id: "ticket",
  title: "Ship the fix",
  description: "",
  stage_id: "open",
  labels: [
    { key: "assignee", value: "Lead", identity_id: LEAD },
    { key: "escalates-to", value: "ann.lee@example.com" },
    { key: "area", value: "billing" },
  ],
  requested_by: "ann.lee@example.com",
  latest_update: null,
  comment_count: 0,
  last_position: 0,
  updated_at: 1,
};

function renderCard(card: Ticket) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <CardStatusProvider projectId="project" enabled={false} visible={false}>
          <TicketCard ticket={card} unread={false} cancelled={false} selected={false} />
        </CardStatusProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return screen.getByTestId("factory-ticket-card").parentElement!;
}

it("shows the agent's icon and the escalation person's avatar instead of their chips", () => {
  const card = renderCard({
    ...ticket,
    escalation: {
      person: "ann.lee@example.com",
      has_access: true,
      escalates_to: "ann.lee@example.com",
    },
  });
  expect(within(card).getByTestId("factory-card-agent-icon")).toHaveAttribute(
    "title",
    "Agent: Lead",
  );
  const escalation = within(card).getByTestId("factory-card-escalation");
  expect(escalation).toHaveAttribute("title", "Escalates to Ann Lee");
  expect(within(escalation).getByTestId("factory-avatar")).toBeInTheDocument();
  expect(card).not.toHaveTextContent("ann.lee@example.com");
  expect(card).toHaveTextContent("billing");
});

it("says when the person it escalates to no longer has access", () => {
  const card = renderCard({
    ...ticket,
    escalation: {
      person: "ann.lee@example.com",
      has_access: false,
      escalates_to: "owner@example.com",
    },
  });
  const escalation = within(card).getByTestId("factory-card-escalation");
  expect(escalation).toHaveAttribute("data-lost-access");
  expect(escalation).toHaveTextContent("Escalates to Ann Lee, who no longer has access");
});

it("shows only the agent's icon when no one is named", () => {
  const card = renderCard({
    ...ticket,
    labels: ticket.labels.filter((label) => label.key !== "escalates-to"),
    escalation: { person: null, has_access: true, escalates_to: "owner@example.com" },
  });
  expect(within(card).getByTestId("factory-card-agent-icon")).toBeInTheDocument();
  expect(within(card).queryByTestId("factory-card-escalation")).toBeNull();
  expect(escalationText({ person: null, has_access: true, escalates_to: null })).toBeNull();
});

it("keeps an ordinary project's card as it was", () => {
  const card = renderCard(ticket);
  expect(within(card).queryByTestId("factory-card-agent-icon")).toBeNull();
  expect(card).toHaveTextContent("ann.lee@example.com");
});

const agentBoardTicket: Ticket = {
  ...ticket,
  owner_id: "ann.lee@example.com",
  labels: [...ticket.labels, { key: "target-date", value: "2027-01-08" }],
  escalation: {
    person: "ann.lee@example.com",
    has_access: true,
    escalates_to: "ann.lee@example.com",
  },
};

it("shows one avatar per person on an agent's board: the agent's icon and who it escalates to", () => {
  const card = renderCard(agentBoardTicket);
  expect(within(card).getAllByTestId("factory-avatar")).toHaveLength(1);
  expect(within(card).getByTestId("factory-card-agent-icon")).toBeInTheDocument();
  expect(card.querySelector('[data-slot="ticket-card-owner"]')).toBeNull();
});

it("shows the target date quietly instead of as a label chip", () => {
  const card = renderCard(agentBoardTicket);
  const target = within(card).getByTestId("factory-card-target-date");
  expect(target).toHaveAttribute("title", "Target date: 2027-01-08");
  expect(target).not.toHaveTextContent("2027");
  expect(card).not.toHaveTextContent("target-date");
  expect(card).not.toHaveTextContent("escalates-to");
});

it("marks an Urgent ticket and no other priority", () => {
  const urgent = renderCard({ ...agentBoardTicket, priority: "urgent" });
  expect(within(urgent).getByTestId("urgent-mark")).toHaveTextContent("Urgent");
  expect(within(urgent).getByTestId("factory-ticket-card")).toHaveAccessibleDescription(/Urgent/);
});

it("leaves a High ticket unmarked", () => {
  const high = renderCard({ ...agentBoardTicket, priority: "high" });
  expect(within(high).queryByTestId("urgent-mark")).toBeNull();
});

it("keeps the owner's avatar on an ordinary project's card", () => {
  const card = renderCard({ ...ticket, owner_id: "ann.lee@example.com" });
  expect(card.querySelector('[data-slot="ticket-card-owner"]')).not.toBeNull();
});

it("keeps a blank target-date label as a chip", () => {
  const card = renderCard({ ...ticket, labels: [{ key: "target-date", value: " " }] });
  expect(within(card).queryByTestId("factory-card-target-date")).toBeNull();
  expect(card).toHaveTextContent("target-date");
});
