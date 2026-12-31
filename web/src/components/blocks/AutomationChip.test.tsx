import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import type * as ScheduledTasksApi from "@/lib/scheduledTasksApi";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RenderItem } from "@/lib/renderItems";
import { FileViewerContext } from "@/shell/FileViewerContext";
import { BlockRenderer } from "./BlockRenderer";
import { checkInAutomation, checkInWords, createdAutomation } from "./AutomationChip";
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

  it("keeps each turn's own chip: the create keeps its schedule and the update shows its own", async () => {
    // The automation as it is now, after the update.
    vi.mocked(getScheduledTask).mockResolvedValue(liveTask(UPDATED_RRULE));
    const updated = { ...TASK, name: "Weekday Slack watch: what needs me", rrule: UPDATED_RRULE };
    render(
      withProviders(
        <BlockRenderer
          items={[
            ...CHIP,
            { kind: "text", itemId: "m1", text: "Set up.", final: true },
            tool(2, "mcp__omnigent__sys_scheduled_task_update", JSON.stringify(updated)),
            { kind: "text", itemId: "m2", text: "Changed.", final: true },
          ]}
          sessionStatus="idle"
        />,
      ),
    );
    await waitFor(() => expect(getScheduledTask).toHaveBeenCalled());
    const [created, changed] = screen.getAllByTestId("automation-chip");
    expect(created).toHaveTextContent("Automation");
    expect(created).toHaveTextContent(/Find work for me\s*· Weekdays at 9:00 AM/);
    expect(created).not.toHaveTextContent("10:00 AM");
    expect(changed).toHaveTextContent("Updated");
    // The whole name shows; it wraps rather than being cut to a stub.
    expect(changed).toHaveTextContent(
      /Weekday Slack watch: what needs me\s*· Every day at 10:00 AM/,
    );
    expect(changed.querySelector(".truncate, [class*='sm:truncate']")).toBeNull();
    // Undoing a change isn't deleting the automation, so only the create offers Undo.
    expect(screen.getAllByRole("button", { name: /Undo automation/ })).toHaveLength(1);
    expect(screen.getAllByRole("link", { name: "Edit" })).toHaveLength(2);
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

const CHECK_IN_RECEIPT = JSON.stringify({
  id: "ticket_1",
  reply: "I'll check in every 15 minutes with what's new.",
  check_in: {
    id: "chk_1",
    name: 'Check in on "Export ramp"',
    rrule: "FREQ=MINUTELY;INTERVAL=15",
    timezone: "UTC",
    owner_user_id: "alice",
    session_mode: "continue",
  },
});

describe("check-in chip", () => {
  it("reads a hand-off's check-in as its interval and schedule id", () => {
    const expected = {
      id: "chk_1",
      name: 'Check in on "Export ramp"',
      schedule: "every 15 min",
      ownerUserId: "alice",
    };
    expect(checkInAutomation(CHECK_IN_RECEIPT)).toEqual(expected);
    const wrapped = JSON.stringify([{ type: "text", text: CHECK_IN_RECEIPT }]);
    expect(checkInAutomation(wrapped)).toEqual(expected);
  });

  it("is null for a hand-off that made no check-in", () => {
    expect(checkInAutomation(JSON.stringify({ id: "ticket_1", reply: "Added." }))).toBeNull();
    expect(checkInAutomation(null)).toBeNull();
  });

  it("words the interval as the chat says it", () => {
    expect(checkInWords("FREQ=MINUTELY;INTERVAL=15")).toBe("every 15 min");
    expect(checkInWords("FREQ=HOURLY;INTERVAL=1")).toBe("every hour");
    expect(checkInWords("FREQ=HOURLY;INTERVAL=2")).toBe("every 2 hours");
  });

  it("shows Checking in with its interval, Edit and Stop, under the MCP-prefixed name too", () => {
    render(
      withProviders(
        <BlockRenderer
          items={[tool(1, "mcp__omnigent__omni_task_record", CHECK_IN_RECEIPT)]}
          sessionStatus="idle"
        />,
      ),
    );
    const chip = screen.getByTestId("automation-chip");
    expect(chip).toHaveTextContent("Checking in");
    expect(chip).toHaveTextContent("every 15 min");
    expect(chip).not.toHaveTextContent("Check in on");
    expect(screen.getByRole("link", { name: "Edit" })).toHaveAttribute(
      "href",
      "/automations/chk_1",
    );
    expect(screen.getByRole("button", { name: "Stop checking in" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
  });

  it("shows the chip for an omni agent's hand-off through the factory's MCP server", () => {
    const blocks = JSON.stringify([{ type: "text", text: CHECK_IN_RECEIPT }]);
    render(
      withProviders(
        <BlockRenderer
          items={[tool(1, "mcp__omnigent___omnigent_factory__omni_task_record", blocks)]}
          sessionStatus="idle"
        />,
      ),
    );
    expect(screen.getByTestId("automation-chip")).toHaveTextContent("Checking in");
  });

  it("Stop deletes the check-in and says it stopped", async () => {
    vi.mocked(deleteScheduledTask).mockResolvedValue(undefined);
    render(
      withProviders(
        <BlockRenderer
          items={[tool(1, "omni_task_record", CHECK_IN_RECEIPT)]}
          sessionStatus="idle"
        />,
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "Stop checking in" }));
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    expect(deleteScheduledTask).toHaveBeenCalledWith("chk_1");
  });

  it("shows no chip for a hand-off without a check-in", () => {
    render(
      withProviders(
        <BlockRenderer
          items={[tool(1, "omni_task_record", JSON.stringify({ id: "ticket_1", reply: "Added." }))]}
          sessionStatus="idle"
        />,
      ),
    );
    expect(screen.queryByTestId("automation-chip")).toBeNull();
  });
});
