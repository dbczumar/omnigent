import { cleanup, render, screen, within } from "@testing-library/react";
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
  const urgent = renderCard({ ...agentBoardTicket, priority: 1 });
  expect(within(urgent).getByLabelText("Urgent")).toBeInTheDocument();
  expect(within(urgent).getByTestId("factory-ticket-card")).toHaveAccessibleDescription(/Urgent/);
});

it("leaves a High ticket without the Urgent mark", () => {
  const high = renderCard({ ...agentBoardTicket, priority: 2 });
  expect(within(high).queryByLabelText("Urgent")).toBeNull();
  expect(within(high).getByLabelText("High")).toBeInTheDocument();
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

function renderCardWithStatus(card: Ticket) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <CardStatusProvider projectId="project" enabled visible>
          <TicketCard ticket={card} unread={false} cancelled={false} selected={false} />
        </CardStatusProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return screen.getByTestId("factory-ticket-card").parentElement!;
}

const AGENT_NAME = "UX test p19 release notes";
const handedOffTicket: Ticket = {
  ...agentBoardTicket,
  labels: [
    ...agentBoardTicket.labels,
    { key: "omni-task", value: "" },
    { key: "omni-task-notice", value: "sent" },
    { key: "omni-via", value: AGENT_NAME },
    { key: "omni-via-thread", value: "thread-1" },
    { key: "omni-via-chat", value: "chat-1" },
    { key: "cancelled-with", value: "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6" },
    { key: "waiting", value: `on ${AGENT_NAME}, which does it` },
  ],
  card_status: {
    observed_at: 1,
    wait: { kind: "unknown", reason: null, responders: [], raised_at: null, until: null },
    agents: null,
    agents_total: null,
    agents_total_capped: null,
  },
};

it("hides an agent's bookkeeping labels from its task cards", () => {
  const card = renderCard(handedOffTicket);
  for (const key of [
    "omni-task",
    "omni-via",
    "omni-via-thread",
    "omni-via-chat",
    "cancelled-with",
    "waiting",
  ]) {
    expect(card).not.toHaveTextContent(key);
  }
  expect(card).toHaveTextContent("billing");
  // Statuses are off here, so the card has no wait line; the ticket panel shows the wait.
  expect(card).not.toHaveTextContent("which does it");
});

it("names the agent doing a handed-off task on its icon, not the board's assignee", () => {
  for (const status of [false, true]) {
    const card = status ? renderCardWithStatus(handedOffTicket) : renderCard(handedOffTicket);
    expect(within(card).getByTestId("factory-card-agent-icon")).toHaveAttribute(
      "title",
      `Agent: ${AGENT_NAME}`,
    );
    cleanup();
  }
  const done = renderCard({
    ...handedOffTicket,
    labels: handedOffTicket.labels.filter((label) => label.key !== "waiting"),
  });
  expect(within(done).getByTestId("factory-card-agent-icon")).toHaveAttribute(
    "title",
    `Agent: ${AGENT_NAME}`,
  );
});

it("says which agent a handed-off task waits on, by its whole name", () => {
  const card = renderCardWithStatus(handedOffTicket);
  const status = within(card).getByTestId("factory-card-status-text");
  expect(status).toHaveTextContent(`Waiting on ${AGENT_NAME}`);
  expect(status).not.toHaveClass("truncate");
  expect(card).not.toHaveTextContent("waiting:");
  expect(card).not.toHaveTextContent("which does it");
  expect(within(card).getByRole("link", { name: handedOffTicket.title })).toHaveAttribute(
    "title",
    expect.stringContaining(`Waiting on ${AGENT_NAME}`),
  );
});

it("keeps a handed-off task's own wait once someone is asked or the wait changes", () => {
  const asked = renderCardWithStatus({
    ...handedOffTicket,
    ask: { reason: "approved", question: null, responders: [] },
  });
  expect(within(asked).queryByText(`Waiting on ${AGENT_NAME}`)).toBeNull();
  expect(asked).not.toHaveTextContent("waiting:");
  cleanup();

  const rewritten = renderCardWithStatus({
    ...handedOffTicket,
    labels: handedOffTicket.labels.map((label) =>
      label.key === "waiting" ? { key: "waiting", value: "on Bob for the logs" } : label,
    ),
  });
  expect(within(rewritten).queryByText(`Waiting on ${AGENT_NAME}`)).toBeNull();
  expect(within(rewritten).getByTestId("factory-card-status-text")).toHaveTextContent(
    "Waiting on Bob for the logs",
  );
  expect(rewritten).not.toHaveTextContent("waiting:");
});

it("says what a sub-task wait is waiting on in its status line, not as a chip", () => {
  const card = renderCardWithStatus({
    ...agentBoardTicket,
    labels: [...agentBoardTicket.labels, { key: "waiting", value: "on T-55" }],
    card_status: handedOffTicket.card_status,
  });
  expect(within(card).getByTestId("factory-card-status-text")).toHaveTextContent("Waiting on T-55");
  expect(card).not.toHaveTextContent("waiting:");
  expect(within(card).getByRole("link", { name: agentBoardTicket.title })).toHaveAttribute(
    "title",
    expect.stringContaining("Waiting on T-55"),
  );
});

it("says what a wait with no time of its own is waiting on", () => {
  const card = renderCardWithStatus({
    ...agentBoardTicket,
    labels: [...agentBoardTicket.labels, { key: "waiting", value: "until the release ships" }],
    card_status: {
      ...handedOffTicket.card_status!,
      wait: { kind: "until", reason: null, responders: [], raised_at: null, until: null },
    },
  });
  expect(within(card).getByTestId("factory-card-status-text")).toHaveTextContent(
    "Waiting until the release ships",
  );
});

it("reads a wait that doesn't start with a preposition after a colon", () => {
  const card = renderCardWithStatus({
    ...agentBoardTicket,
    labels: [...agentBoardTicket.labels, { key: "waiting", value: "CI rerun" }],
    card_status: handedOffTicket.card_status,
  });
  expect(within(card).getByTestId("factory-card-status-text")).toHaveTextContent(
    "Waiting: CI rerun",
  );
});

it("hides the waiting chip when the card can't show the wait", () => {
  const card = renderCard({ ...handedOffTicket, card_status: null });
  expect(card).not.toHaveTextContent("which does it");
  expect(card).not.toHaveTextContent("waiting");
});

it("sizes a card's avatars up on a phone", () => {
  const card = renderCard(agentBoardTicket);
  expect(within(card).getByTestId("factory-avatar")).toHaveClass("max-md:size-6");
});
