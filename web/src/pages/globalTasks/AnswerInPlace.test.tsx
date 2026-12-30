import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { answerTaskPrompt, type GlobalTask, type TaskApproval } from "@/lib/globalTasksApi";

import { AnswerInPlace } from "./AnswerInPlace";

vi.mock("@/lib/globalTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/globalTasksApi")>()),
  answerTaskPrompt: vi.fn(),
}));

const ME = "me@example.com";

// A worker the person can't open: its prompt is answered through the agent's API.
const APPROVAL: TaskApproval = {
  session_id: "conv_worker",
  action: "approve git push",
  tool_name: null,
  elicitation_id: "elicit_1",
  project_id: "p-agent",
  ticket_id: "t-1",
  through_agent: true,
  yes_no: true,
  native_delivery_attempt: null,
  native_delivery_action: null,
  remember: "Any Bash call",
  remember_kind: "Bash",
  remember_fingerprint: null,
};

function taskWith(approval: TaskApproval | null): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-agent",
    project_name: "Omni",
    title: "Fix the flaky test",
    latest_update: "",
    stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: ME,
    owner_id: null,
    agent: "Omni",
    agent_id: "p-agent",
    target_date: null,
    created_at: 0,
    updated_at: 0,
    ask: null,
    needs_you: true,
    needs_human: null,
    mine: true,
    stuck: false,
    waiting_on: null,
    waiting_on_all: [],
    approval,
  } as GlobalTask;
}

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>
  );
}

function setViewport(width: number) {
  Object.defineProperty(window, "innerWidth", { configurable: true, value: width });
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes("max-width") ? width < 768 : false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
}

beforeEach(() => {
  vi.mocked(answerTaskPrompt).mockResolvedValue({ queued: false });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

it("offers Don't ask again for the prompt's scope only when the prompt offers remembering", () => {
  const { unmount } = render(wrap(<AnswerInPlace task={taskWith(APPROVAL)} />));
  expect(screen.getByRole("button", { name: "Don't ask again for Bash" })).toBeInTheDocument();
  unmount();

  render(wrap(<AnswerInPlace task={taskWith({ ...APPROVAL, remember_kind: null })} />));
  expect(screen.queryByRole("button", { name: /Don't ask again/ })).toBeNull();
  expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Deny" })).toBeInTheDocument();
});

it("sends the remember answer when Don't ask again is clicked", async () => {
  render(wrap(<AnswerInPlace task={taskWith(APPROVAL)} />));
  fireEvent.click(screen.getByRole("button", { name: "Don't ask again for Bash" }));
  await waitFor(() =>
    expect(answerTaskPrompt).toHaveBeenCalledWith(APPROVAL, "accept", { remember: true }),
  );
});

it("keeps plain Approve and Deny sending no remember answer", async () => {
  render(wrap(<AnswerInPlace task={taskWith(APPROVAL)} />));
  fireEvent.click(screen.getByRole("button", { name: "Deny" }));
  await waitFor(() =>
    expect(answerTaskPrompt).toHaveBeenCalledWith(APPROVAL, "decline", {
      remember: false,
    }),
  );
});

it("lays the three answers out on a phone as 44px tap targets that wrap instead of overlapping", () => {
  setViewport(390);
  render(wrap(<AnswerInPlace task={taskWith(APPROVAL)} />));
  const row = screen.getByTestId("answer-t-1");
  expect(row).toHaveClass("flex", "flex-wrap");
  for (const name of ["Approve", "Deny", "Don't ask again for Bash"]) {
    expect(screen.getByRole("button", { name })).toHaveClass("mobile-touch-target");
  }
});
