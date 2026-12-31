import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { focusNextAgentThread, resetTaskFocusForTesting } from "@/store/taskFocus";
import { MobileAgentLandingTasks } from "./MobileAgentLandingTasks";

// The panel and its waiting count read the agent's board over the network and have their own
// tests; here the sheet only needs to say whether it is open.
vi.mock("./AgentTasksPanel", () => ({
  AgentTasksPanel: () => <div data-testid="agent-tasks-panel" />,
  useAgentTasksWaitingCount: () => 1,
}));
vi.mock("./useBoardAgent", () => ({ useBoardAgent: () => ({ id: "agent-1" }) }));
// The real drawer animates in and portals over the shell; open or closed is all that matters.
vi.mock("../MobilePanelDrawer", () => ({
  MobilePanelDrawer: ({
    open,
    onClose,
    children,
  }: {
    open: boolean;
    onClose: () => void;
    children: React.ReactNode;
  }) =>
    open ? (
      <div data-testid="drawer">
        <button type="button" onClick={onClose}>
          Close
        </button>
        {children}
      </div>
    ) : null,
}));

const TASK = { projectId: "board-1", ticketId: "t-wait", number: 4, title: "Pick a color" };

afterEach(() => {
  cleanup();
  resetTaskFocusForTesting();
});

it("stays closed when no task is waiting to open", () => {
  render(<MobileAgentLandingTasks projectId="board-1" />);
  expect(screen.queryByTestId("drawer")).toBeNull();
});

it("opens on the task the agent's first thread will open on, and stays closed once closed", () => {
  focusNextAgentThread("agent-1", TASK);
  const { rerender } = render(<MobileAgentLandingTasks projectId="board-1" />);
  expect(screen.getByTestId("drawer")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  rerender(<MobileAgentLandingTasks projectId="board-1" />);
  expect(screen.queryByTestId("drawer")).toBeNull();
});

it("opens again for a different task", () => {
  focusNextAgentThread("agent-1", TASK);
  render(<MobileAgentLandingTasks projectId="board-1" />);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));

  act(() => focusNextAgentThread("agent-1", { ...TASK, ticketId: "t-other", number: 5 }));
  expect(screen.getByTestId("drawer")).toBeTruthy();
});

it("opens again when the agent is opened on the same task again", () => {
  focusNextAgentThread("agent-1", TASK);
  render(<MobileAgentLandingTasks projectId="board-1" />);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));

  act(() => focusNextAgentThread("agent-1", TASK));
  expect(screen.getByTestId("drawer")).toBeTruthy();
});
