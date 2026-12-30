import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { SubTaskCount, SubTaskToggle, subTaskCount } from "./SubTaskParts";

function task(overrides: Partial<GlobalTask>): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-agent",
    project_name: "Builder",
    title: "Ship the release",
    latest_update: "",
    stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: "me@example.com",
    owner_id: null,
    agent: "Builder",
    agent_id: "p-agent",
    target_date: null,
    created_at: 0,
    updated_at: 0,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    ...overrides,
  };
}

afterEach(cleanup);

it("counts the done sub-tasks of those listed, leaving canceled ones out", () => {
  expect(subTaskCount(task({}))).toBeNull();
  expect(subTaskCount(task({ sub_tasks: [] }))).toBeNull();
  expect(
    subTaskCount(
      task({
        sub_tasks: [
          task({ id: "a", state: "done" }),
          task({ id: "b" }),
          task({ id: "c" }),
          task({ id: "d", state: "done", canceled: true }),
        ],
      }),
    ),
  ).toEqual({ done: 1, total: 3 });
  expect(subTaskCount(task({ sub_tasks: [task({ id: "a", canceled: true })] }))).toBeNull();
});

it("the arrow opens and closes the sub-tasks without opening the task", () => {
  const onOpenChange = vi.fn();
  const onRow = vi.fn();
  const { rerender } = render(
    // biome-ignore lint/a11y/useKeyWithClickEvents: stands in for the row, which opens the task.
    <div onClick={onRow}>
      <SubTaskToggle task={task({})} open={false} onOpenChange={onOpenChange} />
    </div>,
  );
  const toggle = screen.getByRole("button", { name: "Sub-tasks: Ship the release" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(toggle);
  expect(onOpenChange).toHaveBeenCalledWith(true);
  expect(onRow).not.toHaveBeenCalled();

  rerender(
    // biome-ignore lint/a11y/useKeyWithClickEvents: stands in for the row, which opens the task.
    <div onClick={onRow}>
      <SubTaskToggle task={task({})} open onOpenChange={onOpenChange} />
    </div>,
  );
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(toggle);
  expect(onOpenChange).toHaveBeenLastCalledWith(false);
  expect(onRow).not.toHaveBeenCalled();
});

it("the count reads done of total", () => {
  render(<SubTaskCount task={task({})} done={0} total={3} />);
  const count = screen.getByTestId("task-row-sub-task-count-t-1");
  expect(count).toHaveTextContent("0/3");
  expect(count).toHaveAccessibleName("0 of 3 sub-tasks done");
});
