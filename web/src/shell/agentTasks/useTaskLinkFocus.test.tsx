import { act, render, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getTicket, getTicketByNumber } from "@/lib/factoryApi";
import { useSessionTasksActions } from "@/store/sessionTasksActions";
import { getFocusedTask, resetTaskFocusForTesting } from "@/store/taskFocus";
import { ApiError } from "@/lib/apiError";
import {
  resetMissingTaskLinksForTesting,
  useMissingTaskLink,
  useTaskLinkFocus,
} from "./useTaskLinkFocus";

vi.mock("@/lib/factoryApi", () => ({
  getTicketByNumber: vi.fn(),
  getTicket: vi.fn(),
}));

let search = "";
let missing: string | null = null;

function Thread({ boardId }: { boardId: string | null }) {
  useTaskLinkFocus("conv_1", boardId);
  missing = useMissingTaskLink("conv_1");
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
    resetMissingTaskLinksForTesting();
    missing = null;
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

  it("reports a task the board doesn't have, keeping the link, instead of opening the chat", async () => {
    vi.mocked(getTicketByNumber).mockRejectedValue(new ApiError("Not found", 404, "not_found"));
    open("/c/conv_1?task=T-99999");
    await waitFor(() => expect(missing).toBe("T-99999"));
    expect(search).toBe("?task=T-99999");
    expect(getFocusedTask("conv_1")).toBeNull();
    expect(getTicketByNumber).toHaveBeenCalledTimes(1);
  });

  it("forgets a missing task once a later link to it opens", async () => {
    vi.mocked(getTicketByNumber).mockRejectedValueOnce(new ApiError("Not found", 404, "not_found"));
    const first = open("/c/conv_1?task=T-4");
    await waitFor(() => expect(missing).toBe("T-4"));
    first.unmount();

    open("/c/conv_1?task=T-4");
    await waitFor(() => expect(search).toBe(""));
    expect(getFocusedTask("conv_1")?.ticketId).toBe("tick_4");
    open("/c/conv_1?task=T-4", null);
    expect(missing).toBeNull();
  });

  it("opens the chat unfocused when the task can't be read right now", async () => {
    vi.mocked(getTicketByNumber).mockRejectedValue(new ApiError("restarting", 503, null));
    open("/c/conv_1?task=T-4");
    await waitFor(() => expect(search).toBe(""));
    await act(async () => {});
    expect(missing).toBeNull();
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
