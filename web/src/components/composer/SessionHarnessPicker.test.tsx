import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { useChatStore } from "@/store/chatStore";
import { conversationRegistry } from "@/store/conversationRegistry";
import { usePaletteCommandsStore } from "@/store/paletteCommands";
import {
  chooseSettingValue,
  expectSetting,
  markupWithoutReactIds as markup,
  registeredPaletteCommands,
} from "@/test/paletteCommands";
import type * as SectionSettingsModule from "./composerSectionSettings";
import { SessionHarnessPicker } from "./SessionHarnessPicker";
import {
  MobileHeaderControlsProvider,
  useHeaderHarnessEntry,
} from "@/shell/MobileHeaderControlsSlot";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { toast } from "sonner";
import { fetchAgentCatalog } from "@/hooks/useAvailableAgents";
import { switchSessionHarness } from "@/lib/harnessSwitch";
import type * as AvailableAgentsModule from "@/hooks/useAvailableAgents";
import type * as SessionModelLabelModule from "@/hooks/useSessionModelLabel";
import { useSessionModelLabel } from "@/hooks/useSessionModelLabel";
import { recordTempConvHydrated } from "@/lib/tempConversationId";
import type * as HarnessSwitchModule from "@/lib/harnessSwitch";
import type { Host } from "@/hooks/useHosts";
import type { NativeModelOption } from "@/lib/types";
import { listOmniAgents, type OmniAgent } from "@/lib/omniAgentsApi";
import type * as OmniAgentsApiModule from "@/lib/omniAgentsApi";

// The Harness submenu reads the built-in catalog and posts the switch; both are the network edge.
vi.mock("@/hooks/useAvailableAgents", async (importOriginal) => ({
  ...(await importOriginal<typeof AvailableAgentsModule>()),
  fetchAgentCatalog: vi.fn(),
}));
vi.mock("@/lib/harnessSwitch", async (importOriginal) => ({
  ...(await importOriginal<typeof HarnessSwitchModule>()),
  switchSessionHarness: vi.fn(),
}));
// The agents list says whether the chat is a shared agent's, and the viewer's access to it.
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApiModule>()),
  listOmniAgents: vi.fn(),
}));

// The label hook stays real unless a test drives a reload through it.
vi.mock("@/hooks/useSessionModelLabel", async (importOriginal) => {
  const actual = await importOriginal<typeof SessionModelLabelModule>();
  return { ...actual, useSessionModelLabel: vi.fn(actual.useSessionModelLabel) };
});

// A phone's menu opens pages in place of flyouts; the viewport is the browser's to report.
const viewport = vi.hoisted(() => ({ mobile: false }));
vi.mock("@/hooks/useIsMobileViewport", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useIsMobileViewport: () => viewport.mobile,
}));

// Records each render of the ⌘K settings, so a picker without a source can prove it never mounts them.
const settingsRenders = vi.hoisted(() => ({ count: 0 }));
vi.mock("./composerSectionSettings", async (importOriginal) => {
  const original = await importOriginal<typeof SectionSettingsModule>();
  return {
    ...original,
    ComposerPaletteSettings: (props: ComponentProps<typeof original.ComposerPaletteSettings>) => {
      settingsRenders.count += 1;
      return original.ComposerPaletteSettings(props);
    },
  };
});

const OPTIONS: NativeModelOption[] = [
  { id: "opus", displayName: "Opus" },
  { id: "sonnet", displayName: "Sonnet" },
];
const initialState = useChatStore.getState();

afterEach(() => {
  cleanup();
  conversationRegistry.clear();
  vi.restoreAllMocks();
  vi.mocked(fetchAgentCatalog).mockReset();
  vi.mocked(switchSessionHarness).mockReset();
  useChatStore.setState(initialState, true);
  usePaletteCommandsStore.setState({ groups: {} });
  settingsRenders.count = 0;
  viewport.mobile = false;
});

/** The open session's picker, as ChatPage's composer renders it, with `quick_pick_palette` on. */
function renderOpenSessionPicker(paletteSettingsSource?: string) {
  return render(openSessionPicker(paletteSettingsSource));
}

function openSessionPicker(paletteSettingsSource?: string) {
  return (
    <CapabilitiesProvider
      info={{ ...FALLBACK_SERVER_INFO, features: { quick_pick_palette: true } }}
    >
      <TooltipProvider>
        <SessionHarnessPicker
          busy={false}
          busyRef={{ current: false }}
          setBusy={() => {}}
          agentName={null}
          harnessLabel="Claude Code"
          showModels
          showEffort
          effortLevels={["low", "high"]}
          modelPickerKind="claude"
          supportsModelReset={false}
          codexModelOptions={OPTIONS}
          modelLabelOptions={OPTIONS}
          modelLabelHostId={null}
          costRoutingEligible
          modelPickWakesSession={false}
          disabled={false}
          paletteSettingsSource={paletteSettingsSource}
        />
      </TooltipProvider>
    </CapabilitiesProvider>
  );
}

it("normalizes generated ids without changing other markup", () => {
  const element = document.createElement("div");
  element.innerHTML = '<label for=":r1a:">Label</label><input id="_r_2b_">';
  expect(markup(element)).toBe('<label for=":id:">Label</label><input id=":id:">');
});

it("without a ⌘K source, mounts none of the settings and renders the same picker", () => {
  useChatStore.setState({ conversationId: "active", llmModel: "opus" });
  const { container, unmount } = renderOpenSessionPicker();
  const withoutSource = markup(container);
  expect(settingsRenders.count).toBe(0);
  expect(registeredPaletteCommands()).toEqual([]);
  unmount();

  // The settings render nothing themselves, so a source changes no markup either.
  const withSource = renderOpenSessionPicker("composer:active");
  expect(settingsRenders.count).toBeGreaterThan(0);
  expect(markup(withSource.container)).toBe(withoutSource);
});

it("keeps the same picker when a new chat's draft becomes a session and gains a ⌘K source", () => {
  useChatStore.setState({ conversationId: "active", llmModel: "opus" });
  const { container, rerender } = renderOpenSessionPicker();
  const picker = container.firstElementChild;
  expect(picker).not.toBeNull();
  rerender(openSessionPicker("composer:active"));
  expect(settingsRenders.count).toBeGreaterThan(0);
  // A remount would replace the picker's nodes and drop its open menu and focus.
  expect(container.firstElementChild).toBe(picker);
});

it("with a ⌘K source, offers Model and Reasoning Effort that change the session as the menu does", async () => {
  useChatStore.setState({ conversationId: "active", llmModel: "opus" });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(true);
  const setEffort = vi.spyOn(store, "setEffort").mockResolvedValue();
  const setCostControlMode = vi.spyOn(store, "setCostControlMode").mockResolvedValue();
  renderOpenSessionPicker("composer:active");

  const model = expectSetting(registeredPaletteCommands(), "Model", {
    current: "Opus",
    choices: ["Smart Routing", "Opus", "Sonnet"],
  });
  await act(async () => chooseSettingValue(model, "Sonnet"));
  await waitFor(() =>
    expect(setModel).toHaveBeenCalledWith("sonnet", { expectConfirmation: true }),
  );
  await act(async () => chooseSettingValue(model, "Smart Routing"));
  await waitFor(() => expect(setCostControlMode).toHaveBeenCalledWith("on"));

  const effort = expectSetting(registeredPaletteCommands(), "Reasoning Effort", {
    choices: ["Low", "High"],
  });
  await act(async () => chooseSettingValue(effort, "High"));
  await waitFor(() => expect(setEffort).toHaveBeenCalledWith("high"));
});

