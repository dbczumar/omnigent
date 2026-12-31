import {
  HarnessPicker,
  HarnessPickerConfigRow,
  HarnessPickerConfigPage,
  HarnessPickerSubContent,
} from "@/components/composer/HarnessPicker";
import * as DropdownMenuPrimitive from "radix-ui/dropdown-menu";
import { PickerSectionHeader } from "@/components/composer/HarnessMenuRow";
import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { WandSparklesIcon } from "lucide-react";
import { CompactShortcutKeys } from "@/components/KeyboardShortcut";
import { ComposerConfigTooltipRows } from "@/components/composer/ComposerControls";
import {
  DropdownMenuCheckboxItem,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubTrigger,
} from "@/components/ui/dropdown-menu";
import { SMART_ROUTING_LABEL } from "@/lib/agentLabels";
import type { NativeModelOption } from "@/lib/types";
import { useSessionModelLabel } from "@/hooks/useSessionModelLabel";
import { MODEL_PICKER_KEYS } from "@/hooks/useModelPickerHotkey";
import { codexEffortLevelsForModel, findNativeModelOption } from "@/lib/codexNativeModels";
import { modelConfigurationSourceRows } from "@/lib/modelConfigurationSource";
import { useChatStore } from "@/store/chatStore";
import { originalConvId } from "@/lib/tempConversationId";
import { useOfferHeaderHarnessEntry } from "@/shell/MobileHeaderControlsSlot";
import {
  NATIVE_CODING_AGENTS,
  nativeCodingAgentForHarness,
  type NativeCodingAgentSpec,
} from "@/lib/nativeCodingAgents";
import { usePendingHarnessSwitch, useSwitchSessionHarness } from "@/hooks/useSwitchSessionHarness";
import { useHarnessSwitchLockedReason } from "@/hooks/useHarnessSwitchLock";
import { AGENT_CATALOG_QUERY_KEY, fetchAgentCatalog } from "@/hooks/useAvailableAgents";
import { useHosts } from "@/hooks/useHosts";
import { harnessReadinessOnHost } from "@/lib/harnessSetup";
import { nativeModelLabel } from "@/components/HarnessConfigControls";
import {
  ComposerConfigSections,
  type ComposerConfigSection,
} from "@/components/composer/ComposerConfigSections";
import {
  ComposerPaletteSettings,
  MODEL_BUSY_REASON,
} from "@/components/composer/composerSectionSettings";
import { useComposerConfigCycleHotkeys } from "@/hooks/useComposerConfigCycleHotkeys";
import { buildFusionSections } from "@/components/composer/fusionSections";
import { fusionOption, isFusionModelUid } from "@/lib/devinFusion";
import {
  claudeModelFamilyLabel,
  compactModelTriggerLabel,
  formatStatusEffortLabel,
  nativeModelTooltip,
} from "@/lib/composerModelLabel";
import { ComposerAgentIcon } from "@/components/ComposerAgentIcon";
import {
  effortAfterModelChange,
  extendedContextBaseRow,
  selectedModelForPicker,
  type NativeModelPickerKind,
} from "@/lib/composerCapabilities";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { useSessionField } from "@/components/composer/sessionPickerInputs";
import { cn } from "@/lib/utils";

/** The conversation a picker targets: *sessionId*, else whichever is active now. */
function useTargetConversationId(sessionId: string | undefined): string | null {
  const active = useChatStore((state) => state.conversationId);
  return sessionId ?? active;
}

/**
 * Whether the session surfaces any run-config the gear modal can edit. Shared
 * render guard for the config gear and click-to-open gate for the model/effort
 * label half of the composer's split pill, so both halves stay in lockstep.
 */
function hasSessionConfig({
  showModels,
  showEffort,
}: {
  showModels: boolean;
  showEffort: boolean;
}): boolean {
  return showModels || showEffort;
}

