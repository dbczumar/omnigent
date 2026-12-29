import { render, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getTicket, getTicketByNumber } from "@/lib/factoryApi";
import { useSessionTasksActions } from "@/store/sessionTasksActions";
import { getFocusedTask, resetTaskFocusForTesting } from "@/store/taskFocus";
import { useTaskLinkFocus } from "./useTaskLinkFocus";

vi.mock("@/lib/factoryApi", () => ({
  getTicketByNumber: vi.fn(),
  getTicket: vi.fn(),
}));

let search = "";

function Thread({ boardId }: { boardId: string | null }) {
  useTaskLinkFocus("conv_1", boardId);
  search = useLocation().search;
  return null;
}

function open(url: string, boardId: string | null = "board_1") {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Thread boardId={boardId} />
    </MemoryRouter>,
  );
}

describe("useTaskLinkFocus", () => {
  beforeEach(() => {
    resetTaskFocusForTesting();
    useSessionTasksActions.setState({ tasksTabToOpen: null });
    vi.mocked(getTicketByNumber).mockResolvedValue({
      id: "tick_4",
      project_id: "board_1",
      number: 4,
    });
    vi.mocked(getTicket).mockResolvedValue({ title: "Ship the 2.1 release" } as never);
  });
  afterEach(() => vi.clearAllMocks());

  it("opens the agent's thread on the task the link names, then drops it from the URL", async () => {
    open("/c/conv_1?task=T-4&keep=1");
    await waitFor(() => expect(search).toBe("?keep=1"));
    expect(getTicketByNumber).toHaveBeenCalledWith("board_1", "T-4", expect.any(AbortSignal));
    expect(getFocusedTask("conv_1")).toEqual({
      projectId: "board_1",
      ticketId: "tick_4",
      number: 4,
      title: "Ship the 2.1 release",
    });
    expect(useSessionTasksActions.getState().tasksTabToOpen).toBe("conv_1");
  });

  it("leaves the chat unfocused when the task isn't on this agent's board", async () => {
    vi.mocked(getTicketByNumber).mockRejectedValue(new Error("404"));
    open("/c/conv_1?task=T-9");
    await waitFor(() => expect(search).toBe(""));
    expect(getFocusedTask("conv_1")).toBeNull();
  });

  it("ignores a malformed task and waits for a chat that is an agent's thread", async () => {
    open("/c/conv_1?task=../x");
    await waitFor(() => expect(search).toBe(""));
    expect(getTicketByNumber).not.toHaveBeenCalled();

    open("/c/conv_1?task=T-4", null);
    expect(getTicketByNumber).not.toHaveBeenCalled();
    expect(search).toBe("?task=T-4");
  });
});
