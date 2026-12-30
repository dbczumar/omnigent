import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Host } from "@/hooks/useHosts";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import type { Session } from "@/lib/types";
import { AgentHoverCard } from "./AgentHoverCard";

const viewer = vi.hoisted(() => ({ id: "me@example.com" }));
vi.mock("@/hooks/useViewerId", () => ({ useViewerId: () => viewer.id }));

const api = vi.hoisted(() => ({
  getOmniAgentThread: vi.fn(),
  getOmniAgentsWorking: vi.fn(),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...api,
}));

const thread = vi.hoisted(() => ({ session: null as Session | null, hosts: [] as Host[] }));
const sessionsApi = vi.hoisted(() => ({ getSessionSlim: vi.fn() }));
vi.mock("@/lib/sessionsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...sessionsApi,
}));
vi.mock("@/hooks/useHosts", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useHosts: () => ({ data: thread.hosts }),
}));

function agent(extra: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id: "builder",
    project_id: "builder",
    name: "Builder D",
    description: "Builds the feature branches",
    instructions: "",
    builtin: null,
    owner: "me@example.com",
    icon: "",
    worker_harness: null,
    created_at: 0,
    updated_at: 0,
    ...extra,
  };
}

function session(extra: Partial<Session> = {}): Session {
  return {
    id: "thread-1",
    agentId: "builder",
    agentName: "builder",
    status: "idle",
    createdAt: 0,
    title: "Builder D",
    labels: { "omnigent.claude_native.permission_mode": "auto" },
    harness: "claude-sdk",
    llmModel: "claude-opus-5-5",
    reasoningEffort: "medium",
    hostId: "host-1",
    ...extra,
  } as unknown as Session;
}

function renderCard(omniAgent: OmniAgent, tapToOpen = false) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <AgentHoverCard agent={omniAgent} tapToOpen={tapToOpen}>
        <button type="button" data-testid="trigger">
          {omniAgent.name}
        </button>
      </AgentHoverCard>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  viewer.id = "me@example.com";
  thread.session = session();
  thread.hosts = [{ host_id: "host-1", name: "Dev laptop" } as Host];
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "builder", conversation_id: "thread-1" });
  api.getOmniAgentsWorking.mockResolvedValue({ agents: [], tasks: [] });
  sessionsApi.getSessionSlim.mockImplementation(async () => thread.session);
});

afterEach(cleanup);

it("shows the thread's harness, model, effort, mode, host and status", async () => {
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  const card = await screen.findByTestId("agent-card");
  expect(card).toHaveTextContent("Builder D");
  // A hover only peeks: opening the thread would turn the agent on and mark it opened.
  expect(api.getOmniAgentThread).toHaveBeenCalledWith("builder", { peek: true });
  expect(card).toHaveTextContent("Builds the feature branches");
  await waitFor(() =>
    expect(screen.getByTestId("agent-card-model")).toHaveTextContent(/^ModelClaude Opus 5\.5$/),
  );
  expect(screen.getByTestId("agent-card-harness")).toHaveTextContent(/^HarnessClaude SDK$/);
  expect(screen.getByTestId("agent-card-effort")).toHaveTextContent(/^EffortMedium$/);
  expect(screen.getByTestId("agent-card-mode")).toHaveTextContent("Auto");
  expect(screen.getByTestId("agent-card-host")).toHaveTextContent("Dev laptop");
  expect(screen.getByTestId("agent-card-status")).toHaveTextContent("Idle");
});

it("names a native harness and a workspace model id the way the composer does, in full", async () => {
  thread.session = session({
    harness: "claude-native",
    labels: {},
    llmModel: "ws_catalog.default.claude-opus-5-5",
    reasoningEffort: "high",
  });
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));
  await waitFor(() =>
    expect(screen.getByTestId("agent-card-harness")).toHaveTextContent(/^HarnessClaude Code$/),
  );
  expect(screen.getByTestId("agent-card-model")).toHaveTextContent(/^ModelClaude Opus 5\.5$/);
  expect(screen.getByTestId("agent-card-effort")).toHaveTextContent(/^EffortHigh$/);
});

it("gives the harness row the composer model picker's harness icon", async () => {
  thread.session = session({ harness: "claude-native", labels: {} });
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  const harness = await screen.findByTestId("agent-card-harness");
  await waitFor(() => expect(harness.querySelector('[data-harness-icon="claude"]')).not.toBeNull());
  expect(harness).toHaveTextContent(/^HarnessClaude Code$/);
});

