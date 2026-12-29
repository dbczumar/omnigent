import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import type * as FactoryApi from "@/lib/factoryApi";
import type { OmniAgent } from "@/lib/omniAgentsApi";

const api = vi.hoisted(() => ({
  shareFactoryProject: vi.fn(),
  listFactoryShares: vi.fn(),
  readFactorySettings: vi.fn(),
}));

vi.mock("@/lib/factoryApi", async (importOriginal) => ({
  ...(await importOriginal<typeof FactoryApi>()),
  shareFactoryProject: api.shareFactoryProject,
  listFactoryShares: api.listFactoryShares,
}));
// The agent's board status, which the server reads from the project.
vi.mock("@/projectHome/useFactoryProject", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  readFactorySettings: api.readFactorySettings,
}));
// The people search reads the host's directory, which these tests don't have.
vi.mock("@/hooks/useUserSearch", () => ({
  useUserSearch: () => ({
    suggestions: [],
    isLoading: false,
    isSettled: true,
    hasError: false,
    retrySearch: () => {},
  }),
}));

const { ACTS_AS_YOU_WARNING, AgentShareDialog } = await import("./AgentShareDialog");

function agent(overrides: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id: "a1",
    project_id: "p1",
    name: "Release helper",
    description: "",
    instructions: "",
    builtin: null,
    owner: "me@example.com",
    access: "owner",
    icon: null,
    worker_harness: null,
    promoted: false,
    created_at: 0,
    updated_at: 0,
    ...overrides,
  } as OmniAgent;
}

function renderDialog(value: OmniAgent, onClose = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <AgentShareDialog agent={value} onClose={onClose} />
    </QueryClientProvider>,
  );
  return onClose;
}

async function sharePerson(userId: string) {
  fireEvent.change(screen.getByLabelText("Person"), { target: { value: userId } });
  await waitFor(() => expect(screen.getByTestId("agent-share-submit")).toBeEnabled());
  fireEvent.click(screen.getByTestId("agent-share-submit"));
}

