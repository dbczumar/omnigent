import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import type * as ScheduledTasksApi from "@/lib/scheduledTasksApi";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RenderItem } from "@/lib/renderItems";
import { FileViewerContext } from "@/shell/FileViewerContext";
import { BlockRenderer } from "./BlockRenderer";
import { createdAutomation } from "./AutomationChip";
import { encodeTriggerPrompt } from "@/components/scheduled/triggerTemplates";

vi.mock("@/lib/scheduledTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof ScheduledTasksApi>()),
  // Undo's request; the chip's own state is the subject here.
  deleteScheduledTask: vi.fn(),
  // The chip reads the task as it is now.
  getScheduledTask: vi.fn(),
}));

import {
  deleteScheduledTask,
  getScheduledTask,
  ScheduledTaskApiError,
  type ScheduledTask,
} from "@/lib/scheduledTasksApi";

afterEach(() => {
  cleanup();
  vi.mocked(deleteScheduledTask).mockReset();
  vi.mocked(getScheduledTask).mockReset();
});

function withProviders(children: ReactNode) {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

const FILE_VIEWER_NOOP = {
  openFile: () => {},
  openGithubTab: () => {},
  isChangedPath: () => false,
  conversationId: undefined,
  workspaceRoot: null,
  workspaceHome: null,
};

const TASK = {
  id: "task_1",
  name: "Find work for me",
  rrule: "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0",
  timezone: "UTC",
};

function tool(n: number, name: string, output: string): RenderItem {
  return {
    kind: "tool",
    itemId: `fc_${n}`,
    execution: {
      name,
      arguments: {},
      argsSummary: "",
      callId: `c_${n}`,
      agentName: "omni",
      executedBy: "server",
      output,
    },
    output,
    state: "output-available",
    startedAt: null,
    duration: undefined,
  };
}

describe("createdAutomation", () => {
  it("reads the task from a plain or MCP-wrapped result", () => {
    const plain = createdAutomation(JSON.stringify(TASK));
    expect(plain).toMatchObject({ id: "task_1", name: "Find work for me" });
    expect(plain?.schedule).toMatch(/9:00/);
    const wrapped = createdAutomation(
      JSON.stringify([{ type: "text", text: JSON.stringify(TASK) }]),
    );
    expect(wrapped).toEqual(plain);
  });

  it("says a watched service's automation runs when new items match", () => {
    const prompt = encodeTriggerPrompt(
      {
        source: "pagerduty",
        event: "triggered",
        scope: "Checkout API",
        conditions: [],
        instructions: "Investigate the incident.",
        linkBack: true,
        worker: {
          placement: "same_host",
          agentId: null,
          model: "",
          effort: "",
          permissionMode: "",
        },
      },
      { sessionLink: "https://omnigent.example.com/c/CONVERSATION_ID" },
    );
    const watcher = { ...TASK, rrule: "FREQ=MINUTELY;INTERVAL=10", prompt };
    expect(createdAutomation(JSON.stringify({ ...watcher, session_mode: "continue" }))).toEqual({
      id: "task_1",
      name: "Find work for me",
      schedule: "Runs when new items match",
    });
    // Only a continued session polls; a plain schedule keeps its own words.
    expect(createdAutomation(JSON.stringify(watcher))?.schedule).not.toBe(
      "Runs when new items match",
    );
  });

  it("is null for a failed call", () => {
    expect(createdAutomation(null)).toBeNull();
    expect(createdAutomation("Error: not allowed")).toBeNull();
    expect(createdAutomation(JSON.stringify({ error: "nothing was scheduled" }))).toBeNull();
  });
});

describe("automation chip in a reply", () => {
  it("shows the automation, linked, even when the turn's tools fold away", () => {
    const items: RenderItem[] = [
      tool(1, "Bash", "ok"),
      tool(2, "Bash", "ok"),
      tool(3, "mcp__omnigent__sys_scheduled_task_create", JSON.stringify(TASK)),
      tool(4, "Bash", "ok"),
      { kind: "text", itemId: "m1", text: "Set up and running now.", final: true },
    ];
    render(
      withProviders(
        <FileViewerContext.Provider value={FILE_VIEWER_NOOP}>
          <BlockRenderer items={items} sessionStatus="idle" />
        </FileViewerContext.Provider>,
      ),
    );
    const chip = screen.getByTestId("automation-chip");
    expect(chip).toHaveTextContent("Automation");
    expect(chip).toHaveTextContent("Find work for me");
    expect(screen.getByRole("link", { name: "Edit" })).toHaveAttribute(
      "href",
      "/automations/task_1",
    );
  });

  it("stays outside the Worked fold in an Omni Agent chat", () => {
    const items: RenderItem[] = [
      { kind: "text", itemId: "m0", text: "On it.", final: true },
      tool(1, "Bash", "ok"),
      tool(2, "mcp__omnigent__sys_scheduled_task_create", JSON.stringify(TASK)),
      { kind: "text", itemId: "m1", text: "Done! It runs weekdays at 9 AM.", final: true },
    ];
    render(
      withProviders(
        <FileViewerContext.Provider value={FILE_VIEWER_NOOP}>
          <BlockRenderer
            items={items}
            sessionStatus="idle"
            turnLifecycle="completed"
            workedForS={5}
            conversationOnly
          />
        </FileViewerContext.Provider>,
      ),
    );
    const fold = screen.getByTestId("turn-worked-fold");
    expect(screen.getByRole("button", { name: "Worked for 5s" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    const chip = screen.getByTestId("automation-chip");
    expect(fold.contains(chip)).toBe(false);
    expect(chip).toHaveTextContent("Find work for me");
    expect(screen.getByRole("link", { name: "Edit" })).toHaveAttribute(
      "href",
      "/automations/task_1",
    );
  });

  it("keeps the work on both sides of it in one Worked fold in an Omni Agent chat", () => {
    const items: RenderItem[] = [
      tool(1, "Bash", "ok"),
      tool(2, "sys_scheduled_task_create", JSON.stringify(TASK)),
      tool(3, "Read", "ok"),
      { kind: "text", itemId: "m1", text: "Set up and running now.", final: true },
    ];
    render(
      withProviders(
        <FileViewerContext.Provider value={FILE_VIEWER_NOOP}>
          <BlockRenderer
            items={items}
            sessionStatus="idle"
            turnLifecycle="completed"
            workedForS={5}
            conversationOnly
          />
        </FileViewerContext.Provider>,
      ),
    );
    const fold = screen.getByTestId("turn-worked-fold");
    expect(within(fold).getByRole("button", { name: "Worked for 5s" })).toBeVisible();
    expect(fold.contains(screen.getByTestId("automation-chip"))).toBe(false);
    expect(screen.getByText("Set up and running now.")).toBeVisible();
  });

  it("leaves a failed create as an ordinary tool row", () => {
    render(
      <MemoryRouter>
        <BlockRenderer
          items={[tool(1, "sys_scheduled_task_create", JSON.stringify({ error: "no" }))]}
          sessionStatus="idle"
        />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("automation-chip")).toBeNull();
  });
});

describe("automation chip undo", () => {
  const chipItem = [tool(1, "sys_scheduled_task_create", JSON.stringify(TASK))];
  const UNDO = "Undo automation Find work for me";

  it("deletes the automation it made and says so", async () => {
    vi.mocked(deleteScheduledTask).mockResolvedValue(undefined);
    render(withProviders(<BlockRenderer items={chipItem} sessionStatus="idle" />));
    fireEvent.click(screen.getByRole("button", { name: UNDO }));
    expect(await screen.findByText("Removed")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Removed");
    expect(deleteScheduledTask).toHaveBeenCalledWith("task_1");
    expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
  });

  it("never confirms a removal the server didn't make", async () => {
    // A 404 is also how the server answers for someone else's automation.
    vi.mocked(deleteScheduledTask).mockRejectedValue(
      new ScheduledTaskApiError("not found", 404, null),
    );
    render(withProviders(<BlockRenderer items={chipItem} sessionStatus="idle" />));
    fireEvent.click(screen.getByRole("button", { name: UNDO }));
    expect(await screen.findByText("Not found, or not yours to remove")).toBeInTheDocument();
    expect(screen.getByRole("status")).not.toHaveTextContent("Removed");
  });

  it("makes Edit and Undo full-size phone tap targets, apart", () => {
    render(withProviders(<BlockRenderer items={chipItem} sessionStatus="idle" />));
    const edit = screen.getByRole("link", { name: "Edit" });
    const undo = screen.getByRole("button", { name: UNDO });
    expect(edit).toHaveClass("mobile-touch-target");
    expect(undo).toHaveClass("mobile-touch-target");
    expect(edit.parentElement).toBe(undo.parentElement);
    expect(edit.parentElement).toHaveClass("gap-2");
  });

  it("keeps Undo and Edit when the delete fails", async () => {
    vi.mocked(deleteScheduledTask).mockRejectedValue(new ScheduledTaskApiError("no", 500, null));
    render(withProviders(<BlockRenderer items={chipItem} sessionStatus="idle" />));
    fireEvent.click(screen.getByRole("button", { name: UNDO }));
    expect(await screen.findByText("Couldn't undo")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: UNDO })).toBeEnabled();
    expect(screen.getByRole("link", { name: "Edit" })).toBeInTheDocument();
  });
});

describe("automation chip live state", () => {
  const CHIP = [tool(1, "sys_scheduled_task_create", JSON.stringify(TASK))];
  const UPDATED_RRULE = "FREQ=DAILY;BYHOUR=10;BYMINUTE=0";

  /** The task as `getScheduledTask` returns it, camelCase. */
  function liveTask(rrule: string): ScheduledTask {
    return {
      id: "task_1",
      name: "Find work for me",
      rrule,
      timezone: "UTC",
      prompt: "Find work",
      sessionMode: "new",
    } as unknown as ScheduledTask;
  }

  function renderChip() {
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <BlockRenderer items={CHIP} sessionStatus="idle" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("shows the schedule the task has now after a reload, not the one it was created with", async () => {
    vi.mocked(getScheduledTask).mockResolvedValue(liveTask(UPDATED_RRULE));
    renderChip();
    expect(await screen.findByText(/10:00 AM/)).toBeInTheDocument();
    expect(screen.getByTestId("automation-chip")).not.toHaveTextContent("9:00 AM");
    expect(screen.getByRole("link", { name: "Edit" })).toBeInTheDocument();
  });

  it("picks up an update the agent makes while the chat is open", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(getScheduledTask).mockResolvedValueOnce(
        liveTask("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"),
      );
      vi.mocked(getScheduledTask).mockResolvedValue(liveTask(UPDATED_RRULE));
      renderChip();
      expect(await screen.findByText(/9:00 AM/)).toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20_000);
      });
      await waitFor(() =>
        expect(screen.getByTestId("automation-chip")).toHaveTextContent("10:00 AM"),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("reads Deleted with no Edit or Undo when the task is gone on reload", async () => {
    vi.mocked(getScheduledTask).mockRejectedValue(new ScheduledTaskApiError("gone", 404, null));
    renderChip();
    expect(await screen.findByText("Deleted")).toBeInTheDocument();
    expect(screen.getByTestId("automation-chip")).not.toHaveTextContent("9:00 AM");
    expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
  });

  it("reads Deleted live when the task disappears while the chat is open", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(getScheduledTask).mockResolvedValueOnce(liveTask("FREQ=DAILY;BYHOUR=9;BYMINUTE=0"));
      vi.mocked(getScheduledTask).mockRejectedValue(new ScheduledTaskApiError("gone", 404, null));
      renderChip();
      expect(await screen.findByText(/9:00 AM/)).toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20_000);
      });
      await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Deleted"));
      expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
      expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
