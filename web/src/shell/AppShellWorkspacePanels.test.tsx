import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  openTask,
  resetTaskFocusForTesting,
  showTaskDetail,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { AppShellWorkspacePanels } from "./AppShellWorkspacePanels";

// The sheets' contents fetch their own data; these tests check only which one a sheet shows.
vi.mock("./agentTasks/AgentTasksPanel", () => ({
  AgentTasksPanel: ({ projectId }: { projectId: string }) => (
    <div data-testid="agent-tasks-panel">{projectId}</div>
  ),
}));
vi.mock("./TasksPanel", () => ({
  TasksPanel: () => <div data-testid="session-tasks-panel" />,
}));

type Props = ComponentProps<typeof AppShellWorkspacePanels>;

function renderPanels(overrides: Partial<Props>) {
  const props: Props = {
    conversationId: "conv_agent",
    terminalFirst: false,
    panelOpen: false,
    panelInitialKey: null,
    setPanelInitialKey: () => {},
    permissionLevel: null,
    executionLogsOpen: false,
    executionLogsKey: null,
    setExecutionLogsKey: () => {},
    showFilesPanel: false,
    filesPanelOpen: false,
    setFilesPanelOpen: () => {},
    openFileViewer: () => {},
    filesDrawerFlatView: false,
    filesPanelShowHidden: false,
    setFilesPanelShowHidden: () => {},
    filesPanelSort: "path" as Props["filesPanelSort"],
    handleFilesSortChange: () => {},
    rootSessionId: null,
    subagentsPanelOpen: false,
    setSubagentsPanelOpen: () => {},
    shellsPanelOpen: false,
    setShellsPanelOpen: () => {},
    openTerminalsPanel: () => {},
    githubPanelOpen: false,
    setGithubPanelOpen: () => {},
    tasksPanelOpen: true,
    setTasksPanelOpen: () => {},
    mobileViewport: true,
    railTabsAvailable: { "content-search": false, tasks: true },
    contentSearchPanelOpen: false,
    setContentSearchPanelOpen: () => {},
    openContentSearchResult: () => {},
    setMobileFileTarget: () => {},
    ...overrides,
  };
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (next: Props) => (
    <QueryClientProvider client={queryClient}>
      <AppShellWorkspacePanels {...next} />
    </QueryClientProvider>
  );
  const view = render(tree(props));
  return {
    ...view,
    update: (changes: Partial<Props>) => view.rerender(tree({ ...props, ...changes })),
  };
}

function DetailShown({ conversationId }: { conversationId: string }) {
  const shown = useTaskDetailShown(conversationId);
  return <output aria-label="Detail shown">{shown ? "yes" : "no"}</output>;
}

afterEach(() => {
  cleanup();
  resetTaskFocusForTesting();
});

describe("AppShellWorkspacePanels — phone Tasks sheet", () => {
  it("shows the agent's board as a full-screen Tasks sheet that closes back to the chat", () => {
    const setTasksPanelOpen = vi.fn();
    renderPanels({ agentBoardId: "proj_agent", setTasksPanelOpen });
    const sheet = screen.getByTestId("tasks-panel-drawer");
    expect(within(sheet).getByText("Tasks")).toBeInTheDocument();
    expect(within(sheet).getByTestId("agent-tasks-panel")).toHaveTextContent("proj_agent");
    expect(within(sheet).queryByTestId("session-tasks-panel")).toBeNull();
    fireEvent.click(within(sheet).getByRole("button", { name: "Close" }));
    expect(setTasksPanelOpen).toHaveBeenCalledWith(false);
  });

  it("closes the task detail however the sheet closes, as when a link inside it opens a file", () => {
    openTask("conv_agent", {
      projectId: "proj_agent",
      ticketId: "t-1",
      number: 1,
      title: "A task",
    });
    showTaskDetail("conv_agent");
    const view = renderPanels({ agentBoardId: "proj_agent" });
    render(<DetailShown conversationId="conv_agent" />);
    view.update({ agentBoardId: "proj_agent", tasksPanelOpen: false });
    expect(screen.getByLabelText("Detail shown")).toHaveTextContent("no");
  });

  it("leaves a detail alone when no sheet showed it", () => {
    openTask("conv_agent", {
      projectId: "proj_agent",
      ticketId: "t-1",
      number: 1,
      title: "A task",
    });
    showTaskDetail("conv_agent");
    const view = renderPanels({ agentBoardId: "proj_agent", tasksPanelOpen: false });
    render(<DetailShown conversationId="conv_agent" />);
    view.update({ agentBoardId: "proj_agent", tasksPanelOpen: false, mobileViewport: false });
    expect(screen.getByLabelText("Detail shown")).toHaveTextContent("yes");
  });

  it("shows an agent chat's own plan in the sheet when its Plan is opened", () => {
    renderPanels({ agentBoardId: "proj_agent", tasksSheetShowsPlan: true });
    const sheet = screen.getByTestId("tasks-panel-drawer");
    expect(within(sheet).getByText("Plan")).toBeInTheDocument();
    expect(within(sheet).getByTestId("session-tasks-panel")).toBeInTheDocument();
    expect(within(sheet).queryByTestId("agent-tasks-panel")).toBeNull();
  });

  it("keeps the session's Plan sheet outside agent chats", () => {
    renderPanels({ agentBoardId: null });
    const sheet = screen.getByTestId("tasks-panel-drawer");
    expect(within(sheet).getByText("Plan")).toBeInTheDocument();
    expect(within(sheet).getByTestId("session-tasks-panel")).toBeInTheDocument();
    expect(within(sheet).queryByTestId("agent-tasks-panel")).toBeNull();
  });
});