describe("AgentShareDialog", () => {
  beforeEach(() => {
    api.shareFactoryProject.mockReset();
    api.readFactorySettings.mockReset();
    api.readFactorySettings.mockResolvedValue({ enabled: true });
    api.listFactoryShares.mockReset();
    api.listFactoryShares.mockResolvedValue({
      data: [],
      next_cursor: null,
      grantable_levels: ["viewer", "editor", "manager"],
    });
  });
  afterEach(cleanup);

  it("asks only who it's for, with teams not set up yet", () => {
    renderDialog(agent());

    expect(screen.getByRole("heading", { name: "Share Release helper" })).toBeInTheDocument();
    expect(screen.getByTestId("agent-share-with-people")).toHaveAttribute("data-state", "checked");
    expect(screen.getByTestId("agent-share-with-team")).toBeDisabled();
    expect(screen.getByText(/Teams aren't set up yet/)).toBeInTheDocument();
    expect(screen.queryByText("Owner")).not.toBeInTheDocument();
    expect(screen.queryByText(/service principal/i)).not.toBeInTheDocument();
    expect(screen.getByText("They get Editor access.")).toBeInTheDocument();
  });

  it("warns that people can act as you while you stay the owner, without blocking", async () => {
    renderDialog(agent());

    expect(screen.getByTestId("agent-share-acts-as-you")).toHaveTextContent(ACTS_AS_YOU_WARNING);
    expect(screen.getByTestId("agent-share-acts-as-you")).toHaveAttribute("role", "note");
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "sam@example.com" } });
    await waitFor(() => expect(screen.getByTestId("agent-share-submit")).toBeEnabled());
  });

  it("names the owner instead when a Manager shares someone else's agent", () => {
    renderDialog(agent({ access: "manager", owner: "lee@example.com" }));

    expect(screen.queryByTestId("agent-share-acts-as-you")).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-share-owner")).toHaveTextContent("lee@example.com owns it");
  });

  it("shares each person at Editor and lists who it went to", async () => {
    api.shareFactoryProject.mockImplementation((_project: string, userId: string) =>
      Promise.resolve({ user_id: userId, level: "editor", factory_enabled: true }),
    );
    renderDialog(agent());

    await sharePerson("sam@example.com");
    await waitFor(() =>
      expect(screen.getByTestId("agent-share-done")).toHaveTextContent(
        "Shared with sam@example.com as Editor.",
      ),
    );
    await sharePerson("kim@example.com");
    await waitFor(() =>
      expect(screen.getByTestId("agent-share-done")).toHaveTextContent(
        "Shared with sam@example.com, kim@example.com as Editor.",
      ),
    );
    expect(api.shareFactoryProject.mock.calls).toEqual([
      ["p1", "sam@example.com", "editor"],
      ["p1", "kim@example.com", "editor"],
    ]);
    expect(screen.getByLabelText("Person")).toHaveValue("");
  });

  it("says plainly when sharing fails", async () => {
    api.shareFactoryProject.mockRejectedValue(new ApiError("Only a Manager can share", 403, null));
    renderDialog(agent());

    await sharePerson("sam@example.com");
    expect(await screen.findByTestId("agent-share-error")).toHaveTextContent(
      "Only a Manager can share",
    );
    expect(screen.queryByTestId("agent-share-done")).not.toBeInTheDocument();
  });

  it("asks for a first chat before an agent that hasn't started can be shared", async () => {
    api.readFactorySettings.mockResolvedValue({ enabled: false });
    renderDialog(agent());

    expect(await screen.findByTestId("agent-share-not-started")).toHaveTextContent(
      "Open a chat with Release helper first.",
    );
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "sam@example.com" } });
    expect(screen.getByTestId("agent-share-submit")).toBeDisabled();
    expect(api.shareFactoryProject).not.toHaveBeenCalled();
  });

  it("treats a board that isn't on yet as not started", async () => {
    api.readFactorySettings.mockRejectedValue(new ApiError("Project not found", 404, "not_found"));
    renderDialog(agent({ access: "manager", owner: "lee@example.com" }));

    expect(await screen.findByTestId("agent-share-not-started")).toHaveTextContent(
      "Its owner needs to open a chat with Release helper",
    );
  });

  it("shows why, not 'not found', when the board goes off before sharing", async () => {
    api.shareFactoryProject.mockRejectedValue(new ApiError("Project not found", 404, "not_found"));
    renderDialog(agent());
    await waitFor(() => expect(api.readFactorySettings).toHaveBeenCalledTimes(1));
    api.readFactorySettings.mockResolvedValue({ enabled: false });

    await waitFor(() => expect(screen.getByTestId("agent-share-submit")).toBeDefined());
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "sam@example.com" } });
    await waitFor(() => expect(screen.getByTestId("agent-share-submit")).toBeEnabled());
    fireEvent.click(screen.getByTestId("agent-share-submit"));

    expect(await screen.findByTestId("agent-share-not-started")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-share-error")).not.toBeInTheDocument();
  });

  it("explains a server that can't share agents yet", async () => {
    api.shareFactoryProject.mockRejectedValue(new ApiError("Not Found", 404, null));
    renderDialog(agent());
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "sam@example.com" } });
    await waitFor(() => expect(screen.getByTestId("agent-share-submit")).toBeEnabled());
    fireEvent.click(screen.getByTestId("agent-share-submit"));

    expect(await screen.findByTestId("agent-share-error")).toHaveTextContent(
      "This server can't share agents yet.",
    );
  });

  it("doesn't offer Share when the app's sharing policy leaves Editor out", async () => {
    api.listFactoryShares.mockResolvedValue({
      data: [],
      next_cursor: null,
      grantable_levels: ["viewer"],
    });
    renderDialog(agent());

    expect(await screen.findByTestId("agent-share-no-editor")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "sam@example.com" } });
    expect(screen.getByTestId("agent-share-submit")).toBeDisabled();
  });

  it("closes from Done", () => {
    const onClose = renderDialog(agent());
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onClose).toHaveBeenCalled();
  });
});