it("skips a model change's follow-up steps when a newer pick replaced it", async () => {
  // Routing is on, so a landed model pick would go on to turn it off.
  useChatStore.setState({
    conversationId: "active",
    llmModel: "opus",
    costControlModeOverride: "on",
  });
  const store = useChatStore.getState();
  // The pick waited out a rate limit, and a newer one replaced it.
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(false);
  const setCostControlMode = vi.spyOn(store, "setCostControlMode").mockResolvedValue();
  renderOpenSessionPicker("composer:active");

  const model = expectSetting(registeredPaletteCommands(), "Model", {
    choices: ["Smart Routing", "Opus", "Sonnet"],
  });
  await act(async () => chooseSettingValue(model, "Sonnet"));
  await waitFor(() =>
    expect(setModel).toHaveBeenCalledWith("sonnet", { expectConfirmation: true }),
  );
  await act(async () => {});
  // The newer pick owns routing and effort; this one doesn't touch them.
  expect(setCostControlMode).not.toHaveBeenCalled();
});

it("shows and changes the given session, not the active conversation", async () => {
  useChatStore.setState({ conversationId: "active", llmModel: "opus" });
  conversationRegistry.acquire("cell").setState({
    sessionHarness: "claude-native",
    llmModel: "sonnet",
    costControlModeOverride: "on",
  });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(true);
  const setEffort = vi.spyOn(store, "setEffort").mockResolvedValue();
  const setCostControlMode = vi.spyOn(store, "setCostControlMode").mockResolvedValue();
  render(
    <TooltipProvider>
      <SessionHarnessPicker
        sessionId="cell"
        busy={false}
        busyRef={{ current: false }}
        setBusy={() => {}}
        agentName={null}
        harnessLabel="Claude Code"
        showModels
        showEffort
        effortLevels={["low", "high"]}
        modelPickerKind="claude"
        supportsModelReset={false}
        codexModelOptions={OPTIONS}
        modelLabelOptions={OPTIONS}
        modelLabelHostId={null}
        costRoutingEligible
        modelPickWakesSession={false}
        disabled={false}
      />
    </TooltipProvider>,
  );
  const openMenu = () =>
    fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Smart Routing");
  openMenu();
  fireEvent.click(screen.getByTestId("composer-agent-model-opus"));
  // Picking a model with routing on also turns this session's routing off.
  await waitFor(() => expect(setCostControlMode).toHaveBeenCalledWith("off", "cell"));
  expect(setModel).toHaveBeenCalledWith("opus", { expectConfirmation: true, sessionId: "cell" });

  act(() => conversationRegistry.peek("cell")!.setState({ costControlModeOverride: null }));
  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Sonnet");
  openMenu();
  fireEvent.keyDown(screen.getByTestId("composer-agent-model-sonnet"), { key: "ArrowRight" });
  fireEvent.click(await screen.findByTestId("composer-agent-effort-high"));
  await waitFor(() => expect(setEffort).toHaveBeenCalledWith("high", "cell"));
});

function renderDesktopPicker({
  hostId = null,
  hosts,
  harnessLabel = "Claude Code",
  modelPickerKind = "claude",
  options = OPTIONS,
  agentAccess,
  costRoutingEligible = false,
  effortLevels = ["low", "medium", "high", "xhigh", "max"],
  appearance,
}: {
  hostId?: string | null;
  hosts?: Host[];
  harnessLabel?: string;
  modelPickerKind?: "claude" | "codex" | "cursor" | null;
  options?: NativeModelOption[];
  /** Makes the active chat a thread of a shared agent the viewer holds this access to. */
  agentAccess?: OmniAgent["access"];
  costRoutingEligible?: boolean;
  effortLevels?: readonly string[];
  appearance?: "composer" | "header";
} = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.mocked(listOmniAgents).mockResolvedValue(
    agentAccess === undefined
      ? []
      : [{ id: "agent_ops", project_id: "proj_ops", access: agentAccess } as OmniAgent],
  );
  if (agentAccess !== undefined)
    client.setQueryData(["session", "active"], { projectId: "proj_ops" });
  // The shared host list every useHosts consumer reads.
  if (hosts) client.setQueryData(["hosts", { includeSandbox: true }], hosts);
  return render(
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <SessionHarnessPicker
          appearance={appearance}
          busy={false}
          busyRef={{ current: false }}
          setBusy={() => {}}
          agentName={null}
          harnessLabel={harnessLabel}
          showModels
          showEffort
          effortLevels={effortLevels}
          modelPickerKind={modelPickerKind}
          supportsModelReset={false}
          codexModelOptions={options}
          modelLabelOptions={options}
          modelLabelHostId={hostId}
          costRoutingEligible={costRoutingEligible}
          modelPickWakesSession={false}
          disabled={false}
        />
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

const BUILTIN_CATALOG = {
  agents: [
    { id: "agent_claude", name: "claude-native-ui", builtin: true },
    { id: "agent_codex", name: "codex-native-ui", builtin: true },
    { id: "agent_pi", name: "pi-native-ui", builtin: true },
    { id: "agent_goose", name: "goose-native-ui", builtin: true },
    { id: "agent_mine", name: "kimi-native-ui", builtin: false },
  ],
  suppressedNames: new Set<string>(),
} as unknown as Awaited<ReturnType<typeof fetchAgentCatalog>>;

async function openHarnessMenu() {
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  fireEvent.keyDown(await screen.findByTestId("composer-harness-row"), { key: "ArrowRight" });
  return screen.findByTestId("composer-harness-menu");
}

it("lists models first, each with its own Effort flyout, and one Harness row last", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "high",
  });
  renderDesktopPicker();
  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus");
  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("High");
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  const menu = await screen.findByTestId("composer-agent-menu");
  // The old single "harness · model" row that opened a combined page is gone.
  expect(screen.queryByTestId("composer-agent-edit")).toBeNull();
  const opus = screen.getByTestId("composer-agent-model-opus");
  const sonnet = screen.getByTestId("composer-agent-model-sonnet");
  const harnessRow = screen.getByTestId("composer-harness-row");
  const rows = Array.from(menu.querySelectorAll('[role^="menuitem"]'));
  expect(rows).toEqual([opus, sonnet, harnessRow]);
  expect(opus).toHaveAttribute("data-active", "true");
  expect(opus).toHaveAttribute("role", "menuitemcheckbox");
  expect(opus).toHaveAttribute("aria-checked", "true");
  expect(sonnet).toHaveAttribute("aria-checked", "false");
  expect(opus).toHaveTextContent("High");
  // The row holds its name to one line, so its tooltip carries the whole name.
  const opusName = opus.querySelector("span.truncate")?.textContent ?? "";
  expect(opusName).not.toBe("");
  expect(opus.getAttribute("title")?.startsWith(opusName)).toBe(true);
  expect(sonnet).not.toHaveAttribute("data-active");
  expect(harnessRow).toHaveTextContent("Claude Code");

  fireEvent.keyDown(opus, { key: "ArrowRight" });
  const efforts = await screen.findByTestId("composer-agent-effort-menu");
  expect(
    Array.from(efforts.querySelectorAll('[role="menuitemcheckbox"]')).map((row) => [
      row.textContent,
      row.getAttribute("aria-checked"),
    ]),
  ).toEqual([
    ["Low", "false"],
    ["Medium", "false"],
    ["High", "true"],
    ["xHigh", "false"],
    ["Max", "false"],
  ]);
});