export const SessionHarnessPicker = memo(function SessionHarnessPicker({
  sessionId,
  appearance = "composer",
  busy,
  busyRef,
  setBusy,
  agentName,
  harnessLabel,
  showModels,
  showEffort,
  effortLevels,
  modelPickerKind,
  supportsModelReset,
  codexModelOptions,
  inferenceConfigured,
  inferenceError,
  modelsFromLaunchPreview,
  modelLabelOptions,
  modelLabelHostId,
  costRoutingEligible,
  modelPickWakesSession,
  disabled,
  openNonce = 0,
  modelPickerShortcutEnabled = false,
  renderIcon,
  paletteSettingsSource,
  offerHeaderEntry = false,
}: {
  appearance?: "composer" | "header";
  busy: boolean;
  busyRef: { current: boolean };
  setBusy: (busy: boolean) => void;
  agentName: string | null;
  harnessLabel: string | null;
  showModels: boolean;
  showEffort: boolean;
  effortLevels: readonly string[];
  modelPickerKind: NativeModelPickerKind | null;
  supportsModelReset: boolean;
  codexModelOptions: readonly NativeModelOption[];
  inferenceConfigured?: boolean;
  inferenceError?: string | null;
  modelsFromLaunchPreview?: boolean;
  modelLabelOptions: readonly NativeModelOption[];
  modelLabelHostId: string | null | undefined;
  costRoutingEligible: boolean;
  /** A model pick must first wake this native session's runner, which can take a while. */
  modelPickWakesSession: boolean;
  disabled: boolean;
  openNonce?: number;
  /** Whether the Ctrl+Shift+M hotkey opens this picker (mirrors its enabled state). */
  modelPickerShortcutEnabled?: boolean;
  /** Read and change this session instead of the active conversation. */
  sessionId?: string;
  /** Also offer this menu as one item of the header's ⋯ menu, as a phone's agent chat shows it. */
  offerHeaderEntry?: boolean;
  /** Renders the session's harness glyph a second time, e.g. on another surface. */
  renderIcon?: (icon: ReactNode) => ReactNode;
  /** Offer Model and Reasoning Effort in ⌘K under this; unset while quick_pick_palette is off. */
  paletteSettingsSource?: string;
}) {
  const isMobile = useIsMobileViewport();
  const [menuOpen, setMenuOpen] = useState(false);
  // Opened from the header's ⋯ menu: its own trigger is hidden there, so focus goes back to ⋯.
  const harnessReturnFocus = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (menuOpen || !harnessReturnFocus.current) return;
    harnessReturnFocus.current.focus();
    harnessReturnFocus.current = null;
  }, [menuOpen]);
  // On a phone, the Harness row opens its page in the same menu.
  const [harnessOpen, setHarnessOpen] = useState(false);
  // A switch closes the menu itself, which Radix doesn't report through onOpenChange.
  const closeMenu = () => {
    setMenuOpen(false);
    setHarnessOpen(false);
  };
  const [startingSession, setStartingSession] = useState(false);
  const [cycleDraft, setCycleDraft] = useState<{
    sessionId: string | null;
    model?: { key: string; id: string | null };
    effort?: string;
  } | null>(null);
  const cycleDraftRef = useRef(cycleDraft);
  const cancelCycle = useCallback(() => {
    cycleDraftRef.current = null;
    setCycleDraft(null);
  }, []);
  useEffect(
    () => () => {
      cycleDraftRef.current = null;
    },
    [],
  );
  const appliedOpenNonce = useRef(0);
  const conversationId = useTargetConversationId(sessionId);
  const harnessLockedReason = useHarnessSwitchLockedReason(conversationId ?? null);
  // The live target: a fixed session, or the conversation active at the time of the call.
  const currentConversationId = () => sessionId ?? useChatStore.getState().conversationId;
  // Store calls for the active conversation keep their exact arguments; a fixed session adds its id.
  const target: [] | [string] = sessionId === undefined ? [] : [sessionId];
  const sessionHarness = useSessionField(sessionId, (state) => state.sessionHarness);
  const subAgentName = useSessionField(sessionId, (state) => state.subAgentName);
  const pendingModelChange = useSessionField(sessionId, (state) => state.pendingModelChange);
  const sessionModelSeeded = useSessionField(sessionId, (state) => state.sessionModelSeeded);
  const selectedEffort = useSessionEffort(sessionId);
  const costControlModeOverride = useSessionField(
    sessionId,
    (state) => state.costControlModeOverride,
  );
  const routingOn = costRoutingEligible && costControlModeOverride === "on";
  const requestedModel = useSessionField(sessionId, (s) => s.sessionModelOverride) ?? null;
  const {
    effectiveModel,
    modelLabel,
    modelLabelLoading,
    modelLabelUnavailable,
    modelOptions,
    pickerSelectedModel,
    modelRowStandIn,
    runsHarnessDefaultModel,
  } = useResolvedComposerModel(
    sessionId,
    modelPickerKind,
    codexModelOptions,
    modelLabelOptions,
    modelLabelHostId,
  );
  // Before Claude or Codex reports (e.g. right after a harness switch), the chip names the
  // model the menu checks, so the two never disagree. Other vendors may run a model the
  // session can't see, so their request isn't named as the model.
  const checkedModelName =
    showModels &&
    pickerSelectedModel !== null &&
    (modelPickerKind === "claude" || modelPickerKind === "codex")
      ? (() => {
          const option = modelOptions.find((model) => model.id === pickerSelectedModel);
          return option ? nativeModelLabel(option) : pickerSelectedModel;
        })()
      : null;
  const modelSummary = modelLabelLoading
    ? "Loading model…"
    : modelLabelUnavailable
      ? "Model name unavailable"
      : (modelLabel ??
        checkedModelName ??
        (runsHarnessDefaultModel && showModels ? "Default" : null));
  const nativeAgent =
    nativeCodingAgentForHarness(sessionHarness) ??
    (modelPickerKind ? nativeCodingAgentForHarness(modelPickerKind + "-native") : undefined);
  const iconAgent = {
    name: nativeAgent?.agentName ?? agentName ?? subAgentName ?? "",
    harness: nativeAgent?.harness ?? sessionHarness,
  };
  const availableEfforts =
    modelPickerKind === "codex"
      ? codexEffortLevelsForModel(codexModelOptions, pickerSelectedModel)
      : effortLevels;
  // With no effort saved, the model runs at its catalog default; until the harness
  // reports, that's the default model's. A default outside the levels the model lists is
  // never shown; a model that lists none is taken at its word.
  const catalogDefaultEffort = showModels
    ? ((
        findNativeModelOption(codexModelOptions, pickerSelectedModel) ??
        (runsHarnessDefaultModel ? codexModelOptions.find((option) => option.isDefault) : null)
      )?.defaultReasoningEffort ?? null)
    : null;
  const harnessDefaultEffort =
    catalogDefaultEffort !== null &&
    (availableEfforts.length === 0 || availableEfforts.includes(catalogDefaultEffort))
      ? catalogDefaultEffort
      : null;
  const shownEffort = selectedEffort ?? harnessDefaultEffort;
  const configurable = hasSessionConfig({
    showModels,
    showEffort,
  });
  const effortLabel = showEffort && !routingOn ? formatStatusEffortLabel(shownEffort) : null;
  const resolvedLabel = routingOn
    ? SMART_ROUTING_LABEL
    : modelLabelLoading
      ? null
      : claudeFamilyOr(
          compactModelTriggerLabel(
            modelSummary ?? nativeAgent?.displayName ?? harnessLabel ?? "Session",
          ),
        );
  // A reload of the same model's label (on load, or after a send) keeps naming it,
  // as does a moment where the model or host isn't known yet. Any other change
  // (chat, host, harness, model) starts over, so a stale name never stands in for a
  // different model. A new chat's first send swaps its temp id for the real one;
  // that is still the same chat.
  const labelChatId = originalConvId(conversationId);
  // Native sessions name their harness differently before and after the snapshot
  // ("claude-native" vs "claude"); the resolved agent's harness reads the same.
  const labelHarness = iconAgent.harness;
  const lastLabelRef = useRef<{
    chat: string | null;
    host: string | null;
    harness: string | null;
    model: string | null;
    label: string;
    summary: string | null;
  } | null>(null);
  // A model the user picked (Default included) or a routing toggle is a deliberate
  // change, so an unknown model after it must not read as the old one.
  const pickedModelChoice = `${requestedModel ?? ""}\u0000${routingOn}`;
  const lastChoiceRef = useRef<{ chat: string | null; choice: string } | null>(null);
  if (
    lastChoiceRef.current !== null &&
    lastChoiceRef.current.chat === labelChatId &&
    lastChoiceRef.current.choice !== pickedModelChoice
  ) {
    lastLabelRef.current = null;
  }
  lastChoiceRef.current = { chat: labelChatId, choice: pickedModelChoice };
  if (!routingOn && !modelLabelLoading && !modelLabelUnavailable && modelLabel) {
    lastLabelRef.current = {
      chat: labelChatId,
      host: modelLabelHostId ?? null,
      harness: labelHarness,
      model: effectiveModel,
      label: resolvedLabel ?? "",
      summary: modelSummary,
    };
  }
  const lastLabel = lastLabelRef.current;
  const keptLabel =
    lastLabel !== null &&
    lastLabel.chat === labelChatId &&
    lastLabel.harness === labelHarness &&
    (lastLabel.host === null || modelLabelHostId == null || lastLabel.host === modelLabelHostId) &&
    (effectiveModel === null || lastLabel.model === effectiveModel)
      ? lastLabel
      : null;
  const showKeptLabel =
    keptLabel !== null && !routingOn && (modelLabelLoading || effectiveModel === null);
  const label = showKeptLabel ? keptLabel.label : (resolvedLabel ?? "");
  const shownModelSummary = showKeptLabel ? keptLabel.summary : modelSummary;
  const summary = useSessionConfigSummary({
    sessionId,
    harnessLabel,
    harnessDefaultEffort,
    showModels,
    showEffort,
    codexModelOptions,
    effectiveModel,
    modelLabel: shownModelSummary,
    costRoutingEligible,
  });
  useEffect(() => {
    if (!openNonce || openNonce === appliedOpenNonce.current) return;
    appliedOpenNonce.current = openNonce;
    if (!disabled && configurable) {
      cancelCycle();
      setMenuOpen(true);
      setHarnessOpen(false);
    }
  }, [openNonce, disabled, configurable, cancelCycle]);
  useEffect(() => {
    cancelCycle();
    setMenuOpen(false);
    setHarnessOpen(false);
  }, [conversationId, cancelCycle]);
  const apply = async (change: () => Promise<unknown>, wakesSession = false) => {
    if (disabled || busyRef.current || pendingModelChange !== null) return;
    busyRef.current = true;
    setBusy(true);
    setStartingSession(wakesSession);
    try {
      await change();
    } catch {
      // The store rolls back a refused change, so the pill shows what applied.
    } finally {
      busyRef.current = false;
      setBusy(false);
      setStartingSession(false);
    }
  };
  const changeModel = async (modelId: string | null, nextEffort?: string) => {
    const store = useChatStore.getState();
    const sourceSessionId = currentConversationId();
    const landed = await store.setModel(modelId, {
      expectConfirmation:
        (modelPickerKind === "claude" || modelPickerKind === "codex") && !modelsFromLaunchPreview,
      ...(sessionId === undefined ? {} : { sessionId }),
    });
    // A newer pick replaced this one, so the effort and routing steps below are its call.
    if (!landed || currentConversationId() !== sourceSessionId) return false;
    if (
      selectedEffort !== null &&
      (isFusionModelUid(modelId) ||
        (nextEffort === undefined &&
          modelPickerKind === "codex" &&
          effortAfterModelChange(
            selectedEffort,
            codexEffortLevelsForModel(codexModelOptions, modelId),
          ) === null))
    )
      await store.setEffort(null, ...target);
    if (costRoutingEligible && routingOn && currentConversationId() === sourceSessionId)
      await store.setCostControlMode("off", ...target);
    return true;
  };
  // Claude and Codex report the model they run, so re-picking the checked one would
  // restart the session for nothing; it only closes the menu. Other vendors may run a
  // model picked in their own UI, so a re-pick there still sends the switch.
  const selectModel = (modelId: string | null, checked: boolean) => {
    cancelCycle();
    if (checked && (modelPickerKind === "claude" || modelPickerKind === "codex")) {
      closeMenu();
      return;
    }
    void apply(() => changeModel(modelId), modelPickWakesSession);
  };
  const selectEffort = (effort: string) => {
    cancelCycle();
    void apply(() => useChatStore.getState().setEffort(effort, ...target));
  };
  // An effort picked under a model that isn't current switches to that model at that effort.
  const selectModelWithEffort = (modelId: string | null, effort: string) => {
    cancelCycle();
    void apply(async () => {
      // Already on that model: only the effort changes, so no `/model` is sent.
      const current =
        modelId === requestedModel && (modelId === null || modelId === pickerSelectedModel);
      if (!current && !(await changeModel(modelId, effort))) return;
      await useChatStore.getState().setEffort(effort, ...target);
    }, modelPickWakesSession);
  };
  // Devin Fusion: the composed `fusion-…` id is the model; the lead effort is
  // baked in, so it carries no separate reasoning effort.
  const composerFusionOption = fusionOption(modelOptions);
  const composerFusion = composerFusionOption?.fusion;
  const fusionSelected = composerFusion !== undefined && isFusionModelUid(pickerSelectedModel);
  const modelValueForKey = (key: string): string | null => {
    if (key === modelRowStandIn?.row) return modelRowStandIn.model;
    const option = modelOptions.find((model) => model.id === key);
    if (composerFusion !== undefined && key === composerFusionOption?.id)
      return composerFusion.default;
    return key === "__default__" || (supportsModelReset && option?.isDefault) ? null : key;
  };
  const modelSection: ComposerConfigSection | undefined = showModels
    ? {
        testId: "composer-agent-models",
        header: "Model",
        leading:
          (inferenceConfigured && inferenceError) || modelOptions.length === 0 ? (
            <div
              className="px-2 py-1 text-xs break-words whitespace-normal text-muted-foreground"
              role="status"
            >
              {inferenceError ?? "No usable models are available for this session."}
            </div>
          ) : undefined,
        choices: [
          ...(supportsModelReset &&
          !inferenceConfigured &&
          !modelOptions.some((model) => model.isDefault)
            ? [
                {
                  key: "__default__",
                  label: "Default",
                  checked: !routingOn && pickerSelectedModel === null,
                  disabled: busy || pendingModelChange !== null || !!inferenceError,
                  onSelect: () => selectModel(null, !routingOn && pickerSelectedModel === null),
                  testId: "composer-agent-model-default",
                },
              ]
            : []),
          ...modelOptions.map((model) => {
            const checked =
              !routingOn &&
              (composerFusion !== undefined && model.id === composerFusionOption?.id
                ? isFusionModelUid(pickerSelectedModel)
                : model.id === pickerSelectedModel);
            return {
              key: model.id,
              label: nativeModelLabel(model),
              checked,
              disabled: busy || pendingModelChange !== null || !!inferenceError,
              onSelect: () => selectModel(modelValueForKey(model.id), checked),
              testId: `composer-agent-model-${model.id}`,
              title: nativeModelTooltip(model),
              className: "whitespace-normal break-words",
              data: { "data-model-id": model.id },
              modelOption: model,
            };
          }),
          ...(pickerSelectedModel &&
          !isFusionModelUid(pickerSelectedModel) &&
          !modelOptions.some((model) => model.id === pickerSelectedModel)
            ? [
                {
                  key: "__current__",
                  label: `${shownModelSummary ?? "Default"} (current)`,
                  checked: !routingOn,
                  disabled: true,
                  className: "whitespace-normal break-words",
                  data: { "data-model-id": pickerSelectedModel },
                },
              ]
            : []),
        ],
      }
    : undefined;
  const buildEffortSection = (
    levels: readonly string[],
    current: string | null,
    routed: boolean,
    onSelect: (effort: string) => void,
  ): ComposerConfigSection => ({
    testId: "composer-agent-efforts",
    header: modelPickerKind === "pi" ? "Thinking level" : "Effort",
    choices: levels.map((effort) => ({
      key: effort,
      label: formatStatusEffortLabel(effort) ?? effort,
      checked: !routed && effort === current,
      disabled: routed || busy || pendingModelChange !== null,
      onSelect: () => onSelect(effort),
      testId: `composer-agent-effort-${effort}`,
      data: { "data-effort-level": effort },
    })),
  });
  const effortSection =
    showEffort && availableEfforts.length > 0
      ? buildEffortSection(availableEfforts, shownEffort, routingOn, selectEffort)
      : undefined;
  // Desktop menu: models first, each opening its own Effort flyout to the right.
  const nestedModelCandidate: ComposerConfigSection | undefined =
    !isMobile && modelSection && effortSection
      ? {
          ...modelSection,
          choices: modelSection.choices.map((choice) => {
            if (!choice.onSelect || choice.key === composerFusionOption?.id) return choice;
            const modelId = modelValueForKey(choice.key);
            const levels =
              modelPickerKind === "codex"
                ? codexEffortLevelsForModel(codexModelOptions, modelId)
                : availableEfforts;
            if (levels.length === 0) return choice;
            const efforts = buildEffortSection(
              levels,
              choice.checked ? shownEffort : null,
              routingOn,
              choice.checked ? selectEffort : (effort) => selectModelWithEffort(modelId, effort),
            );
            return {
              ...choice,
              // The row holds its name to one line, so its tooltip spells the name out.
              title:
                typeof choice.label === "string"
                  ? [choice.label, choice.title].filter(Boolean).join(" · ")
                  : choice.title,
              hint: choice.checked ? (effortLabel ?? undefined) : undefined,
              submenu: (
                <HarnessPickerSubContent
                  // Not the denser config menu: its rows share the height of the
                  // model row it opens from.
                  className="composer-agent-menu w-[13.75rem] max-w-[calc(100vw-2rem)] p-2"
                  sideOffset={-4}
                  data-testid="composer-agent-effort-menu"
                >
                  <ComposerConfigSections efforts={efforts} />
                </HarnessPickerSubContent>
              ),
            };
          }),
        }
      : undefined;
  // Only when the current model's row carries the flyout; otherwise (no catalog, a
  // current model outside it, or none known) the Effort section stays top-level.
  const effortsNested =
    nestedModelCandidate?.choices.some((choice) => choice.checked && choice.submenu) ?? false;
  const nestedModelSection = effortsNested ? nestedModelCandidate : modelSection;
  const fusionSections: readonly ComposerConfigSection[] | undefined =
    composerFusion !== undefined && fusionSelected && !routingOn
      ? buildFusionSections({
          descriptor: composerFusion,
          modelUid: pickerSelectedModel ?? composerFusion.default,
          testIdPrefix: "composer-agent",
          onChange: (modelUid) => selectModel(modelUid, modelUid === pickerSelectedModel),
          disabled: busy || pendingModelChange !== null,
        })
      : undefined;
  const staged = cycleDraft?.sessionId === conversationId ? cycleDraft : null;
  const appliedModelKey = modelSection?.choices.find((choice) => choice.checked)?.key;
  const appliedModelId =
    composerFusion !== undefined && pickerSelectedModel === "fusion"
      ? composerFusion.default
      : pickerSelectedModel;
  const cycleModel = staged?.model ? staged.model.id : pickerSelectedModel;
  const cycleRoutingOn = routingOn && staged?.model === undefined;
  const cycleEffortLevels =
    modelPickerKind === "codex" || modelPickerKind === "devin"
      ? codexEffortLevelsForModel(codexModelOptions, cycleModel)
      : availableEfforts;
  const stageModel = (
    key: string,
    id = key === appliedModelKey ? appliedModelId : modelValueForKey(key),
  ) => {
    const previous = cycleDraftRef.current;
    const levels =
      modelPickerKind === "codex" || modelPickerKind === "devin"
        ? codexEffortLevelsForModel(codexModelOptions, id)
        : availableEfforts;
    const effort = previous?.sessionId === conversationId ? previous.effort : undefined;
    const next = {
      sessionId: conversationId,
      model: { key, id },
      effort: effort !== undefined && levels.includes(effort) ? effort : undefined,
    };
    cycleDraftRef.current = next;
    setCycleDraft(next);
  };
  const stageEffort = (effort: string) => {
    const previous = cycleDraftRef.current;
    const next = {
      ...(previous?.sessionId === conversationId ? previous : {}),
      sessionId: conversationId,
      effort,
    };
    cycleDraftRef.current = next;
    setCycleDraft(next);
  };
  const cycleModelSection = modelSection && {
    ...modelSection,
    choices: modelSection.choices.map((choice) => ({
      ...choice,
      checked: staged?.model ? choice.key === staged.model.key : choice.checked,
      onSelect: choice.onSelect ? () => stageModel(choice.key) : undefined,
    })),
  };
  const cycleEffortSection: ComposerConfigSection | undefined =
    composerFusion !== undefined && isFusionModelUid(cycleModel) && !cycleRoutingOn
      ? buildFusionSections({
          descriptor: composerFusion,
          modelUid: cycleModel ?? composerFusion.default,
          testIdPrefix: "composer-agent",
          onChange: (modelUid) => stageModel(composerFusionOption!.id, modelUid),
          disabled: busy || pendingModelChange !== null,
        })[1]
      : (showEffort || modelPickerKind === "codex" || modelPickerKind === "devin") &&
          cycleEffortLevels.length > 0
        ? buildEffortSection(
            cycleEffortLevels,
            staged?.effort ?? shownEffort,
            cycleRoutingOn,
            stageEffort,
          )
        : undefined;
  const applyCycle = () => {
    const draft = cycleDraftRef.current;
    if (!draft || disabled || draft.sessionId !== currentConversationId()) {
      dismissPreview();
      return;
    }
    if (busyRef.current || pendingModelChange !== null) return;
    const modelChanged =
      draft.model !== undefined &&
      (draft.model.key !== appliedModelKey || draft.model.id !== appliedModelId);
    const effort =
      draft.effort !== undefined && cycleEffortLevels.includes(draft.effort)
        ? draft.effort
        : undefined;
    const effortChanged = effort !== undefined && effort !== selectedEffort;
    const modelChoice = modelSection?.choices.find((choice) => choice.key === draft.model?.key);
    if (
      (modelChanged && (!modelChoice?.onSelect || modelChoice.disabled)) ||
      (effortChanged && cycleRoutingOn)
    ) {
      dismissPreview();
      return;
    }
    if (!modelChanged && !effortChanged) {
      dismissPreview();
      return;
    }
    cancelCycle();
    void apply(async () => {
      if (modelChanged) await changeModel(draft.model!.id, effort);
      if (draft.sessionId !== currentConversationId()) return;
      if (effortChanged) await useChatStore.getState().setEffort(effort, ...target);
    }, modelChanged && modelPickWakesSession);
  };
  const { preview, dismissPreview } = useComposerConfigCycleHotkeys(
    cycleModelSection?.choices,
    cycleEffortSection?.choices.filter(({ key }) => key !== "__fast__"),
    // The window-wide hotkeys belong to the main composer's picker.
    sessionId === undefined && !disabled && !busy && pendingModelChange === null,
    busy || pendingModelChange !== null,
    staged ? { apply: applyCycle, cancel: cancelCycle } : undefined,
  );
  useEffect(() => dismissPreview(), [conversationId, disabled, dismissPreview]);
  const renderConfigContent = (listEfforts: boolean) => (
    <>
      {startingSession && (
        <div
          className="px-2 py-1 text-xs whitespace-normal text-muted-foreground"
          role="status"
          data-testid="composer-agent-starting-session"
        >
          Starting the session to switch models…
        </div>
      )}
      {costRoutingEligible && showModels && (
        <>
          <DropdownMenuItem
            disabled={busy || pendingModelChange !== null}
            onSelect={() => {
              cancelCycle();
              void apply(() =>
                useChatStore.getState().setCostControlMode(routingOn ? "off" : "on", ...target),
              );
            }}
            data-active={routingOn ? "true" : undefined}
            className="items-center text-13 data-[active=true]:bg-muted data-[active=true]:text-foreground dark:data-[active=true]:bg-muted/50"
          >
            <WandSparklesIcon className="size-4" />
            {SMART_ROUTING_LABEL}
          </DropdownMenuItem>
          <DropdownMenuSeparator />
        </>
      )}
      <ComposerConfigSections
        models={effortsNested ? nestedModelSection : modelSection}
        efforts={effortsNested || !listEfforts ? undefined : effortSection}
        extra={fusionSections}
      />
    </>
  );
  const harnessRowLabel = nativeAgent?.displayName ?? harnessLabel ?? "Session";
  useOfferHeaderHarnessEntry(
    offerHeaderEntry && conversationId && !disabled && configurable
      ? {
          sessionId: conversationId,
          // With no model resolved, the label falls back to the harness name: say it once.
          label:
            label && label !== harnessRowLabel ? `${harnessRowLabel} · ${label}` : harnessRowLabel,
          icon: <ComposerAgentIcon agent={iconAgent} />,
          open: (returnFocusTo) => {
            harnessReturnFocus.current = returnFocusTo ?? null;
            cancelCycle();
            setHarnessOpen(false);
            setMenuOpen(true);
          },
        }
      : null,
  );
  const picker = (
    <HarnessPicker
      contentSide={appearance === "header" ? "bottom" : "top"}
      cyclePreview={
        preview === "models"
          ? cycleModelSection
          : preview === "efforts"
            ? cycleEffortSection
            : undefined
      }
      cyclePreviewHint={
        staged ? "Applies after 2 seconds · Enter to apply · Esc to cancel" : undefined
      }
      onDismissCyclePreview={dismissPreview}
      open={menuOpen}
      onOpenChange={(next) => {
        if (!next || (!disabled && !busy && configurable)) setMenuOpen(next);
        if (!next) setHarnessOpen(false);
      }}
      trigger={{
        appearance,
        // A phone's chip is only an icon, so its name says which session and model it configures.
        label:
          appearance === "header"
            ? `Configure session: ${label && label !== harnessRowLabel ? `${harnessRowLabel}, ${label}` : harnessRowLabel}`
            : "Configure session",
        model: label,
        effort: effortLabel ?? undefined,
        icon: (
          <ComposerAgentIcon
            agent={iconAgent}
            className={appearance === "header" ? "size-5" : undefined}
          />
        ),
        disabled: busy || !configurable,
        "aria-disabled": disabled || busy || !configurable,
        className: disabled ? "cursor-default opacity-50" : undefined,
        testIdPrefix: "composer",
        "data-testid": "composer-config-gear",
        loading: modelLabelLoading && !routingOn,
        pending:
          (sessionModelSeeded || pendingModelChange !== null) &&
          (modelPickerKind === "claude" || modelPickerKind === "codex"),
      }}
      tooltip={
        <>
          <ComposerConfigTooltipRows rows={summary} />
          {modelPickerShortcutEnabled && (
            <span className="flex items-center gap-2 pt-1 text-muted-foreground">
              Open model picker
              <CompactShortcutKeys keys={MODEL_PICKER_KEYS} />
            </span>
          )}
        </>
      }
      tooltipTestId="composer-config-gear-tooltip"
      testId="composer-agent-menu"
      contentClassName={cn(
        "flex flex-col overflow-y-hidden",
        // A phone's menu holds effort, models and harness on one page, so it takes the
        // room it has rather than 40% of a short screen.
        isMobile && "max-h-[min(36rem,var(--radix-dropdown-menu-content-available-height))]",
        // Wide enough that five equal Effort columns fit "Medium" at the phone's 14px text,
        // down to a 360px screen, where the shared max width takes over.
        isMobile && "w-[22.5rem]",
      )}
    >
      {isMobile && harnessOpen && harnessLockedReason === null ? (
        <HarnessPickerConfigPage
          backTestId="composer-harness-back"
          testId="composer-harness-menu"
          onBack={() => setHarnessOpen(false)}
        >
          <HarnessSwitchChoices
            sessionId={conversationId ?? null}
            hostId={modelLabelHostId ?? null}
            onSwitched={closeMenu}
            current={nativeAgent}
            currentLabel={harnessRowLabel}
            currentIcon={<ComposerAgentIcon agent={iconAgent} />}
            inline
          />
        </HarnessPickerConfigPage>
      ) : (
        <>
          {/* A phone sets effort in one tap from the top; the model list below it scrolls. */}
          {isMobile && effortSection && <EffortSegments section={effortSection} />}
          {/* Only the models scroll; the Harness row stays pinned below them. */}
          <div
            className="flex min-h-0 shrink flex-col overflow-y-auto"
            data-testid="composer-agent-config-menu"
          >
            {renderConfigContent(!isMobile)}
          </div>
          <DropdownMenuSeparator className="shrink-0" />
          {harnessLockedReason !== null ? (
            <LockedHarnessRow
              currentLabel={harnessRowLabel}
              currentIcon={<ComposerAgentIcon agent={iconAgent} />}
              reason={harnessLockedReason}
            />
          ) : isMobile ? (
            <HarnessPickerConfigRow
              label="Harness"
              value={harnessRowLabel}
              valueIcon={<ComposerAgentIcon agent={iconAgent} />}
              open={harnessOpen}
              onOpenChange={setHarnessOpen}
              isMobile
              disabled={busy}
              testId="composer-harness-row"
              valueTestId="composer-harness-current"
              configTestId="composer-harness-menu"
            >
              {null}
            </HarnessPickerConfigRow>
          ) : (
            <HarnessSwitchRow
              sessionId={conversationId ?? null}
              hostId={modelLabelHostId ?? null}
              onSwitched={closeMenu}
              current={nativeAgent}
              currentLabel={harnessRowLabel}
              currentIcon={<ComposerAgentIcon agent={iconAgent} />}
            />
          )}
        </>
      )}
    </HarnessPicker>
  );
  const routing = costRoutingEligible &&
    showModels && {
      active: routingOn,
      unavailableReason: busy || pendingModelChange !== null ? MODEL_BUSY_REASON : undefined,
      select: () => {
        cancelCycle();
        void apply(() => useChatStore.getState().setCostControlMode("on", ...target));
      },
    };
  // The picker keeps its place as a source comes and goes, so it never remounts; without a
  // source the ⌘K settings never mount and their hooks never run.
  return (
    <>
      {paletteSettingsSource !== undefined && (
        <ComposerPaletteSettings
          source={paletteSettingsSource}
          models={disabled ? undefined : modelSection}
          efforts={disabled ? undefined : effortSection}
          effortRouted={routingOn}
          routing={routing || undefined}
        />
      )}
      {renderIcon?.(<ComposerAgentIcon agent={iconAgent} />)}
      {picker}
    </>
  );
});

