import { beforeEach, describe, expect, it, vi } from "vitest";
import { authenticatedFetch } from "@/lib/identity";
import {
  bulkUnblockSystemicBlocker,
  collapseSystemicBlockers,
  DERIVED_SPEND_LIMIT_BLOCKER_ID,
  type SystemicBlockerGroup,
} from "./needsYouApi";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

const fetchMock = vi.mocked(authenticatedFetch);

const serverBlocker: SystemicBlockerGroup = {
  id: "blk-offline",
  kind: "offline_host",
  title: "Host offline",
  detail: null,
  affected_task_ids: ["t1"],
  affected_count: 1,
  action_label: "Reconnect",
  can_bulk_unblock: true,
};

beforeEach(() => {
  fetchMock.mockReset();
});

describe("bulkUnblockSystemicBlocker", () => {
  it("posts the blocker id and returns the resumed tasks", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ resumed_count: 2, task_ids: ["t1", "t2"] }), { status: 200 }),
    );

    const result = await bulkUnblockSystemicBlocker("blk-offline");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/v1/needs-you/bulk-unblock");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ group_key: "blk-offline" });
    expect(result).toEqual({ resumed_count: 2, task_ids: ["t1", "t2"] });
  });

  it("throws on a server error", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ error: { code: "conflict", message: "busy" } }), {
        status: 409,
      }),
    );
    await expect(bulkUnblockSystemicBlocker("blk")).rejects.toMatchObject({
      status: 409,
      code: "conflict",
    });
  });
});

describe("collapseSystemicBlockers", () => {
  it("passes server blockers through and hides the tasks they cover", () => {
    const tasks = [{ id: "t1" }, { id: "t2" }];
    const { blockers, hiddenTaskIds } = collapseSystemicBlockers(tasks, [serverBlocker]);
    expect(blockers).toEqual([serverBlocker]);
    expect([...hiddenTaskIds]).toEqual(["t1"]);
  });

  it("collapses two or more budget-paused tasks into one spend-limit group", () => {
    const tasks = [
      { id: "b1", paused: true, pause_reason: "budget" as const },
      { id: "b2", lifecycle_state: "paused_budget" },
      { id: "n1" },
    ];
    const { blockers, hiddenTaskIds } = collapseSystemicBlockers(tasks, null);

    expect(blockers).toHaveLength(1);
    expect(blockers[0]).toMatchObject({
      id: DERIVED_SPEND_LIMIT_BLOCKER_ID,
      kind: "spend_limit",
      title: "Monthly spend limit reached",
      affected_task_ids: ["b1", "b2"],
      affected_count: 2,
    });
    expect(blockers[0]?.detail).toContain("Agent settings");
    expect([...hiddenTaskIds].sort()).toEqual(["b1", "b2"]);
  });

  it("leaves a single budget-paused task visible as its own row", () => {
    const tasks = [{ id: "b1", paused: true, pause_reason: "budget" as const }, { id: "n1" }];
    const { blockers, hiddenTaskIds } = collapseSystemicBlockers(tasks, undefined);
    expect(blockers).toEqual([]);
    expect(hiddenTaskIds.size).toBe(0);
  });

  it("does not double-count budget tasks a server blocker already covers", () => {
    const tasks = [
      { id: "b1", paused: true, pause_reason: "budget" as const },
      { id: "b2", paused: true, pause_reason: "budget" as const },
      { id: "b3", paused: true, pause_reason: "budget" as const },
    ];
    const server: SystemicBlockerGroup = {
      ...serverBlocker,
      kind: "model_budget",
      affected_task_ids: ["b1", "b2"],
      affected_count: 2,
    };
    const { blockers, hiddenTaskIds } = collapseSystemicBlockers(tasks, [server]);
    // b3 alone is not enough for a derived group.
    expect(blockers).toEqual([server]);
    expect([...hiddenTaskIds].sort()).toEqual(["b1", "b2"]);
  });

  it("suppresses zero-paused and duplicate server banners", () => {
    const activeSpend: SystemicBlockerGroup = {
      id: "budget:agent:active",
      group_key: "budget:agent:active",
      kind: "spend_limit",
      title: "Monthly spend limit reached",
      detail: "Raise the limit to continue.",
      affected_task_ids: ["b1", "b2"],
      affected_count: 2,
      action_label: "Unblock & resume all (2)",
      can_bulk_unblock: true,
    };
    const zeroPausedA: SystemicBlockerGroup = {
      ...activeSpend,
      id: "budget:agent:stale-a",
      group_key: "budget:agent:stale-a",
      affected_task_ids: [],
      affected_count: 0,
      action_label: "Unblock & resume all (0)",
    };
    const zeroPausedB: SystemicBlockerGroup = {
      ...zeroPausedA,
      id: "budget:agent:stale-b",
      group_key: "budget:agent:stale-b",
    };
    const duplicateActive: SystemicBlockerGroup = {
      ...activeSpend,
      id: "budget:agent:active-dup",
      group_key: "budget:agent:active-dup",
      affected_task_ids: ["b2", "b1"],
    };

    const { blockers, hiddenTaskIds } = collapseSystemicBlockers(
      [
        { id: "b1", paused: true, pause_reason: "budget" },
        { id: "b2", paused: true, pause_reason: "budget" },
      ],
      [zeroPausedA, activeSpend, zeroPausedB, duplicateActive],
    );

    expect(blockers).toEqual([activeSpend]);
    expect([...hiddenTaskIds].sort()).toEqual(["b1", "b2"]);
  });
});