it.each([
  ["desktop", false],
  ["phone", true],
])("heads the model list Model on %s", async (_, mobile) => {
  viewport.mobile = mobile;
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "high",
  });
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  await screen.findByTestId("composer-agent-menu");
  const section = screen.getByTestId("composer-agent-models");
  expect(section.querySelector("[data-harness-menu-section-label]")).toHaveTextContent(/^Model$/);
});

it("picks a model in one click and an effort from the model's flyout", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "high",
  });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(true);
  const setEffort = vi.spyOn(store, "setEffort").mockResolvedValue();
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  fireEvent.click(await screen.findByTestId("composer-agent-model-sonnet"));
  await waitFor(() =>
    expect(setModel).toHaveBeenCalledWith("sonnet", { expectConfirmation: true }),
  );
  expect(setEffort).not.toHaveBeenCalled();
  // As with today's items, the menu stays open after a pick.
  expect(screen.getByTestId("composer-agent-menu")).toBeInTheDocument();

  // The current model's flyout changes only the effort.
  fireEvent.keyDown(screen.getByTestId("composer-agent-model-opus"), { key: "ArrowRight" });
  fireEvent.click(await screen.findByTestId("composer-agent-effort-max"));
  await waitFor(() => expect(setEffort).toHaveBeenCalledWith("max"));
  expect(setModel).toHaveBeenCalledTimes(1);
});

it("keeps naming the running model when the terminal refuses a switch", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionModelOverride: "opus",
    sessionReasoningEffort: "high",
  });
  // The server is the edge: it refuses the switch and keeps the model the pane runs.
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "PATCH" && url.includes("/v1/sessions/active")) {
      return Response.json(
        {
          error: {
            code: "runner_unavailable",
            message:
              "The terminal did not apply the model change. Please check the current selection and try again.",
          },
        },
        { status: 503 },
      );
    }
    if (url.includes("/v1/sessions/active")) {
      return Response.json({ id: "active", model_override: "opus", llm_model: "opus" });
    }
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetchMock);
  try {
    renderDesktopPicker();
    fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
    fireEvent.click(await screen.findByTestId("composer-agent-model-sonnet"));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/v1/sessions/active"),
        expect.objectContaining({ method: "PATCH" }),
      ),
    );
    await waitFor(() => expect(useChatStore.getState().pendingModelChange).toBeNull());
    expect(useChatStore.getState().sessionModelOverride).toBe("opus");
    expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus");
    expect(screen.getByTestId("composer-config-gear")).not.toHaveTextContent("Sonnet");
    expect(screen.getByTestId("composer-agent-model-opus")).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("composer-agent-model-sonnet")).toHaveAttribute(
      "aria-checked",
      "false",
    );
  } finally {
    vi.unstubAllGlobals();
  }
});

it("an effort under the current model reported by its catalog id changes only the effort", async () => {
  // Claude Code reports a workspace catalog id for the bare row the session picked.
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "workspace.default.claude-opus-5-5",
    sessionModelOverride: "claude-opus-5-5",
    sessionReasoningEffort: null,
  });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(true);
  const setEffort = vi.spyOn(store, "setEffort").mockResolvedValue();
  renderDesktopPicker({
    options: [
      { id: "claude-opus-5-5", displayName: "Claude Opus 5.5" },
      { id: "claude-sonnet-4-6", displayName: "Claude Sonnet 4.6" },
    ],
  });
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  const current = await screen.findByTestId("composer-agent-model-claude-opus-5-5");
  expect(current.getAttribute("aria-checked")).toBe("true");
  fireEvent.keyDown(current, { key: "ArrowRight" });
  fireEvent.click(await screen.findByTestId("composer-agent-effort-medium"));
  await waitFor(() => expect(setEffort).toHaveBeenCalledWith("medium"));
  expect(setModel).not.toHaveBeenCalled();
});

it.each([
  [
    "the model a budget fallback moved it to",
    "claude-opus-5-5",
    "Claude Opus 5.5",
    "Claude Opus 5.6",
  ],
  ["the reported model when no fallback is pending", null, "Claude Opus 5.6", "Claude Opus 5.5"],
])("the chip shows %s", (_case, budgetMovedModel, shown, hidden) => {
  // The pane still reports the spent model; the next message hands it the new one.
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "claude-opus-5-6",
    sessionModelOverride: "claude-opus-5-5",
    budgetMovedModel,
  });
  renderDesktopPicker({
    options: [
      { id: "claude-opus-5-6", displayName: "Claude Opus 5.6" },
      { id: "claude-opus-5-5", displayName: "Claude Opus 5.5" },
    ],
  });
  const chip = screen.getByTestId("composer-config-gear");
  expect(chip).toHaveTextContent(shown);
  expect(chip).not.toHaveTextContent(hidden);
});

it("an effort under another model switches to that model at that effort", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "high",
  });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(true);
  const setEffort = vi.spyOn(store, "setEffort").mockResolvedValue();
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  fireEvent.keyDown(await screen.findByTestId("composer-agent-model-sonnet"), {
    key: "ArrowRight",
  });
  const efforts = await screen.findByTestId("composer-agent-effort-menu");
  expect(efforts.querySelector('[aria-checked="true"]')).toBeNull();
  fireEvent.click(screen.getByTestId("composer-agent-effort-low"));
  await waitFor(() => expect(setEffort).toHaveBeenCalledWith("low"));
  expect(setModel).toHaveBeenCalledWith("sonnet", { expectConfirmation: true });
  expect(setModel.mock.invocationCallOrder[0]).toBeLessThan(setEffort.mock.invocationCallOrder[0]);
});

it("the Harness row lists Claude Code, Codex, Pi and Other…, checking the current one", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker();
  const harnesses = await openHarnessMenu();
  await waitFor(() =>
    expect(screen.getByTestId("composer-harness-codex")).not.toHaveAttribute("data-disabled"),
  );
  expect(
    Array.from(harnesses.querySelectorAll('[role^="menuitem"]')).map((row) => [
      row.textContent,
      row.getAttribute("aria-checked"),
    ]),
  ).toEqual([
    ["Claude Code", "true"],
    ["Codex", "false"],
    ["Pi", "false"],
    ["Other…", null],
  ]);
  expect(screen.queryByText(/coming soon/i)).toBeNull();

  // Other… offers the remaining built-ins the server serves, not the user's own agents.
  fireEvent.keyDown(screen.getByTestId("composer-harness-other"), { key: "ArrowRight" });
  const other = await screen.findByTestId("composer-harness-other-menu");
  expect(
    Array.from(other.querySelectorAll('[role="menuitemcheckbox"]')).map((row) => row.textContent),
  ).toEqual(["Goose"]);
});

it.each([false, true])(
  "in a shared agent's thread, an Editor's Harness row is locked with the reason (phone: %s)",
  async (mobile) => {
    viewport.mobile = mobile;
    vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
    useChatStore.setState({
      conversationId: "active",
      sessionHarness: "claude-native",
      llmModel: "opus",
    });
    renderDesktopPicker({ agentAccess: "editor" });
    fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
    const reason = await screen.findByTestId("composer-harness-locked-reason");
    expect(reason).toHaveTextContent("Only Managers can change the harness");
    const row = screen.getByTestId("composer-harness-row");
    expect(row).toHaveAttribute("data-disabled");
    expect(row).toHaveTextContent("Claude Code");
    fireEvent.click(row);
    fireEvent.keyDown(row, { key: "ArrowRight" });
    expect(screen.queryByTestId("composer-harness-menu")).toBeNull();
    expect(switchSessionHarness).not.toHaveBeenCalled();
  },
);

