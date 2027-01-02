import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { NewTaskDialog } from "./NewTaskDialog";

const listOmniAgentsMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  listOmniAgents: listOmniAgentsMock,
  activateOmniAgent: vi.fn(),
}));

vi.mock("@/hooks/useConversations", () => ({
  useProjects: () => ({ data: [] }),
}));

describe("NewTaskDialog", () => {
  beforeEach(() => {
    listOmniAgentsMock.mockReset();
    listOmniAgentsMock.mockResolvedValue([
      {
        object: "omni_agent",
        id: "agent-omni",
        project_id: "agent-omni",
        name: "Omni",
        description: "Chief of staff",
        instructions: "",
        builtin: "omni",
        owner: "user-1",
        icon: "starfish",
        worker_harness: null,
        created_at: 1000,
        updated_at: 1000,
      },
      {
        object: "omni_agent",
        id: "agent-worker",
        project_id: "agent-worker",
        name: "Release QA",
        description: "Checks builds",
        instructions: "",
        builtin: null,
        owner: "user-1",
        icon: "cat",
        worker_harness: null,
        created_at: 2000,
        updated_at: 2000,
      },
    ]);
  });

  afterEach(() => {
    cleanup();
  });

  it("keeps the dialog open and retains the selected agent when choosing from Assign to", async () => {
    const onOpenChange = vi.fn();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={queryClient}>
        <NewTaskDialog
          open={true}
          onOpenChange={onOpenChange}
          projects={[]}
          agents={[
            {
              id: "agent-omni",
              name: "Omni",
              description: "Chief of staff",
              can_file: true,
              builtin: "omni",
              icon: "starfish",
            },
            {
              id: "agent-worker",
              name: "Release QA",
              description: "Checks builds",
              can_file: true,
              builtin: null,
              icon: "cat",
            },
          ]}
        />
      </QueryClientProvider>,
    );

    const dialog = await screen.findByTestId("new-task-dialog");
    const assignTrigger = screen.getByTestId("new-task-assign");
    fireEvent.click(assignTrigger);

    const options = await screen.findByTestId("new-task-assign-options");
    // The Assign to popover must render inside the dialog subtree so Radix Dialog
    // never dismisses New task on pointerdown/click inside the options list.
    expect(dialog.contains(options)).toBe(true);

    const workerOption = screen.getByText("Release QA");
    fireEvent.pointerDown(workerOption);
    fireEvent.click(workerOption);

    await waitFor(() => {
      expect(screen.getByTestId("new-task-assign")).toHaveTextContent("Release QA");
    });
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
    expect(screen.getByTestId("new-task-dialog")).toBeInTheDocument();
  });
});
