// The skill-save card: loads the change by id, answers with the person's choice, and says what
// happened.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import {
  isSkillSaveToolName,
  parseSkillSaveCard,
  type SkillSaveApi,
  type SkillSaveDetail,
  SkillSaveCard,
} from "./SkillSaveCard";

afterEach(() => {
  cleanup();
  window.localStorage.clear();
});

const FENCE = { agentId: "agent_1", saveId: "save_1" };

const SAVE: SkillSaveDetail = {
  name: "release-notes",
  description: "Writes release notes",
  instructions: "Summarize merged PRs into bullets.",
  action: "save",
  files: ["SKILL.md"],
  removed_files: [],
};

function renderCard(api: SkillSaveApi) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SkillSaveCard fence={FENCE} api={api} />
    </QueryClientProvider>,
  );
}

describe("SkillSaveCard", () => {
  it("asks the person to save, with a 44px phone target on each choice", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => SAVE),
      answer: vi.fn(),
    };
    renderCard(api);
    expect(await screen.findByText("Save this skill for everyone on the agent?")).toBeTruthy();
    const save = await screen.findByRole("button", { name: "Save for everyone" });
    expect(save.className).toContain("min-h-[44px]");
    expect(screen.getByRole("button", { name: "Discard" }).className).toContain("min-h-[44px]");
  });

  it("answers with the choice and shows the outcome", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => SAVE),
      answer: vi.fn(async () => ({ status: "saved" as const })),
    };
    renderCard(api);
    fireEvent.click(await screen.findByRole("button", { name: "Save for everyone" }));
    await waitFor(() => expect(screen.getByText("Skill saved for everyone")).toBeTruthy());
    expect(api.answer).toHaveBeenCalledWith("agent_1", "save_1", "everyone");
  });

  it("keeps Discard persisted across chat switches (unmount/remount on the same QueryClient)", async () => {
    let serverState: SkillSaveDetail = SAVE;
    const api: SkillSaveApi = {
      load: vi.fn(async () => serverState),
      answer: vi.fn(async () => {
        serverState = { ...SAVE, status: "discarded" };
        return { status: "discarded" as const };
      }),
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={FENCE} api={api} />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Discard" }));
    await waitFor(() => expect(screen.getByText("Skill not saved")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Save for everyone" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();

    // Switch to another agent chat and return: the discarded card must stay discarded.
    unmount();
    render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={FENCE} api={api} />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Skill not saved")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save for everyone" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
    // Answered state is cached with Infinity staleTime, so returning doesn't refetch unnecessarily.
    expect(api.load).toHaveBeenCalledTimes(1);
  });

  it("reconciles an unanswered cached card with the server on remount", async () => {
    let serverState: SkillSaveDetail = SAVE;
    const api: SkillSaveApi = {
      load: vi.fn(async () => serverState),
      answer: vi.fn(),
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={FENCE} api={api} />
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("button", { name: "Discard" })).toBeTruthy();

    // Answered elsewhere before the user returns to this chat.
    serverState = { ...SAVE, status: "discarded" };
    unmount();
    render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={FENCE} api={api} />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByText("Skill not saved")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Save for everyone" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
    expect(api.load).toHaveBeenCalledTimes(2);
  });

  it("says why when the change is refused", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => SAVE),
      answer: vi.fn(async () => {
        throw new ApiError("Not yours to share.", 403, null);
      }),
    };
    renderCard(api);
    fireEvent.click(await screen.findByRole("button", { name: "Save for everyone" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Not yours to share.");
  });

  it("says it is no longer waiting when the change can't be loaded", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => {
        throw new ApiError("gone", 404, null);
      }),
      answer: vi.fn(),
    };
    renderCard(api);
    expect(await screen.findByText("No longer waiting")).toBeTruthy();
  });

  it("parses proactive sys_skill_write card results and matches MCP-prefixed tool names", () => {
    expect(isSkillSaveToolName("sys_skill_write")).toBe(true);
    expect(isSkillSaveToolName("mcp__omnigent__sys_skill_write")).toBe(true);
    expect(isSkillSaveToolName("mcp__omnigent__omnigent_factory__sys_skill_write")).toBe(true);
    expect(isSkillSaveToolName("mcp__omnigent___omnigent_factory__sys_skill_delete")).toBe(true);
    expect(isSkillSaveToolName("memory_write")).toBe(false);

    const payloadJson = JSON.stringify({
      status: "needs_ok",
      save: "save_42",
      name: "cohort-comparison",
      card: { type: "omni_skill_save", agent: "agent_7", save: "save_42" },
      reply: "That worked; want me to save it as the `cohort-comparison` skill?",
    });

    expect(parseSkillSaveCard(payloadJson)).toEqual({ agentId: "agent_7", saveId: "save_42" });

    // Claude harnesses store MCP tool results as content arrays (parsed or JSON-encoded).
    const mcpArray = [{ type: "text", text: payloadJson }];
    expect(parseSkillSaveCard(mcpArray)).toEqual({ agentId: "agent_7", saveId: "save_42" });
    expect(parseSkillSaveCard(JSON.stringify(mcpArray))).toEqual({
      agentId: "agent_7",
      saveId: "save_42",
    });
    expect(parseSkillSaveCard({ content: mcpArray })).toEqual({
      agentId: "agent_7",
      saveId: "save_42",
    });

    expect(parseSkillSaveCard(JSON.stringify({ error: "denied" }))).toBeNull();
    expect(parseSkillSaveCard(JSON.stringify({ status: "created", name: "direct" }))).toBeNull();

    const immediateJson = JSON.stringify({
      status: "created",
      save: "save_99",
      name: "cohort-comparison",
      card: {
        type: "omni_skill_save",
        agent: "agent_7",
        save: "save_99",
        applied: true,
        name: "cohort-comparison",
      },
      reply: "Saved skill `cohort-comparison`.",
    });
    expect(parseSkillSaveCard(immediateJson)).toEqual({
      agentId: "agent_7",
      saveId: "save_99",
      applied: true,
      name: "cohort-comparison",
    });
  });

  it("renders immediate sys_skill_write saves as a calm 'Saved skill: <name>' card with one-click Undo that persists across switches", async () => {
    let serverState: SkillSaveDetail = {
      ...SAVE,
      applied: true,
      can_undo: true,
      status: "saved",
    };
    const api: SkillSaveApi = {
      load: vi.fn(async () => serverState),
      answer: vi.fn(async () => {
        serverState = { ...serverState, status: "undone", can_undo: false };
        return { status: "undone" as const };
      }),
    };
    const immediateFence = {
      agentId: "agent_1",
      saveId: "save_immediate_1",
      applied: true,
      name: "release-notes",
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={immediateFence} api={api} />
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/Saved skill:/)).toBeTruthy();
    expect(screen.getByText("release-notes")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save for everyone" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();

    const undoButton = screen.getByRole("button", { name: "Undo" });
    expect(undoButton.className).toContain("min-h-[44px]");
    fireEvent.click(undoButton);

    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Undone"));
    expect(api.answer).toHaveBeenCalledWith("agent_1", "save_immediate_1", "undo");
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();

    // Switch chats / reload with a brand-new QueryClient: Undone persists.
    unmount();
    const freshClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={freshClient}>
        <SkillSaveCard fence={immediateFence} api={api} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("status").textContent).toBe("Undone");
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("keeps Undo in-flight and settles to Undone across streaming remounts", async () => {
    let resolveUndo!: (value: { status: "undone" }) => void;
    const undoPromise = new Promise<{ status: "undone" }>((resolve) => {
      resolveUndo = resolve;
    });
    const api: SkillSaveApi = {
      load: vi.fn(async () => ({
        ...SAVE,
        applied: true,
        can_undo: true,
        status: "saved" as const,
      })),
      answer: vi.fn(() => undoPromise),
    };
    const immediateFence = {
      agentId: "agent_1",
      saveId: "save_stream_undo",
      applied: true,
      name: "release-notes",
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={immediateFence} api={api} />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.getByRole("button", { name: "Undoing..." })).toBeTruthy();

    // Simulate a streaming remount while Undo is still in flight.
    unmount();
    render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={immediateFence} api={api} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("button", { name: "Undoing..." })).toBeTruthy();

    resolveUndo({ status: "undone" });
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Undone"));
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("keeps sys_skill_delete held behind Delete for everyone / Keep it confirmation", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => ({ ...SAVE, action: "delete" as const })),
      answer: vi.fn(async () => ({ status: "deleted" as const })),
    };
    renderCard(api);
    expect(await screen.findByText("Delete this skill for everyone on the agent?")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Delete for everyone" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep it" })).toBeTruthy();
  });

  it("reconciles sibling pending delete card on Undo and stays settled across chat switches and fresh sessions", async () => {
    let writeState: SkillSaveDetail = {
      ...SAVE,
      applied: true,
      can_undo: true,
      status: "saved",
    };
    let deleteState: SkillSaveDetail = {
      ...SAVE,
      action: "delete",
    };
    const api: SkillSaveApi = {
      load: vi.fn(async (_agentId, saveId) =>
        saveId === "save_write_1" ? writeState : deleteState,
      ),
      answer: vi.fn(async (_agentId, saveId, choice) => {
        if (saveId === "save_write_1" && choice === "undo") {
          writeState = { ...writeState, status: "undone", can_undo: false };
          deleteState = { ...deleteState, status: "undone" };
          return { status: "undone" as const };
        }
        throw new ApiError("Save not found", 404, null);
      }),
    };
    const writeFence = {
      agentId: "agent_1",
      saveId: "save_write_1",
      applied: true,
      name: "release-notes",
    };
    const deleteFence = {
      agentId: "agent_1",
      saveId: "save_delete_1",
    };

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={writeFence} api={api} />
        <SkillSaveCard fence={deleteFence} api={api} />
      </QueryClientProvider>,
    );

    expect(await screen.findByRole("button", { name: "Delete for everyone" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep it" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));

    await waitFor(() => expect(screen.getByText("Undone")).toBeTruthy());
    await waitFor(() => expect(screen.getByText("No longer waiting")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Delete for everyone" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Keep it" })).toBeNull();

    // Switch chats (remount on same QueryClient): stays reconciled with no delete actions.
    unmount();
    const switched = render(
      <QueryClientProvider client={client}>
        <SkillSaveCard fence={writeFence} api={api} />
        <SkillSaveCard fence={deleteFence} api={api} />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Undone")).toBeTruthy();
    expect(await screen.findByText("No longer waiting")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Delete for everyone" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Keep it" })).toBeNull();

    // Fresh browser session (brand-new QueryClient): server state keeps delete actions disabled.
    switched.unmount();
    const freshClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={freshClient}>
        <SkillSaveCard fence={writeFence} api={api} />
        <SkillSaveCard fence={deleteFence} api={api} />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Undone")).toBeTruthy();
    expect(await screen.findByText("No longer waiting")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Delete for everyone" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Keep it" })).toBeNull();
  });
});