it("in a shared agent's thread, a Manager still switches the harness", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker({ agentAccess: "manager" });
  await waitFor(() => expect(listOmniAgents).toHaveBeenCalled());
  const harnesses = await openHarnessMenu();
  expect(harnesses).toHaveTextContent("Codex");
  expect(screen.queryByTestId("composer-harness-locked-reason")).toBeNull();
});

it("on a phone, effort segments sit on top and a model is one tap from the open menu", async () => {
  viewport.mobile = true;
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "high",
  });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(true);
  const setEffort = vi.spyOn(store, "setEffort").mockResolvedValue();
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  const menu = await screen.findByTestId("composer-agent-menu");

  const segments = within(menu).getByRole("group", { name: "Effort" });
  expect(
    within(segments)
      .getAllByRole("menuitemradio")
      .map((radio) => [radio.textContent, radio.getAttribute("aria-checked")]),
  ).toEqual([
    ["Low", "false"],
    ["Medium", "false"],
    ["High", "true"],
    ["xHigh", "false"],
    ["Max", "false"],
  ]);
  const models = screen.getByTestId("composer-agent-config-menu");
  expect(segments.compareDocumentPosition(models) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByTestId("composer-agent-model-opus")).toHaveAttribute("aria-checked", "true");
  expect(Array.from(menu.querySelectorAll('[role^="menuitem"]')).at(-1)).toBe(
    screen.getByTestId("composer-harness-row"),
  );

  fireEvent.click(screen.getByTestId("composer-agent-model-sonnet"));
  await waitFor(() =>
    expect(setModel).toHaveBeenCalledWith("sonnet", { expectConfirmation: true }),
  );
  fireEvent.click(within(segments).getByRole("menuitemradio", { name: "Max" }));
  await waitFor(() => expect(setEffort).toHaveBeenCalledWith("max"));
});

it("on a phone, re-picking the checked model closes the menu without a switch", async () => {
  viewport.mobile = true;
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  const setModel = vi.spyOn(useChatStore.getState(), "setModel").mockResolvedValue(true);
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  await screen.findByTestId("composer-agent-menu");

  const current = screen.getByTestId("composer-agent-model-opus");
  expect(current).toHaveAttribute("aria-checked", "true");
  fireEvent.click(current);
  await waitFor(() => expect(screen.queryByTestId("composer-agent-menu")).toBeNull());
  expect(screen.queryByTestId("composer-agent-starting-session")).toBeNull();
  expect(setModel).not.toHaveBeenCalled();
});

// Ten or more models make a catalog: the menu adds a search box and browses the rows.
const CATALOG: NativeModelOption[] = Array.from({ length: 12 }, (_, index) => ({
  id: `catalog-${index}`,
  displayName: `Catalog ${index}`,
}));

it.each([
  ["desktop", false],
  ["phone", true],
])(
  "on a %s, the model catalog's list has a height and a row picks its model",
  async (_, mobile) => {
    viewport.mobile = mobile;
    useChatStore.setState({
      conversationId: "active",
      sessionHarness: "claude-native",
      llmModel: "catalog-0",
      sessionReasoningEffort: "high",
    });
    const setModel = vi.spyOn(useChatStore.getState(), "setModel").mockResolvedValue(true);
    renderDesktopPicker({ options: CATALOG });
    fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
    const menu = await screen.findByTestId("composer-agent-menu");
    const list = menu.querySelector<HTMLElement>("[data-model-list]");
    expect(list).not.toBeNull();
    expect(within(menu).getByRole("textbox", { name: "Search models" })).toBeInTheDocument();
    // jsdom has no layout, so the height is asserted through the classes that set it: the
    // desktop floor (10rem) and the phone override (16rem, four 44px rows) that wins under max-md.
    const section = list!.parentElement!;
    expect(section).toHaveClass("min-h-40", "max-md:min-h-64");
    expect(list).toHaveClass("min-h-0", "overflow-y-auto");
    expect(list).not.toHaveClass("overscroll-contain");

    const row = screen.getByTestId("composer-agent-model-catalog-5");
    if (mobile) expect(row).toHaveClass("mobile-touch-target");
    fireEvent.click(row);
    await waitFor(() =>
      expect(setModel).toHaveBeenCalledWith("catalog-5", { expectConfirmation: true }),
    );
  },
);

it("names the phone header chip for the session alone when no model resolves", () => {
  viewport.mobile = true;
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "",
    sessionReasoningEffort: "high",
  });
  renderDesktopPicker({ appearance: "header" });

  expect(screen.getByRole("button", { name: "Configure session: Claude Code" })).toBe(
    screen.getByTestId("composer-config-gear"),
  );
});

it("names the phone header chip for the session and model it configures", () => {
  viewport.mobile = true;
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "high",
  });
  renderDesktopPicker({ appearance: "header" });

  expect(screen.getByRole("button", { name: "Configure session: Claude Code, Opus" })).toBe(
    screen.getByTestId("composer-config-gear"),
  );
});

it("on a phone, arrow keys reach the effort segments like any other menu row", async () => {
  viewport.mobile = true;
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "high",
  });
  const setEffort = vi.spyOn(useChatStore.getState(), "setEffort").mockResolvedValue();
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  const menu = await screen.findByTestId("composer-agent-menu");
  expect(within(menu).getByRole("group", { name: "Effort" })).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("composer-agent-effort-low")).toHaveFocus());

  fireEvent.keyDown(screen.getByTestId("composer-agent-effort-low"), { key: "ArrowDown" });
  await waitFor(() => expect(screen.getByTestId("composer-agent-effort-medium")).toHaveFocus());
  fireEvent.keyDown(screen.getByTestId("composer-agent-effort-medium"), { key: "Enter" });
  await waitFor(() => expect(setEffort).toHaveBeenCalledWith("medium"));
  // Choosing a level keeps the menu open, so a model can be picked next.
  expect(screen.getByTestId("composer-agent-menu")).toBeInTheDocument();
});

it("with no saved effort, the chip and Effort list show the model's default", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "codex-native",
    llmModel: "gpt-5",
    sessionReasoningEffort: null,
  });
  renderDesktopPicker({
    harnessLabel: "Codex",
    modelPickerKind: "codex",
    options: [
      {
        id: "gpt-5",
        displayName: "GPT-5",
        defaultReasoningEffort: "medium",
        supportedReasoningEfforts: [{ reasoningEffort: "medium" }, { reasoningEffort: "high" }],
      },
    ],
  });
  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Medium");
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  fireEvent.keyDown(await screen.findByTestId("composer-agent-model-gpt-5"), { key: "ArrowRight" });
  expect(await screen.findByTestId("composer-agent-effort-medium")).toHaveAttribute(
    "aria-checked",
    "true",
  );
});

