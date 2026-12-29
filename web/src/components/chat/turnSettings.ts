// Model and effort changes recorded in an assistant turn. Their receipts
// (`/model …`, `/effort …`) used to render as a one-line "Command model …"
// row under the reply, truncating the id; the reply's info popover shows them
// in full instead.

import { slashCommandDisplayName } from "@/lib/blocks";
import type { RenderItem } from "@/lib/renderItems";

/** The model and effort a turn switched to, when it ran those commands. */
export interface TurnSettings {
  model?: string;
  effort?: string;
}

const SETTING_COMMANDS = { model: "model", effort: "effort" } as const;
type SettingKey = keyof typeof SETTING_COMMANDS;

// Acknowledgements Claude Code writes when the command carries no argument
// text, e.g. "Set model to Opus 5.5 (claude-opus-5-5)".
const ACKNOWLEDGEMENTS: Record<SettingKey, RegExp> = {
  model: /^Set model to\s+(.+?)(?:\s+and saved\b.*)?$/is,
  effort: /^Set effort level to\s+(.+?)(?:\s*[(:].*)?$/is,
};

function settingKey(item: RenderItem): SettingKey | null {
  if (item.kind !== "slash_command" || item.slashKind !== "command") return null;
  const name = slashCommandDisplayName(item.name).toLowerCase();
  return name === SETTING_COMMANDS.model || name === SETTING_COMMANDS.effort ? name : null;
}

function settingValue(
  key: SettingKey,
  item: Extract<RenderItem, { kind: "slash_command" }>,
): string | null {
  const args = item.arguments.trim();
  if (args) return args;
  const output = item.output?.trim();
  if (!output) return null;
  return output.match(ACKNOWLEDGEMENTS[key])?.[1]?.trim() || null;
}

/**
 * Split a turn's items into what the reply body shows and the settings it
 * changed. Every `/model` and `/effort` receipt leaves the body; the last value
 * of each wins. Returns the input array unchanged when there is nothing to drop,
 * so memoized consumers keep their identity.
 */
export function splitTurnSettings(items: RenderItem[]): {
  items: RenderItem[];
  settings: TurnSettings | null;
} {
  if (!items.some((item) => settingKey(item) !== null)) return { items, settings: null };
  const kept: RenderItem[] = [];
  const settings: TurnSettings = {};
  for (const item of items) {
    const key = settingKey(item);
    if (key === null) {
      kept.push(item);
      continue;
    }
    const value = settingValue(key, item as Extract<RenderItem, { kind: "slash_command" }>);
    if (value) settings[key] = value;
  }
  return {
    items: kept,
    settings: settings.model || settings.effort ? settings : null,
  };
}
