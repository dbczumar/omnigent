import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { TicketAsk } from "@/lib/factoryApi";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { priorityRank } from "@/lib/ticketPriority";
import { showUrgentNotice, takeNewUrgentAsks, urgentAskKey } from "@/lib/urgentNotices";

const toastError = vi.hoisted(() => vi.fn());
vi.mock("sonner", () => ({ toast: { error: toastError } }));

const ask = (position: number): TicketAsk => ({
  reason: "question",
  question: "Roll back or patch forward?",
  position,
});

function task(id: string, overrides: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id,
    number: 7,
    project_id: "p-a",
    project_name: "Alpha",
    title: "Checkout is down",
    state: "in_progress",
    needs_you: true,
    ask: ask(3),
    priority: "urgent",
    ...overrides,
  } as GlobalTask;
}

describe("priorityRank", () => {
  it("sorts Urgent, High, Medium, Low, then none or an absent field", () => {
    const order = (["low", undefined, "urgent", "none", "medium", "high"] as const)
      .map((priority) => ({ priority, rank: priorityRank(priority) }))
      .sort((a, b) => a.rank - b.rank)
      .map((entry) => entry.priority ?? "absent");
    expect(order.slice(0, 4)).toEqual(["urgent", "high", "medium", "low"]);
    expect(new Set(order.slice(4))).toEqual(new Set(["none", "absent"]));
  });
});

describe("takeNewUrgentAsks", () => {
  beforeEach(() => window.localStorage.clear());

  it("takes an Urgent question waiting on the viewer once, across reloads", () => {
    const urgent = task("a");
    const others = [
      task("high", { priority: "high" }),
      task("unasked", { needs_you: false, ask: null }),
      task("theirs", { needs_you: false }),
    ];
    expect(takeNewUrgentAsks([urgent, ...others])).toEqual([urgent]);
    expect(takeNewUrgentAsks([urgent, ...others])).toEqual([]);
    expect(others.map(urgentAskKey)).toEqual([null, null, null]);
  });

  it("takes the task's next question as a new notice", () => {
    expect(takeNewUrgentAsks([task("a")])).toHaveLength(1);
    expect(takeNewUrgentAsks([task("a", { ask: ask(9) })])).toHaveLength(1);
  });
});

describe("showUrgentNotice", () => {
  const original = (globalThis as { Notification?: unknown }).Notification;
  afterEach(() => {
    (globalThis as { Notification?: unknown }).Notification = original;
    toastError.mockReset();
  });

  it("raises a desktop notice that opens the task when allowed", () => {
    const made: { title: string; options: NotificationOptions; notice: FakeNotification }[] = [];
    // jsdom has no Notification; this stands in for the desktop app's.
    class FakeNotification {
      static permission = "granted";
      onclick: (() => void) | null = null;
      constructor(title: string, options: NotificationOptions) {
        made.push({ title, options, notice: this });
      }
      close() {}
    }
    (globalThis as { Notification?: unknown }).Notification = FakeNotification;
    const open = vi.fn();
    showUrgentNotice(task("a"), open);
    expect(made).toHaveLength(1);
    expect(made[0].title).toBe("Urgent: Checkout is down");
    expect(made[0].options.body).toBe("Roll back or patch forward?");
    expect(toastError).not.toHaveBeenCalled();
    made[0].notice.onclick?.();
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ id: "a" }));
  });

  it("falls back to an in-app toast without permission", () => {
    (globalThis as { Notification?: unknown }).Notification = { permission: "denied" };
    showUrgentNotice(task("a"), vi.fn());
    expect(toastError).toHaveBeenCalledWith(
      "Urgent: Checkout is down",
      expect.objectContaining({ description: "Roll back or patch forward?" }),
    );
  });
});
