// An agent's automations on its Settings page: only those aimed at it, in the Automations
// page's rows, and "New automation" with the agent picked. The scheduled-tasks API is mocked;
// the hooks under it run for real.

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO, type ServerInfo } from "@/lib/capabilities";
import * as api from "@/lib/scheduledTasksApi";
import { AgentAutomations } from "./AgentAutomations";

vi.mock("@/lib/scheduledTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof api>()),
  listScheduledTasks: vi.fn(),
  listSharedScheduledTasks: vi.fn(),
}));
// The setup dialog has its own suite; here only the agent it starts on matters.
vi.mock("@/components/scheduled/CreateScheduledTaskDialog", () => ({
  CreateScheduledTaskDialog: ({ initialAgentId }: { initialAgentId?: string }) => (
    <section aria-label="Automation setup">Aimed at {initialAgentId}</section>
  ),
}));

const AGENT = { project_id: "agent_proj", name: "Authoring PRs" };
const SERVER: ServerInfo = {
  ...FALLBACK_SERVER_INFO,
  scheduled_task_projects: true,
  scheduled_task_shared_with_me: true,
  features: { automations_v2: true },
};

function task(overrides: Partial<api.ScheduledTask> = {}): api.ScheduledTask {
  return {
    id: "st_1",
    name: "Review new PRs",
    prompt: "Review it",
    rrule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
    ownerUserId: "alice@example.com",
    agentId: "ag_1",
    timezone: "UTC",
    createdAt: 1,
    updatedAt: 2,
    modelOverride: null,
    reasoningEffort: null,
    permissionMode: null,
    mcpServices: [],
    sessionMode: "new",
    sessionId: null,
    workspace: null,
    hostId: null,
    executionTarget: "connected_host",
    projectId: AGENT.project_id,
    omniAgentId: AGENT.project_id,
    omniAgent: { id: AGENT.project_id, name: AGENT.name, builtin: null, canManage: true },
    state: "active",
    lastRunAt: null,
    lastRunStatus: null,
    lastRunConversationId: null,
    nextRunAt: null,
    ...overrides,
  };
}

function renderSection({
  info = SERVER,
  canCreate = true,
}: { info?: ServerInfo | "loading"; canCreate?: boolean } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <CapabilitiesProvider info={info}>
        <TooltipProvider>
          <MemoryRouter>
            <AgentAutomations agent={AGENT} canCreate={canCreate} />
          </MemoryRouter>
        </TooltipProvider>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(api.listScheduledTasks).mockReset();
  vi.mocked(api.listSharedScheduledTasks).mockReset();
  vi.mocked(api.listSharedScheduledTasks).mockResolvedValue({ tasks: [], nextCursor: null });
});
afterEach(cleanup);

describe("AgentAutomations", () => {
  it("lists only the automations aimed at the agent, in the Automations page's rows", async () => {
    vi.mocked(api.listScheduledTasks).mockResolvedValue([
      task(),
      // Filed under the agent's project from its own setup, but not aimed at the agent.
      task({ id: "st_plain", name: "Plain project job", omniAgentId: null, omniAgent: null }),
      task({
        id: "st_other",
        name: "Triage incidents",
        projectId: "other_proj",
        omniAgentId: "other_proj",
        omniAgent: { id: "other_proj", name: "Incidents", builtin: null, canManage: true },
      }),
    ]);
    vi.mocked(api.listSharedScheduledTasks).mockResolvedValue({
      tasks: [
        task({
          id: "st_bob",
          name: "Bob's review",
          ownerUserId: "bob@example.com",
          viewerRole: "viewer",
        }),
      ],
      nextCursor: null,
    });
    renderSection();

    const list = await screen.findByRole("list", { name: "Authoring PRs automations" });
    const rows = within(list).getAllByTestId("factory-automation-row");
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining("Review new PRs"),
      expect.stringContaining("Bob's review"),
    ]);
    // Each row names the agent, as on the Automations page.
    expect(within(rows[0]!).getByTestId("task-agent")).toHaveTextContent("Authoring PRs");
    expect(vi.mocked(api.listSharedScheduledTasks)).toHaveBeenCalledWith(
      null,
      expect.anything(),
      AGENT.project_id,
    );
  });

  it("opens New automation with the agent already picked", async () => {
    vi.mocked(api.listScheduledTasks).mockResolvedValue([]);
    renderSection();

    expect(await screen.findByTestId("agent-automations-empty")).toHaveTextContent(
      "No automations give Authoring PRs work yet.",
    );
    fireEvent.click(screen.getByRole("button", { name: "New automation" }));
    expect(await screen.findByRole("region", { name: "Automation setup" })).toHaveTextContent(
      `Aimed at ${AGENT.project_id}`,
    );
  });

  it("offers an Editor the list but no New automation", async () => {
    vi.mocked(api.listScheduledTasks).mockResolvedValue([task()]);
    renderSection({ canCreate: false });

    await screen.findByRole("list", { name: "Authoring PRs automations" });
    expect(screen.queryByRole("button", { name: "New automation" })).toBeNull();
  });

  it("shows nothing where the server files no automations under projects", () => {
    const { container } = renderSection({
      info: { ...SERVER, scheduled_task_projects: false },
    });
    expect(container).toBeEmptyDOMElement();
  });
});
