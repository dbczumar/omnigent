import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

const OPTIONS = [
  { id: "opus", displayName: "Opus" },
  { id: "sonnet", displayName: "Sonnet" },
];
const initialState = useChatStore.getState();

afterEach(() => {
  cleanup();
  conversationRegistry.clear();
  vi.restoreAllMocks();
  useChatStore.setState(initialState, true);
  usePaletteCommandsStore.setState({ groups: {} });
  settingsRenders.count = 0;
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

function renderDesktopPicker() {
  return render(
    <TooltipProvider>
      <SessionHarnessPicker
        busy={false}
        busyRef={{ current: false }}
        setBusy={() => {}}
        agentName={null}
        harnessLabel="Claude Code"
        showModels
        showEffort
        effortLevels={["low", "medium", "high", "xhigh", "max"]}
        modelPickerKind="claude"
        supportsModelReset={false}
        codexModelOptions={OPTIONS}
        modelLabelOptions={OPTIONS}
        modelLabelHostId={null}
        costRoutingEligible={false}
        modelPickWakesSession={false}
        disabled={false}
      />
    </TooltipProvider>,
  );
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
  expect(setModel.mock.invocationCallOrder[0]).toBeLessThan(
    setEffort.mock.invocationCallOrder[0],
  );
});

it("the Harness row lists Claude Code, Codex, Pi and Other…, checking the current one", async () => {
  useChatStore.setState({
    conversationId: "active",
    sessionHarness: "claude-native",
    llmModel: "opus",
  });
  const store = useChatStore.getState();
  const setModel = vi.spyOn(store, "setModel");
  renderDesktopPicker();
  fireEvent.keyDown(screen.getByTestId("composer-config-gear"), { key: "ArrowDown" });
  fireEvent.keyDown(await screen.findByTestId("composer-harness-row"), { key: "ArrowRight" });

  const harnesses = await screen.findByTestId("composer-harness-menu");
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
  // Switching isn't wired yet, so picking one changes nothing and keeps the menu open.
  fireEvent.click(screen.getByTestId("composer-harness-codex"));
  expect(screen.getByTestId("composer-harness-menu")).toBeInTheDocument();
  expect(setModel).not.toHaveBeenCalled();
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