/** The most effort levels a phone menu fits in one even row of 44px tap targets. */
const EVEN_EFFORT_ROW_MAX = 5;

/**
 * The effort levels as one segmented row, so a phone changes effort in a single tap. Each
 * segment is a menu radio item, so arrow keys reach it like any other row in the menu. Up to
 * five levels share one row evenly, as the shared segmented control's segments do; a longer
 * ladder (Pi's has seven) can't fit a phone menu in one row, so it wraps instead.
 */
function EffortSegments({ section }: { section: ComposerConfigSection }) {
  const label = typeof section.header === "string" ? section.header : "Effort";
  const evenRow = section.choices.length <= EVEN_EFFORT_ROW_MAX;
  return (
    <div className="shrink-0 pb-1" data-testid={section.testId}>
      <PickerSectionHeader>{section.header}</PickerSectionHeader>
      <DropdownMenuPrimitive.RadioGroup
        aria-label={label}
        value={section.choices.find((choice) => choice.checked)?.key ?? ""}
        className={cn(
          "mx-1 gap-0.5 rounded-lg bg-muted p-0.5",
          evenRow ? "grid auto-cols-fr grid-flow-col" : "flex flex-wrap",
        )}
      >
        {section.choices.map((choice) => (
          <DropdownMenuPrimitive.RadioItem
            key={choice.key}
            value={choice.key}
            disabled={choice.disabled}
            data-testid={choice.testId}
            {...choice.data}
            // Keep the menu open, and save even a level that is only checked as the model's
            // default, as the desktop Effort list does.
            onSelect={(event) => {
              event.preventDefault();
              choice.onSelect?.();
            }}
            className={cn(
              "mobile-touch-target flex min-h-8 cursor-pointer items-center justify-center rounded-md text-xs text-muted-foreground outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring data-[disabled]:cursor-default data-[disabled]:opacity-50 data-[highlighted]:text-foreground",
              // Equal columns share the fixed width, so side padding would only squeeze the label.
              evenRow ? "px-0" : "min-w-fit flex-1 px-1.5",
              choice.checked && "bg-background text-foreground shadow-sm ring-1 ring-border",
            )}
          >
            {choice.label}
          </DropdownMenuPrimitive.RadioItem>
        ))}
      </DropdownMenuPrimitive.RadioGroup>
    </div>
  );
}