it("on a phone, a Harness row below the models opens the host's harnesses", async () => {
  viewport.mobile = true;
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  vi.mocked(switchSessionHarness).mockResolvedValue({
    sessionId: "active",
    agentId: "agent_codex",
    agentName: "codex-native-ui",
    previousAgentName: "claude-native-ui",
    harnessLabel: "Codex",
    previousHarnessLabel: "Claude Code",
    itemId: "item_1",
  });
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  const menu = await screen.findByTestId("composer-agent-menu");
  const harnessRow = screen.getByTestId("composer-harness-row");
  expect(Array.from(menu.querySelectorAll('[role^="menuitem"]')).at(-1)).toBe(harnessRow);
  expect(screen.queryByTestId("composer-agent-edit")).toBeNull();
  expect(harnessRow).toHaveClass("mobile-touch-target");
  expect(harnessRow).toHaveTextContent("Claude Code");
  // The phone row shows the harness's icon before its name, as the desktop row does.
  expect(
    screen.getByTestId("composer-harness-current").querySelector("[data-harness-icon]"),
  ).not.toBeNull();

  fireEvent.click(harnessRow);
  const page = await screen.findByTestId("composer-harness-menu");
  await waitFor(() =>
    expect(screen.getByTestId("composer-harness-codex")).not.toHaveAttribute("data-disabled"),
  );
  // Other harnesses list on the page itself; a nested flyout doesn't fit a phone.
  expect(screen.queryByTestId("composer-harness-other")).toBeNull();
  expect(
    Array.from(page.querySelectorAll('[role="menuitemcheckbox"]')).map((row) => [
      row.textContent,
      row.getAttribute("aria-checked"),
    ]),
  ).toEqual([
    ["Claude Code", "true"],
    ["Codex", "false"],
    ["Pi", "false"],
    ["Goose", "false"],
  ]);
  expect(page).toHaveTextContent("Other");

  fireEvent.click(screen.getByTestId("composer-harness-back"));
  expect(await screen.findByTestId("composer-harness-row")).toBeInTheDocument();
  expect(screen.queryByTestId("composer-harness-menu")).toBeNull();

  fireEvent.click(screen.getByTestId("composer-harness-row"));
  fireEvent.click(await screen.findByTestId("composer-harness-codex"));
  await waitFor(() => expect(switchSessionHarness).toHaveBeenCalledWith("active", "agent_codex"));
  await waitFor(() => expect(screen.queryByTestId("composer-agent-menu")).toBeNull());

  // The switch closed the menu itself; the next open starts from the menu's first page.
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  expect(await screen.findByTestId("composer-harness-row")).toBeInTheDocument();
  expect(screen.queryByTestId("composer-harness-menu")).toBeNull();
});

it("switches the session's harness from the Harness row and closes the menu", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  vi.mocked(switchSessionHarness).mockResolvedValue({
    sessionId: "active",
    agentId: "agent_codex",
    agentName: "codex-native-ui",
    previousAgentName: "claude-native-ui",
    harnessLabel: "Codex",
    previousHarnessLabel: "Claude Code",
    itemId: "item_1",
  });
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker();
  await openHarnessMenu();
  const codex = screen.getByTestId("composer-harness-codex");
  await waitFor(() => expect(codex).not.toHaveAttribute("data-disabled"));

  // The current harness is not a target.
  fireEvent.click(screen.getByTestId("composer-harness-claude"));
  fireEvent.click(codex);
  await waitFor(() => expect(switchSessionHarness).toHaveBeenCalledWith("active", "agent_codex"));
  expect(switchSessionHarness).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.queryByTestId("composer-agent-menu")).toBeNull());
});

it("reports a refused harness switch and keeps the menu open", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  vi.mocked(switchSessionHarness).mockRejectedValue(new Error("The turn did not end in time."));
  const error = vi.spyOn(toast, "error").mockImplementation(() => "");
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker();
  await openHarnessMenu();
  const pi = screen.getByTestId("composer-harness-pi");
  await waitFor(() => expect(pi).not.toHaveAttribute("data-disabled"));
  fireEvent.click(pi);
  await waitFor(() =>
    expect(error).toHaveBeenCalledWith("Couldn't switch to Pi: The turn did not end in time."),
  );
  expect(switchSessionHarness).toHaveBeenCalledWith("active", "agent_pi");
  expect(screen.getByTestId("composer-harness-menu")).toBeInTheDocument();
});

it("keeps a switch pending across closing the menu, and still reports its failure", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  let refuse: (error: Error) => void = () => {};
  vi.mocked(switchSessionHarness).mockReturnValue(
    new Promise((_, reject) => {
      refuse = reject;
    }),
  );
  const error = vi.spyOn(toast, "error").mockImplementation(() => "");
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker();
  await openHarnessMenu();
  const pi = screen.getByTestId("composer-harness-pi");
  await waitFor(() => expect(pi).not.toHaveAttribute("data-disabled"));
  fireEvent.click(pi);
  await waitFor(() => expect(switchSessionHarness).toHaveBeenCalledTimes(1));

  fireEvent.keyDown(screen.getByTestId("composer-agent-menu"), { key: "Escape" });
  await waitFor(() => expect(screen.queryByTestId("composer-agent-menu")).toBeNull());
  await openHarnessMenu();
  expect(screen.getByTestId("composer-harness-pi")).toHaveTextContent("Switching…");
  const codex = screen.getByTestId("composer-harness-codex");
  expect(codex).toHaveAttribute("data-disabled");
  fireEvent.click(codex);
  expect(switchSessionHarness).toHaveBeenCalledTimes(1);

  fireEvent.keyDown(screen.getByTestId("composer-agent-menu"), { key: "Escape" });
  await waitFor(() => expect(screen.queryByTestId("composer-agent-menu")).toBeNull());
  refuse(new Error("The turn did not end in time."));
  await waitFor(() =>
    expect(error).toHaveBeenCalledWith("Couldn't switch to Pi: The turn did not end in time."),
  );
});

it.each([
  ["five levels share one even row", ["low", "medium", "high", "xhigh", "max"], "grid"],
  [
    "a longer ladder wraps",
    ["off", "minimal", "low", "medium", "high", "xhigh", "max"],
    "flex-wrap",
  ],
])("on a phone, %s", async (_, levels, layout) => {
  viewport.mobile = true;
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "medium",
  });
  renderDesktopPicker({ effortLevels: levels });
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  const efforts = await screen.findByTestId("composer-agent-efforts");
  const row = within(efforts).getByRole("group", { name: "Effort" });
  expect(within(row).getAllByRole("menuitemradio")).toHaveLength(levels.length);
  // Seven 44px segments can't share a phone menu's row without overlapping.
  expect(row).toHaveClass(layout);
});

it("keeps the Effort section in the menu when the current model has no row of its own", async () => {
  // A model outside the catalog shows as a disabled "(current)" row with no flyout.
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "claude-future-unknown",
    sessionReasoningEffort: "high",
  });
  const setEffort = vi.spyOn(useChatStore.getState(), "setEffort").mockResolvedValue();
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  const efforts = await screen.findByTestId("composer-agent-efforts");
  expect(screen.getByTestId("composer-agent-config-menu")).toContainElement(efforts);
  fireEvent.click(screen.getByTestId("composer-agent-effort-low"));
  await waitFor(() => expect(setEffort).toHaveBeenCalledWith("low"));
});

it("gives a 1M session its plain row and Effort flyout when the catalog has no 1M rows", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "sonnet[1m]",
    sessionReasoningEffort: "high",
  });
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  const row = await screen.findByTestId("composer-agent-model-sonnet");
  expect(row).toHaveAttribute("data-active", "true");
  expect(row).toHaveAttribute("aria-checked", "true");
  expect(screen.queryByText(/\(current\)/)).toBeNull();
  // Effort is in the row's flyout, not a top-level section.
  expect(screen.queryByTestId("composer-agent-efforts")).toBeNull();
});

