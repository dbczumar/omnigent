import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";
import { groupTasks } from "./taskGrouping";
import { TASK_ROW_GRID, TaskList } from "./TaskList";

const api = vi.hoisted(() => ({ getOmniAgentsWorking: vi.fn() }));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...api,
}));

function task(id: string, overrides: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id,
    number: 1,
    project_id: "p-agent",
    project_name: "Builder",
    title: `Task ${id}`,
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

function parentWithSubTasks(subTasks: GlobalTask[]): GlobalTask {
  return task("parent", { title: "Launch the export", category: "Release", sub_tasks: subTasks });
}

function renderList(tasks: GlobalTask[], onOpen = vi.fn()) {
  const view = render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <TaskList
          groups={groupTasks(tasks, "state")}
          grouping="state"
          doneDays={7}
          doneFold={{ open: true, onOpenChange: () => undefined }}
          onOpen={onOpen}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, onOpen };
}

afterEach(cleanup);

it("shows the arrow and the done count only on a task with sub-tasks", () => {
  renderList([
    parentWithSubTasks([
      task("a", { state: "done" }),
      task("b"),
      task("c"),
      task("d", { state: "done", canceled: true }),
    ]),
    task("plain"),
  ]);
  expect(screen.getByTestId("task-row-sub-tasks-toggle-parent")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  // A canceled sub-task is neither left to do nor done.
  expect(screen.getByTestId("task-row-sub-task-count-parent")).toHaveTextContent("1/3");
  expect(screen.queryByTestId("task-row-sub-tasks-toggle-plain")).toBeNull();
  expect(screen.queryByTestId("task-row-sub-task-count-plain")).toBeNull();
});

it("opens the sub-tasks under the task without opening the task itself", async () => {
  const user = userEvent.setup();
  const { onOpen } = renderList([parentWithSubTasks([task("a"), task("b"), task("c")])]);
  expect(screen.queryByTestId("global-task-a")).toBeNull();

  await user.click(screen.getByTestId("task-row-sub-tasks-toggle-parent"));
  expect(screen.getByTestId("task-row-sub-tasks-toggle-parent")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(screen.getAllByTestId(/^global-task-[abc]$/)).toHaveLength(3);
  expect(onOpen).not.toHaveBeenCalled();

  await user.click(screen.getByTestId("task-row-sub-tasks-toggle-parent"));
  expect(screen.queryByTestId("global-task-a")).toBeNull();
  expect(onOpen).not.toHaveBeenCalled();
});

it("lists only the sub-tasks the count covers when opened", async () => {
  const user = userEvent.setup();
  renderList([
    parentWithSubTasks([task("a"), task("b"), task("c"), task("d", { canceled: true })]),
  ]);
  expect(screen.getByTestId("task-row-sub-task-count-parent")).toHaveTextContent("0/3");
  await user.click(screen.getByTestId("task-row-sub-tasks-toggle-parent"));
  expect(screen.getAllByTestId(/^global-task-[abcd]$/)).toHaveLength(3);
  expect(screen.queryByTestId("global-task-d")).toBeNull();
});

it("indents each open sub-task one step in the same columns as its task", async () => {
  const user = userEvent.setup();
  const { onOpen } = renderList([
    parentWithSubTasks([task("a", { category: "Incidents" }), task("b")]),
  ]);
  await user.click(screen.getByTestId("task-row-sub-tasks-toggle-parent"));

  const parentRow = screen.getByTestId("global-task-parent");
  const subRow = screen.getByTestId("global-task-a");
  expect(parentRow).toHaveStyle({ paddingLeft: "28px" });
  expect(subRow).toHaveStyle({ paddingLeft: "50px" });
  // Sub-tasks use the task row grid, so the agent and date line up with the task above.
  for (const id of ["parent", "a"]) {
    expect(screen.getByTestId(`task-row-line-${id}`)).toHaveClass(...TASK_ROW_GRID.split(" "));
    expect(screen.getByTestId(`task-row-agent-${id}`)).toBeInTheDocument();
    expect(screen.getByTestId(`task-row-when-${id}`)).toBeInTheDocument();
  }
  expect(within(subRow).getByTestId("task-row-category-a")).toHaveTextContent("Incidents");
  // A sub-task's own row has no arrow: sub-tasks are listed one level deep.
  expect(screen.queryByTestId("task-row-sub-tasks-toggle-a")).toBeNull();

  await user.click(within(subRow).getByTestId("task-row-title-text-a"));
  expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ id: "a" }));
});

it("updates the count as a sub-task finishes", () => {
  const sub = [task("a"), task("b")];
  const view = renderList([parentWithSubTasks(sub)]);
  expect(screen.getByTestId("task-row-sub-task-count-parent")).toHaveTextContent("0/2");

  view.rerender(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <TaskList
          groups={groupTasks(
            [parentWithSubTasks([task("a", { state: "done" }), task("b")])],
            "state",
          )}
          grouping="state"
          doneDays={7}
          doneFold={{ open: true, onOpenChange: () => undefined }}
          onOpen={() => undefined}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(screen.getByTestId("task-row-sub-task-count-parent")).toHaveTextContent("1/2");
});
