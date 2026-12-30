// Canonical model / effort label formatting for the composer, shared by the
// landing dialog and the in-session chat composer so both surfaces render the
// same label for the same model.
//
// Pure leaf module (no React, no store) so the landing screen, the chat page,
// the harness config controls, and the store can all depend on one source of
// truth without a circular import.

import { CLAUDE_NATIVE_MODELS } from "@/lib/claudeNativeModels";
import { comparableModelId, findNativeModelOption } from "@/lib/codexNativeModels";
import { fusionModelLabel, isFusionModelUid } from "@/lib/devinFusion";
import type { NativeModelOption } from "@/lib/types";

const DISPLAY_ONLY_CATALOG_PREFIXES = ["databricks-", "system.ai."] as const;

/** The native-catalog fields a model label is built from. A superset like
 *  {@link NativeModelOption} is assignable to this. */
export interface NativeModelLabelFields {
  id: string;
  model?: string;
  displayName?: string;
  isDefault?: boolean;
}

export function nativeModelLabel(option: NativeModelLabelFields): string {
  const label = option.displayName ?? option.model ?? option.id;
  // Some provider catalogs repeat the transport id as their display name.
  // Hide its mechanical namespace while preserving real advertised labels.
  const isTransportLabel = [option.id, option.model].some(
    (id) => id != null && (label === id || label === id.slice(id.indexOf("/") + 1)),
  );
  if (option.displayName != null && !isTransportLabel) return label;
  for (const prefix of DISPLAY_ONLY_CATALOG_PREFIXES) {
    if (label.startsWith(prefix)) return label.slice(prefix.length);
  }
  return label;
}

/** Hover text for a picker row: the exact model id it launches, which a family
 *  label such as "Opus" leaves out. None when the label already shows that id,
 *  or for a Fusion row, which launches the combo picked in its own selectors. */
export function nativeModelTooltip(
  option: NativeModelLabelFields & Pick<NativeModelOption, "fusion">,
): string | undefined {
  if (option.fusion !== undefined) return undefined;
  const id = option.model ?? option.id;
  return id === nativeModelLabel(option) ? undefined : id;
}

export function defaultModelLabel(options: readonly NativeModelLabelFields[]): string {
  const defaultOption = options.find((option) => option.isDefault);
  return defaultOption ? `Default (${nativeModelLabel(defaultOption)})` : "Default";
}

// A gateway or provider prefix ("us.anthropic.", "gw-"), an optional leading version
// ("3-5-"), the family, then the major version that follows it.
const CLAUDE_MODEL_ID =
  /^(?:\S*?[-./])?claude-(?:\d[\d.-]*-)?(fable|opus|sonnet|haiku)(?:[-_](\d+)(?![\d.]))?(?![a-z])/i;

/** The family name ("Opus") of a pinned Claude model id such as ``claude-opus-4-5``, for a
 *  trigger with no catalog name to show; ``null`` for anything else, aliases included. */
export function claudeModelFamilyLabel(value: string): string | null {
  const match = CLAUDE_MODEL_ID.exec(value.trim());
  if (!match) return null;
  const family = match[1].toLowerCase();
  const id = family === "sonnet" && match[2] === "5" ? "sonnet_5" : family;
  return CLAUDE_NATIVE_MODELS.find((model) => model.id === id)?.label ?? null;
}

// A Claude model id's family and version ("claude-opus-5-5", "x.y.claude-sonnet-4-5-20250929").
// Only a release date or provider revision may follow, so a custom endpoint
// ("claude-opus-4-5-finetune") or a 1M variant keeps its raw id rather than passing as the stock model.
const CLAUDE_MODEL_VERSION_ID =
  /^(?:\S*?[-./])?claude-(fable|opus|sonnet|haiku)-(\d)(?:-(\d{1,2}))?(?:[-@]\d{8})?(?:-v\d+(?::\d+)?)?$/i;