/** Harnesses the switch row offers, in the home composer's picker order. */
const HARNESS_SWITCH_CHOICES = ["claude-native", "codex-native", "pi-native"]
  .map((harness) => nativeCodingAgentForHarness(harness))
  .filter((spec): spec is NativeCodingAgentSpec => spec !== undefined);
/** A full Claude model id reads by its family ("Opus"); any other label stays as it is. */
function claudeFamilyOr(label: string): string {
  return claudeModelFamilyLabel(label) ?? label;
}

const HARNESS_OTHER_CHOICES = NATIVE_CODING_AGENTS.filter(
  (spec) => !HARNESS_SWITCH_CHOICES.includes(spec),
);

/** The Harness row for someone who can't switch it: the current harness and why it's locked. */
function LockedHarnessRow({
  currentLabel,
  currentIcon,
  reason,
}: {
  currentLabel: string;
  currentIcon: ReactNode;
  reason: string;
}) {
  return (
    <DropdownMenuItem
      disabled
      className="mobile-touch-target min-h-8 flex-col items-stretch gap-0.5 text-13 data-disabled:opacity-100"
      data-testid="composer-harness-row"
      aria-label={`Harness: ${currentLabel}. ${reason}`}
      textValue="Harness"
    >
      <span className="flex items-center gap-2 opacity-60">
        <span className="flex-1 text-muted-foreground">Harness</span>
        <span className="flex min-w-0 items-center gap-1.5" data-testid="composer-harness-current">
          {currentIcon}
          <span className="truncate">{currentLabel}</span>
        </span>
      </span>
      <span className="text-xs text-muted-foreground" data-testid="composer-harness-locked-reason">
        {reason}
      </span>
    </DropdownMenuItem>
  );
}