it("keeps a 1M session on 1M when its stand-in row is picked", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "sonnet[1m]",
    sessionReasoningEffort: "high",
  });
  const setModel = vi.spyOn(useChatStore.getState(), "setModel").mockResolvedValue(true);
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  // The stand-in row is the checked one, so picking it changes nothing.
  fireEvent.keyDown(await screen.findByTestId("composer-agent-model-sonnet"), { key: "Enter" });
  await waitFor(() => expect(screen.queryByTestId("composer-agent-menu")).toBeNull());
  expect(setModel).not.toHaveBeenCalled();
});

it("keeps 1M when routing is on and the stand-in row is picked", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "sonnet[1m]",
    costControlModeOverride: "on",
  });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(true);
  const setCostControlMode = vi.spyOn(store, "setCostControlMode").mockResolvedValue();
  renderDesktopPicker({ costRoutingEligible: true });
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  fireEvent.click(await screen.findByTestId("composer-agent-model-sonnet"));
  await waitFor(() => expect(setCostControlMode).toHaveBeenCalledWith("off"));
  expect(setModel).toHaveBeenCalledWith("sonnet[1m]", { expectConfirmation: true });
});

it("picks a model with Enter on its row, as the plain rows do", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
    sessionReasoningEffort: "high",
  });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel").mockResolvedValue(true);
  const setEffort = vi.spyOn(store, "setEffort").mockResolvedValue();
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });

  fireEvent.keyDown(await screen.findByTestId("composer-agent-model-sonnet"), { key: "Enter" });
  await waitFor(() =>
    expect(setModel).toHaveBeenCalledWith("sonnet", { expectConfirmation: true }),
  );
  expect(setEffort).not.toHaveBeenCalled();
  expect(screen.queryByTestId("composer-agent-effort-menu")).toBeNull();
});

const HOST: Host = {
  host_id: "host_1",
  name: "laptop",
  owner: "me",
  status: "online",
  configured_harnesses: {
    "claude-native": true,
    "codex-native": "needs-auth",
    "pi-native": "binary-missing",
    "goose-native": true,
  },
};

it("offers only the harnesses set up on the session's host", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker({ hostId: "host_1", hosts: [HOST] });
  const harnesses = await openHarnessMenu();
  await waitFor(() => expect(screen.getByTestId("composer-harness-other")).toBeInTheDocument());
  expect(
    Array.from(harnesses.querySelectorAll('[role^="menuitem"]')).map((row) => row.textContent),
  ).toEqual(["Claude Code", "Other…"]);
  fireEvent.keyDown(screen.getByTestId("composer-harness-other"), { key: "ArrowRight" });
  const other = await screen.findByTestId("composer-harness-other-menu");
  expect(
    Array.from(other.querySelectorAll('[role="menuitemcheckbox"]')).map((row) => row.textContent),
  ).toEqual(["Goose"]);
});

it("leaves out Other… on a host that sets up no harness beyond Claude Code", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker({
    hostId: "host_1",
    hosts: [
      {
        ...HOST,
        configured_harnesses: {
          "claude-native": true,
          "codex-native": true,
          "pi-native": "binary-missing",
          "goose-native": "binary-missing",
          "opencode-native": "binary-missing",
        },
      },
    ],
  });
  const harnesses = await openHarnessMenu();
  // Codex enables once the catalog lands, so Other… has had its chance to appear.
  await waitFor(() =>
    expect(screen.getByTestId("composer-harness-codex")).not.toHaveAttribute("data-disabled"),
  );
  expect(
    Array.from(harnesses.querySelectorAll('[role^="menuitem"]')).map((row) => row.textContent),
  ).toEqual(["Claude Code", "Codex"]);
  expect(screen.queryByTestId("composer-harness-other")).toBeNull();
});

it("leaves out Other… when the server serves no other built-in harness", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue({
    ...BUILTIN_CATALOG,
    agents: BUILTIN_CATALOG.agents.filter((agent) => agent.name !== "goose-native-ui"),
  } as typeof BUILTIN_CATALOG);
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker({
    hostId: "host_1",
    hosts: [
      { ...HOST, configured_harnesses: { ...HOST.configured_harnesses, "codex-native": true } },
    ],
  });
  const harnesses = await openHarnessMenu();
  // Codex enables once the catalog lands, so Other… has had its chance to appear.
  await waitFor(() =>
    expect(screen.getByTestId("composer-harness-codex")).not.toHaveAttribute("data-disabled"),
  );
  expect(
    Array.from(harnesses.querySelectorAll('[role^="menuitem"]')).map((row) => row.textContent),
  ).toEqual(["Claude Code", "Codex"]);
  expect(screen.queryByTestId("composer-harness-other")).toBeNull();
});

it("holds Other… back until the host reports its harnesses", async () => {
  // The host list is still loading, so every served built-in would count as set up.
  let reportHosts: (hosts: Host[]) => void = () => {};
  const hostsReport = new Promise<Host[]>((resolve) => {
    reportHosts = resolve;
  });
  vi.spyOn(globalThis, "fetch").mockImplementation((input) =>
    String(input instanceof Request ? input.url : input).includes("/v1/hosts")
      ? hostsReport.then((hosts) => Response.json({ hosts }))
      : Promise.reject(new TypeError("Failed to fetch")),
  );
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker({ hostId: "host_1" });
  const harnesses = await openHarnessMenu();
  await waitFor(() => expect(fetchAgentCatalog).toHaveBeenCalled());
  // Let the catalog land, so only the pending host report holds Other… back.
  await act(async () => {
    await vi.mocked(fetchAgentCatalog).mock.results[0]?.value;
  });
  expect(screen.queryByTestId("composer-harness-other")).toBeNull();

  // Goose is set up on this host, so Other… appears once the report lands, and opens.
  await act(async () => reportHosts([HOST]));
  await waitFor(() =>
    expect(
      Array.from(harnesses.querySelectorAll('[role^="menuitem"]')).map((row) => row.textContent),
    ).toEqual(["Claude Code", "Other…"]),
  );
  fireEvent.keyDown(screen.getByTestId("composer-harness-other"), { key: "ArrowRight" });
  const other = await screen.findByTestId("composer-harness-other-menu");
  expect(
    Array.from(other.querySelectorAll('[role="menuitemcheckbox"]')).map((row) => row.textContent),
  ).toEqual(["Goose"]);
});

it("does not gate harnesses whose readiness the host never reported", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue({
    ...BUILTIN_CATALOG,
    agents: [
      ...BUILTIN_CATALOG.agents,
      { id: "agent_opencode", name: "opencode-native-ui", builtin: true },
    ],
  } as typeof BUILTIN_CATALOG);
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker({
    hostId: "host_1",
    hosts: [{ ...HOST, configured_harnesses: { "claude-native": true } }],
  });
  await openHarnessMenu();
  await waitFor(() =>
    expect(screen.getByTestId("composer-harness-codex")).not.toHaveAttribute("data-disabled"),
  );
  expect(screen.getByTestId("composer-harness-pi")).toBeInTheDocument();
  fireEvent.keyDown(screen.getByTestId("composer-harness-other"), { key: "ArrowRight" });
  const other = await screen.findByTestId("composer-harness-other-menu");
  expect(
    Array.from(other.querySelectorAll('[role="menuitemcheckbox"]')).map((row) => row.textContent),
  ).toEqual(["OpenCode", "Goose"]);
});

