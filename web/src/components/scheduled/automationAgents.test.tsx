// The agent an automation is aimed at, on its list row, and the Manager-only lock on a
// shared agent's automations.

import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import type { ScheduledTask } from "@/lib/scheduledTasksApi";
import { automationTaskFacts } from "@/hooks/useFactoryWatcher";
import { agentManagerLock, recentFirstAgents } from "./automationAgents";
import { automationAction, automationDetailActions } from "./automationDetailActions";
import { ScheduledTaskRow } from "./ScheduledTaskRow";

function task(overrides: Partial<ScheduledTask> = {}): ScheduledTask {
  return {
    id: "st_1",
    name: "Answer help questions",
    prompt: "Answer",
    rrule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
    ownerUserId: null,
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
    projectId: null,
    state: "active",
    lastRunAt: null,
    lastRunStatus: null,
    lastRunConversationId: null,
    nextRunAt: null,
    ...overrides,
  };
}

const OMNI = { id: "proj_omni", name: "Omni", builtin: "omni", canManage: true };
const SHARED = { id: "proj_inc", name: "Incidents", builtin: null, canManage: false };

function renderRow(t: ScheduledTask) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <CapabilitiesProvider info={{ ...FALLBACK_SERVER_INFO, features: {} }}>
        <MemoryRouter>
          <TooltipProvider>
            <ScheduledTaskRow
              task={t}
              now={new Date("2026-03-10T12:00:00Z")}
              onEdit={vi.fn()}
              onPauseToggle={vi.fn()}
              onRunNow={vi.fn()}
              busy={false}
            />
          </TooltipProvider>
        </MemoryRouter>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);

describe("an automation's row", () => {
  it("adds the agent after the schedule", () => {
    renderRow(task({ omniAgentId: OMNI.id, omniAgent: OMNI }));
    expect(screen.getByTestId("task-schedule-line")).toHaveTextContent(
      "Every day at 9:00 AM · Omni",
    );
    expect(screen.getByTestId("task-agent")).toHaveAttribute("data-agent-id", "proj_omni");
  });

  it("on a narrow row, shortens the next run, then the agent's name, not the schedule", () => {
    renderRow(task({ omniAgentId: OMNI.id, omniAgent: OMNI, nextRunAt: "2026-03-10T16:00:30Z" }));
    const text = screen.getByTestId("task-schedule-text");
    expect(text).toHaveTextContent("Every day at 9:00 AM · Next run in 4 hours");
    expect(text).not.toContainElement(screen.getByTestId("task-agent"));
    const schedule = screen.getByTestId("task-schedule-summary");
    expect(schedule).toHaveTextContent(/^Every day at 9:00 AM$/);
    // The schedule never shrinks; a schedule longer than the line stops short of the
    // agent's stub and ends in an ellipsis.
    expect(schedule).toHaveClass("shrink-0", "truncate", "max-w-[calc(100%-3rem)]");
    expect(screen.getByTestId("task-next-run").parentElement).toHaveClass(
      "shrink-[1000]",
      "truncate",
    );
    expect(screen.getByTestId("task-agent").parentElement).toHaveClass("min-w-12");
    expect(screen.getByTestId("task-agent").querySelector(".truncate")).toHaveTextContent(/^Omni$/);
  });

  it("marks a created agent with the sidebar's bot, not a letter", () => {
    renderRow(task({ omniAgentId: SHARED.id, omniAgent: SHARED }));
    const agent = screen.getByTestId("task-agent");
    expect(agent).toHaveTextContent(/^Incidents$/);
    expect(agent.querySelector('[data-testid="automation-agent-bot"]')).not.toBeNull();
  });

  it("looks as today without an agent", () => {
    renderRow(task());
    expect(screen.queryByTestId("task-agent")).toBeNull();
  });
});

describe("the Manager-only lock", () => {
  it("locks nothing on your own agent or an automation without one", () => {
    expect(agentManagerLock(task({ omniAgent: OMNI }))).toBeNull();
    expect(agentManagerLock(task())).toBeNull();
  });

  it("disables every change for a viewer who doesn't manage the shared agent", () => {
    const facts = automationTaskFacts(task({ omniAgent: SHARED }), {
      busy: false,
      canShare: true,
    });
    const actions = automationDetailActions(facts);
    for (const id of ["run-now", "edit", "pause", "delete", "share"] as const) {
      expect(automationAction(actions, id).availability).toMatchObject({
        available: false,
        reason: "Only the agent's Managers can change its automations.",
      });
    }
  });
});

describe("recentFirstAgents", () => {
  const agents = [{ id: "omni" }, { id: "a" }, { id: "b" }, { id: "c" }];
  const used = (omniAgentId: string | null, createdAt: number, updatedAt = createdAt) => ({
    omniAgentId,
    createdAt,
    updatedAt,
  });

  it("puts the agents of the latest made or changed automations first, newest first", () => {
    expect(
      recentFirstAgents(agents, [used("b", 10, 50), used("c", 40), used("b", 20), used(null, 99)]),
    ).toEqual([{ id: "b" }, { id: "c" }, { id: "omni" }, { id: "a" }]);
  });

  it("keeps the server's order without automations", () => {
    expect(recentFirstAgents(agents, undefined)).toEqual(agents);
    expect(recentFirstAgents(agents, [used("gone", 5)])).toEqual(agents);
  });
});
