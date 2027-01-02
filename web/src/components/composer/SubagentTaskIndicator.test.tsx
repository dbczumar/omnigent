import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OmniChatViewContext } from "@/components/omniAgents/omniChatViewContext";
import type { ChildSessionInfo } from "@/hooks/useChildSessions";
import {
  CLAUDE_NATIVE_DESCRIPTION_LABEL_KEY,
  CLAUDE_NATIVE_SUBAGENT_WRAPPER,
  CODEX_NATIVE_NICKNAME_LABEL_KEY,
  CODEX_NATIVE_SUBAGENT_WRAPPER,
  WRAPPER_LABEL_KEY,
} from "@/lib/nativeCodingAgents";
import { writeOpenSubagentsInPanel } from "@/lib/subagentPanelPreferences";
import { SubagentPanelOpenerContext } from "@/shell/subagentPanelOpener";
import { SubagentTaskIndicator, subagentLabel } from "./SubagentTaskIndicator";

const OMNI_STRICT_ALLOWLIST = {
  isOmniAgentChat: true,
  showInternals: false,
  setShowInternals: () => {},
};

const useChildSessionsMock = vi.fn();
vi.mock("@/hooks/useChildSessions", () => ({
  childSessionsQueryKey: (conversationId: string | null) => [
    "conversation",
    conversationId,
    "child_sessions",
  ],
  useChildSessions: (conversationId: string | null) => useChildSessionsMock(conversationId),
}));

const retrySessionMock = vi.fn();
vi.mock("@/lib/sessionsApi", () => ({
  retrySession: (sessionId: string) => retrySessionMock(sessionId),
}));

function child(overrides: Partial<ChildSessionInfo>): ChildSessionInfo {
  return {
    id: overrides.id ?? "child-1",
    title: overrides.title ?? null,
    task_summary: overrides.task_summary ?? null,
    tool: overrides.tool ?? null,
    session_name: overrides.session_name ?? null,
    labels: overrides.labels ?? {},
    created_at: overrides.created_at ?? null,
    updated_at: overrides.updated_at ?? null,
    current_task_status: overrides.current_task_status ?? null,
    last_task_error: overrides.last_task_error ?? null,
    busy: overrides.busy ?? false,
    last_message_preview: overrides.last_message_preview ?? null,
    pending_elicitations_count: overrides.pending_elicitations_count ?? 0,
    routed_model: overrides.routed_model ?? null,
  };
}

function setChildren(children: ChildSessionInfo[]) {
  useChildSessionsMock.mockReturnValue({ children, isLoading: false, error: null });
}

function renderIndicator(conversationId: string | null = "conv-1", route = "/") {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <SubagentTaskIndicator conversationId={conversationId} />
    </MemoryRouter>,
  );
}

beforeEach(() => setChildren([]));
afterEach(() => {
  cleanup();
  useChildSessionsMock.mockReset();
  localStorage.clear();
});