it("gates by an offline host's last readiness report", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  renderDesktopPicker({
    hostId: "host_1",
    hosts: [{ ...HOST, status: "offline", configured_harnesses: { "pi-native": "needs-auth" } }],
  });
  await openHarnessMenu();
  await waitFor(() =>
    expect(screen.getByTestId("composer-harness-codex")).not.toHaveAttribute("data-disabled"),
  );
  expect(screen.queryByTestId("composer-harness-pi")).toBeNull();
});

it.each([
  ["desktop", false],
  ["phone", true],
])(
  "right after a switch to Codex, names its default model with the effort on %s",
  async (_, mobile) => {
    viewport.mobile = mobile;
    // A switched session has no report from Codex yet, and its model list is still empty.
    useChatStore.setState({
      conversationId: "active",
      sessionHarness: "codex-native",
      llmModel: null,
      sessionReasoningEffort: "high",
    });
    renderDesktopPicker({ harnessLabel: "Codex", modelPickerKind: "codex", options: [] });
    const gear = screen.getByTestId("composer-config-gear");
    expect(gear).toHaveTextContent("Default·High");
    expect(screen.queryByTestId("composer-model-loading")).toBeNull();
    fireEvent.keyDown(gear, { key: "ArrowDown" });
    const menu = await screen.findByTestId("composer-agent-menu");
    expect(menu).not.toHaveTextContent(/Loading model|Model name unavailable/);
  },
);

it.each([
  ["desktop", false],
  ["phone", true],
])(
  "right after a switch to Codex with no effort chosen, names the default model's effort on %s",
  (_, mobile) => {
    viewport.mobile = mobile;
    useChatStore.setState({
      conversationId: "active",
      sessionHarness: "codex-native",
      llmModel: null,
      sessionReasoningEffort: null,
    });
    renderDesktopPicker({
      harnessLabel: "Codex",
      modelPickerKind: "codex",
      options: [
        { id: "gpt-5.5-mini", displayName: "GPT-5.5 Mini", defaultReasoningEffort: "low" },
        {
          id: "gpt-5.5",
          displayName: "GPT-5.5",
          isDefault: true,
          defaultReasoningEffort: "medium",
        },
      ],
    });
    expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Default·Medium");
  },
);

it("names no effort for the default model when the catalog gives none", () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "codex-native",
    llmModel: null,
    sessionReasoningEffort: null,
  });
  renderDesktopPicker({ harnessLabel: "Codex", modelPickerKind: "codex", options: [] });
  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent(/^Default$/);
});

it("doesn't call a kept model request the default after a switch", () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "codex-native",
    llmModel: null,
    sessionModelOverride: "gpt-5.5",
    sessionReasoningEffort: "high",
  });
  renderDesktopPicker({ harnessLabel: "Codex", modelPickerKind: "codex", options: [] });
  expect(screen.getByTestId("composer-config-gear")).not.toHaveTextContent("Default");
});

const CODEX_OPTIONS: NativeModelOption[] = [
  { id: "gpt-6.3-astra", displayName: "GPT-6.3 Astra", defaultReasoningEffort: "medium" },
  { id: "gpt-5.5", displayName: "GPT-5.5", isDefault: true, defaultReasoningEffort: "medium" },
];

it.each([
  ["desktop", false],
  ["phone", true],
])(
  "before Codex's first turn, names the model the menu checks, not the harness, on %s",
  async (_, mobile) => {
    viewport.mobile = mobile;
    // A reloaded chat switched to Codex: the launch carries a model, Codex hasn't reported one.
    useChatStore.setState({
      conversationId: "active",
      sessionHarness: "codex-native",
      llmModel: null,
      sessionModelOverride: "gpt-6.3-astra",
      sessionReasoningEffort: null,
    });
    renderDesktopPicker({
      harnessLabel: "Codex",
      modelPickerKind: "codex",
      options: CODEX_OPTIONS,
    });
    const gear = screen.getByTestId("composer-config-gear");
    expect(gear).toHaveTextContent(/^GPT-6\.3 Astra·Medium$/);
    fireEvent.keyDown(gear, { key: "ArrowDown" });
    const checked = await screen.findByTestId("composer-agent-model-gpt-6.3-astra");
    expect(checked).toHaveAttribute("aria-checked", "true");
  },
);

it.each([
  ["desktop", false],
  ["phone", true],
])("before Codex's first turn with no model known, reads Default on %s", (_, mobile) => {
  viewport.mobile = mobile;
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "codex-native",
    llmModel: null,
    sessionModelOverride: null,
    sessionReasoningEffort: "medium",
  });
  renderDesktopPicker({ harnessLabel: "Codex", modelPickerKind: "codex", options: CODEX_OPTIONS });
  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent(/^Default·Medium$/);
});

it("doesn't call a vendor-owned model the default before it is reported", () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "cursor-native",
    llmModel: null,
    nativeVendorOwnsModel: true,
    sessionReasoningEffort: "high",
  });
  renderDesktopPicker({ harnessLabel: "Cursor", modelPickerKind: "cursor", options: [] });
  expect(screen.getByTestId("composer-config-gear")).not.toHaveTextContent("Default");
});

it("names a Claude model id by its family next to the effort", () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "claude-opus-4-5",
    sessionReasoningEffort: "high",
  });
  renderDesktopPicker();
  expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus·High");
});

it("truncates a long current harness label instead of running under the check", async () => {
  vi.mocked(fetchAgentCatalog).mockResolvedValue(BUILTIN_CATALOG);
  useChatStore.setState({ conversationId: "active", sessionHarness: "claude-sdk" });
  renderDesktopPicker({
    harnessLabel: "A very long custom agent name (Claude SDK)",
    modelPickerKind: null,
  });
  const harnesses = await openHarnessMenu();
  const label = within(harnesses).getByText("A very long custom agent name (Claude SDK)");
  expect(label).toHaveClass("truncate", "min-w-0");
  expect(label.closest('[role="menuitemcheckbox"]')).toHaveAttribute(
    "title",
    "A very long custom agent name (Claude SDK)",
  );
});

it.each([
  ["desktop", false],
  ["phone", true],
])("keeps naming the model while its label reloads on %s", async (_, mobile) => {
  viewport.mobile = mobile;
  const actual = (
    await vi.importActual<typeof SessionModelLabelModule>("@/hooks/useSessionModelLabel")
  ).useSessionModelLabel;
  const labelHook = vi.mocked(useSessionModelLabel);
  try {
    labelHook.mockReturnValue({ label: "Claude Opus 5.5", loading: false, unavailable: false });
    useChatStore.setState({ conversationId: "active", sessionReasoningEffort: "medium" });
    renderDesktopPicker();
    const gear = screen.getByTestId("composer-config-gear");
    expect(gear).toHaveTextContent("Opus 5.5");
    // A send refetches the label; the chip must not drop to a spinner and the effort.
    labelHook.mockReturnValue({ label: null, loading: true, unavailable: false });
    act(() => useChatStore.setState({ sessionReasoningEffort: "high" }));
    expect(screen.getByTestId("composer-model-loading")).toBeInTheDocument();
    expect(screen.getByTestId("composer-agent-model-value")).toHaveTextContent("Opus 5.5");
    expect(screen.queryByTestId("composer-model-placeholder")).toBeNull();
  } finally {
    labelHook.mockImplementation(actual);
  }
});