/** A readable name ("Claude Opus 5.5") for a Claude model id that no catalog names, else ``null``. */
export function claudeModelNameFromId(value: string): string | null {
  const match = CLAUDE_MODEL_VERSION_ID.exec(value.trim());
  if (!match) return null;
  const family = match[1].charAt(0).toUpperCase() + match[1].slice(1).toLowerCase();
  const version = match[3] === undefined ? match[2] : `${match[2]}.${match[3]}`;
  return `Claude ${family} ${version}`;
}

export function compactModelTriggerLabel(value: string): string {
  const withoutDefault = /^Default \((.*)\)$/.exec(value)?.[1] ?? value;
  return withoutDefault.replace(/\s*\((\d+(?:\.\d+)?[KMG]) context\)/gi, " $1");
}

/** Resolve display names across catalog spellings without losing context variants. */
export function findModelLabelOption(
  options: readonly NativeModelOption[],
  model: string | null,
): NativeModelOption | null {
  const raw = model?.trim();
  if (!raw) return null;
  const exact =
    options.find((option) => option.id === raw) ?? options.find((option) => option.model === raw);
  if (exact) return exact;
  const extendedContext = raw.toLowerCase().endsWith("[1m]");
  const sameContext = options.filter(
    (option) =>
      (option.model ?? option.id ?? "").toLowerCase().endsWith("[1m]") === extendedContext,
  );
  return findNativeModelOption(sameContext, raw) ?? catalogNamesake(sameContext, raw);
}

/**
 * The bare row a workspace catalog id names: Claude Code reports
 * `<catalog>.<schema>.claude-opus-5-5` for the session's `claude-opus-5-5` row.
 */
function catalogNamesake(
  options: readonly NativeModelOption[],
  raw: string,
): NativeModelOption | null {
  const parts = raw.split(".");
  if (parts.length !== 3 || parts.some((part) => !part.trim())) return null;
  const bare = comparableModelId(parts[2]);
  const matches = options.filter((option) =>
    [option.id, option.model].some(
      (value) =>
        typeof value === "string" &&
        value.split(".").length !== 3 &&
        comparableModelId(value) === bare,
    ),
  );
  return matches.length === 1 ? matches[0] : null;
}

export function formatStatusModelLabel(
  model: string | null,
  codexModelOptions: readonly NativeModelOption[] = [],
): string | null {
  const raw = model?.trim();
  if (!raw) return null;
  if (isFusionModelUid(raw)) {
    const descriptor = codexModelOptions.find((candidate) => candidate.fusion)?.fusion;
    if (descriptor) return fusionModelLabel(descriptor, raw);
  }
  const option = findModelLabelOption(codexModelOptions, raw);
  return option ? nativeModelLabel(option) : raw;
}

/** Normalize a reasoning-effort value to its display label — the single place
 *  ``xhigh`` becomes ``xHigh``. Any other value is capitalized. */
export function normalizeEffortLabel(effort: string): string {
  if (effort.toLowerCase() === "xhigh") return "xHigh";
  return effort.charAt(0).toUpperCase() + effort.slice(1);
}

/** Display label for a reasoning-effort value, or ``null`` when unset. */
export function formatStatusEffortLabel(effort: string | null): string | null {
  if (!effort) return null;
  return normalizeEffortLabel(effort);
}

/**
 * Compose the current model and effort for the composer status tray.
 *
 * @param model - Model override or bound model id.
 * @param effort - Current reasoning effort override, if any.
 * @returns Compact label such as ``"gpt-5.5 xHigh"``, or ``null`` when neither is known.
 */
export function formatModelEffortStatusLabel(
  model: string | null,
  effort: string | null,
  codexModelOptions: readonly NativeModelOption[] = [],
): string | null {
  const modelLabel = formatStatusModelLabel(model, codexModelOptions);
  const effortLabel = formatStatusEffortLabel(effort);
  const parts = [modelLabel, effortLabel].filter((p): p is string => p != null && p.length > 0);
  return parts.length > 0 ? parts.join(" ") : null;
}
