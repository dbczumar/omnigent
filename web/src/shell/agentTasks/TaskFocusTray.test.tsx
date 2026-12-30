import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import {
  focusNextAgentThread,
  peekNextAgentThreadFocus,
  resetTaskFocusForTesting,
} from "@/store/taskFocus";
import { PendingAgentTaskTray } from "./TaskFocusTray";

const TASK = { projectId: "p-agent", ticketId: "t-7", number: 7, title: "Ship the export" };

afterEach(() => {
  resetTaskFocusForTesting();
});

describe("PendingAgentTaskTray", () => {
  it("shows the task the agent's first thread will be about, and × drops it", () => {
    act(() => focusNextAgentThread("p-agent", TASK));
    render(<PendingAgentTaskTray agentId="p-agent" />);
    // The label names the task by its title, never its board number.
    expect(screen.getByTestId("composer-task-tray")).toHaveTextContent("Chatting about");
    expect(screen.getByTestId("composer-task-tray")).toHaveTextContent("Ship the export");
    expect(screen.getByTestId("composer-task-tray")).not.toHaveTextContent(/T-7/);
    // No thread yet, so there is no detail to open from the tray.
    expect(screen.queryByTestId("composer-task-tray-open")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Stop chatting about this task" }));
    expect(screen.queryByTestId("composer-task-tray")).toBeNull();
    expect(peekNextAgentThreadFocus("p-agent")).toBeNull();
  });

  it("shows nothing for an agent with no pending task", () => {
    render(<PendingAgentTaskTray agentId="p-agent" />);
    expect(screen.queryByTestId("composer-task-tray")).toBeNull();
  });
});
