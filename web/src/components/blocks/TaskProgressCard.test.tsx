// A task's progress card: what changed, the live state, and the duplicate rule for new cards.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  shouldEmitProgressCard,
  TaskProgressCard,
  type TaskProgressCardModel,
  taskProgressStatus,
  waitingLine,
} from "./TaskProgressCard";

afterEach(cleanup);

const NEW: TaskProgressCardModel = {
  ticketId: "ticket_9",
  number: 9,
  title: "Ship the export",
  state: "new",
  lifecycleState: "queued",
  changeSummary: "Planned 2 steps",
  done: 0,
  total: 2,
  finished: [],
  planned: ["Merge the fix", "Tag the release"],
  take: "",
  next: "Merge the fix",
  questions: 0,
  postedAt: null,
};

describe("taskProgressStatus", () => {
  it("counts the steps and reads the lifecycle", () => {
    expect(taskProgressStatus(NEW)).toBe("New · 0 of 2 done");
    expect(taskProgressStatus({ ...NEW, total: 0, planned: [] })).toBe("New");
    expect(taskProgressStatus({ ...NEW, state: "done", lifecycleState: "done" })).toBe("Done");
    expect(taskProgressStatus({ ...NEW, state: "retired", lifecycleState: null })).toBe(
      "No longer needed",
    );
  });

  it("never calls a running task New, whatever the card's own state says", () => {
    const running = { ...NEW, state: "new" as const, lifecycleState: "running" as const, done: 1 };
    expect(taskProgressStatus(running)).toBe("In progress · 1 of 2 done");
  });

  it("names stuck and paused tasks from the typed lifecycle", () => {
    expect(taskProgressStatus({ ...NEW, lifecycleState: "stuck", total: 0 })).toBe("Stuck");
    expect(taskProgressStatus({ ...NEW, lifecycleState: "paused_budget", total: 0 })).toBe(
      "Paused: budget spent",
    );
  });

  it("says a waiting task is waiting on the person", () => {
    expect(
      taskProgressStatus({ ...NEW, state: "waiting", lifecycleState: "waiting_on_user", total: 0 }),
    ).toBe("Waiting on you");
  });
});

describe("waitingLine", () => {
  it("reads the count of questions below the card", () => {
    expect(waitingLine(1)).toBe("1 question waiting for you below");
    expect(waitingLine(3)).toBe("3 questions waiting for you below");
  });
});

describe("shouldEmitProgressCard", () => {
  it("always shows the first card", () => {
    expect(shouldEmitProgressCard(null, NEW)).toBe(true);
    expect(shouldEmitProgressCard(undefined, NEW)).toBe(true);
  });

  it("suppresses a card that renders the same as the last one", () => {
    expect(shouldEmitProgressCard(NEW, { ...NEW, postedAt: 1_700_000_000 })).toBe(false);
  });

  it("shows a card whose change, state or progress moved", () => {
    expect(shouldEmitProgressCard(NEW, { ...NEW, changeSummary: "Started: the fix" })).toBe(true);
    expect(shouldEmitProgressCard(NEW, { ...NEW, done: 1, finished: ["Merge the fix"] })).toBe(
      true,
    );
    expect(shouldEmitProgressCard(NEW, { ...NEW, questions: 1, waitingOnYou: true })).toBe(true);
  });
});

describe("TaskProgressCard", () => {
  it("leads with the change and shows the goal chip", () => {
    render(
      <TaskProgressCard
        card={{
          ...NEW,
          goal: { id: "g1", title: "Ship v2" },
          changeSummary: "Started: the export",
        }}
      />,
    );
    const change = screen.getByTestId("task-progress-change");
    expect(change.textContent).toBe("Started: the export");
    expect(screen.getByTestId("task-progress-goal").textContent).toContain("Ship v2");
  });

  it("adds no internal wording of its own", () => {
    const { container } = render(<TaskProgressCard card={NEW} />);
    expect(container.textContent).not.toMatch(/helper|back office|coordinator|Resolved elsewhere/i);
  });

  it("does not repeat the take when it only repeats the change line", () => {
    render(
      <TaskProgressCard
        card={{ ...NEW, changeSummary: "Done: exported", take: "Done: exported" }}
      />,
    );
    expect(screen.queryByTestId("task-progress-take")).toBeNull();
  });

  it("offers Open task when there is a chat, and says a question waits below", () => {
    const onOpenTask = vi.fn();
    render(
      <TaskProgressCard
        card={{ ...NEW, state: "waiting", lifecycleState: "waiting_on_user", questions: 1 }}
        onOpenTask={onOpenTask}
      />,
    );
    expect(screen.getByTestId("task-progress-waiting").textContent).toBe(
      "1 question waiting for you below",
    );
    const button = screen.getByRole("button", { name: "Open task" });
    expect(button.className).toContain("min-h-[44px]");
    fireEvent.click(button);
    expect(onOpenTask).toHaveBeenCalledTimes(1);
  });

  it("omits Open task when no chat is given", () => {
    render(<TaskProgressCard card={NEW} />);
    expect(screen.queryByRole("button", { name: "Open task" })).toBeNull();
  });
});
