import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import type { RenderItem } from "@/lib/renderItems";
import { FileViewerContext } from "@/shell/FileViewerContext";
import { BlockRenderer } from "./BlockRenderer";
import { createdAutomation } from "./AutomationChip";
import { encodeTriggerPrompt } from "@/components/scheduled/triggerTemplates";

afterEach(cleanup);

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
      <MemoryRouter>
        <FileViewerContext.Provider value={FILE_VIEWER_NOOP}>
          <BlockRenderer items={items} sessionStatus="idle" />
        </FileViewerContext.Provider>
      </MemoryRouter>,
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
      <MemoryRouter>
        <FileViewerContext.Provider value={FILE_VIEWER_NOOP}>
          <BlockRenderer
            items={items}
            sessionStatus="idle"
            turnLifecycle="completed"
            workedForS={5}
            conversationOnly
          />
        </FileViewerContext.Provider>
      </MemoryRouter>,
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
      <MemoryRouter>
        <FileViewerContext.Provider value={FILE_VIEWER_NOOP}>
          <BlockRenderer
            items={items}
            sessionStatus="idle"
            turnLifecycle="completed"
            workedForS={5}
            conversationOnly
          />
        </FileViewerContext.Provider>
      </MemoryRouter>,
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