it.each([
  ["another chat", { conversationId: "other" }],
  ["another model", { llmModel: "claude-sonnet-5-6" }],
])("does not name the old model after switching to %s", async (_, change) => {
  viewport.mobile = false;
  const actual = (
    await vi.importActual<typeof SessionModelLabelModule>("@/hooks/useSessionModelLabel")
  ).useSessionModelLabel;
  const labelHook = vi.mocked(useSessionModelLabel);
  try {
    labelHook.mockReturnValue({ label: "Claude Opus 5.5", loading: false, unavailable: false });
    useChatStore.setState({ conversationId: "active", sessionReasoningEffort: "medium" });
    renderDesktopPicker();
    expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus 5.5");
    labelHook.mockReturnValue({ label: null, loading: true, unavailable: false });
    act(() => useChatStore.setState(change));
    expect(screen.getByTestId("composer-config-gear")).not.toHaveTextContent("Opus 5.5");
    expect(screen.getByTestId("composer-model-placeholder")).toBeInTheDocument();
  } finally {
    labelHook.mockImplementation(actual);
  }
});

function HeaderEntryLabel() {
  return <output data-testid="header-entry-label">{useHeaderHarnessEntry("active")?.label}</output>;
}

it.each([
  { model: "Claude Opus 5.5", entry: "Claude Code · Claude Opus 5.5" },
  // With no model resolved, the label falls back to the harness, which isn't repeated.
  { model: "Claude Code", entry: "Claude Code" },
])("names the harness and model $model once in the header's ⋯ entry", async ({ model, entry }) => {
  vi.mocked(useSessionModelLabel).mockReturnValue({
    label: model,
    loading: false,
    unavailable: false,
  });
  useChatStore.setState({ conversationId: "active" });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <TooltipProvider>
        <MobileHeaderControlsProvider>
          <SessionHarnessPicker
            busy={false}
            busyRef={{ current: false }}
            setBusy={() => {}}
            agentName={null}
            harnessLabel="Claude Code"
            showModels
            showEffort
            effortLevels={["low", "high"]}
            modelPickerKind="claude"
            supportsModelReset={false}
            codexModelOptions={OPTIONS}
            modelLabelOptions={OPTIONS}
            modelLabelHostId={null}
            costRoutingEligible={false}
            modelPickWakesSession={false}
            disabled={false}
            offerHeaderEntry
          />
          <HeaderEntryLabel />
        </MobileHeaderControlsProvider>
      </TooltipProvider>
    </QueryClientProvider>,
  );
  await waitFor(() => expect(screen.getByTestId("header-entry-label")).toHaveTextContent(entry));
  expect(screen.getByTestId("header-entry-label").textContent).toBe(entry);
});

/** Runs *body* with the label hook driven by the test, restoring the real hook after. */
async function withDrivenLabel(
  body: (labelHook: ReturnType<typeof vi.mocked<typeof useSessionModelLabel>>) => unknown,
) {
  const actual = (
    await vi.importActual<typeof SessionModelLabelModule>("@/hooks/useSessionModelLabel")
  ).useSessionModelLabel;
  const labelHook = vi.mocked(useSessionModelLabel);
  try {
    labelHook.mockReturnValue({ label: "Claude Opus 5.5", loading: false, unavailable: false });
    await body(labelHook);
  } finally {
    labelHook.mockImplementation(actual);
  }
}

it("keeps naming the model when a new chat's temp id becomes its real id", async () => {
  await withDrivenLabel((labelHook) => {
    useChatStore.setState({
      conversationId: "temp:first",
      llmModel: "claude-opus-5-5",
      sessionReasoningEffort: "medium",
    });
    renderDesktopPicker();
    expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus 5.5");
    labelHook.mockReturnValue({ label: null, loading: true, unavailable: false });
    recordTempConvHydrated("temp:first", "conv_first");
    act(() => useChatStore.setState({ conversationId: "conv_first" }));
    expect(screen.getByTestId("composer-agent-model-value")).toHaveTextContent("Opus 5.5");
    expect(screen.queryByTestId("composer-model-placeholder")).toBeNull();
  });
});

it("keeps naming the model while it is briefly unknown in the same chat", async () => {
  await withDrivenLabel((labelHook) => {
    useChatStore.setState({
      conversationId: "active",
      llmModel: "claude-opus-5-5",
      sessionReasoningEffort: "medium",
    });
    renderDesktopPicker();
    expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus 5.5");
    labelHook.mockReturnValue({ label: null, loading: false, unavailable: false });
    act(() => useChatStore.setState({ llmModel: null }));
    expect(screen.getByTestId("composer-agent-model-value")).toHaveTextContent("Opus 5.5");
  });
});

it.each([
  ["a chat that isn't the one the temp id became", { conversationId: "conv_other" }],
  ["a different model after a moment unknown", { llmModel: "claude-sonnet-5-6" }],
])("starts fresh after switching from a new chat to %s", async (_, change) => {
  await withDrivenLabel((labelHook) => {
    useChatStore.setState({
      conversationId: "temp:second",
      llmModel: "claude-opus-5-5",
      sessionReasoningEffort: "medium",
    });
    renderDesktopPicker();
    expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus 5.5");
    recordTempConvHydrated("temp:second", "conv_second");
    labelHook.mockReturnValue({ label: null, loading: false, unavailable: false });
    act(() => useChatStore.setState({ llmModel: null }));
    labelHook.mockReturnValue({ label: null, loading: true, unavailable: false });
    act(() => useChatStore.setState(change));
    expect(screen.getByTestId("composer-config-gear")).not.toHaveTextContent("Opus 5.5");
    expect(screen.getByTestId("composer-model-placeholder")).toBeInTheDocument();
  });
});

it("names the current model in the menu instead of loading while its label reloads", async () => {
  await withDrivenLabel(async (labelHook) => {
    useChatStore.setState({
      conversationId: "active",
      llmModel: "claude-opus-5-5",
      sessionReasoningEffort: "medium",
    });
    // The session's own catalog hasn't arrived, as while a question waits for an answer.
    renderDesktopPicker({ options: [] });
    expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus 5.5");
    labelHook.mockReturnValue({ label: null, loading: true, unavailable: false });
    act(() => useChatStore.setState({ sessionReasoningEffort: "high" }));
    fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
    const models = await screen.findByTestId("composer-agent-models");
    expect(models).toHaveTextContent("Claude Opus 5.5 (current)");
    expect(models).not.toHaveTextContent("Loading model…");
  });
});

it.each([
  ["picking Default", [{ sessionModelOverride: null, llmModel: null }]],
  [
    "turning routing on and off",
    [
      { costControlModeOverride: "on" as const, sessionModelOverride: null, llmModel: null },
      { costControlModeOverride: "off" as const },
    ],
  ],
])("does not name the pinned model after %s", async (_, changes) => {
  await withDrivenLabel((labelHook) => {
    useChatStore.setState({
      conversationId: "active",
      sessionModelOverride: "claude-opus-5-5",
      llmModel: "claude-opus-5-5",
      sessionReasoningEffort: "medium",
    });
    renderDesktopPicker({ costRoutingEligible: true });
    expect(screen.getByTestId("composer-config-gear")).toHaveTextContent("Opus 5.5");
    labelHook.mockReturnValue({ label: null, loading: false, unavailable: false });
    for (const change of changes) act(() => useChatStore.setState(change));
    expect(screen.getByTestId("composer-config-gear")).not.toHaveTextContent("Opus 5.5");
  });
});