/**
 * The menu's one Harness row, showing the session's harness and listing the
 * others. Picking one switches the running session in place.
 */
function HarnessSwitchRow({
  sessionId,
  hostId,
  current,
  currentLabel,
  currentIcon,
  onSwitched,
}: {
  sessionId: string | null;
  hostId: string | null;
  current: NativeCodingAgentSpec | undefined;
  currentLabel: string;
  currentIcon: ReactNode;
  onSwitched: () => void;
}) {
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger
        className="mobile-touch-target min-h-8 text-13"
        data-testid="composer-harness-row"
        aria-label={`Harness: ${currentLabel}`}
        textValue="Harness"
      >
        <span className="flex-1 text-muted-foreground">Harness</span>
        <span className="flex min-w-0 items-center gap-1.5" data-testid="composer-harness-current">
          {currentIcon}
          <span className="truncate">{currentLabel}</span>
        </span>
      </DropdownMenuSubTrigger>
      <HarnessPickerSubContent
        className="composer-agent-menu w-[15rem] max-w-[calc(100vw-2rem)] p-2"
        sideOffset={-4}
        data-testid="composer-harness-menu"
      >
        {/* Mounted only while open, so the catalog read and switch hook stay off the composer. */}
        <HarnessSwitchChoices
          sessionId={sessionId}
          hostId={hostId}
          current={current}
          currentLabel={currentLabel}
          currentIcon={currentIcon}
          onSwitched={onSwitched}
        />
      </HarnessPickerSubContent>
    </DropdownMenuSub>
  );
}

