import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type * as OmniAgentsApi from "@/lib/omniAgentsApi";
import type { OmniAgent } from "@/lib/omniAgentsApi";

const api = vi.hoisted(() => ({
  transferOmniAgent: vi.fn(),
  cancelOmniAgentTransfer: vi.fn(),
  setOmniAgentIdentity: vi.fn(),
}));

vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApi>()),
  ...api,
}));

const { AgentTransfer, showsAgentTransfer } = await import("./AgentTransfer");

const ME = "me@example.com";
const CAROL = "carol@example.com";

function agent(overrides: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id: "a1",
    project_id: "a1",
    name: "Release helper",
    description: "",
    instructions: "",
    builtin: null,
    owner: ME,
    identity: ME,
    access: "owner",
    icon: null,
    worker_harness: null,
    created_at: 0,
    updated_at: 0,
    transfer: null,
    transfers: [],
    ...overrides,
  };
}

function show(props: { agent: OmniAgent; isOwner: boolean; viewerId: string | null }) {
  const onChanged = vi.fn(async () => {});
  render(<AgentTransfer {...props} onChanged={onChanged} />);
  return onChanged;
}

describe("AgentTransfer", () => {
  beforeEach(() => vi.resetAllMocks());

  it("transfers only after the owner confirms the named recipient", async () => {
    const pending = agent({ transfer: { to: CAROL, by: ME, at: 1 } });
    api.transferOmniAgent.mockResolvedValue(pending);
    const onChanged = show({ agent: agent(), isOwner: true, viewerId: ME });

    fireEvent.click(screen.getByTestId("agent-transfer-open"));
    // A person is the only kind of recipient, so there's nothing to pick.
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.queryByText(/service principal/i)).toBeNull();
    expect(screen.getByTestId("agent-transfer-submit")).toBeDisabled();
    fireEvent.change(screen.getByTestId("agent-transfer-to"), { target: { value: ` ${CAROL} ` } });
    fireEvent.click(screen.getByTestId("agent-transfer-submit"));

    // The first click only asks: it names who gets the agent and what changes.
    expect(api.transferOmniAgent).not.toHaveBeenCalled();
    expect(screen.getByTestId("agent-transfer-recipient")).toHaveTextContent(CAROL);
    const step = screen.getByTestId("agent-transfer-confirm-step");
    expect(step).toHaveTextContent("becomes its owner once they accept");
    expect(step).toHaveTextContent("you become an Editor");

    fireEvent.click(screen.getByTestId("agent-transfer-confirm"));
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(pending));
    expect(api.transferOmniAgent).toHaveBeenCalledTimes(1);
    expect(api.transferOmniAgent).toHaveBeenCalledWith("a1", CAROL);
  });

  it("changes nothing when the owner backs out of the confirm step", () => {
    const onChanged = show({ agent: agent(), isOwner: true, viewerId: ME });

    fireEvent.click(screen.getByTestId("agent-transfer-open"));
    fireEvent.change(screen.getByTestId("agent-transfer-to"), { target: { value: CAROL } });
    fireEvent.click(screen.getByTestId("agent-transfer-submit"));
    fireEvent.click(screen.getByTestId("agent-transfer-confirm-cancel"));

    expect(screen.queryByTestId("agent-transfer-confirm-step")).toBeNull();
    // Back on the form, with what they typed, so they can fix a wrong address.
    expect(screen.getByTestId("agent-transfer-to")).toHaveValue(CAROL);
    expect(api.transferOmniAgent).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("reopens on the form after the dialog is closed from the confirm step", () => {
    show({ agent: agent(), isOwner: true, viewerId: ME });

    fireEvent.click(screen.getByTestId("agent-transfer-open"));
    fireEvent.change(screen.getByTestId("agent-transfer-to"), { target: { value: CAROL } });
    fireEvent.click(screen.getByTestId("agent-transfer-submit"));
    fireEvent.keyDown(screen.getByTestId("agent-transfer-confirm-step"), { key: "Escape" });
    expect(screen.queryByTestId("agent-transfer-confirm-step")).toBeNull();

    fireEvent.click(screen.getByTestId("agent-transfer-open"));
    expect(screen.getByTestId("agent-transfer-to")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-transfer-confirm-step")).toBeNull();
    expect(api.transferOmniAgent).not.toHaveBeenCalled();
  });

  it("keeps the confirm step open and says why when the transfer fails", async () => {
    api.transferOmniAgent.mockRejectedValue(new Error("Only the agent's owner can transfer it"));
    const onChanged = show({ agent: agent(), isOwner: true, viewerId: ME });

    fireEvent.click(screen.getByTestId("agent-transfer-open"));
    fireEvent.change(screen.getByTestId("agent-transfer-to"), { target: { value: CAROL } });
    fireEvent.click(screen.getByTestId("agent-transfer-submit"));
    fireEvent.click(screen.getByTestId("agent-transfer-confirm"));

    expect(await screen.findByRole("alert")).toHaveTextContent("Only the agent's owner");
    expect(screen.getByTestId("agent-transfer-confirm-step")).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("shows the owner a pending transfer they can cancel", async () => {
    const pending = agent({ transfer: { to: CAROL, by: ME, at: 1 } });
    api.cancelOmniAgentTransfer.mockResolvedValue(agent());
    const onChanged = show({ agent: pending, isOwner: true, viewerId: ME });

    expect(screen.getByTestId("agent-transfer-pending")).toHaveTextContent(
      "Until then it runs as you",
    );
    expect(screen.queryByTestId("agent-transfer-accept")).toBeNull();
    fireEvent.click(screen.getByTestId("agent-transfer-cancel"));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(api.cancelOmniAgentTransfer).toHaveBeenCalledWith("a1");
  });

  it("lets only the recipient set the identity, and says why it failed", async () => {
    const pending = agent({ access: "viewer", transfer: { to: CAROL, by: ME, at: 1 } });
    api.setOmniAgentIdentity.mockRejectedValue(new Error("Factory is off"));
    show({ agent: pending, isOwner: false, viewerId: CAROL });

    fireEvent.click(screen.getByTestId("agent-transfer-accept"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Factory is off");
    expect(api.setOmniAgentIdentity).toHaveBeenCalledWith("a1");
  });

  it("shows others only who transferred it and when, if anyone did", () => {
    const unmoved = agent({ access: "editor" });
    expect(showsAgentTransfer(unmoved, false, "bob@example.com")).toBe(false);

    const moved = agent({
      access: "editor",
      owner: CAROL,
      identity: CAROL,
      transfers: [{ from: ME, to: CAROL, by: ME, at: 1, identity_set_at: 1_798_500_000 }],
    });
    expect(showsAgentTransfer(moved, false, ME)).toBe(true);
    show({ agent: moved, isOwner: false, viewerId: ME });
    expect(screen.getByTestId("agent-transfer-history")).toHaveTextContent(/Transferred from you/);
    expect(screen.queryByTestId("agent-transfer-open")).toBeNull();
  });
});
