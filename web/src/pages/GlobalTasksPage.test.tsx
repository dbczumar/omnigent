import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { authenticatedFetch } from "@/lib/identity";
import type { GlobalTask, GlobalTaskList } from "@/lib/globalTasksApi";
import { GlobalTasksPage } from "@/pages/GlobalTasksPage";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

const fetchMock = vi.mocked(authenticatedFetch);
const now = Math.floor(Date.now() / 1000);

function task(overrides: Partial<GlobalTask>): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-launch",
    project_name: "Launch",
    title: "Task",
    latest_update: "",
    stage: { id: "in_progress", name: "Working", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: "owner@example.com",
    owner_id: null,
    agent: null,
    target_date: null,
    created_at: now - 100,
    updated_at: now - 10,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    ...overrides,
  };
}

const listing: GlobalTaskList = {
  truncated: false,
  projects: [
    { id: "p-docs", name: "Docs", can_file: true },
    { id: "p-launch", name: "Launch", can_file: true },
  ],
  data: [
    task({ id: "t-working", title: "Draft the launch post", latest_update: "Outline done." }),
    task({
      id: "t-asked",
      number: 2,
      project_id: "p-docs",
      project_name: "Docs",
      title: "Pick the export format",
      needs_you: true,
      ask: { reason: "question", question: "CSV or JSON?", responders: ["owner@example.com"] },
    }),
    task({
      id: "t-done",
      number: 3,
      title: "Old cleanup",
      state: "done",
      stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
    }),
    task({
      id: "t-dropped",
      number: 4,
      title: "Dropped idea",
      state: "done",
      canceled: true,
      stage: { id: "dropped", name: "Dropped", is_complete: true, outcome: "cancelled" },
    }),
  ],
};

function respond(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function renderPage() {
  fetchMock.mockImplementation(async (path, init) => {
    const url = String(path);
    if (url.startsWith("/v1/factory/tasks")) return respond(listing);
    if (init?.method === "POST") return respond({ id: "new", ticket: { id: "x" } });
    throw new Error(`unexpected ${url}`);
  });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={["/inbox"]}>
        <GlobalTasksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  fetchMock.mockReset();
});

describe("GlobalTasksPage", () => {
  it("puts Needs you on top, In progress next and folds Done with Canceled inside", async () => {
    renderPage();
    const needs = await screen.findByTestId("global-tasks-needs-you");
    expect(within(needs).getByText("Pick the export format")).toBeTruthy();
    expect(within(needs).getByText("CSV or JSON?")).toBeTruthy();
    const progress = screen.getByTestId("global-tasks-group-in-progress");
    expect(within(progress).getByText("Draft the launch post")).toBeTruthy();
    expect(within(progress).queryByText("Pick the export format")).toBeNull();
    const list = screen.getByTestId("global-tasks-list");
    expect(list.firstElementChild).toBe(needs);

    const done = screen.getByTestId("global-tasks-done");
    expect(within(done).getByText("Done this week")).toBeTruthy();
    expect(within(done).getByText("2")).toBeTruthy();
    expect(within(done).queryByText("Old cleanup")).toBeNull();
    fireEvent.click(within(done).getByRole("button", { name: /Done this week/ }));
    expect(within(done).getByText("Old cleanup")).toBeTruthy();
    expect(within(done).getByText("Canceled")).toBeTruthy();
    expect(fetchMock.mock.calls[0][0]).toBe("/v1/factory/tasks?show=mine&done_days=7");
  });

  it("answers a question in place by commenting on its ticket", async () => {
    renderPage();
    const needs = await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(within(needs).getByRole("button", { name: "Reply" }));
    await userEvent.type(within(needs).getByLabelText("Reply to Pick the export format"), "JSON");
    await userEvent.click(within(needs).getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) =>
            path === "/v1/projects/p-docs/tickets/t-asked/comments" &&
            init?.method === "POST" &&
            JSON.parse(String(init.body)).text === "JSON",
        ),
      ).toBe(true),
    );
  });

  it("files a new task on the chosen project with its target date", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Ship the docs");
    fireEvent.change(within(dialog).getByLabelText("Target date (optional)"), {
      target: { value: "2027-01-15" },
    });
    await userEvent.type(within(dialog).getByLabelText("What done looks like"), "Docs live");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([path, init]) => path === "/v1/projects/p-docs/tickets" && init?.method === "POST",
      );
      expect(call).toBeTruthy();
      expect(JSON.parse(String(call?.[1]?.body))).toEqual({
        title: "Ship the docs",
        description: "Docs live",
        labels: [{ key: "target-date", value: "2027-01-15" }],
      });
    });
  });

  it("files a task set Urgent in the modal with that priority", async () => {
    renderPage();
    await screen.findByTestId("global-tasks-needs-you");
    await userEvent.click(screen.getByTestId("global-tasks-new"));
    const dialog = await screen.findByTestId("new-task-dialog");
    await userEvent.type(within(dialog).getByLabelText("Task title"), "Checkout is down");
    await userEvent.click(within(dialog).getByLabelText("Priority"));
    await userEvent.click(await screen.findByRole("option", { name: "Urgent" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([path, init]) => path === "/v1/projects/p-docs/tickets" && init?.method === "POST",
      );
      expect(JSON.parse(String(call?.[1]?.body))).toEqual({
        title: "Checkout is down",
        description: "",
        labels: [],
        priority: "urgent",
      });
    });
  });

  it("sorts each group Urgent, High, Medium, Low, then none, marking Urgent red", async () => {
    const ranked = (["none", "low", "urgent", "medium", "high"] as const).flatMap((priority) => [
      task({ id: `work-${priority}`, title: `Work ${priority}`, priority }),
      task({
        id: `ask-${priority}`,
        title: `Ask ${priority}`,
        priority,
        needs_you: true,
        ask: { reason: "question", question: `Question ${priority}?` },
      }),
    ]);
    fetchMock.mockImplementation(async () => respond({ ...listing, data: ranked }));
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter initialEntries={["/tasks"]}>
          <GlobalTasksPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const order = ["urgent", "high", "medium", "low", "none"];
    const needs = await screen.findByTestId("global-tasks-needs-you");
    const rows = (root: HTMLElement, prefix: string) =>
      [...root.querySelectorAll<HTMLElement>(`[data-testid^="global-task-${prefix}-"]`)].map(
        (row) => row.dataset.testid?.replace(`global-task-${prefix}-`, ""),
      );
    expect(rows(needs, "ask")).toEqual(order);
    expect(rows(document.body, "work")).toEqual(order);
    const marks = screen.getAllByTestId("urgent-mark");
    expect(marks).toHaveLength(2);
    expect(within(screen.getByTestId("global-task-ask-urgent")).getByTestId("urgent-mark")).toBe(
      marks[0],
    );
    expect(within(screen.getByTestId("global-task-work-high")).queryByTestId("urgent-mark")).toBe(
      null,
    );
  });
});