function HarnessSwitchChoices({
  sessionId,
  hostId,
  current,
  currentLabel,
  currentIcon,
  onSwitched,
  inline = false,
}: {
  sessionId: string | null;
  hostId: string | null;
  current: NativeCodingAgentSpec | undefined;
  currentLabel: string;
  currentIcon: ReactNode;
  onSwitched: () => void;
  /** On a phone's page, the other harnesses list in place; a nested flyout doesn't fit. */
  inline?: boolean;
}) {
  const switchHarness = useSwitchSessionHarness(sessionId ?? "");
  // From the mutation cache, so a switch begun before the menu closed still counts.
  const pendingAgentId = usePendingHarnessSwitch(sessionId ?? "");
  const switching = pendingAgentId !== undefined;
  const catalog = useQuery({
    queryKey: AGENT_CATALOG_QUERY_KEY,
    queryFn: fetchAgentCatalog,
    staleTime: 30_000,
  });
  // The server switches by agent id; only built-ins it serves can be targets.
  const builtinIds = useMemo(() => {
    const ids = new Map<string, string>();
    for (const agent of catalog.data?.agents ?? []) {
      if (agent.builtin !== false && !catalog.data?.suppressedNames.has(agent.name)) {
        ids.set(agent.name, agent.id);
      }
    }
    return ids;
  }, [catalog.data]);
  // Only harnesses set up on the session's host are offered. A host that isn't listed, or
  // never reported readiness, gates nothing.
  const hosts = useHosts({ includeSandbox: true, enabled: hostId !== null });
  const host = hostId === null ? undefined : hosts.data?.find((entry) => entry.host_id === hostId);
  // An offline host's last report still says what's set up; a switch applies on its next wake.
  const setUp = (spec: NativeCodingAgentSpec) =>
    host === undefined ||
    harnessReadinessOnHost(spec.harness, { ...host, status: "online" }).selectable;
  // Rows wait for the host's report, so none vanish under the pointer once it lands.
  const hostPending = hostId !== null && hosts.isPending;
  const listed = current !== undefined && HARNESS_SWITCH_CHOICES.includes(current);
  const choices = HARNESS_SWITCH_CHOICES.filter((spec) => spec === current || setUp(spec));
  // Held back until the host reports, so Other… never shows only to vanish.
  const others = hostPending
    ? []
    : HARNESS_OTHER_CHOICES.filter(
        (spec) => spec !== current && builtinIds.has(spec.agentName) && setUp(spec),
      );
  const keepOpen = (event: Event) => event.preventDefault();
  const pick = (spec: NativeCodingAgentSpec) => (event: Event) => {
    event.preventDefault();
    const agentId = builtinIds.get(spec.agentName);
    if (spec === current || agentId === undefined || sessionId === null) return;
    if (switching) return;
    // The promise settles even if the menu unmounts first, unlike mutate's callbacks.
    switchHarness.mutateAsync(agentId).then(
      () => onSwitched(),
      (error: Error) => toast.error(`Couldn't switch to ${spec.displayName}: ${error.message}`),
    );
  };
  const choice = (spec: NativeCodingAgentSpec) => {
    const pending = switching && pendingAgentId === builtinIds.get(spec.agentName);
    return (
      <DropdownMenuCheckboxItem
        key={spec.key}
        checked={spec === current}
        disabled={
          spec !== current &&
          (sessionId === null || switching || hostPending || !builtinIds.has(spec.agentName))
        }
        onSelect={pick(spec)}
        className="mobile-touch-target"
        data-testid={`composer-harness-${spec.key}`}
      >
        <span className="flex min-w-0 flex-1 items-center gap-2">
          <ComposerAgentIcon agent={{ name: spec.agentName, harness: spec.harness }} />
          {spec.displayName}
        </span>
        {pending && <span className="text-xs text-muted-foreground">Switching…</span>}
      </DropdownMenuCheckboxItem>
    );
  };
  return (
    <>
      <PickerSectionHeader>Harness</PickerSectionHeader>
      {!listed && (
        <DropdownMenuCheckboxItem
          checked
          onSelect={keepOpen}
          className="mobile-touch-target"
          title={currentLabel}
        >
          <span className="flex min-w-0 flex-1 items-center gap-2">
            {currentIcon}
            <span className="min-w-0 truncate">{currentLabel}</span>
          </span>
        </DropdownMenuCheckboxItem>
      )}
      {choices.map(choice)}
      {/* With nothing beyond the listed harnesses, the list ends at its last real choice. */}
      {others.length === 0 ? null : inline ? (
        <>
          <PickerSectionHeader>Other</PickerSectionHeader>
          {others.map(choice)}
        </>
      ) : (
        <DropdownMenuSub>
          <DropdownMenuSubTrigger
            className="mobile-touch-target"
            data-testid="composer-harness-other"
          >
            Other…
          </DropdownMenuSubTrigger>
          <HarnessPickerSubContent
            className="composer-agent-menu w-[15rem] max-w-[calc(100vw-2rem)] p-2"
            sideOffset={-4}
            data-testid="composer-harness-other-menu"
          >
            {others.map(choice)}
          </HarnessPickerSubContent>
        </DropdownMenuSub>
      )}
    </>
  );
}

