import { beforeEach, describe, expect, it, vi } from "vitest";

import { createGlobalTask, listTasks } from "@/lib/globalTasksApi";

const authenticatedFetch = vi.hoisted(() => vi.fn());
vi.mock("@/lib/identity", () => ({ authenticatedFetch }));

function ticketResponse() {
  return {
    ok: true,
    status: 200,
    json: async () => ({ id: "t1", number: 7, title: "Summarize" }),
  } as unknown as Response;
}

function sentBody(): Record<string, unknown> {
  const init = authenticatedFetch.mock.calls[0][1] as { body: string };
  return JSON.parse(init.body);
}

beforeEach(() => {
  authenticatedFetch.mockReset();
  authenticatedFetch.mockResolvedValue(ticketResponse());
});

describe("createGlobalTask", () => {
  it("files an agent's task through the agent, as its own tasks are filed", async () => {
    const ticket = await createGlobalTask({
      projectId: "proj_1",
      agentId: "agent_1",
      title: "Summarize",
      description: "Last two releases",
      targetDate: "2027-01-08",
      priority: "high",
    });

    expect(ticket.id).toBe("t1");
    const [path, init] = authenticatedFetch.mock.calls[0];
    expect(path).toMatch(/\/omni-agents\/agent_1\/tasks$/);
    expect(init.method).toBe("POST");
    // The server adds the task's labels and its assignee; the client sends only the words.
    expect(sentBody()).toEqual({
      title: "Summarize",
      description: "Last two releases",
      target_date: "2027-01-08",
      priority: "high",
    });
  });

  it("leaves out the priority when none is picked", async () => {
    await createGlobalTask({
      projectId: "proj_1",
      agentId: "agent_1",
      title: "Summarize",
      description: "",
      targetDate: null,
      priority: "none",
    });
    expect(sentBody()).toEqual({ title: "Summarize", description: "", target_date: null });
  });

  it("files a project's task on the project's board, as before", async () => {
    await createGlobalTask({
      projectId: "proj_1",
      title: "Plan the offsite",
      description: "",
      targetDate: "2027-01-08",
    });
    const [path] = authenticatedFetch.mock.calls[0];
    expect(path).toMatch(/\/projects\/proj_1\/tickets$/);
    expect(sentBody()).toMatchObject({
      title: "Plan the offsite",
      labels: [{ key: "target-date", value: "2027-01-08" }],
    });
  });
});

describe("listTasks", () => {
  const emptyList = {
    ok: true,
    status: 200,
    json: async () => ({ data: [], projects: [], truncated: false }),
  } as unknown as Response;

  beforeEach(() => {
    authenticatedFetch.mockResolvedValue(emptyList);
  });

  function sentQuery(): URLSearchParams {
    const [path] = authenticatedFetch.mock.calls[0];
    return new URL(path, "http://localhost").searchParams;
  }

  it("reads one goal's tasks with its goal_id", async () => {
    await listTasks({ show: "all", doneDays: 365, goalId: "goal_1" });
    expect(sentQuery().get("goal_id")).toBe("goal_1");
    expect(sentQuery().get("show")).toBe("all");
  });

  it("sends no goal_id for a list that isn't filtered by goal", async () => {
    await listTasks({ show: "mine", doneDays: 365 });
    expect(sentQuery().has("goal_id")).toBe(false);
  });
});