it("picks the harness icon from the session's agent, as the model picker does", async () => {
  thread.session = session({ harness: "claude-sdk", agentName: "polly", labels: {} });
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  const harness = await screen.findByTestId("agent-card-harness");
  // The picker draws the Databricks mark for this agent, not the harness's own glyph.
  await waitFor(() => expect(harness.querySelector('path[fill="#FF3621"]')).not.toBeNull());
  expect(harness.querySelector('[data-harness-icon="claude"]')).toBeNull();
});

it("leaves the Effort row out when the session has no effort value", async () => {
  thread.session = session({ reasoningEffort: null });
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  await waitFor(() =>
    expect(screen.getByTestId("agent-card-model")).toHaveTextContent(/^ModelClaude Opus 5\.5$/),
  );
  expect(screen.getByTestId("agent-card-harness")).toBeInTheDocument();
  expect(screen.queryByTestId("agent-card-effort")).toBeNull();
});

it("names the viewer's own agent without an Owner row", async () => {
  renderCard(agent({ owner: "me@example.com" }));
  fireEvent.focus(screen.getByTestId("trigger"));

  await screen.findByTestId("agent-card");
  expect(screen.queryByTestId("agent-card-owner")).toBeNull();
});

it("names someone else's owner, and their managers, in rows", async () => {
  renderCard(
    agent({
      owner: "alice.smith@example.com",
      managers: ["bob.jones@example.com"],
      shared: true,
      access: "manager",
    }),
  );
  fireEvent.focus(screen.getByTestId("trigger"));

  expect(await screen.findByTestId("agent-card-owner")).toHaveTextContent("OwnerAlice Smith");
  expect(screen.getByTestId("agent-card-managers")).toHaveTextContent("ManagersBob Jones");
});

it("shows no activity line", async () => {
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  const card = await screen.findByTestId("agent-card");
  expect(card).not.toHaveTextContent(/activity/i);
});

it("shows the working state from the server's answer, with the spinner", async () => {
  api.getOmniAgentsWorking.mockResolvedValue({ agents: ["builder"], tasks: [] });
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  await waitFor(() => expect(screen.getByTestId("agent-card-status")).toHaveTextContent("Working"));
  expect(
    screen.getByTestId("agent-card-status").querySelector('[data-testid="running-dot"]'),
  ).not.toBeNull();
});

it("says Waiting on you when the thread has a question open for the viewer", async () => {
  thread.session = session({ status: "running", pendingElicitations: [{ id: "q-1" }] });
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  await waitFor(() =>
    expect(screen.getByTestId("agent-card-status")).toHaveTextContent("Waiting on you"),
  );
});

it("reads a session's background waiting as work, not as waiting on the viewer", async () => {
  api.getOmniAgentsWorking.mockResolvedValue({ agents: ["builder"], tasks: [] });
  thread.session = session({ status: "waiting" });
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  await screen.findByTestId("agent-card-model");
  await waitFor(() => expect(screen.getByTestId("agent-card-status")).toHaveTextContent("Working"));
  expect(screen.getByTestId("agent-card-status")).not.toHaveTextContent("Waiting on you");
});

it("reads the thread without asking the server to refresh its state", async () => {
  thread.session = session();
  renderCard(agent());
  fireEvent.focus(screen.getByTestId("trigger"));

  await screen.findByTestId("agent-card-model");
  expect(sessionsApi.getSessionSlim).toHaveBeenCalledWith("thread-1");
});

it("shows just the name and the rows it can fill when there is no thread yet", async () => {
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "builder", conversation_id: null });
  renderCard(agent({ description: "" }));
  fireEvent.focus(screen.getByTestId("trigger"));

  const card = await screen.findByTestId("agent-card");
  expect(card).toHaveTextContent("Builder D");
  expect(screen.queryByTestId("agent-card-model")).toBeNull();
  expect(screen.queryByTestId("agent-card-host")).toBeNull();
  expect(screen.getByTestId("agent-card-status")).toHaveTextContent("Idle");
});

it("opens on hover after the open delay", async () => {
  renderCard(agent());
  fireEvent.pointerEnter(screen.getByTestId("trigger"), { pointerType: "mouse" });

  expect(await screen.findByTestId("agent-card", {}, { timeout: 2000 })).toBeInTheDocument();
});

it("opens on a tap, not on the focus a touch also sends", async () => {
  renderCard(agent(), true);
  const trigger = screen.getByTestId("trigger");
  fireEvent.pointerDown(trigger, { pointerType: "touch" });
  fireEvent.focus(trigger);
  expect(screen.queryByTestId("agent-card")).toBeNull();

  fireEvent.click(trigger);
  expect(await screen.findByTestId("agent-card")).toBeInTheDocument();
});