describe("SubagentTaskIndicator", () => {
  it("self-hides without requiring a router", () => {
    const { container } = render(<SubagentTaskIndicator conversationId={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing without a conversation", () => {
    const { container } = renderIndicator(null);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when every sub-agent is settled", () => {
    setChildren([child({ id: "done", current_task_status: "completed" })]);
    const { container } = renderIndicator();
    expect(container).toBeEmptyDOMElement();
  });

  it("counts direct children needing attention while excluding settled rows", () => {
    setChildren([
      child({ id: "working", busy: true }),
      child({ id: "parked", busy: true, pending_elicitations_count: 1 }),
      child({
        id: "disconnected",
        current_task_status: "failed",
        last_task_error: { code: "runner_disconnected", message: "Runner tunnel dropped" },
      }),
      child({ id: "failed", current_task_status: "failed" }),
      child({ id: "done", current_task_status: "completed" }),
    ]);
    renderIndicator();

    const pill = screen.getByTestId("subagent-task-pill");
    expect(pill).toHaveTextContent("4");
    expect(pill).toHaveClass("px-1", "md:px-2", "font-normal", "tabular-nums", "text-destructive");
    expect(pill).toHaveAttribute("data-state", "error");
    expect(pill).toHaveAccessibleName(
      "4 sub-agents: 1 active, 1 awaiting input, 1 disconnected, 1 needs attention",
    );
    expect(pill.querySelector("svg")).toHaveAttribute("stroke-width", "1.5");
    expect(useChildSessionsMock).toHaveBeenCalledWith("conv-1");
  });

  it("shows state labels and honest navigation targets in the popover", () => {
    setChildren([
      child({ id: "working", busy: true, task_summary: "Investigate auth", tool: "researcher" }),
      child({ id: "parked", pending_elicitations_count: 1, session_name: "docs" }),
      child({
        id: "failed",
        current_task_status: "failed",
        last_task_error: { code: "tool_error", message: "Tool failed" },
        title: "Review failure",
      }),
    ]);
    renderIndicator(
      "conv-1",
      "/c/conv-1?file=README.md&diff=1&comment=c1&view=changed&message=msg-1&debug=1",
    );
    fireEvent.click(screen.getByTestId("subagent-task-pill"));

    const workingStatus = screen
      .getAllByRole("status")
      .find((status) => status.textContent === "Working");
    expect(workingStatus).toBeDefined();
    expect(workingStatus).toHaveTextContent("Working");
    // The active spinner must use the shared RunningDot (same component as the
    // sidebar), not a one-off inline loader.
    expect(workingStatus?.querySelector('[data-testid="running-dot"]')).toBeInTheDocument();
    expect(
      screen.getAllByRole("status").some((status) => status.textContent === "Needs response"),
    ).toBe(true);
    expect(screen.getAllByRole("status").some((status) => status.textContent === "Failed")).toBe(
      true,
    );
    expect(
      screen.getByRole("link", { name: /Investigate auth.*Working.*researcher/ }),
    ).toHaveAttribute("href", "/c/working?debug=1");
  });

  it("renders disconnected sub-agents as a quiet non-destructive state", () => {
    setChildren([
      child({
        id: "disconnected",
        current_task_status: "failed",
        last_task_error: { code: "runner_disconnected", message: "Runner tunnel dropped" },
      }),
    ]);
    renderIndicator();

    const pill = screen.getByTestId("subagent-task-pill");
    expect(pill).toHaveAttribute("data-state", "quiet");
    expect(pill).not.toHaveClass("text-destructive", "text-warning");
    expect(pill).toHaveAccessibleName("1 sub-agent: 1 disconnected");

    fireEvent.click(pill);
    const disconnectedStatus = screen
      .getAllByRole("status")
      .find((status) => status.textContent === "Disconnected");
    expect(disconnectedStatus).toHaveClass("text-muted-foreground");
    expect(screen.getByRole("link", { name: /Sub-agent.*Disconnected/ })).toBeInTheDocument();
  });

  it("uses the parked trigger treatment when no child has an error", () => {
    setChildren([child({ id: "parked", busy: true, pending_elicitations_count: 1 })]);
    renderIndicator();
    const pill = screen.getByTestId("subagent-task-pill");
    expect(pill).toHaveAttribute("data-state", "parked");
    expect(pill).toHaveClass("text-warning");
    expect(pill).toHaveAccessibleName("1 sub-agent: 1 awaiting input");
  });

  it("excludes superseded disconnected workers while replacement workers run and after they finish", () => {
    const interrupted = [1, 2, 3, 4].map((n) =>
      child({
        id: `old-${n}`,
        created_at: 1_000,
        updated_at: 1_050,
        current_task_status: "failed",
        last_task_error: { code: "runner_disconnected", message: "Host restarted" },
      }),
    );
    const runningReplacements = [1, 2, 3, 4].map((n) =>
      child({
        id: `new-${n}`,
        created_at: 1_060,
        updated_at: 1_065,
        busy: true,
        current_task_status: "in_progress",
      }),
    );
    setChildren([...interrupted, ...runningReplacements]);
    const { rerender } = renderIndicator();

    const pill = screen.getByTestId("subagent-task-pill");
    expect(pill).toHaveTextContent("4");
    expect(pill).toHaveAttribute("data-state", "active");
    expect(pill).toHaveAccessibleName("4 sub-agents: 4 active");

    const completedReplacements = runningReplacements.map((r) => ({
      ...r,
      busy: false,
      current_task_status: "completed",
      updated_at: 1_120,
    }));
    setChildren([...interrupted, ...completedReplacements]);
    rerender(
      <MemoryRouter initialEntries={["/"]}>
        <SubagentTaskIndicator conversationId="conv-1" />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("subagent-task-pill")).not.toBeInTheDocument();
  });

  it("keeps a disconnected worker visible when only a same-wave peer completed", () => {
    setChildren([
      child({
        id: "peer-done",
        created_at: 1_000,
        updated_at: 1_080,
        current_task_status: "completed",
      }),
      child({
        id: "peer-disconnected",
        created_at: 1_000,
        updated_at: 1_050,
        current_task_status: "failed",
        last_task_error: { code: "runner_disconnected", message: "Runner tunnel dropped" },
      }),
    ]);
    renderIndicator();

    const pill = screen.getByTestId("subagent-task-pill");
    expect(pill).toHaveTextContent("1");
    expect(pill).toHaveAccessibleName("1 sub-agent: 1 disconnected");
  });

  it("keeps genuine non-disconnect failures visible even after newer workers finish", () => {
    setChildren([
      child({
        id: "failed",
        created_at: 1_000,
        updated_at: 1_050,
        current_task_status: "failed",
        last_task_error: { code: "tool_error", message: "Tool failed" },
      }),
      child({
        id: "later-done",
        created_at: 1_060,
        updated_at: 1_120,
        current_task_status: "completed",
      }),
    ]);
    renderIndicator();

    const pill = screen.getByTestId("subagent-task-pill");
    expect(pill).toHaveTextContent("1");
    expect(pill).toHaveAttribute("data-state", "error");
    expect(pill).toHaveAccessibleName("1 sub-agent: 1 needs attention");
  });

  describe("with sub-agents opening in the Workspace panel", () => {
    function CurrentPath() {
      return <output data-testid="current-path">{useLocation().pathname}</output>;
    }

    function renderWithOpener(opener: (id: string) => boolean) {
      setChildren([child({ id: "working", busy: true, task_summary: "Investigate auth" })]);
      render(
        <MemoryRouter initialEntries={["/c/conv-1"]}>
          <SubagentPanelOpenerContext.Provider value={opener}>
            <SubagentTaskIndicator conversationId="conv-1" />
          </SubagentPanelOpenerContext.Provider>
          <CurrentPath />
        </MemoryRouter>,
      );
      fireEvent.click(screen.getByTestId("subagent-task-pill"));
      return screen.getByRole("link", { name: /Investigate auth/ });
    }

    it("opens a picked sub-agent beside the chat and closes the popover", () => {
      writeOpenSubagentsInPanel(true);
      const opener = vi.fn(() => true);
      fireEvent.click(renderWithOpener(opener));

      expect(opener).toHaveBeenCalledWith("working");
      expect(screen.getByTestId("current-path")).toHaveTextContent("/c/conv-1");
      expect(screen.queryByRole("link", { name: /Investigate auth/ })).toBeNull();
    });

    it("navigates as before when the setting is off", () => {
      const opener = vi.fn(() => true);
      fireEvent.click(renderWithOpener(opener));

      expect(opener).not.toHaveBeenCalled();
      expect(screen.getByTestId("current-path")).toHaveTextContent("/c/working");
    });
  });

  describe("opaque worker identifier hiding", () => {
    const HEX_17 = "a7f3c91e0b42d851f";
    const HEX_32 = "3246c3a7f75d49249eb05a50f97f2488";
    const THREAD_UUID = "019d61e2-4f3b-7a1c-9e2d-8c4b5a6f7e8d";

    it("prefers human-readable native description and hides 17-char hex worker IDs", () => {
      setChildren([
        child({
          id: "conv_worker_1",
          busy: true,
          tool: "Explore",
          session_name: HEX_17,
          title: `Explore:${HEX_17}`,
          labels: {
            [WRAPPER_LABEL_KEY]: CLAUDE_NATIVE_SUBAGENT_WRAPPER,
            [CLAUDE_NATIVE_DESCRIPTION_LABEL_KEY]: "Audit workspace settings",
          },
        }),
        child({
          id: "conv_worker_2",
          busy: true,
          tool: CODEX_NATIVE_SUBAGENT_WRAPPER,
          session_name: THREAD_UUID,
          title: `${CODEX_NATIVE_SUBAGENT_WRAPPER}:${THREAD_UUID}`,
          labels: {
            [WRAPPER_LABEL_KEY]: CODEX_NATIVE_SUBAGENT_WRAPPER,
            [CODEX_NATIVE_NICKNAME_LABEL_KEY]: "Side chat",
          },
        }),
        child({
          id: "conv_worker_3",
          current_task_status: "failed",
          last_task_error: { code: "tool_error", message: "Tool failed" },
          task_summary: `${HEX_17}: Check release notes`,
          session_name: HEX_32,
          title: HEX_32,
        }),
      ]);

      render(
        <MemoryRouter initialEntries={["/"]}>
          <OmniChatViewContext.Provider value={OMNI_STRICT_ALLOWLIST}>
            <SubagentTaskIndicator conversationId="conv-1" />
          </OmniChatViewContext.Provider>
        </MemoryRouter>,
      );

      fireEvent.click(screen.getByTestId("subagent-task-pill"));

      expect(
        screen.getByRole("link", { name: /Audit workspace settings.*Working.*Explore/ }),
      ).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /Side chat.*Working/ })).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /Check release notes.*Failed/ })).toBeInTheDocument();

      const popoverText = document.body.textContent ?? "";
      expect(popoverText).not.toContain(HEX_17);
      expect(popoverText).not.toContain(HEX_32);
      expect(popoverText).not.toContain(THREAD_UUID);
      expect(popoverText).not.toContain(CODEX_NATIVE_SUBAGENT_WRAPPER);
    });

    it("falls back to Background worker in Omni Agent chats when only opaque IDs exist", () => {
      setChildren([
        child({
          id: "conv_opaque_only",
          busy: true,
          session_name: HEX_17,
          title: HEX_17,
          tool: HEX_32,
        }),
      ]);

      render(
        <MemoryRouter initialEntries={["/"]}>
          <OmniChatViewContext.Provider value={OMNI_STRICT_ALLOWLIST}>
            <SubagentTaskIndicator conversationId="conv-1" />
          </OmniChatViewContext.Provider>
        </MemoryRouter>,
      );

      fireEvent.click(screen.getByTestId("subagent-task-pill"));

      expect(screen.getByRole("link", { name: /Background worker.*Working/ })).toBeInTheDocument();
      const popoverText = document.body.textContent ?? "";
      expect(popoverText).not.toContain(HEX_17);
      expect(popoverText).not.toContain(HEX_32);
    });

    it("strips opaque IDs directly in subagentLabel", () => {
      expect(
        subagentLabel(
          child({
            id: "c1",
            session_name: HEX_17,
            title: `general-purpose:${HEX_17}`,
            tool: "general-purpose",
          }),
          "Background worker",
        ),
      ).toBe("general-purpose");
      expect(
        subagentLabel(
          child({
            id: "c2",
            session_name: "conv_a1b2c3d4e5f6",
            title: HEX_17,
          }),
          "Background worker",
        ),
      ).toBe("Background worker");
    });

    it("renders mobile variant with >= 44px touch targets and hides opaque worker IDs", () => {
      setChildren([
        child({
          id: "conv_mobile_worker",
          busy: true,
          tool: "Explore",
          session_name: HEX_17,
          title: `Explore:${HEX_17}`,
          labels: {
            [WRAPPER_LABEL_KEY]: CLAUDE_NATIVE_SUBAGENT_WRAPPER,
            [CLAUDE_NATIVE_DESCRIPTION_LABEL_KEY]: "Check mobile layout",
          },
        }),
      ]);

      render(
        <MemoryRouter initialEntries={["/"]}>
          <OmniChatViewContext.Provider value={OMNI_STRICT_ALLOWLIST}>
            <SubagentTaskIndicator
              conversationId="conv-1"
              variant="mobile"
              triggerTestId="agent-subagent-mobile-trigger"
            />
          </OmniChatViewContext.Provider>
        </MemoryRouter>,
      );

      const trigger = screen.getByTestId("agent-subagent-mobile-trigger");
      expect(trigger).toHaveClass("min-h-[44px]", "min-w-[44px]");
      fireEvent.click(trigger);

      const link = screen.getByRole("link", { name: /Check mobile layout.*Working.*Explore/ });
      expect(link).toHaveClass("min-h-[44px]");
      expect(document.body.textContent ?? "").not.toContain(HEX_17);
    });

    it("surfaces Stuck and Retry recovery for a worker stalled >10m even in a fresh session", () => {
      retrySessionMock.mockReset();
      retrySessionMock.mockResolvedValue({ queued: true });
      const stalledAt = Math.floor(Date.now() / 1000) - 660;
      setChildren([
        child({
          id: "stalled-worker-1",
          task_summary: "Inspect backend tests",
          busy: true,
          created_at: stalledAt - 60,
          updated_at: stalledAt,
        }),
      ]);

      render(
        <MemoryRouter initialEntries={["/"]}>
          <OmniChatViewContext.Provider value={OMNI_STRICT_ALLOWLIST}>
            <SubagentTaskIndicator
              conversationId="conv-1"
              variant="mobile"
              triggerTestId="agent-subagent-mobile-trigger"
            />
          </OmniChatViewContext.Provider>
        </MemoryRouter>,
      );

      const trigger = screen.getByTestId("agent-subagent-mobile-trigger");
      expect(trigger).toHaveAttribute("data-state", "error");
      expect(trigger).toHaveTextContent("1Stuck");
      fireEvent.click(trigger);

      expect(screen.getByText("No progress for over 10 minutes.")).toBeInTheDocument();
      const retryButton = screen.getByTestId("subagent-retry-stalled-worker-1");
      expect(retryButton).toHaveClass("min-h-[44px]");
      fireEvent.click(retryButton);
      expect(retrySessionMock).toHaveBeenCalledWith("stalled-worker-1");
    });
  });
});