/**
 * Label/value rows summarizing the session's live run-config, for the gear
 * icon's hover tooltip. Mirrors the new-session summary but with in-session
 * values. The Permissions row lives in the modal itself, not this summary.
 */
function useSessionConfigSummary({
  sessionId,
  harnessLabel,
  harnessDefaultEffort,
  showModels,
  showEffort,
  codexModelOptions,
  effectiveModel,
  modelLabel,
  costRoutingEligible,
}: {
  sessionId: string | undefined;
  harnessLabel: string | null;
  /** The effort the harness's default model runs at, while no effort is chosen. */
  harnessDefaultEffort: string | null;
  showModels: boolean;
  showEffort: boolean;
  codexModelOptions: readonly NativeModelOption[];
  effectiveModel: string | null;
  modelLabel: string | null;
  costRoutingEligible: boolean;
}): { label: string; value: string }[] {
  const selectedEffort = useSessionEffort(sessionId);
  const costControlModeOverride = useSessionField(sessionId, (s) => s.costControlModeOverride);
  const routingOn = costRoutingEligible && costControlModeOverride === "on";

  const rows: { label: string; value: string }[] = [];
  if (harnessLabel) rows.push({ label: "Harness", value: harnessLabel });
  if (showModels) {
    rows.push({
      label: "Model",
      value: routingOn ? SMART_ROUTING_LABEL : (modelLabel ?? "Default"),
    });
  }
  // Suppress Effort while routing is on: the router picks the model and its
  // effort per turn, so a pinned effort doesn't apply and would mislead.
  if (showEffort && !routingOn) {
    const effortValue = formatStatusEffortLabel(selectedEffort ?? harnessDefaultEffort);
    if (effortValue) rows.push({ label: "Effort", value: effortValue });
  }
  if (!routingOn) {
    const source =
      findNativeModelOption(codexModelOptions, effectiveModel)?.source ??
      codexModelOptions.find((option) => option.source)?.source;
    rows.push(...modelConfigurationSourceRows(source));
  }
  return rows;
}

