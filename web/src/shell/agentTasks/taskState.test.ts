import { describe, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { listedTaskState, taskState } from "./taskState";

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

describe("listedTaskState of a handed-off task", () => {
  const handOff = { agent: "Builder", session_id: null, since: 0, stalled: false };
  const review = { id: "review", name: "Review", is_complete: false, outcome: null } as const;

  it("reads Not started until its worker starts, as its row's To do icon does", () => {
    const waiting = { needs_you: false, stage: review, started: true };
    expect(listedTaskState({ ...waiting, hand_off: { ...handOff, started: false } })).toBe(
      "Not started",
    );
    expect(listedTaskState({ ...waiting, hand_off: { ...handOff, started: true } })).toBe(
      "In progress",
    );
    expect(listedTaskState({ ...waiting, hand_off: { ...handOff, started: null } })).toBe(
      "In progress",
    );
  });
});

describe("taskState", () => {
  const ticket = { ask: null, completed_at: null };

  it("gives a task's detail the state its Tasks row shows, from the same stage", () => {
    // A task in the board's first stage reads In progress, not the stage's "To do".
    expect(taskState(ticket, active, "me@example.com")).toBe("In progress");
    expect(listedTaskState({ needs_you: false, stage: active })).toBe("In progress");
    // Nobody has picked it up: both say Not started.
    expect(taskState(ticket, active, "me@example.com", undefined, false)).toBe("Not started");
    expect(listedTaskState({ needs_you: false, stage: active, started: false })).toBe(
      "Not started",
    );
    // Started or not, a finished task is finished.
    const done = { id: "done", name: "Shipped", is_complete: true, outcome: "done" } as const;
    expect(taskState(ticket, done, null, undefined, false)).toBe("Done");
    const asked = {
      ask: { reason: "question", responders: ["me@example.com"] },
      completed_at: null,
    };
    expect(taskState(asked as never, active, "me@example.com", undefined, false)).toBe(
      "Waiting on you",
    );
  });
});
