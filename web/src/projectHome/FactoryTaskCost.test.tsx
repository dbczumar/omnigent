import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { authenticatedFetch } from "@/lib/identity";
import { BudgetAskSpend, FactoryTaskCost } from "./FactoryTaskCost";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

const fetchMock = vi.mocked(authenticatedFetch);

function renderCost(
  labels: { key: string }[],
  status = 200,
  taskStatus = "ready",
  via: Record<string, unknown> = {},
  byTask: Record<string, number> = { "tk-1": 3_250_000 },
) {
  fetchMock.mockResolvedValue(
    new Response(
      JSON.stringify({
        tracked: true,
        spent_micros: 0,
        limit_micros: null,
        tasks: { status: taskStatus, days: 29, by_task: byTask, via },
      }),
      { status },
    ),
  );
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <dl>
        <FactoryTaskCost projectId="p-agent" ticketId="tk-1" labels={labels} />
      </dl>
    </QueryClientProvider>,
  );
}

afterEach(() => fetchMock.mockReset());

describe("FactoryTaskCost", () => {
  it("shows a task's cost from its agent's spend", async () => {
    renderCost([{ key: "omni-task" }]);
    expect(await screen.findByTestId("factory-ticket-task-cost")).toHaveTextContent("$3.25");
    expect(fetchMock).toHaveBeenCalledWith("/v1/omni-agents/p-agent/spend", expect.anything());
  });

  it("shows just the amount when the assignee did all the work", async () => {
    renderCost([{ key: "omni-task" }]);
    const cost = await screen.findByTestId("factory-ticket-task-cost");
    expect(cost).toHaveTextContent(/^\$3\.25$/);
    expect(screen.queryByTestId("factory-ticket-task-cost-breakdown")).toBeNull();
  });

  it("totals a task another agent did all of, naming who paid", async () => {
    renderCost(
      [{ key: "omni-task" }],
      200,
      "ready",
      { "tk-1": [{ agent_id: "p-prs", agent_name: "Authoring PRs", micros: 1_060_000 }] },
      {},
    );
    const cost = await screen.findByTestId("factory-ticket-task-cost");
    expect(cost).toHaveTextContent(/^\$1\.06by Authoring PRs$/);
    expect(cost).not.toHaveTextContent("$0");
    expect(screen.getByTestId("factory-ticket-task-cost-breakdown")).toHaveTextContent(
      /^by Authoring PRs$/,
    );
  });

  it("totals a mixed cost and splits it into here and by whom", async () => {
    renderCost([{ key: "omni-task" }], 200, "ready", {
      "tk-1": [{ agent_id: "p-prs", agent_name: "Authoring PRs", micros: 2_500_000 }],
    });
    expect(await screen.findByTestId("factory-ticket-task-cost-breakdown")).toHaveTextContent(
      /^\$3\.25 here · \$2\.50 by Authoring PRs$/,
    );
    expect(screen.getByTestId("factory-ticket-task-cost")).toHaveTextContent(/^\$5\.75/);
  });

  it("shows no total while another agent's share is still being priced", async () => {
    renderCost([{ key: "omni-task" }], 200, "ready", {
      "tk-1": [{ agent_id: "p-prs", agent_name: "Authoring PRs", micros: null }],
    });
    expect(await screen.findByTestId("factory-ticket-task-cost")).toHaveTextContent(
      /^\$3\.25 here · cost pending by Authoring PRs$/,
    );
  });

  it("shows what another agent paid before this agent's own costs are calculated", async () => {
    renderCost([{ key: "omni-task" }], 200, "untracked", {
      "tk-1": [{ agent_id: "p-prs", agent_name: "Authoring PRs", micros: 1_000_000 }],
    });
    expect(await screen.findByTestId("factory-ticket-task-cost")).toHaveTextContent(
      "$1 by Authoring PRs",
    );
    expect(screen.getByTestId("factory-ticket-task-cost")).not.toHaveTextContent("$3.25");
  });

  it("reads nothing for a ticket that isn't a task", () => {
    renderCost([{ key: "bug" }]);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.queryByTestId("factory-ticket-task-cost")).not.toBeInTheDocument();
  });

  it("shows no cost for a spend-limit notice, which spends nothing", async () => {
    renderCost([{ key: "omni-task" }, { key: "omni-budget" }]);
    await waitFor(() => expect(fetchMock).not.toHaveBeenCalled());
    expect(screen.queryByTestId("factory-ticket-task-cost")).not.toBeInTheDocument();
  });

  it("shows no cost to someone who can't read the agent's spend", async () => {
    renderCost([{ key: "omni-task" }], 404);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByTestId("factory-ticket-task-cost")).not.toBeInTheDocument();
  });
});

describe("BudgetAskSpend", () => {
  function renderBudget(response: Response) {
    fetchMock.mockResolvedValue(response);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BudgetAskSpend projectId="p-agent" labels={[{ key: "omni-budget" }]} />
      </QueryClientProvider>,
    );
  }

  it("shows the owner what the agent spent against its limit", async () => {
    renderBudget(
      new Response(
        JSON.stringify({
          tracked: true,
          spent_micros: 42_500_000,
          limit_micros: 50_000_000,
          tasks: { status: "ready", days: 29, by_task: {} },
        }),
        { status: 200 },
      ),
    );
    expect(await screen.findByTestId("factory-ticket-budget-spend")).toHaveTextContent(
      "Spent $42.50 of its $50 monthly limit.",
    );
    expect(fetchMock).toHaveBeenCalledWith("/v1/omni-agents/p-agent/spend", expect.anything());
  });

  it("shows no amounts to a viewer the spend read refuses, and doesn't ask again", async () => {
    renderBudget(new Response(JSON.stringify({ detail: "forbidden" }), { status: 403 }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    await new Promise((resolve) => {
      setTimeout(resolve, 1_500);
    });
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(screen.queryByTestId("factory-ticket-budget-spend")).toBeNull();
  });
});
