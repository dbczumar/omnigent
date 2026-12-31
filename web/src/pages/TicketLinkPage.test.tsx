import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import { getTicketByNumber } from "@/lib/factoryApi";
import { getProject } from "@/lib/projectsApi";
import { TicketLinkPage } from "./TicketLinkPage";

vi.mock("@/lib/factoryApi", () => ({ getTicketByNumber: vi.fn() }));
vi.mock("@/lib/projectsApi", () => ({ getProject: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function open(path: string) {
  const queryClient = new QueryClient();
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/projects/:projectId/:ticketRef" element={<TicketLinkPage />} />
          <Route path="/inbox" element={<div data-testid="tasks-page" />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("TicketLinkPage", () => {
  it.each([
    ["a board that doesn't exist", new ApiError("Not found", 404, "not_found")],
    ["a board this person can't read", new ApiError("Forbidden", 403, null)],
  ])("says the task wasn't found on %s, with a way back to Tasks", async (_case, error) => {
    vi.mocked(getTicketByNumber).mockRejectedValue(error);
    open("/projects/proj_gone/T-5");

    expect(await screen.findByRole("heading", { name: "Task not found" })).toBeInTheDocument();
    expect(screen.getByText("There's no task at this link.")).toBeInTheDocument();
    expect(screen.queryByText(/doesn't match any route/)).toBeNull();
    expect(screen.queryByText(/proj_gone/)).toBeNull();
    expect(document.title).toBe("Task not found");
    expect(getTicketByNumber).toHaveBeenCalledTimes(1);
    expect(getProject).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("link", { name: "Back to Tasks" }));
    expect(await screen.findByTestId("tasks-page")).toBeInTheDocument();
  });

  it("says a malformed task number wasn't found without asking the server", async () => {
    open("/projects/proj_1/T-abc");
    expect(await screen.findByRole("heading", { name: "Task not found" })).toBeInTheDocument();
    expect(getTicketByNumber).not.toHaveBeenCalled();
  });
});
