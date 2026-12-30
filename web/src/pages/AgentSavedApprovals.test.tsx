import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type * as OmniAgentsApi from "@/lib/omniAgentsApi";
import type { OmniAgentStandingApproval } from "@/lib/omniAgentsApi";
import { ApiError } from "@/lib/apiError";

const api = vi.hoisted(() => ({
  list: vi.fn(),
  revoke: vi.fn(),
  viewerId: vi.fn<() => string | null>(),
}));

vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApi>()),
  listOmniAgentStandingApprovals: api.list,
  revokeOmniAgentStandingApproval: api.revoke,
}));
vi.mock("@/hooks/useViewerId", () => ({ useViewerId: () => api.viewerId() }));

const { AgentSavedApprovals } = await import("./AgentSavedApprovals");

const ME = "me@example.com";
const BOB = "bob.lee@example.com";
const CAROL = "carol@example.com";

function approval(overrides: Partial<OmniAgentStandingApproval> = {}): OmniAgentStandingApproval {
  return {
    id: "sa_mine",
    object: "standing_approval",
    agent_id: "a1",
    owner: ME,
    harness: "claude",
    rule: { type: "tool", tool: "Bash" },
    label: "Any Bash call",
    created_at: 1_767_225_600,
    created_from_session_id: null,
    ...overrides,
  };
}

function renderSection(access: string | undefined) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <AgentSavedApprovals agent={{ id: "a1", access }} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  api.viewerId.mockReturnValue(ME);
  api.revoke.mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
});

describe("AgentSavedApprovals as an Editor", () => {
  it("lists only the caller's own rules, saying what each allows and who saved it", async () => {
    api.list.mockResolvedValue([
      approval(),
      approval({
        id: "sa_fetch",
        rule: { type: "domain", tool: "WebFetch", domain: "github.com" },
        label: "WebFetch on github.com",
      }),
    ]);
    renderSection("editor");

    const list = await screen.findByRole("list", { name: "Your saved approvals" });
    expect(api.list).toHaveBeenCalledWith("a1", "me", expect.anything());
    expect(within(list).getByText("Any Bash call")).toBeInTheDocument();
    expect(within(list).getByText("WebFetch on github.com")).toBeInTheDocument();
    expect(within(list).getAllByText(/Saved by you on/)).toHaveLength(2);
    // No one else's rules, so no person headings to group them under.
    expect(screen.queryByRole("heading", { name: "Bob Lee" })).toBeNull();
  });

  it("revokes one of their own after confirming, and the list drops it", async () => {
    api.list.mockResolvedValueOnce([approval()]).mockResolvedValue([]);
    renderSection("editor");

    const row = await screen.findByTestId("agent-settings-saved-approval");
    fireEvent.click(within(row).getByRole("button", { name: "Revoke" }));
    expect(api.revoke).not.toHaveBeenCalled();
    expect(within(row).getByText(/Its next worker will ask again/)).toBeInTheDocument();
    fireEvent.click(within(row).getByRole("button", { name: "Revoke approval" }));

    await waitFor(() => expect(api.revoke).toHaveBeenCalledWith("a1", "sa_mine"));
    expect(await screen.findByTestId("agent-settings-saved-approvals-empty")).toHaveTextContent(
      "No saved approvals",
    );
  });

  it("keeps the rule when the revoke is cancelled", async () => {
    api.list.mockResolvedValue([approval()]);
    renderSection("editor");

    const row = await screen.findByTestId("agent-settings-saved-approval");
    fireEvent.click(within(row).getByRole("button", { name: "Revoke" }));
    fireEvent.click(within(row).getByRole("button", { name: "Cancel" }));

    expect(within(row).getByRole("button", { name: "Revoke" })).toBeInTheDocument();
    expect(api.revoke).not.toHaveBeenCalled();
  });
});

describe("AgentSavedApprovals as a Manager", () => {
  it.each([
    ["manager", "manager"],
    ["owner", undefined],
  ] as const)("lists everyone's rules, grouped by person, for a %s", async (_, access) => {
    api.list.mockResolvedValue([
      approval(),
      approval({
        id: "sa_bob",
        owner: BOB,
        label: "WebSearch",
        rule: { type: "tool", tool: "WebSearch" },
      }),
      approval({
        id: "sa_carol",
        owner: CAROL,
        label: "Commands starting with `git push`",
        harness: "codex",
      }),
    ]);
    renderSection(access);

    const groups = await screen.findAllByTestId("agent-settings-saved-approvals-group");
    expect(api.list).toHaveBeenCalledWith("a1", "all", expect.anything());
    expect(groups).toHaveLength(3);
    expect(within(groups[0]).getByRole("heading", { name: "You" })).toBeInTheDocument();
    expect(within(groups[1]).getByRole("heading", { name: "Bob Lee" })).toBeInTheDocument();
    expect(within(groups[1]).getByText("WebSearch")).toBeInTheDocument();
    expect(within(groups[1]).getByText(/Saved by bob lee on/i)).toBeInTheDocument();
    expect(within(groups[2]).getByRole("heading", { name: "Carol" })).toBeInTheDocument();
  });

  it("revokes anyone's rule from their group", async () => {
    api.list
      .mockResolvedValueOnce([approval({ id: "sa_bob", owner: BOB, label: "WebSearch" })])
      .mockResolvedValue([]);
    renderSection("manager");

    const row = await screen.findByTestId("agent-settings-saved-approval");
    fireEvent.click(within(row).getByRole("button", { name: "Revoke" }));
    fireEvent.click(within(row).getByRole("button", { name: "Revoke approval" }));

    await waitFor(() => expect(api.revoke).toHaveBeenCalledWith("a1", "sa_bob"));
    expect(await screen.findByText("No saved approvals")).toBeInTheDocument();
  });
});

describe("AgentSavedApprovals empty state", () => {
  it("says there are no saved approvals, for an Editor and a Manager alike", async () => {
    api.list.mockResolvedValue([]);
    const { unmount } = render(
      <QueryClientProvider client={new QueryClient()}>
        <AgentSavedApprovals agent={{ id: "a1", access: "editor" }} />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("No saved approvals")).toBeInTheDocument();
    unmount();

    renderSection("manager");
    expect(await screen.findByTestId("agent-settings-saved-approvals-empty")).toHaveTextContent(
      "No saved approvals",
    );
  });

  it("shows the empty state on a server without Factory, which answers 400", async () => {
    api.list.mockRejectedValue(
      new ApiError("Tasks from Slack need Factory on this server", 400, "invalid_input"),
    );
    renderSection("manager");
    expect(await screen.findByText("No saved approvals")).toBeInTheDocument();
    expect(screen.queryByText(/Couldn't load/)).not.toBeInTheDocument();
  });

  it("says it couldn't load them on any other failure", async () => {
    api.list.mockRejectedValue(new ApiError("boom", 403, "forbidden"));
    renderSection("editor");
    expect(
      await screen.findByText("Couldn't load the saved approvals. Try again later."),
    ).toBeInTheDocument();
  });
});
