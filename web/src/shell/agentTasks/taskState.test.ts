import { describe, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { listedTaskState } from "./taskState";

const active = { id: "open", name: "To do", is_complete: false, outcome: null } as const;

function listed(overrides: Partial<Pick<GlobalTask, "needs_you" | "stage">>) {
  return listedTaskState({ needs_you: false, stage: active, ...overrides });
}

describe("listedTaskState", () => {
  it("reads a listed task in the same words as its detail, never a stage name", () => {
    expect(listed({})).toBe("In progress");
    expect(listed({ stage: { ...active, id: "review", name: "Review" } })).toBe("In progress");
    expect(listed({ needs_you: true })).toBe("Waiting on you");
    expect(
      listed({ stage: { id: "done", name: "Shipped", is_complete: true, outcome: "done" } }),
    ).toBe("Done");
    expect(
      listed({
        stage: { id: "dropped", name: "Dropped", is_complete: true, outcome: "cancelled" },
      }),
    ).toBe("Canceled");
  });
});