/**
 * The effort this conversation is actually at.
 *
 * `sessionReasoningEffort` is conversation-scoped, so two live conversations at
 * different efforts each read their own.
 */
function useSessionEffort(sessionId: string | undefined): string | null {
  return useSessionField(sessionId, (s) => s.sessionReasoningEffort);
}

/**
 * Resolve the session's live model + its picker option list from the store,
 * per harness family. Shared by the AgentPicker trigger, the gear config
 * modal, and the gear hover summary so all three agree on what "the current
 * model" is (the resolution differs by wrapper — see the inline notes).
 *
 * @param modelPickerKind Native picker family, or ``null`` for SDK/bundle.
 * @param codexModelOptions Server-provided model options (codex/cursor/…).
 */
function useResolvedComposerModel(
  targetSessionId: string | undefined,
  modelPickerKind: NativeModelPickerKind | null,
  codexModelOptions: readonly NativeModelOption[],
  modelLabelOptions: readonly NativeModelOption[],
  hostId: string | null | undefined,
) {
  const sessionId = useTargetConversationId(targetSessionId);
  const agentId = useSessionField(targetSessionId, (s) => s.boundAgentId);
  const harness = useSessionField(targetSessionId, (s) => s.sessionHarness);
  const sessionModelOverride = useSessionField(targetSessionId, (s) => s.sessionModelOverride);
  const sessionModelSeeded = useSessionField(targetSessionId, (s) => s.sessionModelSeeded);
  const reportedModel = useSessionField(targetSessionId, (s) => s.llmModel);
  const budgetMovedModel = useSessionField(targetSessionId, (s) => s.budgetMovedModel);
  // A budget fallback the pane hasn't taken yet is the one request shown as the
  // model: the server hands it to the pane with the next message, so it's what
  // the next turn runs.
  const llmModel =
    budgetMovedModel !== null && budgetMovedModel === sessionModelOverride
      ? budgetMovedModel
      : reportedModel;
  const nativeVendorOwnsModel = useSessionField(targetSessionId, (s) => s.nativeVendorOwnsModel);

  // Native model pickers populate from the snapshot's runner-backed
  // ``model_options`` field. Claude's rows are the aliases pinned to the
  // launch-time Databricks catalog; Codex carries richer effort metadata.
  const usesServerModelOptions =
    modelPickerKind === "claude" ||
    modelPickerKind === "codex" ||
    modelPickerKind === "cursor" ||
    modelPickerKind === "kiro" ||
    modelPickerKind === "pi" ||
    modelPickerKind === "opencode" ||
    modelPickerKind === "devin" ||
    modelPickerKind === "acp" ||
    modelPickerKind === "configured";
  const modelOptions: readonly {
    id: string;
    model?: string;
    label?: string;
    displayName?: string;
    isDefault?: boolean;
  }[] = usesServerModelOptions ? codexModelOptions : [];
  const isNativeModelPicker = modelPickerKind !== null;

  // The harness's own report is the display authority for claude-/codex-
  // native sessions: `llmModel` carries the verbatim reported model (the
  // launch's own report, or an in-pane switch), and the chip, the gear
  // highlight, and the hover summary all resolve from it alone. The user's
  // request (`sessionModelOverride`) is input, never display state — rendering
  // a request as if it were truth is exactly how a record/pane divergence hides.
  const isReportedModelPicker = modelPickerKind === "claude" || modelPickerKind === "codex";
  const reportedPickerModel = selectedModelForPicker(
    modelPickerKind,
    codexModelOptions,
    sessionModelOverride,
    llmModel,
  );
  // A 1M session keeps its plain row (and that row's Effort flyout) in a catalog
  // with no 1M rows. Picks on that row send the 1M model, so they keep its context.
  const standInRow = isReportedModelPicker
    ? extendedContextBaseRow(codexModelOptions, reportedPickerModel)
    : null;
  const modelRowStandIn =
    standInRow && reportedPickerModel ? { row: standInRow, model: reportedPickerModel } : null;
  const pickerSelectedModel = standInRow ?? reportedPickerModel;
  const effectiveModel = sessionModelSeeded
    ? (sessionModelOverride ?? llmModel)
    : nativeVendorOwnsModel
      ? modelPickerKind === "cursor" || modelPickerKind === "kiro"
        ? sessionModelOverride
        : modelPickerKind === "opencode" || modelPickerKind === "pi" || modelPickerKind === "devin"
          ? (sessionModelOverride ?? llmModel)
          : null
      : isReportedModelPicker
        ? llmModel
        : (sessionModelOverride ?? llmModel);
  const {
    label: modelLabel,
    loading: modelLabelLoading,
    unavailable: modelLabelUnavailable,
  } = useSessionModelLabel(
    { sessionId, hostId: hostId ?? null, agentId, harness },
    effectiveModel,
    modelLabelOptions,
    usesServerModelOptions,
    hostId !== undefined &&
      !sessionModelSeeded &&
      (!isReportedModelPicker || effectiveModel === llmModel),
    codexModelOptions,
  );
  return {
    llmModel,
    usesServerModelOptions,
    modelOptions,
    isNativeModelPicker,
    pickerSelectedModel,
    modelRowStandIn,
    effectiveModel,
    modelLabel,
    modelLabelLoading,
    modelLabelUnavailable,
    // Claude and Codex launch their default when nothing is requested, so
    // before the first report the chip can name it. Other vendors may run a
    // model picked in their own UI, which the session can't see.
    runsHarnessDefaultModel:
      isReportedModelPicker && effectiveModel === null && !sessionModelOverride,
  };
}
