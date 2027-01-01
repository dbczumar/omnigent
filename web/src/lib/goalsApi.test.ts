import { beforeEach, describe, expect, it, vi } from "vitest";
import { authenticatedFetch } from "@/lib/identity";
import {
  createAgentGoal,
  createGlobalGoal,
  deleteGoal,
  formatGoalCounts,
  listAgentGoals,
  listGlobalGoals,
  updateGoal,
  type Goal,
} from "./goalsApi";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

const fetchMock = vi.mocked(authenticatedFetch);

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const goal: Goal = {
  id: "g1",
  agent_id: "a1",
  title: "Ship onboarding",
  description: null,
  status: "active",
  priority: "normal",
  created_by: "user",
  created_at: 1,
  updated_at: 2,
  active_tasks: 2,
  done_tasks: 4,
  needs_you_count: 1,
  projects_count: 0,
};

beforeEach(() => {
  fetchMock.mockReset();
});

describe("listAgentGoals", () => {
  it("reads the agent's goals from the envelope shape and fills missing counts", async () => {
    const {
      active_tasks: _a,
      done_tasks: _d,
      needs_you_count: _n,
      projects_count: _p,
      ...bare
    } = goal;
    fetchMock.mockResolvedValueOnce(jsonResponse({ data: [bare] }));

    const goals = await listAgentGoals("agent/1");

    expect(fetchMock.mock.calls[0][0]).toBe("/v1/omni-agents/agent%2F1/goals");
    expect(goals).toHaveLength(1);
    expect(goals[0]).toMatchObject({
      id: "g1",
      active_tasks: 0,
      done_tasks: 0,
      needs_you_count: 0,
      projects_count: 0,
    });
  });

  it("accepts a bare array response", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse([goal]));
    await expect(listAgentGoals("a1")).resolves.toEqual([goal]);
  });

  it("returns an empty list when the backend has no goals route yet", async () => {
    fetchMock.mockResolvedValueOnce(new Response("", { status: 404 }));
    await expect(listAgentGoals("a1")).resolves.toEqual([]);
  });

  it("throws an ApiError on other failures", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ error: { code: "forbidden", message: "nope" } }, 403),
    );
    await expect(listAgentGoals("a1")).rejects.toMatchObject({ status: 403, code: "forbidden" });
  });
});

describe("listGlobalGoals", () => {
  it("omits filters that are not set", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ data: [] }));
    await listGlobalGoals();
    expect(fetchMock.mock.calls[0][0]).toBe("/v1/goals");
  });

  it("sends status and agent filters as query params", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse([goal]));
    await listGlobalGoals({ status: "paused", agentId: "a1" });
    expect(fetchMock.mock.calls[0][0]).toBe("/v1/goals?status=paused&agent_id=a1");
  });

  it("treats status all as no filter", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse([]));
    await listGlobalGoals({ status: "all" });
    expect(fetchMock.mock.calls[0][0]).toBe("/v1/goals");
  });
});

describe("create, update, delete", () => {
  it("creates an agent goal on the agent route without echoing agent_id in the body", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(goal));
    await createAgentGoal("a1", { title: "Ship", agent_id: "a1", priority: "high" });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/v1/omni-agents/a1/goals");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ title: "Ship", priority: "high" });
  });

  it("routes a global create with an agent_id to the agent endpoint", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(goal));
    await createGlobalGoal({ title: "Ship", agent_id: "a1" });
    expect(fetchMock.mock.calls[0][0]).toBe("/v1/omni-agents/a1/goals");
  });

  it("creates a personal goal on the global route", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ data: { ...goal, agent_id: null } }));
    const created = await createGlobalGoal({ title: "Read more" });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/v1/goals");
    expect(JSON.parse(String(init?.body))).toMatchObject({ title: "Read more", agent_id: null });
    expect(created.agent_id).toBeNull();
  });

  it("patches a goal", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ ...goal, status: "paused" }));
    const updated = await updateGoal("g/1", { status: "paused" });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/v1/goals/g%2F1");
    expect(init?.method).toBe("PATCH");
    expect(JSON.parse(String(init?.body))).toEqual({ status: "paused" });
    expect(updated.status).toBe("paused");
  });

  it("deletes a goal and surfaces failures", async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await expect(deleteGoal("g1")).resolves.toBeUndefined();
    expect(fetchMock.mock.calls[0][1]?.method).toBe("DELETE");

    fetchMock.mockResolvedValueOnce(jsonResponse({ error: { message: "gone" } }, 500));
    await expect(deleteGoal("g1")).rejects.toMatchObject({ status: 500 });
  });
});

describe("formatGoalCounts", () => {
  it("lists the non-zero parts in order", () => {
    expect(
      formatGoalCounts({ needs_you_count: 1, active_tasks: 2, done_tasks: 4, projects_count: 0 }),
    ).toBe("1 needs you · 2 active · 4 done");
  });

  it("pluralises projects and skips zero counts", () => {
    expect(
      formatGoalCounts({ needs_you_count: 0, active_tasks: 3, done_tasks: 0, projects_count: 1 }),
    ).toBe("3 active · 1 project");
    expect(
      formatGoalCounts({ needs_you_count: 0, active_tasks: 0, done_tasks: 0, projects_count: 2 }),
    ).toBe("2 projects");
  });

  it("describes a goal with no tasks", () => {
    expect(
      formatGoalCounts({ needs_you_count: 0, active_tasks: 0, done_tasks: 0, projects_count: 0 }),
    ).toBe("No tasks yet");
  });
});
