// The automation chip an agent's reply shows: the schedule in words, undo, and a read that says
// whether the automation still exists.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as ScheduledTasksApi from "@/lib/scheduledTasksApi";
import { AutomationChip, createdAutomation, scheduleWords } from "./AutomationChip";

vi.mock("@/lib/scheduledTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof ScheduledTasksApi>()),
  deleteScheduledTask: vi.fn(),
  getScheduledTask: vi.fn(),
}));

const TASK = {
  id: "task_1",
  name: "Find work for me",
  rrule: "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0",
  timezone: "UTC",
};

function renderChip(props: Partial<Parameters<typeof AutomationChip>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AutomationChip
          automation={{ id: TASK.id, name: TASK.name, schedule: "Weekdays at 9:00 AM" }}
          {...props}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(ScheduledTasksApi.getScheduledTask).mockResolvedValue(TASK as never);
});

afterEach(() => {
  cleanup();
  vi.mocked(ScheduledTasksApi.deleteScheduledTask).mockReset();
  vi.mocked(ScheduledTasksApi.getScheduledTask).mockReset();
});

describe("createdAutomation", () => {
  it("reads the task from a plain or MCP-wrapped result, in words", () => {
    const plain = createdAutomation(JSON.stringify(TASK));
    expect(plain).toMatchObject({ id: "task_1", name: "Find work for me" });
    expect(plain?.schedule).not.toMatch(/FREQ=/);

    const wrapped = createdAutomation(
      JSON.stringify([{ type: "text", text: JSON.stringify(TASK) }]),
    );
    expect(wrapped?.id).toBe("task_1");
  });

  it("returns null for a failed create", () => {
    expect(createdAutomation(null)).toBeNull();
    expect(createdAutomation(JSON.stringify({ error: "nope" }))).toBeNull();
  });

  it("never falls back to a raw recurrence rule in the schedule", () => {
    const created = createdAutomation(JSON.stringify({ ...TASK, rrule: "FREQ=HOURLY;BYMINUTE=7" }));
    expect(created?.schedule).not.toMatch(/FREQ=/);
  });
});

describe("scheduleWords", () => {
  it("says Scheduled for a rule it cannot phrase, rather than the raw rule", () => {
    expect(scheduleWords({ rrule: "FREQ=MINUTELY;BYHOUR=9", timezone: "UTC" })).toBe("Scheduled");
    expect(scheduleWords({ rrule: TASK.rrule, timezone: "UTC" })).not.toBe("Scheduled");
  });
});

describe("AutomationChip", () => {
  it("shows the name and schedule, and an Undo that is a full phone tap target", () => {
    renderChip();
    expect(screen.getByTestId("automation-chip").textContent).toContain("Find work for me");
    expect(
      screen.getByRole("button", { name: "Undo automation Find work for me" }).className,
    ).toContain("min-h-[44px]");
  });

  it("offers Edit only when given a destination", () => {
    const { unmount } = renderChip();
    expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
    unmount();
    renderChip({ editHref: "/automations/task_1" });
    expect(screen.getByRole("link", { name: "Edit" }).getAttribute("href")).toBe(
      "/automations/task_1",
    );
  });

  it("undoes the automation and says so", async () => {
    vi.mocked(ScheduledTasksApi.deleteScheduledTask).mockResolvedValue(undefined as never);
    renderChip();
    fireEvent.click(screen.getByRole("button", { name: "Undo automation Find work for me" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Removed"));
    expect(ScheduledTasksApi.deleteScheduledTask).toHaveBeenCalledWith("task_1");
  });

  it("reads a deleted automation as deleted once the live read 404s", async () => {
    vi.mocked(ScheduledTasksApi.getScheduledTask).mockRejectedValue(
      new ScheduledTasksApi.ScheduledTaskApiError("gone", 404, null),
    );
    renderChip();
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Deleted"));
  });

  it("says it is not the viewer's when the owner is someone else", async () => {
    vi.mocked(ScheduledTasksApi.getScheduledTask).mockRejectedValue(
      new ScheduledTasksApi.ScheduledTaskApiError("gone", 404, null),
    );
    renderChip({
      automation: { id: "task_1", name: "Find work", schedule: "", ownerUserId: "someone-else" },
      viewerId: "me",
    });
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toBe("Not found, or not yours"),
    );
  });
});
